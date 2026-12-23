"""What the showcase display shows right now, and the background work that keeps it current.

Sources, all of them optional:

* recordings folder   -> latest clip and crack results per position (``ClipIndex``)
* MQTT                -> load cycles of the testing machine, moving drives, camera angles
* camera app (HTTP)   -> which camera is recording

A missing source leaves a gap on the display, it never stops it.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx
from pydantic import BaseModel, ValidationError

from backend.kreuzstoss_store import load_kreuzstoss_config
from backend.mqtt.client import MqttClient
from backend.mqtt.load_cycles import LoadCycleTracker
from backend.mqtt.models import DrivePosition, IMUAngle
from backend.mqtt.topics import Topics

from .clips import Candidate, ClipIndex, Crack, angle_between, thin_out
from .config import REPO_ROOT, ModelConfig, PositionConfig, ScenesConfig, ShowcaseSettings
from .preview import make_preview
from .timelapse import Timelapse, TimelapseMaker, still_folder

logger = logging.getLogger(__name__)

_MAX_ATTEMPTS = 5          # per clip; the recorder may still be closing the newest file
_CURVE_POINTS = 160        # per position, more than a screen can resolve
_RETRY_S = 10.0
_STORE_COUNT_EVERY_S = 30.0
_STATUS_POLL_S = 2.0
_MOVE_TIMEOUT_S = 60.0     # a drive that "moves" longer has lost its connection
_ANGLE_FRESH_S = 5.0       # the camera app sends two angles per second
_USUAL_TILT_DEG = 45.0
_KEEP_PREVIEWS_S = 600.0   # browsers may still be playing a replaced clip
_PREVIEW_NAME = re.compile(
    r"[0-9a-f]{16}_(\d+_[\d.]+_\d+\.mp4|timelapse\.mp4|timelapse\.json)"
)


# ---------------------------------------------------------------------------
# API models (mirrored in frontend/src/display/types.ts)
# ---------------------------------------------------------------------------

class CycleState(BaseModel):
    count: int
    frequency_hz: float   # 0 while the machine stands still
    fresh: bool           # False = counter offline, count is the last known one
    age_s: float
    target: int | None


class ClipState(BaseModel):
    id: str
    url: str
    age_s: float
    load_cycles: int | None
    analysed: bool
    cracks: list[Crack]
    longest_mm: float | None
    cracks_drawn_in: bool


class TimelapseState(BaseModel):
    id: str
    url: str
    data_url: str


class CurvePoint(BaseModel):
    time: float  # seconds since the epoch
    load_cycles: int | None
    length_mm: float


class PositionState(BaseModel):
    id: str
    label: str
    cam_id: str
    side: str
    spot: str
    rotate_180: bool
    clip: ClipState | None
    timelapse: TimelapseState | None
    curve: list[CurvePoint]


class CameraState(BaseModel):
    cam_id: str
    side: str
    tilt_deg: float  # 0 = level, positive = looks up
    live: bool       # False = nobody measures it right now, angle of the last recording


class Activity(BaseModel):
    recording: str | None = None  # cam_id
    moving: list[str] = []        # cam_ids
    next_cycle_in_s: float | None = None


class ShowcaseState(BaseModel):
    demo: bool
    title: str
    specimen: str
    intro: str
    has_logo: bool
    cycles: CycleState | None  # None = no counter was ever connected
    positions: list[PositionState]
    clip_count: int
    analysed_count: int
    activity: Activity
    cameras: list[CameraState]
    scenes: ScenesConfig
    model: ModelConfig


# ---------------------------------------------------------------------------
# Display
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class _Shown:
    candidate: Candidate
    preview: Path


class Showcase:
    def __init__(
        self,
        settings: ShowcaseSettings,
        tracker: LoadCycleTracker,
        demo: Callable[[Showcase], Awaitable[None]] | None = None,
    ) -> None:
        """``demo`` runs in place of the MQTT and camera app connections."""
        self.settings = settings
        self.tracker = tracker
        self._demo = demo

        self.app_status: dict[str, Any] = {}  # last answer of /api/kreuzstoss/status
        self._app_save_dir: str | None = None
        self._http: httpx.AsyncClient | None = None
        self._moving: dict[tuple[str, str], float] = {}  # (cam_id, axis) -> since
        self._rolls: dict[str, tuple[float, float]] = {}  # cam_id -> roll angle, time

        self._index = ClipIndex(self.recordings_dir(), settings.positions)
        self._index_updated = asyncio.Event()
        self._reported_unmatched = 0

        self._previews = settings.preview.cache_dir / "previews"
        self._shown: dict[str, _Shown] = {}
        self._attempts: dict[str, int] = {}
        self._files: dict[str, Path] = {}  # name -> file, what the browser may ask for
        self._timelapses = self._timelapse_makers()

        self._count_file = settings.preview.cache_dir / "last_count.json"
        self._stored_count: tuple[int, float] | None = None  # count, wall clock time

    # ---------------------- state for the browser ----------------------
    def state(self) -> ShowcaseState:
        s = self.settings
        return ShowcaseState(
            demo=self._demo is not None,
            title=s.title,
            specimen=s.specimen or self._index.root.name,
            intro=s.intro,
            has_logo=s.logo is not None and s.logo.is_file(),
            cycles=self._cycles(),
            positions=[self._position(p) for p in s.positions],
            clip_count=self._index.clip_count,
            analysed_count=self._index.analysed_count,
            activity=self._activity(),
            cameras=self._cameras(),
            scenes=s.scenes,
            model=s.model,
        )

    def file(self, name: str) -> Path | None:
        return self._files.get(name)

    def _position(self, p: PositionConfig) -> PositionState:
        shown = self._shown.get(p.id)
        maker = self._timelapses.get(p.id)
        curve = thin_out(self._index.growth.get(p.id, []), _CURVE_POINTS)
        return PositionState(
            id=p.id, label=p.label, cam_id=p.cam_id, side=p.side, spot=p.spot,
            rotate_180=p.rotate_180,
            clip=_clip_state(shown) if shown else None,
            timelapse=_timelapse_state(maker.current) if maker and maker.current else None,
            curve=[
                CurvePoint(
                    time=point.recorded_at.timestamp(),
                    load_cycles=point.load_cycles,
                    length_mm=point.length_mm,
                )
                for point in curve
            ],
        )

    def _cycles(self) -> CycleState | None:
        target = self.settings.target_cycles
        reading = self.tracker.read()
        if reading is not None:
            running = reading.fresh and reading.running is not False
            return CycleState(
                count=reading.count,
                frequency_hz=(reading.frequency_hz or 0.0) if running else 0.0,
                fresh=reading.fresh, age_s=reading.age_s, target=target,
            )
        if self._stored_count is not None:
            count, at = self._stored_count
            return CycleState(
                count=count, frequency_hz=0.0, fresh=False,
                age_s=max(0.0, time.time() - at), target=target,
            )
        return None

    def _activity(self) -> Activity:
        now = time.monotonic()
        moving = {cam for (cam, _), t in self._moving.items() if now - t < _MOVE_TIMEOUT_S}
        status = self.app_status
        recording = None
        if status.get("running") and str(status.get("current_step")).startswith(
            ("Recording", "Snapshot")
        ):
            recording = str(status.get("phase", "")).removesuffix("_active") or None
        return Activity(
            recording=recording,
            moving=sorted(moving),
            next_cycle_in_s=status.get("interval_remaining_s") if status.get("running") else None,
        )

    def _cameras(self) -> list[CameraState]:
        now = time.monotonic()
        cameras = []
        for cam_id in dict.fromkeys(p.cam_id for p in self.settings.positions):
            positions = [p for p in self.settings.positions if p.cam_id == cam_id]
            roll, at = self._rolls.get(cam_id, (None, 0.0))
            live = roll is not None and now - at < _ANGLE_FRESH_S
            if not live:
                clips = [s.candidate.clip for p in positions if (s := self._shown.get(p.id))]
                latest = max(clips, key=lambda clip: clip.recorded_at, default=None)
                roll = latest.roll_deg if latest else None
            cameras.append(CameraState(
                cam_id=cam_id, side=positions[0].side, live=live,
                tilt_deg=round(tilt(positions, roll), 1),
            ))
        return cameras

    # ---------------------- background work ----------------------
    async def run(self) -> None:
        """Runs until cancelled."""
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(_forever("Reading the recordings", self._update_index))
            tasks.create_task(_forever("Making previews", self._update_previews))
            tasks.create_task(_forever("Making time-lapses", self._update_timelapses))
            if self._demo is not None:
                tasks.create_task(self._demo(self))
                return
            self._stored_count = self._load_count()
            tasks.create_task(_forever("Storing the load cycles", self._store_count))
            tasks.create_task(self._listen_to_mqtt())
            if self.settings.camera_app_url:
                tasks.create_task(_forever("Asking the camera app", self._poll_camera_app))

    async def _update_index(self) -> float:
        root = self.recordings_dir()
        if root != self._index.root:  # new specimen
            logger.info("Showing the recordings in %s", root)
            self._index = ClipIndex(root, self.settings.positions)
            self._shown.clear()
            self._timelapses = self._timelapse_makers()
            self._stored_count = self._load_count()
            if self.tracker.current_count() is None:
                self.tracker.reset()  # an old count belongs to the previous specimen
        index = self._index
        more = await asyncio.to_thread(index.refresh)
        self._index_updated.set()
        if not more and index.unmatched_count > self._reported_unmatched:
            if self._reported_unmatched == 0:
                logger.warning(
                    "%d of %d recordings fit none of the positions in config/showcase.yaml. "
                    "Run 'python -m backend.showcase --angles' to see their angles.",
                    index.unmatched_count, index.clip_count,
                )
            self._reported_unmatched = index.unmatched_count
        return 0.0 if more else self.settings.scan_interval_s

    async def _update_previews(self) -> float:
        await self._index_updated.wait()
        self._index_updated.clear()
        for position in self.settings.positions:
            await self._update_preview(position.id)
        await asyncio.to_thread(self._clean_previews)
        return 0.0

    async def _update_preview(self, position_id: str) -> None:
        index = self._index
        for candidate in index.candidates.get(position_id, []):
            shown = self._shown.get(position_id)
            if shown is not None and shown.candidate.id == candidate.id:
                # Same picture, but the crack result may have arrived in the meantime.
                self._shown[position_id] = replace(shown, candidate=candidate)
                return
            if self._attempts.get(candidate.id, 0) >= _MAX_ATTEMPTS:
                continue
            cfg = self.settings.preview
            target = self._previews / (
                f"{candidate.id}_{cfg.width}_{cfg.max_fps}_{cfg.crf}.mp4"
            )
            if not target.exists():
                try:
                    await asyncio.to_thread(make_preview, candidate.source, target, cfg)
                except Exception as exc:
                    attempt = self._attempts[candidate.id] = self._attempts.get(candidate.id, 0) + 1
                    logger.log(
                        logging.WARNING if attempt == _MAX_ATTEMPTS else logging.DEBUG,
                        "No preview of %s: %s", candidate.source.name, exc,
                    )
                    return  # keep the current clip and try again after the next scan
            if index is not self._index:
                return  # the folder changed meanwhile
            if shown is not None:
                _touch(shown.preview)
            self._files[target.name] = target
            self._shown[position_id] = _Shown(candidate, target)
            return

    def _timelapse_makers(self) -> dict[str, TimelapseMaker]:
        seconds, cfg = self.settings.scenes.timelapse_s, self.settings.preview
        if seconds == 0:
            return {}
        stills = still_folder(cfg.cache_dir, self._index.root)
        return {
            p.id: TimelapseMaker(stills, self._previews, seconds, cfg)
            for p in self.settings.positions
        }

    async def _update_timelapses(self) -> float:
        index = self._index
        for position_id, maker in self._timelapses.items():
            old = maker.current
            while await asyncio.to_thread(maker.step, index.history.get(position_id, [])):
                if index is not self._index:
                    return 0.0  # the folder changed meanwhile
            new = maker.current
            if new is not None and new is not old:
                self._files |= {path.name: path for path in (new.video, new.data)}
                if old is not None:
                    _touch(old.video, old.data)
        return self.settings.scan_interval_s

    def _clean_previews(self) -> None:
        in_use = {shown.preview for shown in self._shown.values()}
        for maker in self._timelapses.values():
            if maker.current is not None:
                in_use |= {maker.current.video, maker.current.data}
        for path in self._previews.glob("*"):
            if not _PREVIEW_NAME.fullmatch(path.name):
                continue  # not ours
            try:
                if path not in in_use and time.time() - path.stat().st_mtime > _KEEP_PREVIEWS_S:
                    path.unlink()
            except OSError:
                pass  # still being sent to a browser, next time
        self._files = {i: p for i, p in self._files.items() if p in in_use or p.exists()}

    async def _poll_camera_app(self) -> float:
        url = f"{self.settings.camera_app_url}/api/kreuzstoss/status"
        if self._http is None:
            self._http = httpx.AsyncClient(timeout=_STATUS_POLL_S, trust_env=False)
        try:
            response = await self._http.get(url)
            self.app_status = response.raise_for_status().json()
            self._app_save_dir = self.app_status.get("save_dir") or self._app_save_dir
        except (httpx.HTTPError, ValueError):
            self.app_status = {}  # not running, or busy
        return _STATUS_POLL_S

    async def _listen_to_mqtt(self) -> None:
        client = MqttClient(announce_offline=False)
        client.on(Topics.status_load_cycles(), self.tracker.handle_message)
        client.on(Topics.STATUS_DRIVES_ALL, self.handle_drive_position)
        client.on(Topics.TELEMETRY_IMU_ALL, self.handle_imu)
        await client.start()
        try:
            await asyncio.Event().wait()  # until cancelled
        finally:
            await client.stop()

    async def handle_drive_position(self, topic: str, data: Any) -> None:
        cam_id = topic.split("/")[2]
        try:
            position = DrivePosition.model_validate(data)
        except ValidationError as exc:
            logger.debug("Invalid DrivePosition on %s: %s", topic, exc)
            return
        key = (cam_id, position.drive_axis)
        if position.state in ("moving", "homing"):
            self._moving.setdefault(key, time.monotonic())
        else:
            self._moving.pop(key, None)

    async def handle_imu(self, topic: str, data: Any) -> None:
        try:
            angle = IMUAngle.model_validate(data)
        except ValidationError as exc:
            logger.debug("Invalid IMUAngle on %s: %s", topic, exc)
            return
        self._rolls[angle.cam_id] = (angle.roll_deg, time.monotonic())

    # ---------------------- last known count ----------------------
    async def _store_count(self) -> float:
        reading = self.tracker.read()
        if reading is not None and reading.fresh:
            data = {
                "count": reading.count, "time": time.time(),
                "recordings_dir": str(self._index.root),
            }
            self._count_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._count_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(data), encoding="utf-8")
            tmp.replace(self._count_file)
        return _STORE_COUNT_EVERY_S if reading is not None else 1.0

    def _load_count(self) -> tuple[int, float] | None:
        """So that the display does not start with an empty counter after a restart."""
        try:
            data = json.loads(self._count_file.read_text(encoding="utf-8"))
            if data["recordings_dir"] == str(self._index.root):  # else: another specimen
                return int(data["count"]), float(data["time"])
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError) as exc:
            logger.warning("Ignoring %s: %s", self._count_file, exc)
        return None

    def recordings_dir(self) -> Path:
        if self.settings.recordings_dir is not None:
            return REPO_ROOT / self.settings.recordings_dir
        # The camera app knows best: it falls back to another folder if the disk is missing.
        return REPO_ROOT / (self._app_save_dir or load_kreuzstoss_config()["save_dir"])


def tilt(positions: list[PositionConfig], roll_deg: float | None) -> float:
    """Tilt of a camera in degrees: negative = looks down at the top weld, positive = looks up.

    How the roll angle relates to that depends on the mounting of the camera. The configured
    angles of its positions tell: the level view lies half-way between top and bottom.
    """
    def middle(spot: str) -> float | None:
        angles = [p.roll_deg for p in positions if p.spot == spot and p.roll_deg is not None]
        if not angles:
            return None
        return angles[0] + sum(angle_between(a, angles[0]) for a in angles) / len(angles)

    top, bottom = middle("top"), middle("bottom")
    if roll_deg is None or (top is None and bottom is None):
        return 0.0
    if top is None or bottom is None:  # the other angle is unknown, assume the usual mounting
        known, there = (top, -_USUAL_TILT_DEG) if bottom is None else (bottom, _USUAL_TILT_DEG)
        return angle_between(roll_deg, known) + there
    span = angle_between(bottom, top)
    return angle_between(roll_deg, top + span / 2) * (1 if span >= 0 else -1)


def _touch(*paths: Path) -> None:
    """These files were replaced: _KEEP_PREVIEWS_S starts now."""
    for path in paths:
        with contextlib.suppress(OSError):
            os.utime(path)


def _timelapse_state(timelapse: Timelapse) -> TimelapseState:
    return TimelapseState(
        id=timelapse.id,
        url=f"/api/showcase/files/{timelapse.video.name}",
        data_url=f"/api/showcase/files/{timelapse.data.name}",
    )


def _clip_state(shown: _Shown) -> ClipState:
    candidate = shown.candidate
    clip, analysis = candidate.clip, candidate.analysis
    return ClipState(
        id=candidate.id,
        url=f"/api/showcase/files/{shown.preview.name}",
        age_s=max(0.0, time.time() - clip.recorded_at.timestamp()),
        load_cycles=clip.load_cycles,
        analysed=analysis is not None,
        cracks=analysis.cracks if analysis else [],
        longest_mm=analysis.longest_mm if analysis else None,
        cracks_drawn_in=candidate.cracks_drawn_in,
    )


async def _forever(what: str, step: Callable[[], Awaitable[float]]) -> None:
    """Repeat ``step``, which returns the pause after it. The display has to run for weeks:
    an error is reported once and never ends the loop."""
    reported = ""
    while True:
        try:
            pause = await step()
            reported = ""
        except Exception as exc:
            pause = _RETRY_S
            if repr(exc) != reported:
                reported = repr(exc)
                logger.exception("%s failed, trying again every %.0f s", what, _RETRY_S)
        await asyncio.sleep(pause)
