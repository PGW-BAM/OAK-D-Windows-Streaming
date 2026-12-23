"""Clip index of the showcase display: positions, unfinished files, crack results."""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from backend.showcase.clips import (
    ANALYSIS_SUFFIX,
    ClipAnalysis,
    ClipIndex,
    Crack,
    match_position,
    thin_out,
    write_analysis,
)
from backend.showcase.config import PositionConfig, load_showcase_settings

START = datetime(2026, 5, 4, 8, 0, tzinfo=timezone.utc)
POSITIONS = load_showcase_settings().positions


def _add(
    root: Path, minute: float, roll: float = -45.0, *, cam: str = "cam1", video: bool = True,
    name: str | None = None, **sidecar: Any,
) -> Path:
    """A finished recording as VideoRecorder leaves it. Returns the path of the video."""
    folder = root / cam
    folder.mkdir(parents=True, exist_ok=True)
    start = START + timedelta(minutes=minute)
    path = folder / (name or f"P02_{cam}_1080p_59fps_{start:%Y-%m-%dT%H-%M-%S}-000.mp4")
    data = {
        "cam_id": cam, "start_timestamp": start.isoformat(),
        "end_timestamp": (start + timedelta(seconds=5)).isoformat(),
        "roll_deg_start": roll, "roll_deg_end": roll, "load_cycles_start": round(minute * 600),
    } | sidecar
    path.with_suffix(".json").write_text(json.dumps(data))
    if video:
        path.write_bytes(b"x")
    return path


def _index(root: Path) -> ClipIndex:
    index = ClipIndex(root, POSITIONS)
    while index.refresh():
        pass
    return index


def _shown(index: ClipIndex, position: str) -> list[str]:
    return [c.source.name for c in index.candidates[position]]


def _crack(mm: float | None) -> ClipAnalysis:
    return ClipAnalysis(cracks=[Crack(length_mm=mm)])


# ---------------------- positions ----------------------

@pytest.mark.parametrize(("cam", "roll", "expected"), [
    ("cam1", -131.0, "front_top"), ("cam1", -50.0, "front_bottom"),
    ("cam2", 40.0, "back_top"), ("cam2", 149.0, "back_bottom"),
    ("cam1", -90.0, None), ("cam1", None, None), ("cam3", -45.0, None),
])
def test_match_position(cam: str, roll: float | None, expected: str | None) -> None:
    assert match_position(POSITIONS, cam, roll, None) == expected


def test_match_position_by_height_and_across_180_degrees() -> None:
    def pos(id_: str, **kw: Any) -> PositionConfig:
        return PositionConfig(id=id_, label=id_, cam_id="cam1", side="front", spot="top", **kw)

    heights = [pos("low", roll_deg=178, drive_a=0), pos("high", roll_deg=178, drive_a=50)]
    assert match_position(heights, "cam1", -179.0, 48.0) == "high"
    assert match_position(heights, "cam1", -179.0, 25.0) is None
    assert match_position([pos("any")], "cam1", None, None) == "any"


def test_recording_during_a_move_belongs_to_no_position(tmp_path: Path) -> None:
    _add(tmp_path, 0, roll=-45, roll_deg_end=-90)
    index = _index(tmp_path)
    assert index.unmatched_count == 1 and _shown(index, "front_bottom") == []


# ---------------------- which clip ----------------------

def test_newest_analysed_clip_wins_over_newer_raw_clips(tmp_path: Path) -> None:
    clips = [_add(tmp_path, m) for m in range(4)]
    index = _index(tmp_path)
    assert _shown(index, "front_bottom")[0] == clips[3].name  # nothing analysed yet

    write_analysis(clips[0], _crack(1.0))
    write_analysis(clips[1], _crack(2.0))
    index.refresh()
    assert _shown(index, "front_bottom") == [clips[i].name for i in (1, 0, 3, 2)]
    assert index.candidates["front_bottom"][0].analysis == _crack(2.0)
    assert (index.clip_count, index.analysed_count) == (4, 2)


def test_clip_appears_once_the_recording_has_ended(tmp_path: Path) -> None:
    path = _add(tmp_path, 0, end_timestamp=None)
    index = _index(tmp_path)
    assert index.clip_count == 0
    _add(tmp_path, 0)  # the recorder updates the same sidecar
    index.refresh()
    assert _shown(index, "front_bottom") == [path.name]


def test_crashed_recording_is_given_up(tmp_path: Path) -> None:
    path = _add(tmp_path, 0, end_timestamp=None)
    long_ago = time.time() - 3600
    os.utime(path.with_suffix(".json"), (long_ago, long_ago))
    index = _index(tmp_path)
    assert index.clip_count == 0 and not index._new_clips


def test_annotated_video_is_used_and_not_mistaken_for_a_recording(tmp_path: Path) -> None:
    clip = _add(tmp_path, 0)
    annotated = clip.with_name(clip.stem + "_annotated.mp4")
    annotated.write_bytes(b"x")
    long_ago = time.time() - 3600
    os.utime(annotated, (long_ago, long_ago))
    index = _index(tmp_path)
    assert index.clip_count == 1 and _shown(index, "front_bottom") == [clip.name]

    write_analysis(clip, ClipAnalysis(cracks=[], annotated_video=annotated.name))
    index.refresh()
    best = index.candidates["front_bottom"][0]
    assert best.source == annotated and best.cracks_drawn_in


def test_recordings_without_sidecar_need_a_position_without_angle(tmp_path: Path) -> None:
    folder = tmp_path / "cam1"
    folder.mkdir()
    video = folder / "P02_cam1_1080p_59fps_2026-05-04T08-00-00-000.mp4"
    video.write_bytes(b"x")
    fixed = [PositionConfig(id="front", label="Vorne", cam_id="cam1", side="front", spot="top")]
    index = ClipIndex(tmp_path, fixed)
    index.refresh()
    assert index.clip_count == 0  # may still be written
    long_ago = time.time() - 60
    os.utime(video, (long_ago, long_ago))
    index.refresh()
    assert _shown(index, "front") == [video.name]


# ---------------------- crack analysis ----------------------

def test_growth_curve_survives_deleted_videos(tmp_path: Path) -> None:
    clips = [_add(tmp_path, m) for m in range(3)]
    write_analysis(clips[0], ClipAnalysis(cracks=[]))
    write_analysis(clips[1], ClipAnalysis(cracks=[Crack(length_mm=2.5), Crack(length_mm=4.0)]))
    write_analysis(clips[2], _crack(None))  # found, but not measured: no point in the curve
    index = _index(tmp_path)
    for clip in clips:
        clip.unlink()
    index.refresh()
    assert index.candidates["front_bottom"] == []
    assert [(p.load_cycles, p.length_mm) for p in index.growth["front_bottom"]] == [
        (0, 0.0), (600, 4.0),
    ]


def test_half_written_analysis_is_read_later(tmp_path: Path) -> None:
    clip = _add(tmp_path, 0)
    path = clip.with_name(clip.stem + ANALYSIS_SUFFIX)
    path.write_text('{"cracks": [')
    index = _index(tmp_path)
    assert index.analysed_count == 0
    path.write_text('{"cracks": []}')
    index.refresh()
    assert index.analysed_count == 1


def test_repeated_analysis_is_noticed(tmp_path: Path) -> None:
    clip = _add(tmp_path, 0)
    write_analysis(clip, _crack(1.0))
    index = _index(tmp_path)
    path = write_analysis(clip, _crack(7.0))
    os.utime(path, (time.time() + 5, time.time() + 5))
    index.refresh()
    assert index.growth["front_bottom"][0].length_mm == 7.0


@pytest.mark.parametrize("content", [
    "[]", "{}", '{"cracks": [{"path": [[0.1]]}]}',
    '{"cracks": [], "annotated_video": "../../secret.mp4"}',
    '{"cracks": [], "annotated_video": "C:\\\\x\\\\y.mp4"}',
])
def test_broken_analysis_does_not_count_as_a_result(tmp_path: Path, content: str) -> None:
    clip = _add(tmp_path, 0)
    path = clip.with_name(clip.stem + ANALYSIS_SUFFIX)
    path.write_text(content)
    os.utime(path, (time.time() - 60, time.time() - 60))
    index = _index(tmp_path)
    assert index.analysed_count == 0 and _shown(index, "front_bottom") == [clip.name]
    assert not index._new_analyses  # not read again and again


def test_other_json_files_are_no_clips(tmp_path: Path) -> None:
    clip = _add(tmp_path, 0)
    other = clip.with_name("settings.json")
    other.write_text('{"a": 1}')
    os.utime(other, (time.time() - 60, time.time() - 60))
    index = _index(tmp_path)
    assert index.clip_count == 1 and not index._new_clips


def test_missing_folder(tmp_path: Path) -> None:
    index = _index(tmp_path / "nope")
    assert index.clip_count == 0


def test_large_folder_is_read_in_portions_newest_first(tmp_path: Path) -> None:
    for m in range(7):
        path = _add(tmp_path, m)
        os.utime(path.with_suffix(".json"), (time.time() + m, time.time() + m))
    index = ClipIndex(tmp_path, POSITIONS)
    assert index.refresh(budget=3) is True
    assert index.clip_count == 3 and _shown(index, "front_bottom")[0] == path.name
    assert index.refresh(budget=3) is True
    assert index.refresh(budget=3) is False
    assert index.clip_count == 7


def test_thin_out_keeps_both_ends(tmp_path: Path) -> None:
    clips = [_add(tmp_path, m) for m in range(50)]
    for i, clip in enumerate(clips):
        write_analysis(clip, _crack(float(i)))
    points = _index(tmp_path).growth["front_bottom"]
    thin = thin_out(points, 10)
    assert len(thin) == 10 and thin[0] == points[0] and thin[-1] == points[-1]
