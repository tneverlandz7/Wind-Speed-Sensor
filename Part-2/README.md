# Part 2: Raspberry Pi camera test

Run [camera_test.py](camera_test.py) on a Raspberry Pi with a connected camera
and Raspberry Pi OS. It prints the camera properties and available sensor modes,
then tests the capture settings intended for detection: **1332 × 990, 10-bit
sensor mode, targeting 120 fps**, using the HQ Camera (IMX477). It does not save
photos or record video.

Every captured frame is full-resolution colour. The preview displays only every
fourth frame at half size (666 × 495), about 30 fps, to reduce display overhead.
The sensor mode has a narrower field of view, so check that the dowel's whole
movement fits inside the image.

Each second, the terminal reports the configured frame rate, frames received by
Picamera2, frames captured by the loop, and estimated skipped frames. Received
and captured rates should both be near 120 fps. Detection processing will need
checking again once added; this test measures capture and preview performance.
Automatic exposure and white balance remain enabled. Use sufficient light to
avoid noisy or blurred images.

Use a terminal on the **Pi desktop**, either with a monitor attached or through
Raspberry Pi Connect **Screen sharing**. The preview needs a desktop window, so
it will not work in Pi Connect **Remote shell**.

## 1. Check the camera

Before running Python, check that the Pi detects the camera:

```bash
rpicam-hello --list-cameras
rpicam-hello -t 0
```

The second command opens a preview so you can check the picture and focus the
lens. Press **Ctrl+C** to stop it before continuing. Only one program can use
the camera at a time.

## 2. Install the packages

On the Pi, with an internet connection:

```bash
sudo apt update
sudo apt install -y git python3-venv python3-picamera2 python3-opencv
```

Use these system packages rather than installing Picamera2, OpenCV or NumPy with
`pip`. Pip copies can conflict with the Pi's camera libraries.

## 3. Download this repository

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

The camera test and this README must be committed and pushed to GitHub from
your development computer before the Pi can download them. Local changes on
your laptop do not appear on GitHub automatically.

## 4. Create the virtual environment (once)

We use the same `comp0219` environment as the course tutorials:

```bash
python3 -m venv ~/comp0219 --system-site-packages
```

**If `~/comp0219` already exists from a course tutorial, skip this command.**
The `--system-site-packages` option lets the environment use the camera packages
installed with apt.

## 5. Activate the environment and run

Run these commands each time you open a new terminal:

```bash
source ~/comp0219/bin/activate
cd ~/Wind-Speed-Sensor/Part-2
python camera_test.py
```

You should see camera information in the terminal, followed by a live video
window. Click the window and press **q** to quit. Closing the window or pressing
**Ctrl+C** in the terminal also stops the test and releases the camera.

To leave the virtual environment afterwards:

```bash
deactivate
```

## Troubleshooting

- **Required sensor mode unavailable:** check the printed camera model and modes.
  The test requires the HQ Camera's 1332 × 990, 10-bit, approximately 120 fps mode
  and stops if it is unavailable, rather than testing different settings.
- **`No module named picamera2` or `cv2`:** check that the apt installation
  succeeded and that your environment was created with `--system-site-packages`.
  Verify imports with
  `python -c "from picamera2 import Picamera2; import cv2; print(cv2.__version__)"`.
- **Camera busy / pipeline handler in use:** stop `rpicam-hello` and any other
  camera scripts, including those started by another team member.
- **No camera detected:** shut down the Pi, disconnect its power, and check the
  camera cable connections before powering it up again.
- **Preview cannot open:** run from the Pi desktop or Pi Connect Screen sharing,
  rather than Remote shell.
- **`Part-2` or `camera_test.py` is missing:** check that the files have been
  pushed to GitHub, then run `git pull` in `~/Wind-Speed-Sensor` on the Pi.

Based on the course's
[Week 6 Picamera2 tutorial](https://github.com/Dkaka/COMP0219_Tutorials/tree/main/tutorials/week06_picamera2_tutorial).

## Live marker-colour test

Run this before building the angle detector. It uses the **same camera setup** as
`camera_test.py`, now defined once in [camera_config.py](camera_config.py):
1332 × 990 colour output, 1332 × 990 10-bit HQ Camera sensor mode, targeting 120 fps.
No arguments are needed:

```bash
source ~/comp0219/bin/activate
cd ~/Wind-Speed-Sensor/Part-2
python colour_test.py
```

The Pi desktop is required. The preview shows three live panels: **original
colour image**, **HSV mask** (white = selected colour) and **candidate outlines**.
The mask is processed at full capture resolution; each displayed panel is
444 × 330. The display targets at most 30 fps, while the loop attempts to process
every captured frame. Full-frame processing can be slower than 120 fps on your
Pi; use the reported rates to measure it rather than assuming every frame is kept.
The test does not record video, calculate angles or estimate wind speed.

### Tune the marker

1. Position the camera looking squarely at the plane of the dowel's rotation,
   approximately along the pivot axis. Keep the pivot and marker visible over
   the entire swing. Use steady lighting and a plain, contrasting background.
2. Wait a few seconds for automatic exposure/white balance to settle. Initial
   HSV values select **yellow only as a starting point**; change them for your tape.
3. Set **Exposure us** and **Gain x10**, then press **l** in the preview window.
   This disables automatic exposure, uses those manual values and freezes white
   balance at its current gains. Exposure defaults to 1000 us (1 ms), gain to 1×;
   these are trial values, not guaranteed suitable settings. Moving these two
   sliders changes the manual settings while locked. Their sliders have no effect
   while automatic exposure is enabled. Actual exposure/gain are shown on screen.
   Add light if needed and check for blur during fast movement. Press **a** to
   return to automatic exposure and white balance.
4. Tune **H low/high**, then **S low/high**, then **V low/high** using the guide
   below. All three live panels share these settings and update together.
   Aim for a white marker in the middle mask with the background black. Establish
   exposure and white balance first; retune HSV if lighting or camera controls change.
5. Adjust **Min area**, measured in full-resolution pixels squared, to ignore
   small blobs. Optional **Cleanup = 1** applies a 3 × 3 opening to remove specks;
   leave it off if it erases a thin marker. Min area at zero is treated as 1.
6. Move through the whole swing slowly and quickly, then test in airflow. Check
   acrylic reflections and tunnel walls. Cover/remove the marker: its candidate
   should disappear. A good mask isolates the marker across the intended motion.
7. Press **s** to save thresholds, minimum area and cleanup to
   `Part-2/colour_settings.json`. These reload on the next launch. Camera exposure
   metadata and lock state are saved for reference, but manual camera controls
   are **not** automatically restored: wait for settling and lock them each run.
8. Press **p** to save a diagnostic snapshot in a new folder beneath
   `Part-2/colour_snapshots/`: full-resolution original, mask, overlay and settings
   with metadata from the **same frame**. This briefly interrupts processing;
   skipped frames can increase while saving. Press **s** as well if you want the
   tuning to reload next time. Neither action saves a video recording.

Press **q** in the preview or use **Ctrl+C** to stop. Closing either window also
stops the test on backends supporting visibility queries. If yours does not, use
Ctrl+C in the terminal after closing a window.
Settings and snapshots stay beside the script even if you launch it from a
different directory. They are git-ignored to avoid accidentally sharing lab data.
Malformed saved settings cause a startup error; correct or rename that JSON file.

### What each slider does

| Control | Meaning and how to adjust it |
| --- | --- |
| **H low / H high** | Hue: selects the colour, on a 0–179 scale. Narrow the range until other colours disappear while the full marker remains. |
| **S low** | Minimum saturation, 0–255. Raise it to reject pale/grey backgrounds and acrylic reflections; lower it if the marker becomes patchy. |
| **S high** | Maximum saturation. Usually leave at **255**. |
| **V low** | Minimum brightness, 0–255. Raise it to reject dark pixels; lower it if shaded parts of the marker disappear. |
| **V high** | Maximum brightness. Usually leave at **255**. |
| **Min area** | Minimum contour area in full-resolution pixels squared. Raise just enough to reject small blobs without losing the marker. This filters candidate outlines, not the pixels shown in the mask. |
| **Cleanup** | **1** applies a 3 × 3 opening to remove specks; **0** leaves the raw mask. Turn it off if it erases or breaks a thin marker. |
| **Exposure us** | Manual exposure time in microseconds, applied after **l**. Shorter exposure reduces motion blur but needs more light. |
| **Gain x10** | Manual gain after **l**: 10 means 1×, 20 means 2×. Raising it brightens the image but can increase noise. |

Approximate hue starting ranges for coloured tape:

| Marker colour | H low | H high |
| --- | ---: | ---: |
| Yellow | 20 | 40 |
| Green | 35 | 85 |
| Blue | 100 | 130 |
| Red | 170 | 10 |

These are starting points, not calibrated thresholds. Actual tape, lighting and
white balance affect the values. Start S low and V low around **100**, keep both
upper bounds at **255**, then adjust while watching the mask. H low greater than
H high wraps across the red boundary: 170–179 plus 0–10 in the red example.
S and V do not wrap: an inverted range produces an empty mask and a warning.

### Check the tuning before saving

- Sweep the dowel through its entire expected movement, slowly and quickly.
  The marker should stay a continuous white shape in the mask, with a single
  candidate outline in the overlay.
- Test in airflow and inspect acrylic reflections and the tunnel background.
  If extra matching shapes remain, refine HSV before increasing minimum area.
- Cover or remove the marker. No candidate should remain; otherwise the colour
  settings also select something in the scene.
- If the marker breaks into pieces, check motion blur, glare and colour thresholds
  before raising minimum area. Disable cleanup if it removes a thin strip.
- Press **s** to keep the tuned settings, and **p** to save evidence of the result.
  Repeat under the intended test lighting. Settle and lock camera controls again
  after restarting; saved HSV tuning alone does not reproduce exposure or white balance.

### Interpret the results

Green means **one area-qualified colour candidate**, not verified dowel detection.
Orange indicates multiple candidates or a candidate touching the image boundary.
Geometry and angle checks will be added later. Candidates can be reflections or
other objects of the same colour, so inspect the preview and no-marker test.

Each second the terminal reports received FPS (all frames arriving at Picamera2),
processed FPS (frames this loop actually analysed), estimated skips from camera
timestamps, the fraction with exactly one non-clipped candidate, and mean mask
processing time. The candidate percentage is **not a measured accuracy score**.
Counts include periods while you tune controls. Preview and snapshot overhead
also affect the actual processing rate. The frame duration targets 8.3 ms; verify
short exposure, acceptable noise and actual throughput on the Pi.

For local software checks without a Pi (OpenCV and NumPy must be available):

```bash
cd ~/Wind-Speed-Sensor
python3 -m unittest discover -s Part-2/tests -v
```

These checks use synthetic images plus a camera/GUI double; they do not verify
physical marker separation, hardware controls or the actual display on the Pi.
The earlier angle-tracking plan/tests in `docs/` are paused drafts, not implemented
features of this colour test.
