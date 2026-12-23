"""Demo without the rig: synthetic recordings, crack results and load cycles.

``DemoRig`` stands in for the test rig, the crack analysis and the counter. It writes the
same files they write, with the real ``VideoRecorder``, so everything behind it is the
real display. All numbers are invented; the display says "Demo" the whole time.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import shutil
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import cv2
import numpy as np

from backend.mqtt.load_cycles import LoadCycleTracker
from backend.mqtt.models import DrivePosition, IMUAngle, LoadCycleCount
from backend.mqtt.topics import Topics
from backend.recording import RecordingMetadata, VideoRecorder

from .clips import ClipAnalysis, Crack, write_analysis
from .config import PositionConfig, ShowcaseSettings
from .display import Showcase
from .timelapse import still_folder

WIDTH, HEIGHT = 1280, 720
FPS = 24
SECONDS = 4               # 96 frames fit into the recorder's queue without dropping any
MM_PER_PX = 110 / WIDTH   # the 100 mm wide specimen nearly fills the picture

SPECIMEN = "P02"
FREQUENCY_HZ = 12.0
COUNT_AT_START = 1_284_000
TARGET = 2_000_000
MOVE_S = 5                # to the next position
PAUSE_S = 4               # then, until the recording starts
HISTORY_POINTS = 160

# length in mm at COUNT_AT_START (None = no crack), growth per load cycle, start of the crack
_SCENARIOS: list[tuple[float | None, float, float]] = [
    (23.6, 3.9e-6, 0.43),
    (6.1, 5.1e-6, 0.61),
    (None, 0.0, 0.5),
    (11.8, 4.4e-6, 0.30),
]


class DemoRig:
    def __init__(self, settings: ShowcaseSettings, tracker: LoadCycleTracker) -> None:
        self._root = settings.preview.cache_dir / "demo_recordings"
        for folder in (self._root, still_folder(settings.preview.cache_dir, self._root)):
            shutil.rmtree(folder, ignore_errors=True)  # of the last start
        self.settings = settings.model_copy(update={
            "specimen": settings.specimen or SPECIMEN,
            "recordings_dir": self._root,
            "target_cycles": settings.target_cycles or TARGET,
        })
        self._tracker = tracker
        self._started = time.time()
        self._welds = [
            _Weld(position, *_SCENARIOS[i % len(_SCENARIOS)], seed=7 + i)
            for i, position in enumerate(settings.positions)
        ]
        self._rolls = {weld.position.cam_id: weld.roll_deg for weld in reversed(self._welds)}
        logging.getLogger(VideoRecorder.__module__).setLevel(logging.WARNING)

    async def run(self, showcase: Showcase) -> None:
        past = await asyncio.to_thread(self._write_history)
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(self._count())
            tasks.create_task(self._measure_angles(showcase))
            tasks.create_task(self._record(showcase))
            tasks.create_task(self._write_past_videos(past))

    def _count_now(self) -> int:
        return COUNT_AT_START + round((time.time() - self._started) * FREQUENCY_HZ)

    async def _count(self) -> None:
        while True:
            self._tracker.update(
                LoadCycleCount(count=self._count_now(), frequency_hz=FREQUENCY_HZ, running=True)
            )
            await asyncio.sleep(1.0)

    async def _measure_angles(self, showcase: Showcase) -> None:
        """Two angles per second, like the camera app."""
        noise = np.random.default_rng(1)
        while True:
            for cam_id, roll in self._rolls.items():
                angle = IMUAngle(cam_id=cam_id, roll_deg=roll + noise.normal(0, 0.1), pitch_deg=0)
                await showcase.handle_imu(
                    Topics.telemetry_imu(cam_id), angle.model_dump(mode="json")
                )
            await asyncio.sleep(0.5)

    async def _move(self, showcase: Showcase, weld: _Weld) -> None:
        """The camera of this weld drives there, slowly at both ends."""
        cam_id = weld.position.cam_id
        start, way = self._rolls[cam_id], weld.roll_deg - self._rolls[cam_id]
        if way == 0:
            return

        async def report(state: str) -> None:
            position = DrivePosition(
                drive_axis="b", current_position=self._rolls[cam_id], state=state
            )
            await showcase.handle_drive_position(
                Topics.status_drive_position(cam_id), position.model_dump(mode="json")
            )

        await report("moving")
        for i in range(1, 10 * MOVE_S + 1):
            await asyncio.sleep(0.1)
            t = i / (10 * MOVE_S)
            self._rolls[cam_id] = start + way * (3 - 2 * t) * t * t
        await report("reached")

    async def _record(self, showcase: Showcase) -> None:
        for weld in self._welds:
            await asyncio.to_thread(self._write_clip, weld)
        while True:
            for weld in self._welds:
                await self._move(showcase, weld)
                for remaining in range(PAUSE_S, 0, -1):
                    showcase.app_status = {
                        "running": True, "phase": "interval", "interval_remaining_s": remaining,
                    }
                    await asyncio.sleep(1.0)
                showcase.app_status = {
                    "running": True, "phase": f"{weld.position.cam_id}_active",
                    "current_step": "Recording",
                }
                await asyncio.sleep(SECONDS)
                await asyncio.to_thread(self._write_clip, weld)
                showcase.app_status = {}

    def _write_history(self) -> list[tuple[_Weld, int, Path]]:
        """Earlier recordings of this "test", first only their sidecars and results."""
        now = datetime.now(timezone.utc)
        past = []
        for weld in self._welds:
            for i in range(HISTORY_POINTS):
                count = round(COUNT_AT_START * i / HISTORY_POINTS)
                at = now - timedelta(seconds=(COUNT_AT_START - count) / FREQUENCY_HZ)
                path = self._clip_path(weld, at)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.with_suffix(".json").write_text(json.dumps({
                    "cam_id": weld.position.cam_id,
                    "start_timestamp": at.isoformat(),
                    "end_timestamp": (at + timedelta(seconds=SECONDS)).isoformat(),
                    "roll_deg_start": weld.roll_deg, "roll_deg_end": weld.roll_deg,
                    "drive_a_start": weld.position.drive_a, "load_cycles_start": count,
                }))
                write_analysis(path, weld.analysis(count))
                past.append((weld, count, path))
        return past

    async def _write_past_videos(self, past: list[tuple[_Weld, int, Path]]) -> None:
        """One picture each is enough for the time-lapse."""
        def write(weld: _Weld, count: int, path: Path) -> None:
            recorder = VideoRecorder(
                weld.position.cam_id, fps=FPS, output_dir=self._root, filename_override=path.name
            )
            recorder.start()
            recorder.feed(weld.past_picture(count))
            recorder.stop()

        for weld, count, path in past:
            await asyncio.to_thread(write, weld, count, path)

    def _write_clip(self, weld: _Weld) -> None:
        count = self._count_now()

        def metadata() -> RecordingMetadata:
            return RecordingMetadata(
                cam_id=weld.position.cam_id, timestamp=datetime.now(timezone.utc),
                roll_deg=weld.roll_deg, pitch_deg=0.0, drive_a=weld.position.drive_a,
                drive_b=None, load_cycles=count,
            )

        recorder = VideoRecorder(
            weld.position.cam_id, fps=FPS, output_dir=self._root, metadata_provider=metadata,
            filename_override=self._clip_path(weld, datetime.now(timezone.utc)).name,
        )
        path = recorder.start()
        for i, jpeg in enumerate(weld.frames(count)):
            recorder.feed(jpeg, capture_ts_s=i / FPS, seq_num=i)
        recorder.stop()
        write_analysis(path, weld.analysis(count))
        weld.videos.append(path)
        for video in weld.videos[:-2]:  # ~10 MB each; the display has its own copies
            with contextlib.suppress(OSError):  # still being read, next time
                video.unlink(missing_ok=True)
                weld.videos.remove(video)

    def _clip_path(self, weld: _Weld, at: datetime) -> Path:
        stamp = at.strftime("%Y-%m-%dT%H-%M-%S-%f")[:-3]
        cam = weld.position.cam_id
        name = f"{SPECIMEN}_{cam}_1080p_59fps_{stamp}_{weld.position.id}.mp4"
        return self._root / cam / name


@dataclass
class _Weld:
    """One weld toe under UV light with a crack that grows along it."""
    position: PositionConfig
    length_mm: float | None
    growth: float
    start: float  # where the crack begins, 0..1 across the picture
    seed: int
    videos: list[Path] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._rng = np.random.default_rng(self.seed)
        x = np.arange(WIDTH)
        waves = self._rng.uniform(0, 2 * np.pi, 3)
        self._bead = [
            HEIGHT / 2 + side * 118
            + 7 * np.sin(x / 97 + waves[0] + side) + 4 * np.sin(x / 41 + waves[1] * side)
            + 2.5 * np.sin(x / 17 + waves[2])
            for side in (-1, 1)
        ]
        toe = self._bead[0 if self.position.spot == "top" else 1]
        jitter = np.cumsum(self._rng.normal(0, 1.1, WIDTH))
        jitter -= cv2.GaussianBlur(jitter[None], (0, 0), 28)[0]
        self._crack_y = toe + jitter
        self._picture = self._paint()

    @property
    def roll_deg(self) -> float:
        if self.position.roll_deg is not None:
            return self.position.roll_deg
        return -90.0 if self.position.cam_id == "cam1" else 90.0

    def _crack(self, count: int) -> tuple[int, int, float] | None:
        """First and last pixel column and the length in mm."""
        if self.length_mm is None:
            return None
        length = min(90.0, self.length_mm * math.exp(self.growth * (count - COUNT_AT_START)))
        if length < 1.0:
            return None
        px = length / MM_PER_PX
        first = max(70, round(self.start * WIDTH - 0.42 * px))
        return first, min(WIDTH - 70, round(first + px)), length

    def analysis(self, count: int) -> ClipAnalysis:
        crack = self._crack(count)
        if crack is None:
            return ClipAnalysis(cracks=[])
        first, last, length = crack
        # The curve looks measured, not calculated. But no crack shrinks in front of the visitors.
        scatter = 1 + 0.02 * math.sin(count * 0.37 + self.seed) if count < COUNT_AT_START else 1
        columns = np.unique(np.linspace(first, last, max(2, min(60, last - first))).astype(int))
        return ClipAnalysis(cracks=[Crack(
            length_mm=round(length * scatter, 1),
            path=[(round(c / WIDTH, 4), round(self._crack_y[c] / HEIGHT, 4)) for c in columns],
        )])

    # ---------------------- picture ----------------------
    def frames(self, count: int) -> list[bytes]:
        """One seamless loop at 2 Hz, slow enough to see: the crack opens and closes."""
        loads = [math.sin(2 * math.pi * 2 * i / FPS) for i in range(FPS * SECONDS)]
        return self._draw(count, loads, (0.0, 0.0))

    def past_picture(self, count: int) -> bytes:
        """The camera never returned to exactly the same place."""
        x, y = self._rng.normal(0, 5, 2)
        return self._draw(count, [1.0], (x, y))[0]

    def _draw(self, count: int, loads: list[float], offset: tuple[float, float]) -> list[bytes]:
        crack = self._crack(count)
        area = None
        if crack is not None:  # only the surroundings of the crack change
            first, last, _ = crack
            rows = self._crack_y[first:last]
            y0, x0 = int(rows.min()) - 40, first - 40
            area = np.s_[y0 : int(rows.max()) + 40, x0 : last + 40]
            points = np.stack([np.arange(first, last) - x0, rows - y0], axis=1)
            line = np.zeros(self._picture[area].shape[:2], np.uint8)
            cv2.polylines(line, [np.round(points * 16).astype(np.int32)], False, 255, 2,
                          cv2.LINE_AA, shift=4)
            columns = np.arange(line.shape[1]) + x0
            tips = np.clip(np.minimum(columns - first, last - columns) / 60, 0, 1)
            core = (line / 255 * tips)[..., None]
            glow = cv2.GaussianBlur(core, (0, 0), 7)[..., None] * 5
        out = []
        for load in loads:
            picture = self._picture
            if area is not None:
                picture = picture.copy()
                light = core * (0.75 + 0.25 * load) + glow * (0.3 + 0.2 * load)
                lit = picture[area] * (1 - 0.6 * core) + light * (90, 255, 190)
                picture[area] = np.clip(lit, 0, 255).astype(np.uint8)
            shift = np.float32([[1, 0, offset[0]], [0, 1, offset[1] + 1.6 * load]])
            picture = cv2.warpAffine(picture, shift, (WIDTH, HEIGHT),
                                     borderMode=cv2.BORDER_REPLICATE)
            out.append(cv2.imencode(".jpg", picture, [cv2.IMWRITE_JPEG_QUALITY, 88])[1].tobytes())
        return out

    def _paint(self) -> np.ndarray:
        """Steel plate with a weld bead across, lit by two UV lamps (BGR)."""
        rng = self._rng
        x, y = np.meshgrid(np.arange(WIDTH, dtype=np.float32), np.arange(HEIGHT, dtype=np.float32))

        def noise(sx: float, sy: float) -> np.ndarray:
            n = cv2.GaussianBlur(rng.normal(0, 1, (HEIGHT, WIDTH)).astype(np.float32), (0, 0),
                                 sigmaX=sx, sigmaY=sy)
            return n / n.std()

        surface = 0.62 + 0.035 * noise(0.7, 9) + 0.05 * noise(26, 40) + 0.02 * noise(1.2, 1.2)
        top, bottom = self._bead[0][None, :], self._bead[1][None, :]
        across = (y - (top + bottom) / 2) / ((bottom - top) / 2)  # -1..1 on the bead
        on_bead = 1 / (1 + np.exp((np.abs(across) - 1) * 45))
        ripple = np.sin(2 * np.pi * (x + 34 * across**2 + 5 * noise(30, 30)) / 25)
        bead = (0.66 - 0.2 * across - 0.14 * across**2 + 0.085 * ripple * (1 - 0.6 * across**2)
                + 0.03 * noise(1.5, 1.5))
        steel = surface * (1 - on_bead) + bead * on_bead
        for edge in (top, bottom):
            steel *= 1 - 0.42 * np.exp(-(((y - edge) / 4.5) ** 2))
            steel *= 1 - 0.16 * np.exp(-(((y - edge) / 26) ** 2))
        for _ in range(26):  # spatter
            cx, cy, r = rng.uniform(80, WIDTH - 80), rng.uniform(0, HEIGHT), rng.uniform(2, 5)
            dot = np.exp(-(((x - cx) ** 2 + (y - cy) ** 2) / r**2))
            steel += 0.22 * dot - 0.16 * np.exp(-(((x - cx - 2) ** 2 + (y - cy - 3) ** 2) / r**2))

        lamps = sum(
            np.exp(-(((x - lx * WIDTH) / 520) ** 2 + ((y - ly * HEIGHT) / 430) ** 2))
            for lx, ly in ((0.24, 0.3), (0.78, 0.62))
        )
        light = steel * (0.16 + 0.95 * lamps)
        plate = 1 / (1 + np.exp(-(np.minimum(x - 58, WIDTH - 58 - x)) / 1.5))
        light = light * (0.05 + 0.95 * plate)
        blue, green, red = light * 262, light * 118 + light**2 * 40, light * 150 + light**2 * 30
        return np.clip(np.stack([blue, green, red], axis=-1), 0, 255).astype(np.uint8)
