# Showcase Display

A full-screen page for visitors: the latest clip of every position with the detected cracks,
the load cycles of the testing machine, how the cracks grew as a time-lapse, and the rig as a
3D model. During a test the curtain hides the rig, so this screen is all that visitors see of it.

It is a separate, read-only process on port 8100. It reads finished recordings and listens to
MQTT, it cannot control the rig, and it runs with low priority so that the recording always
goes first.

## Start

| What | How |
|------|-----|
| Try it without the rig | `start_display.bat --demo` (invented data, the page says so) |
| Real recordings | `start_display.bat` |
| Without opening a browser | `.venv\Scripts\python.exe -m backend.showcase` |

The first start builds the page (`npm install` and `npm run build` in `frontend/`). After an
update of the code, run both again by hand.

`start_display.bat` opens Microsoft Edge in full screen. Set `browser.left` in
`config/showcase.yaml` to choose the monitor, close it with Alt+F4.

By itself the display repeats four scenes: all positions, one position in large, the time-lapse
of that position, the 3D model. Every round shows another position. `scenes` in
`config/showcase.yaml` sets how long each one takes, `0` leaves it out.

| Key | Mouse, touch | Shows |
|-----|--------------|-------|
| `1` to `9` | on a video | that position in large |
| `Z` | on the large video | its time-lapse; by key otherwise the one with the longest crack |
| `M` | on the steel cross | the 3D model, drag to turn it |
| `0`, `Esc` | once more | all positions |

After a minute the automatic sequence continues.

**Screen on another device** (mini PC, TV browser): set `server.host: "0.0.0.0"` and open
`http://<IP of the Windows PC>:8100` there. Everybody in that network can then see the page.
Turn off the screen saver of that device, the page can only do this itself on the same machine.

## Set up the positions

Every position in `config/showcase.yaml` gets its own video. A recording belongs to the
position whose `roll_deg` is closest to the roll angle in its `.json` sidecar.

**The angles in the file are placeholders.** List the real ones with

```bat
.venv\Scripts\python.exe -m backend.showcase --angles
```

```
cam1
  roll_deg  -133.4   (-134.0 to -132.9, 75 recordings)   -> Vorne oben
  roll_deg   -46.1   (-46.8 to -45.5, 75 recordings)   -> no position
```

A recording during which the camera moved belongs to no position.

## Load cycle counter

Whatever hardware reads the machine only has to publish to one MQTT topic. A plain number is
enough:

```bash
mosquitto_pub -h 169.254.10.10 -t status/machine/load_cycles -m 1284512
```

- **once per second**, also while the machine stands still
- **not retained**, otherwise an old number looks like a new one
- the **absolute count** since the start of the test. If the hardware counter restarts at zero,
  the publisher adds the offset.

Optional as JSON: `{"count": 1284512, "frequency_hz": 12.0, "running": true}`. Without them, both
are derived from the count. After 5 s without a message (`load_cycles.stale_after_s` in
`config/mqtt.yaml`) the counter is offline: the display keeps the last number and says so.

The camera app listens to the same topic and stores `load_cycles_start` and `load_cycles_end`
in the sidecar of every recording. That is what the growth curve is plotted against.

## Crack analysis

The analysis writes its result next to the clip, as `<clip>.analysis.json`:

```json
{
  "cracks": [
    {"length_mm": 23.6, "confidence": 0.93, "path": [[0.31, 0.34], [0.35, 0.33], [0.41, 0.34]]}
  ]
}
```

| Field | Meaning |
|-------|---------|
| `cracks: []` | analysed, no crack |
| `length_mm` | leave it out if the length was not measured |
| `path` | course of the crack, 0 to 1 from the left and top edge of the picture; the display outlines it |
| `confidence` | optional, not shown |
| `annotated_video` | optional: name of an `.mp4` in the same folder with the cracks already drawn in, shown instead of the clip |

From Python:

```python
from backend.showcase.clips import ClipAnalysis, Crack, write_analysis

write_analysis(video_path, ClipAnalysis(cracks=[Crack(length_mm=23.6, path=points)]))
```

Clips without a result are shown as raw video, but only until the first result for their
position arrives. From then on, the newest analysed clip is shown.

## Time-lapse

How the crack of a position grew from the first recording until now. The load cycles and the
curve run along with it. The display makes it by itself:

- It takes **one picture of every clip**, the one in which the crack shines brightest, because
  there the load holds it open. Small differences between the camera positions are evened out.
- It starts with **24 recordings** of a position and is renewed every 10 minutes. As long as the
  crack analysis finds no crack, there is no time-lapse.
- At most 240 pictures, evenly spread over the load cycles (over time without a counter).

The pictures are kept in `data/showcase/stills`, one folder per specimen. Once a clip has its
picture, its video may be deleted, but its `.json` files are still needed. **Do not delete that
folder during a test** if the videos are gone: the pictures cannot be made again.

## 3D model

The rig as the digital twin of the Pi project knows it (`src/sim` there), moving with the real
cameras:

| Shown | Source |
|-------|--------|
| Tilt of the cameras | roll angle from the IMU (`telemetry/cam/+/imu`), otherwise the angle of the latest clip |
| Height of the cameras | **calculated**, not measured: where a camera with this tilt sees the weld |
| Camera that is recording | camera app |
| Cracks | crack analysis of the clip that is shown |
| Arrows of the testing machine | drawn while the load cycles are counting; not in time with the machine |

Which roll angle means "looks up" follows from the angles of the positions, so set these up
first. The sizes are under `model` in `config/showcase.yaml`. The testing machine and the UV
light are only hinted at.

The model needs a graphics card, any built-in one will do. Without it the processor would have to
draw it, and that belongs to the recording: the sequence then leaves the model out. `M` still
shows it.

## When something is missing

| Missing | The display shows |
|---------|-------------------|
| Counter | the number of recordings; after a failure the last count and its age |
| Crack analysis | raw videos and "Auswertung folgt" |
| Camera app | no status line ("Kamera 1 nimmt gerade auf"), and the 3D model stands still |
| Enough recordings for a time-lapse | the other scenes |
| Display server | the last state and a note, and it reconnects by itself |

## Good to know

- Browsers cannot play the MJPEG recordings, so the display makes small H.264 copies in
  `data/showcase/previews` and deletes them once they are no longer shown. The recordings are
  never changed or deleted.
- The sidecars and results are enough for the growth curve, old videos may be deleted. The
  time-lapse needs one picture of each first, see above.
- `--demo` writes to `data/showcase/demo_recordings` and empties that folder at every start.
- `rotate_180: true` turns the video and the crack outline of a position.

## Code

| File | Content |
|------|---------|
| `backend/showcase/clips.py` | finds clips, positions and crack results |
| `backend/showcase/display.py` | state of the display and its background work |
| `backend/showcase/preview.py` | MJPEG to H.264 |
| `backend/showcase/timelapse.py` | one picture per clip, and the video made of them |
| `backend/showcase/demo.py` | invented data |
| `backend/mqtt/load_cycles.py` | load cycles, also used by the camera app |
| `frontend/display.html`, `frontend/src/display/` | the page |
| `frontend/src/display/rigScene.ts` | the 3D model (three.js) |
