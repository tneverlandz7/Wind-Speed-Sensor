# Part 2 — camera wind sensor

The camera tracks the **green** marker on one **60 × 60 × 6 mm** acrylic plate.
The **orange** hinge marker and **red** backplate reference define the angle
reference. The measured deflection is converted to wind speed by the curve
fitted from the tunnel reference CSV.

## Programs

| File | Purpose |
| --- | --- |
| `camera_test.py` | Check the camera and view its live image. |
| `colour_test.py` | Tune the green, orange and red colour profiles. |
| `sensor_setup.py` | Learn the green marker shape, choose the crop, and verify the references. |
| `calibrate.py` | Record timestamped camera observations and mark zero, calibration and validation windows. |
| `calibrate_from_csv.py` | Import the reference sensor CSV, fit and validate the thick plate curve, and optionally activate it. |
| `wind_sensor.py` | Measure the thick plate using its calibration curve and save a CSV log. |
| `marker_profiles.py`, `reference_config.py`, `reference_tracking.py`, `rectangular_marker.py`, `plate_calibration.py` | Shared colour, geometry, detection and model code. |

The camera programs show live video. Calibration recording and measurement
save detections and timestamps as CSV and JSON.

## Raspberry Pi preparation

Run these commands in a terminal on the Raspberry Pi. The live camera windows
need a Pi desktop session.

```bash
sudo apt update
sudo apt install -y git python3-venv python3-picamera2 python3-opencv python3-numpy
cd ~
git clone https://github.com/tneverlandz7/Wind-Speed-Sensor.git
python3 -m venv ~/comp0219 --system-site-packages
source ~/comp0219/bin/activate
cd ~/Wind-Speed-Sensor/Part-2
```

If the repository or environment already exists, skip its creation. To update
an existing clone, run `git pull` from `~/Wind-Speed-Sensor`, then return to
`Part-2`. Keep the environment active while running the programs. The apt
packages supply Picamera2, OpenCV (`cv2`) and NumPy; do not install these three
with pip on the Pi.

Check the camera connection with `rpicam-hello --list-cameras`. Stop any other
camera program before starting a Part-2 script; only one program can use the
camera at a time.

```bash
python camera_test.py
```

The camera configuration requests the HQ camera’s 1332 × 990, 10-bit mode at
120 frames/s. This is the capture target, not a guarantee that every frame will
be processed or displayed. `camera_test.py` reports the camera modes and shows
a live preview; click the preview and press **q** to quit.

### Try reducing light flicker

For a first comparison, run the tuner without saving. Hold the plate still
under the same lamp and start the trial from the Pi terminal:

```bash
export WIND_SENSOR_FLICKER_50HZ=1
python colour_test.py
```

This lowers the camera target to **80 fps** to leave room for a **10,000 µs**
exposure. With a supported camera driver, auto exposure also requests flicker
avoidance for that 10 ms lighting cycle. If the image still pulses, press
**l** and set **Exposure us** to **10000**. Check the actual exposure printed
in the preview, whether the colour mask stays steady, and whether the tape
blurs when the plate moves.

If this helps and you want to use it, save tuning with **s**, then run setup
and calibration with the same environment variable set. The saved setup
checks the frame period before recording or measuring. Use
`unset WIND_SENSOR_FLICKER_50HZ` to return to the 120 fps mode. If you switch
modes after saving tuning, save tuning again in the selected mode before setup.

To try a longer exposure, start the tuner at **40 fps**:

```bash
WIND_SENSOR_LONG_EXPOSURE=1 python colour_test.py
```

Press **l** in the preview, set **Exposure us** to **20000**, and check the
actual exposure shown on screen. Check the mask while moving the plate too,
since the longer exposure can blur the marker. To save and use this mode,
run with `export WIND_SENSOR_LONG_EXPOSURE=1` in the terminal you use for
tuning, setup, calibration and measurement. Save tuning after the exposure
settles, then rerun setup and calibration with the new camera settings.
`unset WIND_SENSOR_LONG_EXPOSURE` returns to the previous frame-rate selection.

## 1. Tune all three colours

With the intended lighting and camera position, run:

```bash
python colour_test.py
```

Switch roles with **1** for the green plate, **2** for the orange pivot and
**3** for the red reference. Tune each mask against the actual tape under the
tunnel lighting, then press **s** to save to `colour_settings.json`. Magenta
outlines mark raw fragments and cyan boxes mark tentative groups. Check that
the green candidate box follows the marker as the raw group count changes.

Older tuning opens with fresh defaults. Press **s** when the three roles are
ready. The internal `yellow` JSON and CSV fields refer to the orange pivot.

The saved tuning includes the camera exposure, analogue gain and white-balance
gains read from the camera. Setup reuses these values. If you want to lock the
current automatic camera settings in `colour_test.py`, press **l** in the video
window. **a** restores automatic exposure and white balance. HSV edits apply
immediately; saving persists them for the next program run.

**Gap close** has a range of **0–20** and is saved per colour. Increase it
while the marker is at the clear support edge until nearby fragments form one
green candidate box that follows the marker. Use the lowest setting that
closes the seam without including other objects. The raw colour mask is kept
for the geometry checks.

## 2. Create or repeat the sensor setup

```bash
python sensor_setup.py
```

Setup requires a stable, locked camera image. The framing preview and timed
marker captures tint colour matches magenta and draw candidate boxes in each
marker colour. Setup then:

1. Checks the full frame for a complete, unambiguous orange pivot and red reference
   over two seconds. Keep them unobstructed and at least 50 native pixels apart.
   The check requires at least 30 stable frames and 75% of the sampled frames
   to pass.
2. Lets you select whether cropping is enabled. If enabled, draw a fixed crop
   containing the orange pivot, red reference and the complete movement of
   the green marker, with margin. Cropping only limits where pixels are
   processed; it does not move to follow the plate or reconstruct a marker
   cut off by the crop.
3. Captures the fully visible green rectangle for two seconds to learn its
   shape. Keep it steady until the capture ends. It requires at least 30 stable
   frames and a 75% pass rate. A clear four-corner outline can fill as little
   as 80% of its fitted rectangle. The green box shows a colour candidate. The
   message below the image reports whether the frame passes the template
   checks. If the batch fails, read the reason in the terminal and press
   **Enter** to retry the capture or type **q** to cancel.
4. Asks you to confirm the orange marker is centred on the hinge axis. Review
   the live detector and press **s** to save or **q** to cancel. To record
   optional angle limits, press **g** at each end of the swing, show the marker
   through the middle, then press **f** before saving. Skipping the sweep
   keeps compatible saved limits or uses the default full angle search.

Setup can reuse the marker template when its tuning, camera controls and
fixed-reference settings match. Choose to relearn it if the tape changed or
if an older template intermittently loses the centre of a visible tapered strip.

The sweep-verification view draws colour matches in magenta, the accepted plate marker and
its hinge line in green, the shared pivot in orange, the fixed reference
in red, a white line between the fixed markers, and the crop boundary.
An amber box identifies a reconstructed rectangle. A repaired narrow seam uses the direct full
rectangle measurement. If an obstruction partly hides the marker, the detector
tries to reconstruct a full rectangle only when the visible edge evidence
identifies one centre and angle. Ambiguous fragments give no measurement.
If a fully visible marker looks skewed and the rigid fit cannot settle on
an angle, the detector can use its four visible corners. It takes their
diagonal intersection as the centre after checking the outline against the
learned marker size, pivot distance, and any saved angle limits. The preview
and logs label this fit `quadrilateral`.
For a tapered strip, setup can also store the outline of the fully visible
marker. Live tracking labels a successful match to that learned shape
`outline`. This fit checks that the observed pixels still support the whole
outline before reporting an angle.
If one compact marker fills a rotated rectangle and stays within six
camera pixels of the learned pivot distance, tracking can use the centre
of the bounding box shown in colour tuning. Its screen width and height
change as the strip rotates.
The fit allows the observed strip to be up to 40% narrower, 80% wider or
30% longer than learned, with small pixel allowances for narrow tape.
It allows two pixels of shortening, or up to 10% for a strip far enough from
the pivot that the possible midpoint error stays within roughly one degree.
The preview labels this fit `box`.
When no fit is accepted, the preview can show why the direct box was rejected,
including its measured dimensions or distance from the pivot.
An amber box, dot and dashed line show the best visible green match when
the solid fit fails. The sweep-verification view marks it `candidate only`.
During calibration recording and live measurement, the dashed line can
supply the angle. It requires valid orange and red references and a green
candidate that meets the minimum area, stays inside the crop, and falls
inside any saved sweep limits. Live speed still uses the calibrated range
and the existing zero check.
The fit ranks candidates by how much of the observed marker lies inside the
rectangle, how close the visible edges are, and how much of the outer boundary
is supported. It skips the reading when competing fits disagree.
A one-pixel image error can exceed one degree when the marker is closer than
about 58 native pixels to the pivot. Tracking rejects detections at those
radii. Increase the projected radius by moving the marker or adjusting the
camera framing.

## 3. Record camera data and mark windows

Start saving the reference wind sensor’s CSV on the separate laptop. Copy that
CSV onto the Pi after the experiment. Run the camera recording on the Pi:

```bash
python calibrate.py
```

At startup, `calibrate.py` finds orange and red across the full image and
realigns the crop if the camera framing moved. It saves that alignment with
the recording and tracks only green after the check. The signed angle is
measured at the orange pivot, from the fixed orange-to-red line to the
moving orange-to-green line. Keep the camera fixed during the recording.

The Pi records timestamped camera detections continuously. In the **Pi
terminal**, mark intervals with commands; they do not go in the video window.
Use a unique name each time:

```text
beginzero thick zero
end
begincal thick level_1
end
begincal thick level_2
end
begincal thick level_3
end
beginval thick held_out
end
stop
```

For the zero window, turn the airflow off and wait for the plate to settle
naturally. For calibration and validation, wait for the plate and reference
reading to settle before beginning the window. Keep each condition steady
for at least six seconds. Analysis trims half a second from each end and
requires five usable seconds. `stop` closes the recording. **q** in the video
retains completed data, and unfinished windows are excluded.

Use at least three distinct positive reference speeds for fitting. Record
independent validation windows to check accuracy. The zero sets the angle
baseline. Record within the 0–10
m/s tunnel domain. The program interpolates squared speed between measured
points and takes the square root to report m/s. For a curve that rises away
from zero on one side, it uses the same relationship between zero and the
first measured point. The plot draws that estimated segment as a dashed
line. The measured coverage and validation results refer to the measured
speed range.

The CSV timestamps from the Pi and the reference recorder are compared as
recorded. This workflow assumes their clocks are aligned closely enough; it
does not use SSH or shift timestamps. Keep the Pi and reference CSV from the
same experiment, and do not reset either recorder’s clock during it.

## 4. Fit, inspect and activate calibration

Copy the reference CSV onto the Pi and run:

```bash
python calibrate_from_csv.py
```

Enter the camera run folder and reference CSV path when prompted. The program
archives copies of the inputs and creates an analysis folder with per-window
results, exclusions, a thick plate timeline and a candidate v3 calibration
bundle. Review the reported speed ranges, rejected windows, validation errors
and coverage. Type **yes** to activate the curve for a matching mounted sensor.
If no validation window was usable, the program labels the curve available
for testing and the validation report shows zero usable windows.

Calibration and validation windows allow up to 2.5° of plate-angle standard
deviation by default. The no-wind window requires plate-angle standard
deviation of at most 1° and a mean reference speed within ±1.0 m/s. The report
flags variation in reference speed, and the fitter uses the mean of each
accepted window.

The active model contains one thick plate curve. If rerunning `sensor_setup.py`
changes the setup profile while the physical assembly stays the same, rerun
`calibrate_from_csv.py` with the original camera run and reference CSV. When
you type **yes**, the fitter compares the recorded and current marker geometry
using the orange-to-red span as the scale. It accepts changes of up to 50% in
green-to-pivot distance and changes of up to 25% in the orange and green marker
areas after normalizing by that span. The red marker supplies the reference
direction. The active curve then uses the new profile. Check
the zero in `wind_sensor.py` with the fan off before taking readings. A
substantially changed camera viewpoint or physical assembly needs a new
calibration run.

To check an existing calibration, make a new recording with only `beginval thick NAME`
windows. In `calibrate_from_csv.py`, enter the saved calibration JSON at the
validation-only prompt. The report uses the archived curves and leaves the active
calibration file untouched.

## 5. Measure wind speed

```bash
python wind_sensor.py
```

Like `calibrate.py`, `wind_sensor.py` checks orange and red once at startup
and keeps their coordinates fixed for the run. If either marker is missing
or unclear at startup, the program reports the problem before measuring.
Restart if the camera or sensor moves during a run.

The preview and CSV report the thick plate's angle, deflection, `thick_*`
fit diagnostics, and speed. For a curve calibrated on positive deflections,
zero and negative deflections report 0 m/s once the zero check passes. A
missing angle or failed zero check leaves speed blank. Positive angles
beyond the last calibrated angle also leave speed blank. Press **q**
in the preview or **Ctrl+C** in the terminal to stop. Runs are saved under
`sensor_runs/`.

To set the zero for this run, turn airflow off, wait for the plate to settle,
then press **z** in the preview. You can repeat this during the run. The two-second check needs at
least 10 valid frames and a 90% pass rate. The mean resting angle must be within
5° of the calibrated zero, with a standard deviation of at most 1°.
A passing check uses the measured resting angle for subsequent deflections
and saves it with the run. Headless runs can still
record angles while waiting for matching zero evidence. `sensor_setup.json`
remains the original geometry. If the viewing angle changed substantially,
verify the curve with the reference sensor because the two fixed markers
only establish position, image rotation and scale.

## Send live readings to the Wind Tunnel Logger

`wind_sensor.py` sends 200 serial lines per second. It interpolates between
valid camera speed readings with a 200 ms delay so the logger shows a smooth
ramp between camera frames. The Pi CSV, terminal and preview use the original
per-frame speeds. Each serial line is `speed,uncertainty`, with both values
in m/s to three decimal places. The uncertainty is a temporary fixed `0.500`.

The sender waits for two valid readings at startup and after tracking loss
or a zero check. If the next camera result is briefly late, it repeats the
last valid speed for up to 300 ms after that reading. A longer gap clears the
buffer. Set `SERIAL_INTERPOLATION_DELAY_S = 0` in `wind_sensor.py` to compare
with the original repeat-latest mode. The terminal and CSV continue to work
if the serial port is unavailable.

The logger timestamps values on arrival, so account for the 200 ms delay
when comparing a live fan-speed change with the tunnel reference. For offline
timing comparisons, use the original camera CSV timestamps.

## Test the serial output

Run `python serial_test.py` on the Pi to keep the normal camera preview and
measurement CSV while the laptop receives a synthetic speed from 0 to 10 m/s.
Each speed lasts five seconds, with a fixed 0.500 m/s uncertainty. The serial
test sends one 55-second sequence. Use `python serial_test.py --serial-only`
to test the cable without starting the camera or loading calibration files.

The script uses PySerial (`python3-serial` on Raspberry Pi OS) and sends
200 lines per second through `/dev/ttyAMA0` at 115200 baud. Use Wind Tunnel
Logger 1.1.0 or newer for the two-column format. See the
[course serial cable guide](https://github.com/Dkaka/COMP0219_Tutorials/tree/main/pi_serial_cable#4-data-format-for-the-demonstration).

## Saved and generated files

Tuning, the active setup and the active calibration are local Pi files
ignored by Git. Recordings and snapshots under `sensor_runs/` can be tracked.
The single-plate workflow uses version 3 artifacts.
Start with new tuning, setup, and calibration for this assembly. Keep earlier
runs and their reference CSVs as historical records. Runs recorded with the
previous dimension metadata can still be analysed against their own saved
setup. A new setup records the corrected 60 × 60 × 6 mm dimensions and has a
corresponding calibration identity.

The Python tests run on a development computer without a camera:

```bash
python3 -m unittest discover -s Part-2/tests -q
python3 -m compileall -q Part-2
```

## Pi and wind tunnel acceptance

1. Measure the actual marker dimensions. Check that the camera views the
   plate sweep from the side and that the shared pivot stays valid throughout.
2. Compare the detected centre and angle with independently known positions
   for fully visible, split and partly covered markers. Use 2 native pixels
   and 1 degree as initial test tolerances. Check that ambiguous, hidden and
   crop-clipped markers give no reading.
3. Confirm the no-wind check and repeat it after moving the camera. Check
   that the speed is blank if the new alignment has no passing zero.
4. Compare held-out reference speed errors at low and high tunnel speeds.
   Measure actual coverage and count full, split, partial, quadrilateral and
   missing detections, along with processing rate and skipped frames.
