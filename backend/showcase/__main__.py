"""Start the showcase display: python -m backend.showcase [--kiosk] [--demo | --angles]"""
from __future__ import annotations

import argparse
import logging
import os
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from itertools import groupby
from pathlib import Path

import uvicorn
import yaml
from pydantic import ValidationError

from backend.mqtt.config import mqtt_settings
from backend.mqtt.load_cycles import LoadCycleTracker

from .clips import Clip, ClipIndex
from .config import SHOWCASE_YAML, ShowcaseSettings, load_showcase_settings
from .display import Showcase
from .server import create_app

logger = logging.getLogger(__name__)

_ANGLE_GAP_DEG = 5.0


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m backend.showcase", description=__doc__)
    parser.add_argument("--config", type=Path, default=SHOWCASE_YAML)
    parser.add_argument(
        "--kiosk", action="store_true", help="also open the browser in full screen"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--demo", action="store_true", help="synthetic recordings and load cycles, no rig needed"
    )
    mode.add_argument(
        "--angles", action="store_true",
        help="list the camera angles found in the recordings, to set up the positions",
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # logs every status request

    try:
        settings = load_showcase_settings(args.config)
    except (OSError, yaml.YAMLError, ValidationError) as exc:
        sys.exit(f"Please check {args.config}:\n{exc}")
    tracker = LoadCycleTracker(mqtt_settings.load_cycles.stale_after_s)
    if args.demo:
        from .demo import DemoRig  # needs OpenCV, the real display does not

        rig = DemoRig(settings, tracker)
        showcase = Showcase(rig.settings, tracker, demo=rig.run)
    else:
        showcase = Showcase(settings, tracker)
    if args.angles:
        print_angles(ClipIndex(showcase.recordings_dir(), settings.positions), settings)
        return

    lower_priority()
    server = settings.server
    host = "127.0.0.1" if server.host == "0.0.0.0" else server.host
    logger.info("Showcase display: http://%s:%d", host, server.port)
    if args.kiosk:
        threading.Thread(target=open_kiosk, args=(host, settings), daemon=True).start()
    uvicorn.run(
        create_app(showcase), host=server.host, port=server.port,
        log_level="warning", access_log=False,
    )


def open_kiosk(host: str, settings: ShowcaseSettings) -> None:
    """Open the page as soon as the server answers."""
    port = settings.server.port
    while True:
        try:
            socket.create_connection((host, port), timeout=1).close()
            break
        except OSError:
            time.sleep(0.2)
    url = f"http://{host}:{port}"
    edge = _edge_path()
    if edge is None:
        webbrowser.open(url)
        return
    # With its own profile, because an Edge that is already running ignores --kiosk.
    profile = settings.preview.cache_dir / "browser"
    left, top = settings.browser.left, settings.browser.top
    subprocess.Popen([
        edge, "--kiosk", url, "--edge-kiosk-type=fullscreen", "--no-first-run",
        f"--user-data-dir={profile}", f"--window-position={left},{top}",
    ])


def _edge_path() -> str | None:
    if sys.platform != "win32":
        return None
    import winreg

    key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe"
    try:
        return winreg.QueryValue(winreg.HKEY_LOCAL_MACHINE, key) or None
    except OSError:
        return None


def lower_priority() -> None:
    """The recording on the same machine always goes first."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        below_normal = 0x4000
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.SetPriorityClass.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        if not kernel32.SetPriorityClass(kernel32.GetCurrentProcess(), below_normal):
            logger.warning("Could not lower the priority: error %d", ctypes.get_last_error())
    else:
        os.nice(10)


def print_angles(index: ClipIndex, settings: ShowcaseSettings) -> None:
    """Group the recordings by roll angle, so that positions can be copied into the YAML."""
    while index.refresh():
        pass
    print(f"{index.clip_count} recordings in {index.root}")
    labels = {p.id: p.label for p in settings.positions}
    clips = sorted(index.clips, key=lambda c: c.cam_id)
    for cam_id, of_camera in groupby(clips, key=lambda c: c.cam_id):
        print(f"\n{cam_id}")
        with_angle: list[Clip] = []
        without = 0
        for clip in of_camera:
            if clip.roll_deg is None:
                without += 1
            else:
                with_angle.append(clip)
        with_angle.sort(key=lambda c: c.roll_deg or 0.0)
        group: list[Clip] = []
        for clip in [*with_angle, None]:
            if group and (clip is None or clip.roll_deg - group[-1].roll_deg > _ANGLE_GAP_DEG):
                print("  " + _describe(group, labels))
                group = []
            if clip is not None:
                group.append(clip)
        if without:
            print(f"  {without} recordings without an angle")


def _describe(group: list[Clip], labels: dict[str, str]) -> str:
    angles = [c.roll_deg or 0.0 for c in group]
    heights = [c.drive_a for c in group if c.drive_a is not None]
    text = (
        f"roll_deg {sum(angles) / len(angles):7.1f}   "
        f"({angles[0]:.1f} to {angles[-1]:.1f}, {len(group)} recordings)"
    )
    if heights:
        text += f"   drive_a {min(heights):.0f} to {max(heights):.0f}"
    names = sorted({labels[c.position_id] for c in group if c.position_id})
    return text + "   -> " + (", ".join(names) or "no position")


if __name__ == "__main__":
    main()
