"""Time-lapse of a position: how the crack grew from the first recording until now.

One still per clip is enough for that. The stills are kept in the cache folder, so the
recordings themselves may be deleted at any time.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import time
from dataclasses import dataclass
from pathlib import Path

import av
import cv2
import numpy as np

from .clips import Recorded, thin_out
from .config import PreviewConfig
from .preview import MILLISECONDS, add_h264

logger = logging.getLogger(__name__)

MAX_FRAMES = 240
MIN_FRAMES = 24            # fewer look like a broken video
_MIN_FPS = 5.0             # with few frames the video gets shorter, not slower

_SAMPLES = 8               # pictures looked at per clip
_MAX_ATTEMPTS = 5          # per clip; the recorder may still be closing the newest file
_RENDER_EVERY_S = 600.0    # unless the number of frames has grown by a tenth
_PATH_POINTS = 60          # per crack, more cannot be seen
_JPEG_QUALITY = 90
_GOLDEN_RATIO = 0.618

# Alignment
_MIN_RESPONSE = 0.1        # of the phase correlation: ~0.7 = same scene, ~0.03 = another one
_MAX_SHIFT = 0.1           # of the picture width; more is not a positioning error


@dataclass(frozen=True)
class Timelapse:
    id: str
    video: Path
    data: Path  # what belongs to each frame, see _describe()


# ---------------------------------------------------------------------------
# Which clips
# ---------------------------------------------------------------------------

def still_folder(cache_dir: Path, recordings: Path) -> Path:
    """One folder per recordings folder, so the stills of earlier specimens stay available."""
    digest = hashlib.sha256(str(recordings).encode()).hexdigest()[:8]
    return cache_dir / "stills" / f"{recordings.name}_{digest}"


def still_name(recorded: Recorded) -> str:
    video = recorded.clip.video
    return f"{video.parent.name}_{video.stem}.jpg"


def choose(
    history: list[Recorded], stills: set[str], limit: int = MAX_FRAMES
) -> list[Recorded]:
    """At most ``limit`` clips, one per step of load cycles (of time without a counter).

    Only clips that have a still or a video. The steps are powers of two: when a test outgrows
    ``limit``, two steps become one, and the still of at least one of them already exists.
    """
    by_cycles = sum(r.clip.load_cycles is not None for r in history) > len(history) / 2
    placed: list[tuple[int, Recorded]] = []
    for r in history:
        place = r.clip.load_cycles if by_cycles else int(r.clip.recorded_at.timestamp())
        if place is not None and (r.has_video or still_name(r) in stills):
            placed.append((place, r))
    if not placed:
        return []
    first, last = min(p for p, _ in placed), max(p for p, _ in placed)
    step = 0  # as a power of two
    while (last >> step) - (first >> step) >= limit:
        step += 1

    best: dict[int, tuple[int, Recorded]] = {}
    for place, r in placed:
        rank = 2 * (r.analysis is not None) + (still_name(r) in stills)
        if rank > best.get(place >> step, (-1, r))[0]:
            best[place >> step] = (rank, r)
    return [best[key][1] for key in sorted(best)]


# ---------------------------------------------------------------------------
# Stills
# ---------------------------------------------------------------------------

def make_still(source: Path, target: Path, width: int) -> None:
    """Save the picture in which the crack shines brightest: there the load holds it open.

    Any other choice would make the time-lapse flicker, because each clip starts at a
    different moment of the load cycle.
    """
    best: av.VideoFrame | None = None
    best_light = -1.0
    with av.open(str(source)) as src:
        stream = src.streams.video[0]
        stream.codec_context.thread_count = 1
        start, duration = stream.start_time or 0, stream.duration or 0
        seen: set[int | None] = set()
        for i in range(_SAMPLES):
            # Uneven steps, so that they do not coincide with the frequency of the machine.
            at = (i + i * _GOLDEN_RATIO % 1) / _SAMPLES
            src.seek(start + int(at * duration), stream=stream)
            try:
                frame = next(src.decode(stream), None)
            except av.error.InvalidDataError:
                continue  # one broken JPEG
            if frame is None or frame.pts in seen:
                continue
            seen.add(frame.pts)
            light = _brightest(frame)
            if light > best_light:
                best, best_light = frame, light
    if best is None:
        raise ValueError(f"no usable frame in {source.name}")

    width = min(width, best.width) // 2 * 2
    height = round(best.height * width / best.width / 2) * 2
    picture = best.to_ndarray(format="bgr24", width=width, height=height)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".part")
    # Not cv2.imwrite(): on Windows it fails for a path with an umlaut.
    jpeg = cv2.imencode(".jpg", picture, [cv2.IMWRITE_JPEG_QUALITY, _JPEG_QUALITY])[1]
    tmp.write_bytes(jpeg.tobytes())
    os.replace(tmp, target)


def _brightest(frame: av.VideoFrame) -> float:
    """Mean of the brightest 0.1 % of the pixels."""
    gray = frame.to_ndarray(format="gray")
    wanted = max(1, gray.size // 1000)
    counts = cv2.calcHist([gray], [0], None, [256], [0, 256]).ravel()[::-1]
    taken = np.diff(np.minimum(np.cumsum(counts), wanted), prepend=0)
    return float(taken @ np.arange(255, -1, -1) / wanted)


def _read(path: Path, flags: int = cv2.IMREAD_COLOR) -> np.ndarray:
    picture = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), flags)
    if picture is None:
        raise ValueError(f"damaged still {path.name}")
    return picture


# ---------------------------------------------------------------------------
# Video
# ---------------------------------------------------------------------------

def render(stills: list[Path], target: Path, seconds: float, cfg: PreviewConfig) -> np.ndarray:
    """Write the video. Returns the shift (x, y) of every frame, 1 = the whole picture."""
    fps = len(stills) / seconds
    shifts = _align(stills)
    height, width = _read(stills[-1]).shape[:2]
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.stem + ".part.mp4")
    try:
        with av.open(str(tmp), "w", options={"movflags": "+faststart"}) as dst:
            stream = add_h264(dst, width, height, fps, cfg)
            for i, (path, (dx, dy)) in enumerate(zip(stills, shifts)):
                picture = cv2.resize(_read(path), (stream.width, stream.height))
                move = np.float32([[1, 0, dx * stream.width], [0, 1, dy * stream.height]])
                picture = cv2.warpAffine(
                    picture, move, (stream.width, stream.height), borderMode=cv2.BORDER_REPLICATE
                )
                frame = av.VideoFrame.from_ndarray(picture, format="bgr24")
                frame = frame.reformat(format="yuv420p")
                frame.pts = round(i * 1000 / fps)
                frame.time_base = MILLISECONDS
                dst.mux(stream.encode(frame))
            dst.mux(stream.encode())
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)
    return shifts


def _align(stills: list[Path]) -> np.ndarray:
    """The camera never returns to exactly the same place, which would make the video shake.

    Compares every picture with the average of the later ones, so the last frame stays where
    it is and matches the current clip.
    """
    shifts = np.zeros((len(stills), 2))
    average: np.ndarray | None = None
    window: np.ndarray | None = None
    for i in range(len(stills) - 1, -1, -1):
        small = _read(stills[i], cv2.IMREAD_REDUCED_GRAYSCALE_2).astype(np.float32)
        small -= cv2.GaussianBlur(small, (0, 0), 6)  # only edges and marks, not the light
        height, width = small.shape
        if average is None or window is None or average.shape != small.shape:
            average, window = small, cv2.createHanningWindow((width, height), cv2.CV_32F)
            continue
        (dx, dy), response = cv2.phaseCorrelate(small, average, window)
        if response < _MIN_RESPONSE or max(abs(dx), abs(dy)) > _MAX_SHIFT * width:
            continue  # lamp off, or the camera was set up differently
        shifts[i] = dx / width, dy / height
        move = np.float32([[1, 0, dx], [0, 1, dy]])
        moved = cv2.warpAffine(small, move, (width, height), borderMode=cv2.BORDER_REPLICATE)
        average = 0.8 * average + 0.2 * moved
    return shifts


def _describe(frames: list[Recorded], shifts: np.ndarray, seconds: float) -> dict:
    """Mirrored in frontend/src/display/types.ts."""
    result = []
    length: float | None = None
    for recorded, (dx, dy) in zip(frames, shifts):
        clip, analysis = recorded.clip, recorded.analysis
        if analysis is not None and analysis.longest_mm is not None:
            length = analysis.longest_mm  # valid until the next measurement
        result.append({
            "time": clip.recorded_at.timestamp(),
            "load_cycles": clip.load_cycles,
            "length_mm": length,
            "cracks": [
                crack.model_copy(update={"path": [
                    (round(x + dx, 4), round(y + dy, 4))
                    for x, y in thin_out(crack.path, _PATH_POINTS)
                ]}).model_dump()
                for crack in (analysis.cracks if analysis else [])
            ],
        })
    return {"seconds": seconds, "frames": result}


# ---------------------------------------------------------------------------
# Keeping it up to date
# ---------------------------------------------------------------------------

class TimelapseMaker:
    """Keeps the time-lapse of one position current, in small steps that run in a thread."""

    def __init__(self, stills: Path, target: Path, seconds: float, cfg: PreviewConfig) -> None:
        self.current: Timelapse | None = None
        self._stills = stills
        self._target = target
        self._seconds = seconds
        self._cfg = cfg
        self._history: list[Recorded] | None = None
        self._frames: list[Recorded] = []
        self._missing: list[Recorded] = []
        self._attempts: dict[str, int] = {}
        self._settled = ""         # id of the last pass
        self._rendered = (0, 0.0)  # number of frames, monotonic time

    def step(self, history: list[Recorded]) -> bool:
        """Do one piece of work. False = nothing more to do until the next recording."""
        if history is not self._history:
            self._history = history
            self._choose()
        while self._missing:
            recorded = self._missing.pop(0)  # oldest first, its video is the next to be deleted
            if self._make_still(recorded):
                return True
        frames = [r for r in self._frames if (self._stills / still_name(r)).exists()]
        if len(frames) < MIN_FRAMES or not _worth_showing(history):
            return False
        return self._render(frames)

    def _choose(self) -> None:
        try:
            stills = set(os.listdir(self._stills))
        except FileNotFoundError:
            stills = set()
        given_up = {name for name, n in self._attempts.items() if n >= _MAX_ATTEMPTS}
        usable = [r for r in self._history or [] if still_name(r) not in given_up]
        self._frames = choose(usable, stills)
        self._missing = [r for r in self._frames if still_name(r) not in stills]

    def _make_still(self, recorded: Recorded) -> bool:
        name = still_name(recorded)
        try:
            make_still(recorded.clip.video, self._stills / name, self._cfg.width)
            return True
        except Exception as exc:
            attempt = self._attempts[name] = self._attempts.get(name, 0) + 1
            logger.log(
                logging.WARNING if attempt == _MAX_ATTEMPTS else logging.DEBUG,
                "No still of %s: %s", recorded.clip.video.name, exc,
            )
            self._history = None  # choose again in the next pass
            return False

    def _render(self, frames: list[Recorded]) -> bool:
        id_ = self._id(frames)
        if self.current is not None and self.current.id == id_:
            return False
        settled, self._settled = self._settled == id_, id_
        if not settled:
            return False  # more recordings are just coming in
        count, at = self._rendered
        if len(frames) < 1.1 * count and time.monotonic() - at < _RENDER_EVERY_S:
            return False

        made = Timelapse(
            id_, self._target / f"{id_}_timelapse.mp4", self._target / f"{id_}_timelapse.json"
        )
        try:  # made before the last restart
            os.utime(made.video)
            os.utime(made.data)
        except FileNotFoundError:
            paths = [self._stills / still_name(r) for r in frames]
            seconds = min(self._seconds, len(frames) / _MIN_FPS)
            shifts = render(paths, made.video, seconds, self._cfg)
            data = _describe(frames, shifts, seconds)
            made.data.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
            logger.info("Time-lapse of %s: %d frames", frames[-1].clip.position_id, len(frames))
        self.current = made
        self._rendered = (len(frames), time.monotonic())
        return False

    def _id(self, frames: list[Recorded]) -> str:
        """Changes whenever the video or its data would look different."""
        digest = hashlib.sha256(f"{self._seconds} {self._cfg.width} {self._cfg.crf}".encode())
        for r in frames:
            digest.update(still_name(r).encode())
            digest.update(r.analysis.model_dump_json().encode() if r.analysis else b"-")
        return digest.hexdigest()[:16]


def _worth_showing(history: list[Recorded]) -> bool:
    """Nothing to see as long as every analysis says "no crack". Without analyses: maybe."""
    analyses = [r.analysis for r in history if r.analysis is not None]
    return not analyses or any(a.cracks for a in analyses)
