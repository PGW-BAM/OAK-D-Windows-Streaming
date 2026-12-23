"""Load-cycle counter: freshness, derived frequency and the count in recording sidecars."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from backend.mqtt.load_cycles import LoadCycleTracker
from backend.mqtt.topics import Topics
from backend.recording import RecordingMetadata, VideoRecorder

TOPIC = Topics.status_load_cycles()


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture()
def clock() -> Clock:
    return Clock()


@pytest.fixture()
def tracker(clock: Clock) -> LoadCycleTracker:
    return LoadCycleTracker(stale_after_s=5.0, clock=clock)


async def _run(tracker: LoadCycleTracker, clock: Clock, counts: list[Any], step: float = 1.0) -> None:
    for c in counts:
        await tracker.handle_message(TOPIC, c)
        clock.now += step
    clock.now -= step  # "now" is the arrival of the last message


async def test_nothing_received(tracker: LoadCycleTracker) -> None:
    assert tracker.read() is None
    assert tracker.current_count() is None


@pytest.mark.parametrize("payload", [1284512, 1284512.0, {"count": 1284512}])
async def test_minimal_payloads(tracker: LoadCycleTracker, payload: Any) -> None:
    await tracker.handle_message(TOPIC, payload)
    assert tracker.current_count() == 1284512


@pytest.mark.parametrize("payload", [True, -1, "1284512x", [], {"n": 5}, 3.7, None])
async def test_invalid_payload_keeps_last_value(tracker: LoadCycleTracker, payload: Any) -> None:
    await tracker.handle_message(TOPIC, 10)
    await tracker.handle_message(TOPIC, payload)
    assert tracker.current_count() == 10


async def test_stale_count_is_not_written_to_recordings(
    tracker: LoadCycleTracker, clock: Clock
) -> None:
    await tracker.handle_message(TOPIC, 500)
    clock.now += 5.1
    assert tracker.current_count() is None
    reading = tracker.read()
    assert reading is not None and reading.count == 500 and not reading.fresh


async def test_frequency_derived_from_counts(tracker: LoadCycleTracker, clock: Clock) -> None:
    await _run(tracker, clock, [1000 + 12 * i for i in range(15)])
    reading = tracker.read()
    assert reading is not None
    assert reading.frequency_hz == pytest.approx(12.0)
    assert reading.running is True


async def test_stop_is_noticed_within_three_seconds(
    tracker: LoadCycleTracker, clock: Clock
) -> None:
    await _run(tracker, clock, [12 * i for i in range(15)] + [168] * 3)
    reading = tracker.read()
    assert reading is not None
    assert reading.running is False and reading.frequency_hz == 0.0


async def test_slow_test_does_not_flicker_to_stopped(
    tracker: LoadCycleTracker, clock: Clock
) -> None:
    states = []
    for i in range(60):  # 0.25 Hz: the count moves every 4th message only
        await tracker.handle_message(TOPIC, i // 4)
        reading = tracker.read()
        assert reading is not None
        if i >= 12:
            states.append(reading.running)
        clock.now += 1.0
    assert all(states)


async def test_publisher_values_win(tracker: LoadCycleTracker) -> None:
    await tracker.handle_message(TOPIC, {"count": 7, "frequency_hz": 30.0, "running": False})
    reading = tracker.read()
    assert reading is not None
    assert reading.frequency_hz == 30.0 and reading.running is False


async def test_new_test_restarts_the_estimate(tracker: LoadCycleTracker, clock: Clock) -> None:
    await _run(tracker, clock, [5000, 5012, 5024, 0, 12, 24, 36])
    reading = tracker.read()
    assert reading is not None
    assert reading.count == 36 and reading.frequency_hz == pytest.approx(12.0)


def test_video_sidecar_contains_load_cycles(tmp_path: Path) -> None:
    counts = iter([100, 160])

    def provider() -> RecordingMetadata:
        return RecordingMetadata(
            cam_id="cam1", timestamp=datetime.now(timezone.utc), roll_deg=-45.0, pitch_deg=0.0,
            drive_a=None, drive_b=None, load_cycles=next(counts),
        )

    rec = VideoRecorder("cam1", output_dir=tmp_path, metadata_provider=provider)
    path = rec.start()
    running = json.loads(path.with_suffix(".json").read_text())
    rec.stop()
    done = json.loads(path.with_suffix(".json").read_text())
    assert (running["load_cycles_start"], running["load_cycles_end"]) == (100, None)
    assert (done["load_cycles_start"], done["load_cycles_end"]) == (100, 160)
