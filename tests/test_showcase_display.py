"""State, background work and web server of the showcase display."""

from __future__ import annotations

import asyncio
import json
import os
import socket
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from backend.mqtt.load_cycles import LoadCycleTracker
from backend.mqtt.models import DrivePosition, IMUAngle, LoadCycleCount
from backend.mqtt.topics import Topics
from backend.showcase import __main__ as entry_point
from backend.showcase import display as display_module
from backend.showcase.__main__ import main
from backend.showcase.clips import ClipAnalysis, Crack, write_analysis
from backend.showcase.config import (
    SHOWCASE_YAML, BrowserConfig, PositionConfig, PreviewConfig, ServerConfig, ShowcaseSettings,
    load_showcase_settings,
)
from backend.showcase.display import Showcase, tilt
from backend.showcase.server import create_app


@pytest.fixture
def previews(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Copies instead of transcoding. A source that says "unfinished" fails like a real one."""
    made: list[str] = []

    def fake(source: Path, target: Path, cfg: PreviewConfig) -> None:
        if source.read_bytes() == b"unfinished":
            raise ValueError("moov atom not found")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(source.read_bytes())
        made.append(source.name)

    monkeypatch.setattr(display_module, "make_preview", fake)
    return made


@pytest.fixture
def recordings(tmp_path: Path) -> Path:
    return tmp_path / "P07"


@pytest.fixture
def settings(tmp_path: Path, recordings: Path) -> ShowcaseSettings:
    base = load_showcase_settings()
    return base.model_copy(update={
        "recordings_dir": recordings,
        "preview": base.preview.model_copy(update={"cache_dir": tmp_path / "cache"}),
    })


def _clip(folder: Path, minutes_ago: float, content: bytes = b"video", **sidecar: Any) -> Path:
    start = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
    cam = folder / "cam1"
    cam.mkdir(parents=True, exist_ok=True)
    path = cam / f"P07_cam1_1080p_59fps_{start:%Y-%m-%dT%H-%M-%S}-000.mp4"
    path.write_bytes(content)
    path.with_suffix(".json").write_text(json.dumps({
        "cam_id": "cam1", "start_timestamp": start.isoformat(),
        "end_timestamp": start.isoformat(), "roll_deg_start": -45.0, "roll_deg_end": -45.0,
        "load_cycles_start": 5000,
    } | sidecar))
    return path


async def _scan(showcase: Showcase) -> None:
    await showcase._update_index()
    await showcase._update_previews()


def _position(showcase: Showcase, id_: str = "front_bottom") -> Any:
    return next(p for p in showcase.state().positions if p.id == id_)


# ---------------------- clips ----------------------

async def test_empty_folder_gives_an_empty_but_complete_state(settings: ShowcaseSettings) -> None:
    showcase = Showcase(settings, LoadCycleTracker(5.0))
    await _scan(showcase)
    state = showcase.state()
    assert [p.id for p in state.positions] == [
        "front_top", "front_bottom", "back_top", "back_bottom",
    ]
    assert all(p.clip is None and p.curve == [] for p in state.positions)
    assert state.cycles is None and state.specimen == "P07" and state.demo is False


async def test_raw_clip_first_then_its_analysis(
    settings: ShowcaseSettings, recordings: Path, previews: list[str]
) -> None:
    path = _clip(recordings, minutes_ago=2)
    showcase = Showcase(settings, LoadCycleTracker(5.0))
    await _scan(showcase)
    clip = _position(showcase).clip
    assert (clip.analysed, clip.longest_mm, clip.load_cycles) == (False, None, 5000)
    assert clip.age_s == pytest.approx(120, abs=5)

    write_analysis(path, ClipAnalysis(cracks=[Crack(length_mm=3.5, path=[(0.1, 0.5), (0.2, 0.5)])]))
    await _scan(showcase)
    after = _position(showcase)
    assert after.clip.id == clip.id and after.clip.longest_mm == 3.5
    assert after.curve[0].length_mm == 3.5
    assert previews == [path.name]  # the picture is the same, so no second conversion


async def test_unfinished_video_is_retried_and_the_old_clip_stays(
    settings: ShowcaseSettings, recordings: Path, previews: list[str]
) -> None:
    showcase = Showcase(settings, LoadCycleTracker(5.0))
    _clip(recordings, minutes_ago=9)
    await _scan(showcase)
    old = _position(showcase).clip.id

    newest = _clip(recordings, minutes_ago=1, content=b"unfinished")
    await _scan(showcase)
    assert _position(showcase).clip.id == old
    newest.write_bytes(b"done")
    await _scan(showcase)
    assert _position(showcase).clip.id != old


async def test_damaged_video_is_given_up_for_the_next_one(
    settings: ShowcaseSettings, recordings: Path, previews: list[str]
) -> None:
    good = _clip(recordings, minutes_ago=9)
    _clip(recordings, minutes_ago=1, content=b"unfinished")
    showcase = Showcase(settings, LoadCycleTracker(5.0))
    for _ in range(display_module._MAX_ATTEMPTS):
        await _scan(showcase)
        assert _position(showcase).clip is None
    await _scan(showcase)
    assert previews == [good.name] and _position(showcase).clip is not None


async def test_cache_is_cleaned_but_never_foreign_files(
    settings: ShowcaseSettings, recordings: Path, previews: list[str]
) -> None:
    showcase = Showcase(settings, LoadCycleTracker(5.0))
    _clip(recordings, minutes_ago=9)
    await _scan(showcase)
    folder = settings.preview.cache_dir / "previews"
    (old,) = folder.iterdir()
    foreign = folder / "holiday.mp4"
    foreign.write_bytes(b"x")
    long_ago = time.time() - 3600
    for path in (old, foreign):
        os.utime(path, (long_ago, long_ago))

    _clip(recordings, minutes_ago=1)
    await _scan(showcase)
    assert old.exists()  # replaced a moment ago, a browser may still be playing it
    os.utime(old, (long_ago, long_ago))
    await _scan(showcase)
    assert not old.exists() and foreign.exists() and len(list(folder.iterdir())) == 2


async def test_folder_follows_the_camera_app(
    settings: ShowcaseSettings, tmp_path: Path, previews: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        display_module, "load_kreuzstoss_config", lambda: {"save_dir": str(tmp_path / "P01")}
    )
    _clip(tmp_path / "P01", minutes_ago=5)
    showcase = Showcase(
        settings.model_copy(update={"recordings_dir": None}), LoadCycleTracker(5.0)
    )
    await _scan(showcase)
    assert showcase.state().specimen == "P01" and _position(showcase).clip is not None
    showcase._app_save_dir = str(tmp_path / "P02")
    await _scan(showcase)
    assert showcase.state().specimen == "P02" and _position(showcase).clip is None


# ---------------------- load cycles ----------------------

async def test_counter_states(settings: ShowcaseSettings, recordings: Path) -> None:
    now = [100.0]
    tracker = LoadCycleTracker(5.0, clock=lambda: now[0])
    showcase = Showcase(settings.model_copy(update={"target_cycles": 2_000_000}), tracker)
    assert showcase.state().cycles is None

    tracker.update(LoadCycleCount(count=1000, frequency_hz=12, running=True))
    cycles = showcase.state().cycles
    assert cycles is not None
    assert (cycles.count, cycles.frequency_hz, cycles.fresh, cycles.target) == (
        1000, 12, True, 2_000_000,
    )
    tracker.update(LoadCycleCount(count=1000, frequency_hz=12, running=False))
    cycles = showcase.state().cycles
    assert cycles is not None and cycles.frequency_hz == 0 and cycles.fresh  # stands still
    now[0] += 60
    cycles = showcase.state().cycles
    assert cycles is not None and not cycles.fresh and cycles.age_s == 60  # counter offline


async def test_last_count_survives_a_restart_but_not_a_new_specimen(
    settings: ShowcaseSettings, tmp_path: Path
) -> None:
    tracker = LoadCycleTracker(5.0)
    tracker.update(LoadCycleCount(count=777))
    await Showcase(settings, tracker)._store_count()

    again = Showcase(settings, LoadCycleTracker(5.0))
    again._stored_count = again._load_count()
    cycles = again.state().cycles
    assert cycles is not None and cycles.count == 777 and not cycles.fresh

    other = Showcase(
        settings.model_copy(update={"recordings_dir": tmp_path / "P08"}), LoadCycleTracker(5.0)
    )
    assert other._load_count() is None


async def test_last_count_when_the_folder_comes_from_the_camera_app(
    settings: ShowcaseSettings, recordings: Path, tmp_path: Path
) -> None:
    """After a restart the folder is only known once the camera app has answered."""
    tracker = LoadCycleTracker(5.0)
    tracker.update(LoadCycleCount(count=777))
    await Showcase(settings, tracker)._store_count()

    now = [0.0]
    tracker = LoadCycleTracker(5.0, clock=lambda: now[0])
    showcase = Showcase(settings.model_copy(update={"recordings_dir": None}), tracker)
    showcase._app_save_dir = str(recordings)
    await showcase._update_index()
    cycles = showcase.state().cycles
    assert cycles is not None and cycles.count == 777

    # A new specimen while the counter is offline: its last count belongs to the old one.
    tracker.update(LoadCycleCount(count=900))
    now[0] += 60
    showcase._app_save_dir = str(tmp_path / "P08")
    await showcase._update_index()
    assert showcase.state().cycles is None


# ---------------------- rig status ----------------------

async def test_activity(settings: ShowcaseSettings) -> None:
    showcase = Showcase(settings, LoadCycleTracker(5.0))
    showcase.app_status = {
        "running": True, "phase": "cam2_active", "current_step": "Recording cam2 5 s @ 4K",
        "interval_remaining_s": 0,
    }
    assert showcase.state().activity.recording == "cam2"
    showcase.app_status = {
        "running": True, "phase": "interval", "current_step": "Waiting", "interval_remaining_s": 90,
    }
    activity = showcase.state().activity
    assert activity.recording is None and activity.next_cycle_in_s == 90
    showcase.app_status = {"running": False, "current_step": "idle", "interval_remaining_s": 5}
    assert showcase.state().activity.next_cycle_in_s is None


async def test_moving_drives(settings: ShowcaseSettings, monkeypatch: pytest.MonkeyPatch) -> None:
    showcase = Showcase(settings, LoadCycleTracker(5.0))

    topic = Topics.status_drive_position("cam1")

    async def drive(state: Any) -> None:
        message = DrivePosition(drive_axis="b", current_position=1.0, state=state)
        await showcase.handle_drive_position(topic, message.model_dump(mode="json"))

    await drive("moving")
    assert showcase.state().activity.moving == ["cam1"]
    await drive("reached")
    assert showcase.state().activity.moving == []
    await drive("moving")
    later = time.monotonic() + 120  # the drive never reported its arrival
    monkeypatch.setattr(display_module.time, "monotonic", lambda: later)
    assert showcase.state().activity.moving == []
    await showcase.handle_drive_position(topic, {"broken": 1})


async def test_model_follows_the_measured_angle(
    settings: ShowcaseSettings, recordings: Path, previews: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    showcase = Showcase(settings, LoadCycleTracker(5.0))
    assert [(c.cam_id, c.side, c.tilt_deg, c.live) for c in showcase.state().cameras] == [
        ("cam1", "front", 0, False), ("cam2", "back", 0, False),
    ]
    _clip(recordings, minutes_ago=2, roll_deg_start=-44.0, roll_deg_end=-44.0)
    await _scan(showcase)
    camera = showcase.state().cameras[0]
    assert (camera.tilt_deg, camera.live) == (46, False)  # nothing measured: the last recording

    message = IMUAngle(cam_id="cam1", roll_deg=-100.0, pitch_deg=1.0).model_dump(mode="json")
    await showcase.handle_imu(Topics.telemetry_imu("cam1"), message)
    camera = showcase.state().cameras[0]
    assert (camera.tilt_deg, camera.live) == (-10, True)
    later = time.monotonic() + 60
    monkeypatch.setattr(display_module.time, "monotonic", lambda: later)
    assert showcase.state().cameras[0].live is False
    await showcase.handle_imu(Topics.telemetry_imu("cam1"), {"broken": 1})


def _at(spot: str, roll: float | None) -> PositionConfig:
    return PositionConfig(
        id=f"p{roll}".replace("-", "m").replace(".", "_").lower(), label="", cam_id="cam1",
        side="front", spot=spot, roll_deg=roll,
    )


@pytest.mark.parametrize(("top", "bottom", "roll", "expected"), [
    (-135, -45, -135, -45),   # looks down at the top weld
    (-135, -45, -90, 0),
    (45, 135, 120, 30),
    (135, 45, 120, -30),      # mounted the other way round
    (170, -100, -145, 0),     # across +-180
    (-130, None, -100, -15),  # only one position: 45 degrees are assumed
    (None, None, 12, 0),
])
def test_tilt_follows_from_the_configured_positions(
    top: float | None, bottom: float | None, roll: float, expected: float
) -> None:
    assert tilt([_at("top", top), _at("bottom", bottom)], roll) == pytest.approx(expected)


async def test_camera_app_may_be_off(settings: ShowcaseSettings) -> None:
    showcase = Showcase(
        settings.model_copy(update={"camera_app_url": "http://127.0.0.1:9"}), LoadCycleTracker(5.0)
    )
    showcase.app_status = {"running": True}
    assert await showcase._poll_camera_app() > 0
    assert showcase.state().activity.recording is None


# ---------------------- robustness ----------------------

async def test_a_failing_step_is_reported_once_and_repeated(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr(display_module, "_RETRY_S", 0.0)
    calls = 0

    async def step() -> float:
        nonlocal calls
        calls += 1
        if calls < 5:
            raise OSError("disk is gone")
        await asyncio.Event().wait()
        return 0.0

    task = asyncio.create_task(display_module._forever("Reading", step))
    while calls < 5:
        await asyncio.sleep(0)
    task.cancel()
    assert len(caplog.records) == 1 and "Reading failed" in caplog.text


# ---------------------- web server ----------------------

def _client(app: FastAPI) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://display")


async def test_server_only_hands_out_known_clips(
    settings: ShowcaseSettings, recordings: Path, previews: list[str], tmp_path: Path
) -> None:
    _clip(recordings, minutes_ago=1, content=b"0123456789")
    (tmp_path / "cache" / "previews").mkdir(parents=True)
    (tmp_path / "cache" / "previews" / "secret.mp4").write_bytes(b"x")
    showcase = Showcase(settings, LoadCycleTracker(5.0))
    await _scan(showcase)
    async with _client(create_app(showcase)) as http:
        state = (await http.get("/api/showcase/state")).json()
        url = next(p["clip"]["url"] for p in state["positions"] if p["clip"])
        part = await http.get(url, headers={"Range": "bytes=2-4"})
        assert (part.status_code, part.content) == (206, b"234")
        assert part.headers["content-type"] == "video/mp4"
        for bad in ("secret", "0" * 16, "..%2F..%2Fsecret"):
            assert (await http.get(f"/api/showcase/files/{bad}.mp4")).status_code == 404
        assert (await http.get("/api/showcase/logo")).status_code == 404


async def test_server_offers_nothing_that_changes_the_rig(settings: ShowcaseSettings) -> None:
    app = create_app(Showcase(settings, LoadCycleTracker(5.0)))
    methods = {m for route in app.routes for m in getattr(route, "methods", None) or ()}
    assert methods <= {"GET", "HEAD"}


# ---------------------- start ----------------------

def test_a_typo_in_the_config_is_named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = tmp_path / "showcase.yaml"
    config.write_text(SHOWCASE_YAML.read_text(encoding="utf-8").replace("focus_s", "focus_sec"),
                      encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["showcase", "--config", str(config)])
    with pytest.raises(SystemExit, match=r"showcase\.yaml:\n(.|\n)*scenes\.focus_sec"):
        main()


def test_kiosk_opens_edge_once_the_server_answers(
    settings: ShowcaseSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[list[str]] = []
    monkeypatch.setattr(entry_point, "_edge_path", lambda: r"C:\Edge\msedge.exe")
    monkeypatch.setattr(entry_point.subprocess, "Popen", started.append)
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
        entry_point.open_kiosk("127.0.0.1", settings.model_copy(update={
            "server": ServerConfig(port=port), "browser": BrowserConfig(left=1920),
        }))
    assert started[0][:3] == [r"C:\Edge\msedge.exe", "--kiosk", f"http://127.0.0.1:{port}"]
    assert "--window-position=1920,0" in started[0]
