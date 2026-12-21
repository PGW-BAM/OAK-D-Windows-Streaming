# Video Recording Codec (MJPEG / H.265 / H.264)

By default every recorded frame is a full JPEG (MJPEG in an MP4 container).
That is frame-exact but huge: 4K at 30 fps is roughly 725 Mbit/s, about 5 GB
per minute. The OAK-D 4 Pro also has a hardware H.265 (HEVC) and H.264
encoder; using it for recordings shrinks the files by roughly a factor of ten
and takes the same load off the PoE link.

> **Status:** implemented and covered by host-side tests with a software
> encoder standing in for the camera. It has **not yet been run against the
> real cameras** — run the comparison test below before relying on it.
> MJPEG remains the default.

## How it works

| | MJPEG (default) | H.265 / H.264 |
|---|---|---|
| Camera encoders | one MJPEG at full resolution | video encoder at full resolution **plus** a small MJPEG preview |
| Recording | JPEG frames → MP4 | camera's video packets → MP4 (no re-encoding on the PC) |
| Live view, snapshots, interval images | full resolution | preview resolution (default 720p / 15 fps) |
| Bandwidth 4K/30 | ~725 Mbit/s | ~50 Mbit/s + ~35 Mbit/s preview |
| Recording start | immediately | on the next keyframe (≤ 0.5 s later by default) |

Stereo (left/right) recordings stay MJPEG.

If a camera cannot start the dual-encoder pipeline it falls back to MJPEG on
its own; the reason is shown in the control panel and in
`record_codec_error` of `GET /api/cameras`.

## Selecting the codec

* **Dashboard:** Control panel → *Stream Settings* → *Video recording codec*,
  optionally a fixed bitrate (0 = automatic for the resolution).
* **API:** `POST /api/camera/{id}/stream-settings` (or
  `/api/cameras/stream-settings` for all) with
  `{"record_codec": "h265", "record_bitrate_kbps": 0}`.
* **Default for all cameras:** `.env` / environment, see below.

Changing the codec restarts the camera pipeline, like any stream setting.

## Configuration (`backend/config.py`, overridable via `.env`)

| Setting | Default | Meaning |
|---|---|---|
| `RECORD_CODEC` | `mjpeg` | Start-up codec: `mjpeg`, `h265`, `h264` |
| `RECORD_BITRATE_KBPS` | `{"4k": 50000, "1080p": 16000, "720p": 8000, "480p": 4000}` | Target bitrate per resolution up to 30 fps; scaled linearly above |
| `RECORD_KEYFRAME_INTERVAL_S` | `0.5` | Keyframe spacing = longest start delay. Shorter = larger files |
| `RECORD_PREVIEW_RESOLUTION` | `720p` | Live-view size while H.26x is active |
| `RECORD_PREVIEW_FPS` | `15` | Live-view rate while H.26x is active (0 = stream FPS) |

## Things to know

* **Full-resolution stills need MJPEG.** Snapshots and interval images come
  from the JPEG stream. The Kreuzstoss program handles this itself: it
  switches a camera to MJPEG for each snapshot step and back for video.
* **Frame-by-frame analysis.** H.265 stores differences between frames. For
  measurements on single frames use a generous bitrate; every keyframe
  (2 per second by default) is a fully independent picture.
* **Playback.** H.265 files are tagged `hvc1` and play in VLC, QuickTime and
  current browsers; the Windows "Films & TV" app needs Microsoft's HEVC
  extension. H.264 plays everywhere but needs about twice the bitrate.
* **4K is documented by Luxonis at up to 30 fps** for the video encoder.

## Comparison test on the real camera

Stop the dashboard first (a camera can only be opened by one process), then:

```
python -m uv run python -m backend.codec_test
python -m uv run python -m backend.codec_test --resolution 1080p --fps 59
python -m uv run python -m backend.codec_test --bitrates 20,35,50,80 --seconds 10
```

For each configuration (MJPEG, then H.265 at several bitrates) it records a
clip through the real app pipeline and prints file size, measured bitrate,
frame rate, keyframe count and the longest gap between frames. Clips, a PNG
still from the middle of each clip and `codec_test_results.json` are written
to `recordings/codec_test/<timestamp>/`. Compare the stills at 100 % zoom and
pick the lowest bitrate that still looks right.
