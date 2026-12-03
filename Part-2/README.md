# Part 2 — Camera-based wind-speed sensor

This part of the wind-speed sensor project uses a Raspberry Pi camera to observe
a black acrylic plate that rotates about a hinge, viewed from the side.

The tracker still uses the historical `dowel_tracking.py` filename. Current setup
selects the hinge's rotation centre manually; automatic reference-marker setup is
being designed separately.

The diagnostic programs test capture and marker colour. The final programs track
its angle, guide you through measured-reference calibration, and estimate wind
speed using the saved calibration. They do not record video files.

**Cropping is explicit:** setup asks you to select a fixed region of interest
(ROI) covering the pivot and the marker's entire swing. The final preview shows
the full scene with that boundary and a **CROPPING ON/OFF** label. A qualifying
colour shape touching the crop boundary makes the angle/speed invalid; the
program does not silently use a partial marker.

## Programs

| File | Purpose |
| --- | --- |
| [camera_test.py](camera_test.py) | Basic live preview, camera information and frame-rate checks |
| [colour_test.py](colour_test.py) | Live original image, adjustable colour mask and candidate overlay |
| [camera_config.py](camera_config.py) | Camera settings shared by all camera programs |
| [colour_processing.py](colour_processing.py) | Colour masking, candidate filtering and saved settings/images |
| [sensor_setup.py](sensor_setup.py) | Guided crop/pivot selection, camera controls and tracking preview |
| [dowel_tracking.py](dowel_tracking.py) | Shared cropped patch-centre tracking and signed-angle detection; optional legacy strip mode |
| [calibrate.py](calibrate.py) | Continuous raw-angle capture and terminal-marked zero/calibration/validation windows |
| [calibration_recording.py](calibration_recording.py) | Recording files, sheet identity and measurement-window checks |
| [check_calibration_clocks.py](check_calibration_clocks.py) | Optional clock diagnostic; not needed for the standard calibration workflow |
| [calibration_timing.py](calibration_timing.py) | Exposure-to-epoch mapping and direct use of recorded timestamps |
| [calibrate_from_csv.py](calibrate_from_csv.py) | Offline reference CSV import, fitting, validation and reviewed activation |
| [reference_calibration.py](reference_calibration.py) | Shared-window averages, input validation and quality checks |
| [calibration_report.py](calibration_report.py) | Aligned camera/reference timeline SVG |
| [calibration_preview.py](calibration_preview.py) | Nonblocking terminal commands; existing responsive prompt helper |
| [calibration_model.py](calibration_model.py) | Signed monotonic interpolation, model files and validation reports |
| [wind_sensor.py](wind_sensor.py) | Live calibrated speed, crop warnings and CSV logging |
| [sensor_config.py](sensor_config.py) | Validated setup and compatibility fingerprint |
| [sensor_runtime.py](sensor_runtime.py) | Shared measurement stream, preview and batch logging |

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

## 3. Activate the Python environment

**Our lab Pi already has `~/comp0219`, created by David. Skip environment
creation on that kit.** Activate the existing environment every time you open a
new terminal:

```bash
source ~/comp0219/bin/activate
cd ~/Wind-Speed-Sensor/Part-2
```

Keep this environment active while running the colour test, setup, calibration
and measurement. You do not need to deactivate between programs.

For a new Pi only, create the environment once before activating it:

```bash
python3 -m venv ~/comp0219 --system-site-packages
```

The `--system-site-packages` option exposes the apt-installed camera libraries.
If the scripts already run, you can skip the import check below. Use it after a
fresh installation or to diagnose a missing-library error:

```bash
python -c "from picamera2 import Picamera2; import cv2, numpy; print('Imports OK:', cv2.__version__, numpy.__version__)"
```

## 4. Run the basic camera test

```bash
source ~/comp0219/bin/activate
cd ~/Wind-Speed-Sensor/Part-2
python camera_test.py
```

The terminal prints camera properties, available sensor modes and the selected
mode. A live colour preview opens. Click it and press **q** to quit, or press
**Ctrl+C** in the terminal.

All camera programs use these settings from `camera_config.py`:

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
| **s** | Save HSV thresholds, minimum area, cleanup and actual frame camera controls for sensor setup |
| **p** | Save the current original image, mask, overlay and settings as diagnostic files |
| **l** (lowercase L) | Freeze the current exposure, gain and white balance from the latest captured frame; align exposure/gain sliders to those values |
| **a** | Restore automatic exposure, gain and white balance |
| **q** | Quit and release the camera |

**Saving is not required for changes to take effect.** HSV, area and cleanup
changes apply live. Pressing **l** freezes the current camera values; it does not
apply trial slider defaults. Moving exposure/gain sliders after locking makes
manual changes. In automatic mode, the camera chooses exposure and gain instead.

Press **Ctrl+C** in the terminal to stop at any time. Closing a window also stops
the test on OpenCV backends that support window-visibility queries; use Ctrl+C
if closing the window does not stop the program.

## 6. Tune the marker colour

Use the intended tunnel lighting, a plain contrasting background and a clearly
coloured patch fixed to the acrylic sheet. Start with the tunnel off.

### Establish brightness and colour first

The colour test starts in **AUTO** mode. The camera adjusts exposure (light-gathering
time), gain (signal amplification) and white balance (colour correction).

1. Wait a few seconds for the automatic picture to settle.
2. Press **l** to freeze the actual exposure, gain and white balance from the latest
   captured frame. The program does not replace them with 1000 us and 1× defaults.
3. Check the picture and actual exposure/gain displayed in the preview. If the
   marker blurs during movement, you can deliberately shorten exposure using its
   slider after locking, and improve lighting or adjust gain as needed.
4. Tune HSV once the picture is stable, then press **s** while locked. Wait at
   least one second after locking or moving camera-control sliders; saving is
   temporarily blocked while controls settle. This saves
   the colour tuning and camera controls together for `sensor_setup.py`.
5. Press **a** to return to automatic adjustments if needed, wait for settling,
   then **l** to freeze the new values. Save again if you want setup to reuse them.

Exposure/gain sliders initially show 1000 us and 10 (1×) as placeholders while
AUTO is active. They have no effect in AUTO. On **l**, their positions update to
match the frozen camera values. The gain slider has 0.1× steps, so its position
can be approximate; rounding alone does not change the frozen camera gain.
The preview metadata shows the actual value. Moving one camera-control slider
changes only that parameter; the other exact frozen setting is preserved. Short exposure needs more light;
more gain can add noise. A 120 fps frame rate alone does not ensure a sharp marker.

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
| **Gap close** | **0** disables gap filling. **1** uses a 3 × 3 closing filter; **2** uses 5 × 5, up to **5** for 11 × 11. Use the smallest value that joins a narrow split in one marker. Sizes refer to full-resolution camera pixels, not the reduced preview. |
| **Exposure us** | Updated from the current exposure on **l**. Moving it while locked manually changes exposure; shorter values reduce blur but darken the image. |
| **Gain x10** | Updated from the current gain on **l**. Moving it while locked manually changes gain: 10 means 1×, 20 means 2×. Positions below 10 are treated as 1×. |

Approximate hue starting ranges:

| Marker | H low | H high |
| --- | ---: | ---: |
| Yellow | 20 | 40 |
| Green | 35 | 85 |
| Blue | 100 | 130 |
| Red | 170 | 10 |

Start S low and V low around **100**, with their upper bounds at **255**, then
adjust for the real tape and lighting. The program starts with the green range (H 35–85)
unless saved tuning exists.

When changing an existing yellow marker to green, saved tuning still takes
priority. In `colour_test.py`, start with H low **35**, H high **85**, S/V low
**100** and S/V high **255**, tune for the actual tape, then press **s**. Rerun
`sensor_setup.py` using the green patch; existing saved yellow profiles are not
overwritten automatically. A changed setup requires a compatible calibration.

Hue is circular: H low greater than H high wraps through zero, so the red example
selects 170–179 and 0–10. Saturation and brightness do not wrap: inverted S or V
bounds produce an empty mask and a warning.

### If the clear support's edge splits the marker

A narrow colour-mask gap can make one green marker appear as two candidates.
Hold the plate where it crosses the clear acrylic edge, leave **Cleanup at 0**,
then set **Gap close to 1**. If the seam remains, try **2**, increasing only as
needed. Stop at the smallest setting that produces one continuous white marker
throughout the swing. Keep unrelated green shapes separate; a large setting can
join nearby objects too. Larger gaps or optical position distortion still need
camera/lighting/marker-placement changes.

Gap close runs before Cleanup. Its value is saved with **s** and used by colour
testing, setup, calibration capture and normal measurement. After changing it,
rerun `sensor_setup.py` and create a compatible calibration because the detected
marker shape/centre may change. Existing saved tuning without this field defaults
to **0**, and existing setup fingerprints stay unchanged while it is disabled.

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

The saved file includes actual exposure, analogue gain and white-balance gains
from the captured frame. **`sensor_setup.py` reuses those camera controls**, so you
do not need to enter manual values or establish the picture a second time. Older
files with complete `capture_metadata` are supported, including files saved in AUTO.
Setup applies the saved values as fixed controls even if they came from AUTO.

`colour_test.py` itself still starts in AUTO when relaunched; press **l** to freeze
its current values before tuning for repeatable lighting. If the saved file lacks
usable camera metadata, setup starts in AUTO and asks you to press **l** once the
picture settles. It never substitutes trial manual defaults.

Press **p** to create a new folder under `Part-2/colour_snapshots/` containing:

- `original.png` — full-resolution camera image.
- `mask.png` — matching colour mask.
- `overlay.png` — candidate outlines.
- `settings.json` — tuning and metadata from that frame.

A snapshot does not update the tuning loaded at startup; press **s** too if you
want that. Saving images can briefly interrupt processing and increase skipped
frames. Neither **s** nor **p** records a video.

Output paths are relative to the script location, regardless of where you launch
it. Tuning, snapshots, final sensor setup/model/runs and the local `docs/` folder
are ignored by Git. To return
to default green tuning, stop the program and rename `colour_settings.json`.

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

## Where to enter commands

| Program or stage | Where you enter things |
| --- | --- |
| Launching any program | Type `python filename.py` in the **terminal**, then Enter |
| `colour_test.py` | Move sliders in the controls window; click the **video preview** for **l**, **a**, **s**, **p** or **q**; no Enter after shortcuts |
| `sensor_setup.py` crop enable prompt | Answer in the **terminal**, then Enter; Enter alone enables cropping |
| Setup image/crop/pivot stages | Click the relevant **image window**, use mouse selection and press Enter there |
| Setup verification | Click the **video**, then **s** to save or **q** to cancel |
| Calibration recorder | Type `begin zero NAME`, `begin cal NAME`, `begin val NAME`, `end` or `stop` in the **Pi terminal**, then Enter |
| Calibration video | **q** stops recording; an active window remains unfinished and is excluded |
| Offline CSV fitter | Answer its **Pi terminal** prompts; it does not open the camera or require SSH |
| Normal measurement | **q** in the video or **Ctrl+C** in the terminal stops measurement |

The video and terminal are separate windows. Keyboard shortcuts go to the focused
video window; text answers go to the focused terminal.

## Final program workflow

Complete the installation and environment steps above, then follow this order.
Use the actual tunnel camera position, lighting, pivot and a **coloured patch on
the acrylic sheet**, away from the pivot. Setup now uses **patch-centre tracking**:
it finds the centre of the selected colour shape and measures the direction from
the pivot to that centre. It does not require a long strip or a patch aligned with
the dowel. The patch must stay fixed to the rotating assembly and remain visible.

This corrects the earlier strip-only assumption, which could report `no marker`
for a broad patch even though `colour_test.py` found its colour. After updating,
**rerun setup and calibration**; old strip-mode setup/calibration must not be used
as patch-mode calibration.

### A. Save colour tuning

```bash
source ~/comp0219/bin/activate
cd ~/Wind-Speed-Sensor/Part-2
python colour_test.py
```

Tune the actual tape under the intended lighting and press **s**. Stop the test
before opening another camera program. This produces `colour_settings.json`,
which the guided setup requires.

### B. Select and verify the setup

```bash
python sensor_setup.py
```

The program asks whether to enable cropping. It loads exposure, gain and white
balance from the frame metadata in `colour_settings.json`, whether saved in AUTO
or locked mode. There are **no manual exposure/gain prompts**. The terminal tells
you whether saved controls were restored. Wait at least a second, check the picture, then press
**Enter** in the preview to continue to crop/pivot selection.

If saved camera controls are unavailable, setup starts in AUTO. Let the image
settle and press **l** to freeze its current automatic exposure, gain and white
balance. Wait at least a second and press **Enter**. To re-establish the picture
even when saved controls were restored, press **a**, wait for settling, then **l**.
Changing camera conditions may require retuning HSV and recalibration.

If cropping is enabled, drag a rectangle containing the **pivot and the marker's
whole expected movement**, with margin, then press **Enter**. This is a fixed
processing region, not a box that follows the current marker. Selection is shown
on a resized image but stored in full-resolution coordinates. Disabling cropping
uses the entire captured frame and can be slower.

Next click the pivot centre inside that region and press **Enter**. In the final
verification view, sweep the dowel through its full movement. You should see a
green dot at the patch centre, a green line from the pivot to that centre, `ok`,
and a raw orientation angle. Press **s** to save only
when detection is valid, or **q** to cancel. Cancellation preserves earlier setup.

The saved `sensor_setup.json` includes the crop, pivot, HSV, geometry limits,
actual applied exposure/gain/white-balance values and camera settings. Calibration
and normal measurement both load this same setup and automatically reapply its
fixed camera controls.

The line is the **pivot-to-patch vector**, not a straight-line fit through the
patch. 0° points downward; a positive angle points to the right. Its fixed offset
relative to the dowel is handled by subtracting the measured no-wind baseline.
Click the true rotation centre, not the patch centre, during pivot selection.
The angle is an image-plane measurement: view the motion as squarely as possible,
and validate it over the full movement in the actual tunnel geometry.

**Crop warning:** the full-scene preview always draws the processing boundary.
Boundary contact turns it red and gives `crop boundary`, with no numeric angle
or speed. This check is conservative: another qualifying same-colour shape at
the boundary also blocks the reading. Enlarge/reselect the ROI, improve the
background or retune colour instead of ignoring the warning. Colour pixels
outside the ROI are not processed at all.

When you press **s**, setup saves the patch's apparent area and distance from the
pivot as reference geometry. During calibration/measurement, a distance change
beyond **20%**, or area change beyond **25%**, makes the reading invalid. This
helps reject occlusion and unrelated colour objects; it is not proof of identity.
The patch centre must be at least 10 pixels from the pivot for a usable direction.
Multiple eligible patches are ambiguous rather than blindly selecting the largest.

A patch that looks distorted or changes apparent distance because of perspective
may need the camera repositioned or a more appropriate geometric model. Check the
whole swing after saving. These tolerances are starting safeguards, not physical
accuracy specifications.

The tracker also retains `marker_mode='strip'` for existing strip-based code/tests,
with length/aspect/line checks. New `sensor_setup.py` profiles explicitly use
`marker_mode='patch'`. Do not hand-edit a fingerprinted profile to switch modes;
rerun setup and calibration instead.

### Colour highlights in the final previews

Setup, calibration capture and live measurement tint matching HSV pixels
**magenta** and outline their colour regions. This includes colour matches that
later fail the tracker geometry checks, so you can see potential marker-colour matches even
when the status is `no marker` or `ambiguous`. The overlay shows matches inside
the selected ROI; pixels outside it are not analysed. It uses the same mask as
detection, including optional cleanup.

**Green** marks an accepted patch centre and its pivot-to-patch line. **Blue**
shows the fixed ROI, changing to **red** on a crop-boundary warning. A magenta
highlight alone does not mean the patch is accepted. Highlights are drawn only
in the preview; raw images, angles and logged measurements are unaffected.

### C. Record angles and stable measurement windows

Calibration now uses the **reference instrument's CSV**, like Part-1. You do not
type a wind speed or sweep direction. The camera records continuously; you mark
which intervals were steady, then the offline fitter averages both instruments
within the **same time intervals**. Different sample rates are supported.

#### Use the recorded timestamps

The camera recording and calibration run on the **Pi**. Record the reference
sensor's CSV on the laptop, copy that CSV onto the Pi, then run the offline
calibration there. **No SSH connection or before/after clock-check files are
required.**

Calibration uses the epoch timestamps already present in both recordings,
assuming the Pi and reference recorder clocks are sufficiently aligned. It does
not shift either recording or reset each file's first timestamp to zero. The
analysis report records this as an assumption, not a measured clock check.

The camera's first-row exposure estimate subtracts each frame's actual
`ExposureTime` from `SensorTimestamp`, following the [Picamera2 guide, section 6.4.1](https://pip-assets.raspberrypi.com/categories/659-raspberry-pi-high-quality-camera/documents/RP-008156-DS-7-picamera2-manual.pdf#page=39).
The original sensor timestamp and exposure duration are both retained.

#### Start the two recordings

1. Start saving the reference instrument's CSV on the laptop **before the zero
   window**, including its real no-wind readings.
2. On the **Pi desktop**, with the virtual environment active, run:

   ```bash
   python calibrate.py
   ```

3. Enter a sheet description such as `thin acrylic`, then its thickness in mm:
   `1.5` or `3`. The current assembly is recorded as 70 x 60 mm. Use one sheet
   throughout a run; swapping sheets requires a separate recording and baseline.

The camera remains live and records raw angles continuously. It shows magenta
colour matches, the accepted green patch centre and pivot-to-patch line, the
blue/red ROI box and the current window's elapsed duration. Before offline
calibration, the displayed orientation is raw; the baseline is computed from the
saved zero window later. Camera access and drawing stay on the main thread.

#### Mark the no-wind window

Turn airflow **off** and let the sheet and reference reading settle. In the
running program's **Pi terminal**, type:

```text
begin zero rest
```

Hold that condition for about **10 seconds**, then type:

```text
end
```

This is the one baseline window for the run. It does not assume the sheet hangs
vertically. If this zero measurement is unusable, start a new recording; do not
change the zero halfway through a run.

#### Mark calibration and validation windows

Set a wind speed and wait for the sheet and reference reading to settle. Type:

```text
begin cal point_1
```

Hold the setting steady for about 10 seconds, then type `end`. Repeat at several
speeds across the sheet's intended range, using unique names (`point_2`,
`point_3`, ...). Names are only labels; even a name such as `speed_3` does **not**
tell the fitter to assume 3 m/s. The actual mean comes from the reference CSV.

Also record at least one **separate validation window**, preferably between
calibration speeds:

```text
begin val check_1
```

Hold steady for about 10 seconds, then type `end`. Validation windows check
accuracy and never enter the fit. Repeat some conditions while increasing and
decreasing speed to check repeatability. Direction labels are derived later from
measured means for plotting; there is no direction prompt.

Between windows, adjust the airflow freely. Those transition frames stay in the
raw recording but are excluded from fitting. **`end` closes a window, not the
recorder.** When all measurements are finished, type:

```text
stop
```

All commands above go in the program's terminal, followed by Enter, not in the
shell or camera window. **q** in the video or **Ctrl+C** in the terminal stops the
whole recording and preserves completed windows and partial raw data. An
unfinished window has a blank end time and is excluded by the importer.

#### Save and transfer the reference CSV

Stop and save the reference recorder on the laptop. Copy its CSV onto the Pi,
preferably into the camera run folder printed by `calibrate.py`. You can use a
USB drive or your usual file-transfer method; a network connection is not
required for calibration.

Each `sensor_runs/calibration_capture_.../` contains:

| File | Contents |
| --- | --- |
| `readings.csv` | Continuous raw camera angles, validity, exposure/receipt timestamps and performance |
| `windows.csv` | Window name, zero/cal/val role, start epoch and end epoch |
| `setup.json` | Exact camera, HSV, ROI, pivot and patch settings |
| `run.json` | Sheet description/thickness, identities, clock anchors, row count and completion state |

No reference speed is needed during camera capture. No calibration is built yet,
and the existing active `calibration.json` stays unchanged.

### D. Import the reference CSV, inspect and activate

On the Pi, run:

```bash
python calibrate_from_csv.py
```

This program does not use the camera or open a preview. Answer its terminal
prompts with:

1. The camera run folder printed by the recorder.
2. The reference CSV path.
3. Press Enter for default analysis settings, or supply a settings JSON path.

The reference file must have **`timestamp_epoch` and `value_raw_mps`** columns;
additional columns are allowed. Use the measured raw speed, not the clipped
column or the fan setting. For comparison, Part-1's `lab_run03.csv` is our old
load-cell log; `T4_20261104_155058_giga_vdas.csv` is the reference export example.
Use a newly recorded reference file for a new camera experiment.

The importer uses the recorded epoch timestamps unchanged and averages each
stream independently in each marked window. It does not pair row 1 with row 1,
reset each file's first time to zero, or fit a delay from the sheet's movement.
It trims 0.5 seconds from both window edges to reduce boundary contamination.

Initial quality limits are:

| Check | Default |
| --- | --- |
| Pi wall-clock step relative to boot clock | A step over 0.10 s blocks calibration |
| Usable window duration | At least 5 s after trimming |
| Camera samples | At least 30 valid and at least 90% valid detections |
| Angle standard deviation | At most 1 degree |
| Reference coverage | At least two distinct timestamps; no internal gap or uncovered edge over 1 s |
| Reference speed standard deviation | At most the larger of 0.10 m/s and 5% of the mean magnitude |
| No-wind reference mean | Within +/-0.20 m/s; no silent subtraction of reference bias |

Camera coverage is checked using both received-frame times and **valid-angle**
times, so a long lost/clipped-marker section cannot hide behind an otherwise
high valid fraction. Bad nonzero windows are listed as excluded. An unusable
initial zero prevents fitting. The limits are
initial lab settings, not an accuracy specification. Optional analysis JSON uses
the field names in `AnalysisSettings` in `reference_calibration.py`; omitted fields
keep their defaults. The exact settings are archived with every analysis.

A new `analysis_.../` folder inside the capture folder contains:

- `timeline.svg`: aligned camera deflection and reference speed on separate axes,
  with the selected windows; rejected windows are red.
- `windows_summary.csv` and `summary.json`: means, variation, coverage, sample
  counts and exclusions.
- `points.csv` / `points.json`: the paired measurements and their roles.
- `fit_points.json`: calibration-only levels after grouping nearby repeated speeds.
- `calibration.svg` / `calibration.json`: the fitted curve and candidate model,
  if fitting succeeds.
- `validation.json`: held-out RMSE, bias (prediction minus reference), maximum
  absolute error and unscored validation count.
- `inputs/`: copies of both raw recordings, setup/run metadata and window markers.
  `analysis.json` records hashes, model readiness and the assumption that the
  recorded timestamps are aligned (`verified: false`, offset 0).

Open the SVGs using the Pi file manager/browser before answering the final
activation prompt. The existing model uses one signed monotonic branch with
piecewise-linear interpolation. It requires at least three distinct speeds
including zero, checks inconsistent repeats, and does not extrapolate. A fit
failure retains timeline and window diagnostics rather than overwriting the
current calibration.

For CSV fitting, calibration windows whose measured means span at most
**0.10 m/s** are treated as repeats by default (`repeat_speed_tolerance_m_s`).
Groups use their full minimum-to-maximum span, so a chain of small differences
cannot merge distant speeds. Repeats must agree within the larger of 2 degrees
and three times their largest angle standard deviation. Consistent repeats are
averaged equally per window, including their measured speeds; they count as one
distinct level. Validation windows are never grouped into the fit. Review these
settings against the reference instrument's resolution and your intended speed
spacing.

At least one usable independent validation window is required to activate. There
is no automatic accuracy pass/fail threshold: compare the reported errors against
your project requirement. Type **`yes`** only when you have reviewed the results
and the mounted sheet matches the displayed sheet. That atomically replaces the
active `calibration.json`; Enter leaves it unchanged. Altered analysis files or a
mismatched current setup block activation.

Keep separate capture/analysis folders for the **1.5 mm** and **3 mm** sheets.
Each has its own baseline and model. There is one active calibration at a time;
the software cannot identify a physical sheet automatically. Reanalyse the
matching saved run to review and activate that sheet's model again, provided the
physical camera/marker setup still matches. Do not combine their points.

Hold steady before, during and after each window. This workflow evaluates
steady wind-speed calibration; it does not compensate for recorder clock
differences, reference instrument buffering or the sheet's physical response delay.

### E. Run the wind-speed sensor

```bash
python wind_sensor.py
```

The program checks that the saved setup and calibration agree, reapplies fixed
camera controls, then reports signed deflection and calibrated speed. **It does
not automatically zero at startup**—the tunnel may already be running.

The preview shows the full scene, the ROI boundary, pivot, patch centre, pivot-to-patch line, angle,
speed, status and performance. Press **q** in the preview or **Ctrl+C** in the
terminal to stop. The preview updates at most about 10 times per second; capture
and angle analysis continue between display updates. Set `SHOW_PREVIEW = False`
in `wind_sensor.py` to avoid desktop drawing overhead and stop with Ctrl+C.

Missing, ambiguous, geometrically unsuitable or crop-boundary detections produce
blank angle/speed readings. A valid angle outside the calibration range keeps its
angle but gives blank speed and `out of calibration range`. It is not clamped,
extrapolated or replaced with zero. Noise just beyond a calibration endpoint can
also produce this range warning. The program does not add smoothing, so raw
response and delay remain available for evaluation.

Each measurement gets its own `sensor_runs/measurement_.../` folder, including the
exact setup/model and a streaming `readings.csv`:

| Column | Meaning |
| --- | --- |
| `sensor_timestamp_ns` | Original first-pixel readout timestamp in nanoseconds since Pi boot |
| `time_s` | Seconds from the first frame of this recording |
| `frame_epoch_s` | Pi exposure epoch estimate during calibration capture; blank in ordinary measurement without an exposure clock |
| `host_epoch_s` | Pi wall-clock time when the frame was received; not the exposure time |
| `exposure_us` | Actual exposure duration from that frame's metadata, used to estimate exposure start |
| `raw_angle_deg` | Absolute image-plane orientation, blank if detection is invalid |
| `angle_deg` | Signed deflection relative to the saved no-wind baseline |
| `wind_speed_m_s` | Interpolated speed, blank if invalid or outside calibration |
| `detection_valid` | Whether marker geometry passed the detector |
| `status` | Detection/range status, including crop warnings |
| `skipped_frames` | Estimated skips since the preceding captured frame |
| `processing_ms` | Time spent in angle detection for this frame |

Continuous calibration CSVs use the same columns; speed and baseline-relative
deflection are blank until offline fitting. Their `time_s` runs continuously,
including transitions between windows. Only explicitly marked windows enter the
calibration. Logs flush periodically and close on normal exit or Ctrl+C. A disk
error can leave partial data; failed camera recordings cannot be fitted.

### When to repeat setup or calibration

Setup files are fingerprinted. Changes to recorded camera settings, ROI, pivot,
HSV or tracking tolerances require a compatible new calibration. Editing the JSON
by hand is rejected. Physically moving the camera, pivot or marker, changing the
plate/mechanism, or changing lighting can also invalidate calibration **even if
the files have not changed**. The software cannot detect every physical change;
verify the setup and recalibrate as needed.

Actual tunnel accuracy, sustained frame rate and hardware control behaviour must
be checked on the Pi. The earlier screenshot demonstrated colour selection, not
validated tracking or calibrated wind-speed accuracy.

## Troubleshooting

| Problem | What to check |
| --- | --- |
| No camera detected | Stop, shut down the Pi and disconnect power before checking both ends of the camera cable. |
| Camera busy / pipeline handler in use | Stop `rpicam-hello` and other camera programs, including programs run by another team member. |
| Required sensor mode unavailable | Read the printed camera model and modes. These scripts require the HQ Camera's 1332 × 990, 10-bit, approximately 120 fps mode. |
| `No module named picamera2`, `cv2` or `numpy` | Install the apt packages, activate the environment and run the import check. The environment must have access to system packages. |
| Missing `camera_config` or `colour_processing` | Download/update the whole repository, not just the test script. |
| Preview cannot open | Use a Pi desktop terminal or Pi Connect Screen sharing, not Remote shell. |
| No overlapping reference samples / missing coverage | Use the reference CSV from the same experiment. Both recordings must cover each marked window and use comparable epoch timestamps. |
| CSV missing timestamp_epoch/value_raw_mps | Supply the reference instrument export, not our sensor log or window-marker file. |
| No candidate / cannot activate | Inspect excluded windows and fit error; collect a usable zero, multiple calibration speeds and separate in-range validation. |
| Calibration asks for an interactive terminal | Launch `python calibrate.py` directly in a Pi desktop terminal, with no piped/redirected answer file. |
| Red crop box / `crop boundary` | A qualifying colour shape touches the ROI edge, even if it is unrelated background. Reselect a crop with margin around the full patch swing and exclude matching equipment. If the patch is outside the camera image, reposition the camera first. |
| Exposure/gain sliders do nothing | Press **l**; the camera overrides them in automatic mode. |
| Empty colour mask | Check hue bounds, lower S/V thresholds and exposure. Ensure S low ≤ S high and V low ≤ V high. |
| Extra candidates | Check reflections and background colours; refine HSV before filtering by area. |
| Colour test sees the patch but setup says `no marker` | Update to patch-centre tracking and rerun setup. Check that the patch is inside the ROI and the saved HSV/area settings match. |
| `patch radius changed` / `patch area changed` | Check pivot placement, occlusion, perspective and whether the correct patch is selected. Reverify setup instead of silently accepting a different object. |
| Marker disappears during motion | Check exposure blur, glare, clipping, HSV, cleanup and the saved patch area/radius checks. |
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
