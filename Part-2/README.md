# Part 2 — Camera and marker-colour tests

This part of the wind-speed sensor project uses a Raspberry Pi camera to observe
an acrylic sheet attached to a dowel that rotates around a pivot.

The current programs test camera capture and help isolate a coloured marker on
the dowel. They show live video. They do **not** yet measure angles, calculate
wind speed or record video files.

## Programs

| File | Purpose |
| --- | --- |
| [camera_test.py](camera_test.py) | Basic live preview, camera information and frame-rate checks |
| [colour_test.py](colour_test.py) | Live original image, adjustable colour mask and candidate overlay |
| [camera_config.py](camera_config.py) | Camera settings shared by both programs |
| [colour_processing.py](colour_processing.py) | Colour masking, candidate filtering and saved settings/images |

Download the whole repository: the test programs need the helper files too.

## 1. Prepare the Raspberry Pi

Use a Raspberry Pi with Raspberry Pi OS and the **HQ Camera (IMX477)** connected.
The scripts require its 1332 × 990, 10-bit, approximately 120 fps sensor mode and
stop if the required mode is unavailable.

Open a terminal **on the Pi desktop**, using either an attached monitor or
Raspberry Pi Connect **Screen sharing**. Pi Connect **Remote shell** has no desktop
for the preview windows. Run the camera scripts on the Pi, not your laptop.

If using a preconfigured course kit, use its existing operating system.

### Install the dependencies

With an internet connection, run on the Pi:

```bash
sudo apt update
sudo apt install -y git python3-venv python3-picamera2 python3-opencv python3-numpy
```

| Library | Package | Purpose |
| --- | --- | --- |
| Picamera2 | `python3-picamera2` | Camera setup, captured frames and metadata |
| OpenCV (`cv2`) | `python3-opencv` | Colour masks, outlines, windows and sliders |
| NumPy | `python3-numpy` | Image arrays and preview layout |

Other imports are included with Python or supplied by the local helper files.
Use the apt packages above. Do not install Picamera2, OpenCV or NumPy with `pip`
for this setup: pip copies can conflict with the Pi's compiled camera libraries.

### Check the camera connection

```bash
rpicam-hello --list-cameras
rpicam-hello -t 0
```

The first command lists detected cameras; the second opens a live preview.
Check the picture and focus the lens. Press **Ctrl+C** to stop that preview before
running either Python script. Only one program can use the camera at a time.

## 2. Download or update the code

For the first download:

```bash
cd ~
git clone https://github.com/tneverlandz7/Wind-Speed-Sensor.git
cd ~/Wind-Speed-Sensor/Part-2
```

If the repository is already on the Pi, update it instead:

```bash
cd ~/Wind-Speed-Sensor
git pull
cd Part-2
```

Changes made on a laptop must be committed and pushed to GitHub before the Pi
can download them. `git pull` cannot download changes that exist only locally
on another computer.

## 3. Create and activate the Python environment

Create the course environment **once**. Skip this command if `~/comp0219` already
exists from the course tutorials (David did this for us!!!!):

SKIP!!!
```bash
python3 -m venv ~/comp0219 --system-site-packages
```

The `--system-site-packages` option makes the apt-installed camera libraries
visible inside the environment.

Activate it **every time you open a new terminal**:

DO THIS THO!!!!
```bash
source ~/comp0219/bin/activate
```

Check that all three libraries import:

(I dont think we need to do this)
```bash
python -c "from picamera2 import Picamera2; import cv2, numpy; print('Imports OK:', cv2.__version__, numpy.__version__)"
```

(DONTTTT)
When finished with the environment, leave it with `deactivate`.

## 4. Run the basic camera test

```bash
source ~/comp0219/bin/activate
cd ~/Wind-Speed-Sensor/Part-2
python camera_test.py
```

The terminal prints camera properties, available sensor modes and the selected
mode. A live colour preview opens. Click it and press **q** to quit, or press
**Ctrl+C** in the terminal.

Both scripts use these settings from `camera_config.py`:

| Setting | Value |
| --- | --- |
| Camera sensor mode | 1332 × 990, 10-bit |
| Image received by Python | 1332 × 990 colour, `RGB888` (BGR array order for OpenCV) |
| Target capture rate | Approximately 120 fps |
| Requested frame duration | 8333 microseconds |

The selected sensor mode has a narrower field of view than full-sensor modes.
Position the camera so the visible dowel and marker stay inside the image over
the entire swing. Look squarely at the plane of rotation, approximately along
the pivot axis, so the camera sees the angle clearly.

The basic test displays every fourth captured frame at half size (666 × 495),
about 30 fps when capture keeps up. Capture rate and display rate are different.
Automatic exposure and white balance remain enabled in this basic test.

## 5. Run the live colour test

Stop the basic test first, then run:

```bash
source ~/comp0219/bin/activate
cd ~/Wind-Speed-Sensor/Part-2
python colour_test.py
```

Two windows open: the live preview and a separate set of sliders. The preview
contains three panels that update together:

| Panel | What it shows |
| --- | --- |
| Original | The camera's colour image |
| HSV mask | White pixels match the selected colour; black pixels do not |
| Candidates | Matching shapes outlined on the original image |

Mask processing uses the full-resolution frame. Each displayed image is reduced
to 444 × 330, and the preview targets at most 30 fps to reduce display overhead.
The loop attempts to process every captured frame, but actual throughput depends
on the Pi and its workload. Check the reported rates.

### Keyboard controls

Click the preview window before pressing a key.

| Key | Action |
| --- | --- |
| **s** | Save HSV thresholds, minimum area and cleanup for the next run |
| **p** | Save the current original image, mask, overlay and settings as diagnostic files |
| **l** (lowercase L) | Disable automatic exposure, apply the exposure/gain sliders and freeze current white balance |
| **a** | Restore automatic exposure, gain and white balance |
| **q** | Quit and release the camera |

**Saving is not required for changes to take effect.** HSV, area and cleanup
changes apply live. Exposure and gain sliders apply only after **l**, then update
live while locked. In automatic mode, the camera chooses exposure and gain instead.

Press **Ctrl+C** in the terminal to stop at any time. Closing a window also stops
the test on OpenCV backends that support window-visibility queries; use Ctrl+C
if closing the window does not stop the program.

## 6. Tune the marker colour

Use the intended tunnel lighting, a plain contrasting background and a clearly
coloured strip on the dowel. Start with the tunnel off.

### Establish brightness and colour first

The colour test starts in **AUTO** mode. The camera adjusts exposure (light-gathering
time), gain (signal amplification) and white balance (colour correction).

1. Wait a few seconds for the automatic settings to settle.
2. Set **Exposure us** and **Gain x10**, then press **l**.
3. Check the actual exposure and gain displayed in the preview. Adjust the sliders
   while locked until the image is bright enough and the moving marker is sharp.
4. Tune HSV only after those conditions are stable. Retune if lighting or camera
   controls change. Press **a** if you want to return to automatic adjustments.

The exposure slider initially reads **1000 us (1 ms)** and gain **10 (1×)**. These
are trial values, not established settings for your tunnel. Short exposure needs
more light; more gain can make the picture noisier. A 120 fps frame rate alone
does not guarantee a sharp moving marker.

### Adjust the sliders

Aim for one continuous white marker in the mask, with the background black.

| Slider | How to adjust it |
| --- | --- |
| **H low / H high** | Select hue, the colour itself, on a 0–179 scale. Narrow the range until other colours disappear while the entire marker remains. |
| **S low** | Minimum saturation, 0–255. Raise it to reject grey/pale objects; lower it if the marker becomes patchy. |
| **S high** | Maximum saturation. Usually leave at **255**. |
| **V low** | Minimum brightness, 0–255. Raise it to reject dark pixels; lower it if shaded marker pixels disappear. |
| **V high** | Maximum brightness. Usually leave at **255**. |
| **Min area** | Minimum contour area in full-resolution pixels squared. Raise just enough to ignore small blobs. It filters candidate outlines, not pixels in the mask. Zero is treated as 1. |
| **Cleanup** | **1** applies a 3 × 3 opening to remove specks. Leave at **0** if it erases or breaks the thin marker. |
| **Exposure us** | Manual exposure in microseconds, active after **l**. Shorter values reduce motion blur but darken the image. |
| **Gain x10** | Manual gain, active after **l**. 10 means 1×, 20 means 2×. Positions below 10 are treated as 1×. |

Approximate hue starting ranges:

| Marker | H low | H high |
| --- | ---: | ---: |
| Yellow | 20 | 40 |
| Green | 35 | 85 |
| Blue | 100 | 130 |
| Red | 170 | 10 |

Start S low and V low around **100**, with their upper bounds at **255**, then
adjust for the real tape and lighting. The program starts with the yellow range
unless saved tuning exists.

Hue is circular: H low greater than H high wraps through zero, so the red example
selects 170–179 and 0–10. Saturation and brightness do not wrap: inverted S or V
bounds produce an empty mask and a warning.

### Validate before saving

- Move the dowel through its full swing, slowly and quickly. The marker should
  remain a continuous white shape with a single candidate outline.
- Test in airflow. Check that motion blur and acrylic reflections do not break
  the marker mask or create extra matching shapes.
- Cover or remove the marker. No candidate should remain. Otherwise something
  else in the scene also matches the selected colour.
- Refine HSV before increasing minimum area to hide unwanted shapes. If the
  marker splits into pieces, check blur, glare and cleanup as well as thresholds.

Green outlines mean **one area-qualified candidate**, not confirmed dowel
identity. Orange warns of multiple candidates or a candidate touching the image
edge. The test currently checks colour and area; it does not validate dowel shape
or calculate its angle.

## 7. Save and reuse tuning

Press **s** to save to `Part-2/colour_settings.json`. It reloads HSV thresholds,
minimum area and cleanup on the next launch.

The saved file also includes camera metadata and lock state for reference.
**It does not automatically restore exposure, gain or white balance.** Each run
starts in automatic mode; establish the picture and press **l** again.
The exposure and gain sliders start at their trial values on each launch.

Press **p** to create a new folder under `Part-2/colour_snapshots/` containing:

- `original.png` — full-resolution camera image.
- `mask.png` — matching colour mask.
- `overlay.png` — candidate outlines.
- `settings.json` — tuning and metadata from that frame.

A snapshot does not update the tuning loaded at startup; press **s** too if you
want that. Saving images can briefly interrupt processing and increase skipped
frames. Neither **s** nor **p** records a video.

Output paths are relative to the script location, regardless of where you launch
it. Tuning, snapshots and the local `docs/` folder are ignored by Git. To return
to default yellow tuning, stop the program and rename `colour_settings.json`.

## 8. Read the performance output

| Colour-test field | Meaning |
| --- | --- |
| Received | Frames per second arriving at Picamera2 |
| Processed | Frames per second this loop actually analysed |
| Skipped | Estimated missed frames from gaps in camera timestamps during the reporting interval |
| One candidate | Percentage of processed frames with exactly one non-clipped candidate |
| Mask | Mean time spent analysing a frame, in milliseconds |

Statistics are printed approximately once per second. They include periods while
you tune, and the program reports a total estimated skip count on exit. The basic
camera test uses **Captured** for its loop rate and also reports the configured rate.

**One candidate is not an accuracy score.** A reflection or another same-colour
object can satisfy that condition. Preview, snapshots and other programs all add
work beyond mask processing. The 120 fps target gives about 8.3 ms per frame;
measure actual capture and processing rates on the Pi.

## Troubleshooting

| Problem | What to check |
| --- | --- |
| No camera detected | Stop, shut down the Pi and disconnect power before checking both ends of the camera cable. |
| Camera busy / pipeline handler in use | Stop `rpicam-hello` and other camera programs, including programs run by another team member. |
| Required sensor mode unavailable | Read the printed camera model and modes. These scripts require the HQ Camera's 1332 × 990, 10-bit, approximately 120 fps mode. |
| `No module named picamera2`, `cv2` or `numpy` | Install the apt packages, activate the environment and run the import check. The environment must have access to system packages. |
| Missing `camera_config` or `colour_processing` | Download/update the whole repository, not just the test script. |
| Preview cannot open | Use a Pi desktop terminal or Pi Connect Screen sharing, not Remote shell. |
| Exposure/gain sliders do nothing | Press **l**; the camera overrides them in automatic mode. |
| Empty colour mask | Check hue bounds, lower S/V thresholds and exposure. Ensure S low ≤ S high and V low ≤ V high. |
| Extra candidates | Check reflections and background colours; refine HSV before filtering by area. |
| Marker disappears during motion | Check exposure blur, glare, clipping, thresholds and whether cleanup removes a thin strip. |
| Startup error reading saved tuning | Stop the program, correct or rename `colour_settings.json`, then restart. |
| Files are missing or old after `git pull` | Ensure the changes were committed and pushed from the development computer. |

If an existing environment cannot see the apt libraries, you can create a separate
camera environment without removing the old one:

```bash
python3 -m venv ~/comp0219-camera --system-site-packages
source ~/comp0219-camera/bin/activate
```

Use that activation command instead of `source ~/comp0219/bin/activate` in future
terminals. If an environment contains conflicting pip-installed camera libraries,
use a fresh environment and the apt packages above.

## Local software tests

On a computer with OpenCV and NumPy available, run from the repository root:

```bash
cd ~/Wind-Speed-Sensor
python3 -m unittest discover -s Part-2/tests -v
```

The tests use synthetic images and camera/GUI doubles. They check software
behaviour, not actual Pi throughput, hardware controls or physical marker accuracy.

Camera setup is based on the course's
[Week 6 Picamera2 tutorial](https://github.com/Dkaka/COMP0219_Tutorials/tree/main/tutorials/week06_picamera2_tutorial).
