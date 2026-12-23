# Showcase Display

A full-screen page for visitors: the latest clip of every position with the detected cracks,
the load cycles of the testing machine, and how the cracks grow.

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

Keys: `1` to `9` show one position in large, `0` or `Esc` go back to all positions. Clicking a
video does the same. After a minute the automatic sequence continues.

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

## When something is missing

| Missing | The display shows |
|---------|-------------------|
| Counter | the number of recordings; after a failure the last count and its age |
| Crack analysis | raw videos and "Auswertung folgt" |
| Camera app | no status line ("Kamera 1 nimmt gerade auf") |
| Display server | the last state and a note, and it reconnects by itself |

## Good to know

- Browsers cannot play the MJPEG recordings, so the display makes small H.264 copies in
  `data/showcase/previews` and deletes them once they are no longer shown. The recordings are
  never changed or deleted.
- The sidecars and results are enough for the growth curve, old videos may be deleted.
- `--demo` writes to `data/showcase/demo_recordings` and empties that folder at every start.
- `rotate_180: true` turns the video and the crack outline of a position.

## Code

| File | Content |
|------|---------|
| `backend/showcase/clips.py` | finds clips, positions and crack results |
| `backend/showcase/display.py` | state of the display and its background work |
| `backend/showcase/preview.py` | MJPEG to H.264 |
| `backend/showcase/demo.py` | invented data |
| `backend/mqtt/load_cycles.py` | load cycles, also used by the camera app |
| `frontend/display.html`, `frontend/src/display/` | the page |
