"""Index of finished recordings: which clip shows which position, and how long the crack is.

Reads what is already on disk, ``<recordings>/<cam_id>/``:

* ``<clip>.mp4`` and ``<clip>.json``   written by ``VideoRecorder``
* ``<clip>.analysis.json``             written by the crack analysis, see ``ClipAnalysis``

The JSON files are enough for the growth curve, so old videos may be deleted.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, TypeVar

from pydantic import BaseModel, Field, ValidationError, field_validator

from .config import PositionConfig

logger = logging.getLogger(__name__)
T = TypeVar("T")

ANALYSIS_SUFFIX = ".analysis.json"

# A clip without sidecar has no "finished" mark: wait until the file has been quiet this long.
_QUIET_S = 15.0
# A sidecar that never got its end timestamp belongs to a recording that crashed.
_ABANDONED_S = 600.0
_CANDIDATES = 5


# ---------------------------------------------------------------------------
# File formats
# ---------------------------------------------------------------------------

class Crack(BaseModel):
    """One crack in the picture."""
    length_mm: float | None = Field(default=None, ge=0)
    confidence: float | None = Field(default=None, ge=0, le=1)
    # Course of the crack in the full frame: 0..1 from the left / top edge.
    path: list[tuple[float, float]] = Field(default_factory=list)


class ClipAnalysis(BaseModel):
    """Result of the crack analysis for one clip. ``cracks: []`` = analysed, nothing found."""
    cracks: list[Crack]
    # Name of a video in the same folder that already has the cracks drawn in.
    annotated_video: str | None = None

    @field_validator("annotated_video")
    @classmethod
    def _plain_name(cls, value: str | None) -> str | None:
        if value is not None and (set(value) & set("/\\:") or not value.endswith(".mp4")):
            raise ValueError("must be the name of an .mp4 file in the folder of the clip")
        return value

    @property
    def longest_mm(self) -> float | None:
        """0 without a crack, None if there are cracks but none was measured."""
        if not self.cracks:
            return 0.0
        return max((c.length_mm for c in self.cracks if c.length_mm is not None), default=None)


class _Sidecar(BaseModel):
    cam_id: str
    start_timestamp: datetime
    end_timestamp: datetime | None = None
    roll_deg_start: float | None = None
    roll_deg_end: float | None = None
    drive_a_start: float | None = None
    drive_a_end: float | None = None
    load_cycles_start: int | None = None


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Clip:
    video: Path
    cam_id: str
    recorded_at: datetime
    position_id: str | None
    roll_deg: float | None = None
    drive_a: float | None = None
    load_cycles: int | None = None


@dataclass(frozen=True)
class Candidate:
    """A clip that could be shown, with the file to show."""
    clip: Clip
    source: Path
    analysis: ClipAnalysis | None
    cracks_drawn_in: bool = False  # source is the annotated video

    @property
    def id(self) -> str:
        return hashlib.sha256(str(self.source).encode()).hexdigest()[:16]


@dataclass(frozen=True)
class GrowthPoint:
    recorded_at: datetime
    load_cycles: int | None
    length_mm: float


@dataclass(frozen=True)
class Recorded:
    """A recording of the past. Its video may have been deleted since."""
    clip: Clip
    analysis: ClipAnalysis | None
    has_video: bool


# ---------------------------------------------------------------------------
# Position matching
# ---------------------------------------------------------------------------

def angle_between(a: float, b: float) -> float:
    """From b to a the short way round, -180..180."""
    return (a - b + 180.0) % 360.0 - 180.0


def match_position(
    positions: list[PositionConfig],
    cam_id: str,
    roll_deg: float | None,
    drive_a: float | None,
) -> str | None:
    """Id of the closest position within its tolerances, or None."""
    best: tuple[float, str] | None = None
    for p in positions:
        if p.cam_id != cam_id:
            continue
        distance = 0.0
        if p.roll_deg is not None:
            if roll_deg is None:
                continue
            distance += abs(angle_between(roll_deg, p.roll_deg)) / p.roll_tolerance_deg
            if distance > 1:
                continue
        if p.drive_a is not None:
            if drive_a is None or abs(drive_a - p.drive_a) > p.drive_a_tolerance:
                continue
            distance += abs(drive_a - p.drive_a) / p.drive_a_tolerance
        if best is None or distance < best[0]:
            best = (distance, p.id)
    return best[1] if best else None


# ---------------------------------------------------------------------------
# Index
# ---------------------------------------------------------------------------

class ClipIndex:
    """Incremental view of one recordings folder.

    ``refresh()`` runs in a worker thread, everything else may be called from the event
    loop at any time: results are replaced as a whole, never changed in place.

    A week of recordings is ~100k files. A pass therefore only lists the names and reads
    what was added; keys are plain strings (the clip's path without suffix) for speed.
    """

    def __init__(self, root: Path, positions: list[PositionConfig]) -> None:
        self.root = root
        self._positions = positions
        self._files: set[str] = set()
        self._sidecars: set[str] = set()
        self._videos: set[str] = set()
        self._clips: dict[str, Clip] = {}
        self._analyses: dict[str, tuple[int, ClipAnalysis | None]] = {}  # mtime_ns, result
        self._new_clips: set[str] = set()  # not read yet, or still being recorded
        self._new_analyses: set[str] = set()
        self._recheck_at = 0

        self.candidates: dict[str, list[Candidate]] = {}
        self.growth: dict[str, list[GrowthPoint]] = {}
        self.history: dict[str, list[Recorded]] = {}  # oldest first
        self.clip_count = 0
        self.analysed_count = 0
        self.unmatched_count = 0

    @property
    def clips(self) -> list[Clip]:
        return list(self._clips.values())

    def refresh(self, budget: int = 1000) -> bool:
        """Pick up new files, newest first. True = more are waiting, call again right away."""
        changed = self._update_names()
        self._recheck_analyses()

        clips = _newest_first(self._new_clips, lambda key: self._any_file(key))
        for mtime, key in clips[:budget]:
            changed |= self._read_clip(key, mtime)
        analyses = _newest_first(self._new_analyses, lambda key: key + ANALYSIS_SUFFIX)
        for _, key in analyses[:budget]:
            changed |= self._read_analysis(key)

        if changed:
            self._summarise()
        return len(clips) > budget or len(analyses) > budget

    # ---------------------- file names ----------------------
    def _update_names(self) -> bool:
        files: set[str] = set()
        for folder in self._camera_folders():
            prefix = folder + os.sep
            files.update(prefix + name for name in os.listdir(folder))

        gone, new = self._files - files, files - self._files
        self._files = files
        for path in gone:
            if path.endswith(ANALYSIS_SUFFIX):
                key = path[: -len(ANALYSIS_SUFFIX)]
                self._new_analyses.discard(key)
                self._analyses.pop(key, None)
            elif path.endswith((".json", ".mp4")):
                key, dot, suffix = path.rpartition(".")
                (self._sidecars if suffix == "json" else self._videos).discard(key)
                if key not in self._sidecars and key not in self._videos:
                    self._new_clips.discard(key)
                    self._clips.pop(key, None)
        for path in new:
            if path.endswith(ANALYSIS_SUFFIX):
                self._new_analyses.add(path[: -len(ANALYSIS_SUFFIX)])
            elif path.endswith((".json", ".mp4")):
                key, dot, suffix = path.rpartition(".")
                (self._sidecars if suffix == "json" else self._videos).add(key)
                self._new_clips.add(key)
        return bool(gone or new)

    def _camera_folders(self) -> list[str]:
        try:
            with os.scandir(self.root) as it:
                return sorted(e.path for e in it if e.is_dir())
        except FileNotFoundError:
            return []

    def _any_file(self, key: str) -> str:
        return key + (".json" if key in self._sidecars else ".mp4")

    # ---------------------- clips ----------------------
    def _read_clip(self, key: str, mtime: float) -> bool:
        """True if the clip was added. A clip that is still being recorded stays in the queue."""
        age = time.time() - mtime
        if key in self._sidecars:
            clip, final = self._from_sidecar(key, age)
        elif _is_derived(key, self._sidecars) or _is_derived(key, self._videos):
            clip, final = None, True
        else:
            clip, final = self._without_sidecar(key, mtime), age >= _QUIET_S
        if final:
            self._new_clips.discard(key)
        if clip is None or not final:
            return False
        self._clips[key] = clip
        return True

    def _without_sidecar(self, key: str, mtime: float) -> Clip:
        video = Path(key + ".mp4")
        cam_id = video.parent.name
        return Clip(
            video=video,
            cam_id=cam_id,
            recorded_at=datetime.fromtimestamp(mtime, timezone.utc),
            position_id=match_position(self._positions, cam_id, None, None),
        )

    def _from_sidecar(self, key: str, age: float) -> tuple[Clip | None, bool]:
        """Returns (clip, final). Not final = unfinished, look again later."""
        try:
            s = _Sidecar.model_validate_json(Path(key + ".json").read_text(encoding="utf-8"))
        except (OSError, ValidationError) as exc:
            logger.debug("Not a recording sidecar (yet): %s (%s)", key, exc)
            return None, age > _QUIET_S
        if s.end_timestamp is None:
            return None, age > _ABANDONED_S

        position = match_position(self._positions, s.cam_id, s.roll_deg_start, s.drive_a_start)
        if position is not None and s.roll_deg_end is not None:
            # Recorded while the camera was moving: belongs to neither position.
            drive_a_end = s.drive_a_end if s.drive_a_end is not None else s.drive_a_start
            if position != match_position(
                self._positions, s.cam_id, s.roll_deg_end, drive_a_end
            ):
                position = None
        clip = Clip(
            video=Path(key + ".mp4"),
            cam_id=s.cam_id,
            recorded_at=_utc(s.start_timestamp),
            position_id=position,
            roll_deg=s.roll_deg_start,
            drive_a=s.drive_a_start,
            load_cycles=s.load_cycles_start,
        )
        return clip, True

    # ---------------------- crack analyses ----------------------
    def _read_analysis(self, key: str) -> bool:
        path = Path(key + ANALYSIS_SUFFIX)
        result: ClipAnalysis | None = None
        try:
            stat = path.stat()
            result = ClipAnalysis.model_validate_json(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return False  # the next listing notices that it is gone
        except (OSError, ValidationError) as exc:
            if time.time() - stat.st_mtime < _QUIET_S:
                return False  # probably still being written
            logger.warning("Ignoring crack analysis %s: %s", path.name, exc)
        self._new_analyses.discard(key)
        self._analyses[key] = (stat.st_mtime_ns, result)
        return True

    def _recheck_analyses(self, count: int = 500) -> None:
        """Look for repeated analyses, a slice of the known files per pass."""
        keys = list(self._analyses)
        part = keys[self._recheck_at : self._recheck_at + count]
        self._recheck_at = self._recheck_at + count if len(part) == count else 0
        for key in part:
            try:
                if os.stat(key + ANALYSIS_SUFFIX).st_mtime_ns != self._analyses[key][0]:
                    self._new_analyses.add(key)
            except OSError:
                pass  # the next listing notices that it is gone

    # ---------------------- results ----------------------
    def _summarise(self) -> None:
        analysed: dict[str, list[Candidate]] = {}
        raw: dict[str, list[Candidate]] = {}
        growth: dict[str, list[GrowthPoint]] = {}
        history: dict[str, list[Recorded]] = {}
        analysed_count = unmatched = 0

        newest_first = sorted(
            self._clips.items(), key=lambda item: item[1].recorded_at, reverse=True
        )
        for key, clip in newest_first:
            analysis = self._analyses.get(key, (0, None))[1]
            analysed_count += analysis is not None
            if clip.position_id is None:
                unmatched += 1
                continue
            history.setdefault(clip.position_id, []).append(
                Recorded(clip, analysis, key in self._videos)
            )
            if analysis is not None and analysis.longest_mm is not None:
                growth.setdefault(clip.position_id, []).append(
                    GrowthPoint(clip.recorded_at, clip.load_cycles, analysis.longest_mm)
                )
            best = (analysed if analysis is not None else raw).setdefault(clip.position_id, [])
            if len(best) >= _CANDIDATES:
                continue
            if analysis is not None and analysis.annotated_video is not None:
                annotated = clip.video.with_name(analysis.annotated_video)
                if str(annotated)[:-4] in self._videos:
                    best.append(Candidate(clip, annotated, analysis, cracks_drawn_in=True))
                    continue
            if key in self._videos:
                best.append(Candidate(clip, clip.video, analysis))

        self.growth = {pid: points[::-1] for pid, points in growth.items()}
        self.history = {pid: recorded[::-1] for pid, recorded in history.items()}
        self.candidates = {
            p.id: analysed.get(p.id, []) + raw.get(p.id, []) for p in self._positions
        }
        self.clip_count = len(self._clips)
        self.analysed_count = analysed_count
        self.unmatched_count = unmatched


def _newest_first(keys: set[str], path: Callable[[str], str]) -> list[tuple[float, str]]:
    dated = []
    for key in keys:
        try:
            dated.append((os.stat(path(key)).st_mtime, key))
        except OSError:
            pass  # deleted meanwhile
    return sorted(dated, reverse=True)


def _is_derived(key: str, keys: set[str]) -> bool:
    """True for e.g. ``<clip>_annotated``: starts with the full name of another recording."""
    return any(key[i] in "_.-" and key[:i] in keys for i in range(len(key) - 1, 0, -1))


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def thin_out(points: list[T], limit: int) -> list[T]:
    """Evenly spaced selection that keeps the first and the last point."""
    if len(points) <= limit:
        return points
    step = (len(points) - 1) / (limit - 1)
    return [points[round(i * step)] for i in range(limit)]


def write_analysis(video: Path, analysis: ClipAnalysis) -> Path:
    """Store a result next to its clip. For use by the crack analysis."""
    path = video.with_name(video.stem + ANALYSIS_SUFFIX)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(analysis.model_dump(exclude_none=True), indent=2), encoding="utf-8"
    )
    os.replace(tmp, path)
    return path
