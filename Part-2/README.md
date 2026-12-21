# Wind speed sensor | Raspberry Pi 5

A Raspberry Pi HQ camera measures the deflection of a hinged acrylic paddle.
View the paddle along the hinge axis, with airflow from left to right.
**Orange** marks the hinge, **red** marks a fixed point on the pillar and
**green** moves with the paddle. The software measures the angle between
the orange-to-red and orange-to-green lines, subtracts the resting angle
and converts the deflection to m/s using a wind tunnel calibration.

## Choose a starting point

| What you have | Where to start |
| --- | --- |
| Configured Pi and active calibration | [Start a live run](#start-a-live-run) |
| New installation or changed paddle | [Prepare the Pi](#raspberry-pi-preparation), then follow stages 1 to 5 |
| Supplied final recordings | [Reproduce the final calibration](#reproduce-the-final-calibration) |
| Fresh Pi recording and matching VDAS export | [Fit a calibration](#4-fit-inspect-and-activate-calibration) |
| Recreate the two demonstration graphs | [Report figures and source CSVs](analysis/README.md) |
| Logger or cable to check | [Test the serial output](#test-the-serial-output) |
| Unexpected behaviour | [Troubleshooting](#troubleshooting) |

## Start a live run

From the Pi desktop terminal, with the fan off and the logger connected:

```bash
source ~/comp0219/bin/activate
cd ~/Wind-Speed-Sensor/Part-2
python wind_sensor.py
```

1. Check the paddle and markers. The program loads `sensor_setup.json`
   and `calibration.json` from this directory.
2. Click the camera preview. Keep the saved controls or press **A**, let
   exposure and white balance settle, then press **L** to lock.
3. If needed, select **1** green, **2** orange or **3** red. Press **C**,
   click inside the tape in the camera image and press **Enter** to apply
   the suggested HSV limits. Inspect the mask and repeat for other colours.
4. Once locked and settled, press **Enter** to align the fixed references.
   Keep the camera and pillar still from this point onwards.
5. If prompted for zero, let the paddle hang freely with no airflow and
   press **Z**. You can also re-zero voluntarily. Confirm a valid speed
   and incoming data on the laptop before starting airflow.
6. Press **Q** in the preview to stop. The terminal prints the log path.

Use letter keys without Shift. Preview shortcuts require focus on the image
window. Type recording commands and answers to text prompts in the terminal.
See [live measurement](#5-measure-wind-speed) for retries and zero checks.

## Workflow

| Stage | Command | Output |
| --- | --- | --- |
| 1 | `python camera_test.py` | Camera mode and live frame statistics |
| 2A | `python colour_test.py` | Saved HSV masks and camera controls |
| 2B | `python sensor_setup.py` | Reference geometry, green template and optional crop |
| 3 | `python calibrate.py` | Timestamped camera recording and labelled windows |
| 4 | `python calibrate_from_csv.py` | Review, validation report and optional activation |
| 5 | `python wind_sensor.py` | Live estimates, serial output and measurement logs |

The separate `serial_test.py` utility sends synthetic speeds. Keep `wind/`
beside the programs. Paths in this guide assume you are in the `Part-2/`
directory unless indicated otherwise.

## Raspberry Pi preparation

Run these commands in a terminal on the Raspberry Pi. The live camera windows
need a Pi desktop session.

```bash
sudo apt update
sudo apt install -y git python3-venv python3-picamera2 python3-opencv python3-numpy python3-serial
cd ~
git clone https://github.com/tneverlandz7/Wind-Speed-Sensor.git
python3 -m venv ~/comp0219 --system-site-packages
source ~/comp0219/bin/activate
cd ~/Wind-Speed-Sensor/Part-2
```

If the repository or environment already exists, skip its creation. To update
an existing clone, run `git pull` from `~/Wind-Speed-Sensor`, then return to
`Part-2`. Keep the environment active while running the programs. The apt
packages supply Picamera2, OpenCV (`cv2`) and NumPy. Do not install these three
with pip on the Pi.

Check the camera connection with `rpicam-hello --list-cameras`. Stop any other
camera program before starting another script. Only one program can use the
camera at a time.

## 1. Check the camera

```bash
python camera_test.py
```

The camera configuration requests the HQ camera’s 1332 × 990, 10-bit mode at
120 frames/s. This is the capture target, not a guarantee that every frame will
be processed or displayed. `camera_test.py` reports the camera modes and shows
a live preview. Click the preview and press **q** to quit.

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

## 2A. Tune all three colours

Starting limits before loading a saved profile use OpenCV hue from 0 to
179 and saturation and value from 0 to 255.

| Tape | Lower HSV | Upper HSV |
| --- | --- | --- |
| Green | (35, 100, 100) | (85, 255, 255) |
| Orange | (11, 100, 100) | (24, 255, 255) |
| Red | (170, 100, 100) | (10, 255, 255) |

With the intended lighting and camera position, run:

```bash
python colour_test.py
```

The tuner restores compatible camera settings with exposure and white balance locked.
When the frame period changes, it retains the colours and starts in automatic mode.
Press **A** for automatic exposure and white balance, then **L** to lock them
after the image settles. Adjust exposure and gain while locked. Check actual
values in the preview and move the plate to check for blur.

| Key | Action in the preview |
|---|---|
| 1 / 2 / 3 | Tune green plate, orange pivot or red pillar tape |
| C | Click inside the tape in the original panel. Enter applies the suggested HSV range and Esc cancels |
| M / F | Switch between raw and processed masks or toggle magenta raw outlines |
| [ / ] | Decrease or increase minimum area by 10 square pixels |
| - / + | Decrease or increase minimum area by one square pixel |
| R / U | Reset this colour with Enter or restore its last saved settings |
| 4 | Check all three bounding boxes, candidate counts and contour areas. Return to a single colour to edit HSV |
| H / P | Show shortcuts or save a diagnostic snapshot in colour_snapshots |
| S / Q | Save all three profiles or quit. Press Q twice to discard edits |

A lower hue above the upper hue wraps through red. Sampling uses the central
80% of HSV values in a 9 by 9 pixel patch with margins of 5 hue units and
30 saturation and value units. Fine-tune under tunnel lighting.

Use **Gap close** (0–20 native pixels of radius) to join fragments. Start at
zero and raise it just until the processed mask shows one connected region
and the candidate count is one. **Cleanup** removes small specks. Coloured
boxes mark processed regions passing minimum area. Geometry checks follow in
sensor_setup.py. The green marker should stay visible through the full swing.

**S** writes the actual camera values and all colour profiles to
`colour_settings.json`, including when auto is active. Setup locks these
values. Wait for manual changes to settle before saving. Older tuning opens
with defaults. The internal `yellow` field still means orange.

## 2B. Create or repeat the sensor setup

```bash
python sensor_setup.py
```

1. Check the tape in the framing window. The camera starts with the saved
   controls from `colour_settings.json`. Use **A** for automatic exposure and
   white balance after repositioning, then **L** to lock. Adjust exposure or
   gain if necessary. Press **Enter** once locked and settled. Setup saves the
   actual values separately in `sensor_setup.json`. HSV, minimum area,
   cleanup and gap closing stay as tuned.
2. Keep the orange pivot and red reference unobstructed and at least 20 native
   pixels apart for two seconds. Below 50 pixels you get a warning.
   The existing check requires at least 30 stable
   frames and 75% of sampled frames. On failure use the terminal to retry
   with **Enter** or return to framing with **B**.
3. Press **Enter** without dragging for full frame. Alternatively drag a crop
   around both fixed markers and the complete rightward swing, then press
   **Enter**. Use **R** to reuse a compatible projected crop when offered.
4. In the terminal press **Enter** to reuse a compatible template or **R**
   to relearn it. For a fresh capture, expose the complete green rectangle,
   hold it still and press **Enter**. The two-second capture requires at least
   30 stable frames and a 75% pass rate. Retry if needed.
5. Check the orange centre is on the hinge axis. Move the plate and inspect
   tracking. Optionally press **Z** at rest for a temporary displayed zero.
   **S** saves and **Q** cancels. New setups have no manual sweep limits.
   Previously saved setups still honour their original limits until replaced.

Reusing a verified template after changing only camera controls keeps the
active calibration curve. The complete setup ID includes the current controls
and alignment. When a new zero check is needed, turn off airflow and press
**Enter** at the terminal prompt, or type **skip** and check later with **Z**
in wind_sensor.py. The preview zero never counts as this check.

The final setup preview locks the aligned orange and red coordinates and
tracks only green, just like recording and live measurement. If the camera
or pillar moves, repeat alignment. The optional saved zero check still
verifies both references.

The setup verification view draws green mask matches in magenta, the accepted plate marker and
its hinge line in green, the shared pivot in orange, the fixed reference
in red, a white line between the fixed markers, and the crop boundary.

### What to repeat after a change

| Change | Action |
| --- | --- |
| Lighting only | Use A then L and temporary mask controls in Stage 3 or 5. To persist new masks, save Stage 2A and repeat 2B. |
| Camera or pillar moved | Restart and align before collecting more data. Check zero and compare against a known speed. Repeat 2B if the crop or template no longer fits. |
| Saved setup no longer matches the active model | Review Stage 4 transfer checks before reactivating the original calibration. |
| New paddle, hinge, tape placement or substantially different viewing angle | Repeat setup and record a new calibration. |

Reference alignment compensates for in-plane rotation. A different viewing
angle can distort the measured swing even when zero passes.

### Green marker tracking

The default `bounding` method uses the midpoint of the visible green box
from colour tuning through setup, zero checks, recording and live speed.
Template capture still learns the full tape geometry once. Tracking uses the
saved colour and cleanup settings, crop and minimum area. Radius helps rank green candidates
without a percentage cutoff. Orange and red must be at least 20 pixels
apart. Alignment warns below 50 pixels because angular accuracy may suffer.
Green must be at least 20 pixels from orange. Below about 57.3 pixels,
tracking warns once per session and continues if the minimum is met.
It rejects crop contact, saved sweep violations and ties in the area and radius ranking.
The optional rectangle tracker retains its stricter one-degree limit to reject partial occlusions.

A solid green box and line indicate acceptance. Rejected frames have a
blank angle. Keep the whole tape visible since partial obstruction can
shift the midpoint. Recheck zero and a known speed after switching methods.
Stored zero evidence and calibration IDs do not distinguish detector modes.

New accepted rows use `thick_source=bounding`. The existing
`thick_box_fraction` summary counts both `box` and `bounding`. Offline
calibration reads the original angles in each recording.

For the original rectangle fits and dashed candidate fallback, change
`TRACKING_METHOD` in `wind/tracking.py` to `'rectangle'` and restart.

## 3. Record camera data and mark windows

Start a VDAS recording in Wind Tunnel Logger on the laptop. Copy the
`*_vdas.csv` export to the Pi afterwards. The fitter reads `timestamp_epoch`
and `value_raw_mps`. The student and aligned logs serve different purposes.
Run the camera recording on the Pi:

```bash
python calibrate.py
```

Compare the Pi clock with the laptop. Press **Enter** when the saved camera
settings look good and have settled. For different lighting, use **A** for
automatic exposure and white balance, **L** to lock, adjust gain or exposure
if needed, then **Enter**. During startup, including automatic adjustment,
select **1** green, **2** orange or **3** red to tune HSV, minimum area,
cleanup and gap closing. **R** restores the selected colour from setup.
Click sampling with **C** is available in stages 2A and 5 only.
Edits apply to alignment and the entire recording, including zero windows.
They survive retries but are never written to the setup or run snapshot. Setup
automatically locates orange and red and realigns the crop. If alignment
fails, retry with **Enter** or type **B** in the terminal to return to framing.
Camera adjustments and alignment are saved only in the recording's `setup.json`.

Keep the camera fixed after alignment. The recorder tracks green against the
locked orange and red positions and logs every processed frame, including
transitions and invalid detections. Enter commands in the **Pi terminal**.

Wait between each start command and `end` while recording that level.
Do not paste the example as a single block.

```text
zero
end
cal 2
end
cal 4
end
cal 6
end
cal 10
end
val 3
end
status
stop
```

Turn off airflow for `zero`. Allow the plate to settle before marking steady
windows. Names like `4` are labels. Actual reference speeds come from CSV
analysis. Repeating `cal 4` or `val 4` generates unique names such as `4_2`.
All commands store the target `thick` automatically. The original
`beginzero thick NAME`, `begincal thick NAME` and `beginval thick NAME`
commands still work with unique names.

- `end` saves the window immediately, regardless of duration or stability.
- `cancel` removes the active marker only. Raw measurements remain available.
- `status` lists saved and active windows. Use `help` for the full command list.
- `stop` finishes the run. Use `end` first to include the last window.
  **Q** in the preview or Ctrl+C retains completed data and marks the run
  interrupted. Unfinished windows have a blank end and are excluded at analysis.

The live mean and population standard deviation describe valid **reference
angles** in the whole marked interval, including its start and excluding its
end. They are display-only. Stage 4 defaults trim 0.5 seconds at each end
and recommend five usable seconds. Allow at least six seconds when recording.
The resting zero requires the full usable duration.

Use at least three distinct positive reference speeds for fitting. Record
independent validation windows to check accuracy. The zero sets the angle
baseline. Positive reference speeds above 10 m/s are accepted. The program interpolates squared speed between measured
points and takes the square root to report m/s. For a curve that rises away
from zero on one side, it uses the same relationship between zero and the
first measured point. The plot draws that estimated segment as a dashed
line. The measured coverage and validation results refer to the measured
speed range.

The CSV timestamps from the Pi and the reference recorder are compared as
recorded. This workflow assumes their clocks are aligned closely enough. It
does not use SSH or shift timestamps. Keep the Pi and reference CSV from the
same experiment, and do not reset either recorder’s clock during it.

## 4. Fit, inspect and activate calibration

Copy the reference CSV onto the Pi and run:

```bash
python calibrate_from_csv.py
```

Enter the run folder and reference CSV from the same experiment. Press
**Enter** at the settings prompt to use defaults and at the saved model
prompt to fit a new curve. The program archives copies of the inputs.
For older two-run datasets only, `python calibrate_from_csv.py --combined PATH`
expects `old/`, `new/` and `roles.json` under PATH. The supplied final data
uses the standard prompts instead.

### Review the windows

Check the trimmed durations, reference means and standard deviations,
signed deflections, angle standard deviations and valid frame percentages.
Enter a window ID to switch an accepted CAL window to VAL or vice versa.
The table refreshes after each change. Enter the same ID again to undo.
Zero and excluded windows stay fixed. Press **Enter** to finish review.

For example, if ID 2 is cal_4 and ID 5 is val_3, entering **2**, then **5**,
then **Enter** uses the 3 m/s measurement for fitting and checks the 4 m/s
measurement against the curve. Names remain unchanged. Use the role column
to identify the final assignment. The original windows.csv stays intact.
Treat validation after retrospective changes as exploratory. Use a fresh
validation run for an independent accuracy check.

Short CAL and VAL windows or angle standard deviation above 2.5° produce
warnings and remain included if the other checks pass. Reference speed
variation above the larger of 0.1 m/s and 5% of the absolute mean also
produces a warning. Defaults require at least 30 valid frames, 90% validity
and gaps no larger than one second. Zero still requires angle standard
deviation at most 1° and mean reference speed within ±1 m/s.

### How the curve is fitted

Each usable window contributes a mean reference speed and a mean angle.
Subtracting the resting angle gives deflection. Repeated levels within
0.10 m/s are pooled subject to angle consistency checks. The fit requires
at least three distinct positive speeds and a strictly monotonic relationship.
Between neighbouring points the program interpolates **squared speed**:

```text
f = (angle - angle_i) / (angle_next - angle_i)
speed = sqrt((1 - f) * speed_i² + f * speed_next²)
```

Here `angle` denotes zero-referenced deflection in degrees. CAL points
define the fitted segments. VAL points measure prediction error.

### Inspect and activate

Review **review.txt** for final assignments, warnings, exclusions and errors.
The analysis folder also contains windows_summary.csv, timeline.svg and,
after successful fitting, thick_calibration.svg and calibration.json.
Only validation points with both speed and deflection inside measured
coverage contribute to RMSE, bias and maximum absolute error. Predictions
on the dashed segment from rest are listed separately as low-speed estimates.
Above the final measured angle, the report lists extrapolated predictions
and errors separately from the measured statistics.
Signed error equals prediction minus reference. The percentage is absolute.

At the activation prompt use **Y** to replace the active model or **N** to
keep it unchanged. Both choices preserve the analysis. Lowercase works too.
Blank or invalid answers repeat the question. A curve without usable
measured-range validation remains available for testing.

The active model contains one thick plate curve. If rerunning `sensor_setup.py`
changes the plate calibration ID while the physical assembly stays the same, rerun
`calibrate_from_csv.py` with the original camera run and reference CSV. When
you type **Y**, the fitter compares the recorded and current marker geometry
using the orange-to-red span as the scale. It accepts changes of up to 50% in
green-to-pivot distance and changes of up to 25% in the orange and green marker
areas after normalizing by that span. The red marker supplies the reference
direction. The active curve then uses the new profile. Check
the zero in `wind_sensor.py` with the fan off before taking readings. A
substantially changed camera viewpoint or physical assembly needs a new
calibration run.

To check an existing calibration, make a new recording with only `val NAME`
windows. In `calibrate_from_csv.py`, enter the saved calibration JSON at the
validation-only prompt. The report uses the archived curves and leaves the active
calibration file untouched.

## Reproduce the final calibration

The repository includes the paired camera and VDAS inputs in
`sensor_runs/Final_Cal_Data/`. They are already combined. Use the normal
single-recording prompts. No Pi camera or serial connection is needed to
fit and inspect the model. A compatible setup is needed for live use.

```bash
python calibrate_from_csv.py
```

| Prompt | Response |
| --- | --- |
| Camera run folder | `sensor_runs/Final_Cal_Data/camera` |
| Reference CSV | `sensor_runs/Final_Cal_Data/reference.csv` |
| Analysis settings JSON | **Enter** |
| Saved calibration JSON for validation only | **Enter** |
| Review window assignments | **Enter** to keep the archived roles |
| Activate this calibration? | **N** to review only. **Y** to replace the active curve for a compatible setup |

The program writes a new `analysis_.../` directory under the camera run.
Both activation choices retain the report. Back up an existing active model
if you want to restore it later. Do not use `Manipulated_Data_TEST` as
measured calibration data.

### Expected results with the archived roles

Five positive-speed windows from 17 December define the curve. The fan-off
baseline is approximately 90.561°. The table shows rounded means.

| Deflection (°) | VDAS (m/s) |
| ---: | ---: |
| 3.133 | 2.578 |
| 10.990 | 3.067 |
| 18.453 | 4.095 |
| 58.531 | 8.749 |
| 65.463 | 10.200 |

Of nine validation windows, seven are inside both measured ranges.
The expected **window RMSE is 0.509 m/s**, bias is +0.330 m/s and maximum
absolute error is 0.992 m/s. One earlier reading is below the reference
speed range and one exceeds the measured deflection range.

The demonstration used a different calculation. Its RMSE of **0.400 m/s**
used 362 time-aligned pairs with VDAS at least 2 m/s. That filter belongs
to the demonstration analysis only. It does not limit live readings or
change Stage 4 window scoring. The **0.561 m/s** sent over serial is the
[estimated uncertainty](#send-live-readings-to-the-wind-tunnel-logger).

## 5. Measure wind speed

```bash
python wind_sensor.py
```

### Camera and zero

Start with saved controls. Press **Enter** once they settle, or use **A** for
automatic exposure and white balance, wait for the image to settle, press
**L** to lock and then **Enter**. An alignment failure offers Enter to
retry, B for camera controls or Q to quit. The run snapshot includes the
locked camera controls. The original setup and activated curve stay unchanged.

**Run-only colour controls** start from sensor_setup.json. Select **1** green,
**2** orange or **3** red. Tune HSV limits, minimum area, cleanup and gap
closing while watching the selected mask and all candidate boxes. The
minimum area filter applies to contours. Use **[** and **]** for ten-pixel area
steps or **-** and **+** for single steps. **R** restores only the selected
colour. Press **Enter** to use the current settings. They survive retries,
including **B**, and apply to alignment, green tracking and manual zero
checks. Colour edits are never saved, even to the run snapshot. The next
session starts from the saved setup.

In **wind_sensor.py**, select a colour and press **C**. Click inside the tape
in the camera preview. **Enter** applies the suggested HSV limits and
**Esc** cancels sampling. Check the mask, then press **Enter** again when
the camera is locked and ready.

Orange and red are detected again at startup. A stable reference whose
area differs by over 25% from the saved area after scaling produces a
warning in wind_sensor.py. Missing, ambiguous or unstable references still
block alignment. Colour edits alone do not require a new resting zero.

Orange and red are aligned once, then only green is tracked. Restart after
moving the camera or pillar. If the setup lacks matching zero evidence,
stop the airflow, wait for the plate to settle and press **Z** in the preview.
This also works mid-run. A two-second check needs at least 10 valid frames,
90% validity and angular SD at most 1°. Pressing **Z** sets the resting angle
for this run only. Offsets over 5° from calibration trigger a warning.
Offset alone never blocks a live zero. Startup still applies
the 5° limit to saved evidence. A failed or cancelled check suspends speed until a new
check passes. With SHOW_PREVIEW disabled, saved controls and automatic
alignment still apply. Use the preview to obtain a required zero.

### Live readings and recording

For a positive-deflection curve, nonpositive deflection gives zero. The
segment from rest to the first measured point is estimated. Beyond the
high-speed endpoint, the last segment of squared speed versus deflection
continues beyond the measured range. The preview and readings.csv mark
these values as extrapolated. The terminal warns on entry. Serial continues
at the usual 200 Hz target with the same two numeric fields and no clipping
at 10 m/s. Accuracy beyond the fitted range is unverified. The historical
0–10 range in setup and model metadata remains for compatibility. Update
both the fitting and live software before loading models fitted above 10 m/s.

Press **Q**, close the preview or press **Ctrl+C** to stop. Each new
measurement folder contains setup.json, calibration.json, readings.csv
and performance.json. The latter tracks camera rate, detection counts,
measurement states, estimated skipped frames, processing and age
percentiles, tracking gaps and serial statistics. Camera throughput
excludes deliberate zero checks. Serial effective Hz includes waiting
time, including startup and deliberate pauses. Held writes include
repeated values when the interpolation buffer runs out of newer samples.

## Send live readings to the Wind Tunnel Logger

Connect the GPIO UART using the course serial cable and select the
corresponding COM port in Wind Tunnel Logger. The sender targets 200 lines/s
on `/dev/ttyAMA0` at 115200 baud, 8N1. For example, `5.123,0.561` reports
5.123 m/s with a fixed standard uncertainty of 0.561 m/s.
Each line is `speed,uncertainty` in m/s with three decimals. The uncertainty
is the sample standard deviation of 826 camera-minus-VDAS
errors from the 17 December green curve replay, using the 200 ms delay
and 2–10 m/s reference readings outside trimmed calibration and zero
intervals. New performance.json files record it as `uncertainty_m_s`.
Reassess this constant if the curve, delay or physical setup changes. Use Logger 1.1.0 or newer.

Linear interpolation uses exposure timestamps mapped to monotonic time
on the Pi. The configured delay is 200 ms. A zero delay selects
repeat-latest mode. The logger timestamps arrivals, so consider delay
when comparing transitions. Check the logger's received rate independently
of local writes. A 200 Hz stream contains interpolated and sometimes held
values. It does not represent 200 independent camera observations per second.

If the green marker disappears, the sender repeats the last valid speed
while rejected frames keep arriving. After 250 ms the preview warns about
stale speed. No marker means blank camera speed in the CSV. Recovery
restarts interpolation with fresh observations. No initial valid speed
means no transmission. Zero checks clear the buffer. A stalled camera
expires normal interpolated output after 300 ms without a result, or
held and repeat-latest output after one second without a result. Serial
failure leaves camera recording available.

The serial line has no status field. Use `readings.csv` and `performance.json`
to inspect camera measurements, tracking gaps and extrapolation.
Fitting a new curve does not update `SERIAL_UNCERTAINTY_M_S` automatically.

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

Paths below are relative to the directory containing the seven programs.

| Location | Contents |
| --- | --- |
| `colour_settings.json` | Permanent settings from colour tuning |
| `colour_snapshots/` | Optional colour diagnostics |
| `sensor_setup.json` | Saved camera, colour and geometry settings |
| `calibration.json` | Activated speed curve |
| `sensor_runs/` | Recordings, analyses and measurement logs |

The three active JSON files and colour snapshots are local and ignored by
Git. Keep them when deploying an existing assembly. Copying only the Python
code to a new Pi will not transfer those settings. Existing version 3 runs
remain readable. Keep their reference CSVs with the recordings.

### Compatibility and physical dimensions

The team describes the final paddle as 60 × 60 × 6 mm. The archived
setup and `wind/assembly.py` still encode `thick_plate_mm = [70, 60, 3]`.
This field contributes to setup identity. The empirical speed calculation
uses the measured curve. Verify the physical paddle before reusing a
calibration and avoid hand-editing identity fields in archived JSON.
The legacy names `thick` and `yellow` mean the single moving paddle and
orange hinge marker respectively.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Python cannot import `wind` | Copy the complete `Part-2/` folder, including `wind/__init__.py`. Launch a top-level program. |
| Alignment fails | Make orange and red fully visible. Use **B** to revisit the controls. |
| Speed is blank despite an angle | Check the zero status. With the fan off, press **Z** when required. |
| A speed is held | Check the green mask and visibility. The camera CSV preserves missing readings. |
| Camera frame period mismatch | Restore the environment variables used during tuning, or retune and repeat setup in the intended mode. |
| Green tape is missed | Check the mask, minimum contour area, crop clearance and lighting throughout the swing. |
| Enter does not continue | Finish sampling with Enter or Esc. Lock with L and wait for the camera to settle. |
| Model incompatible after setup | Check the assembly and repeat Stage 4 activation with the original camera recording and VDAS file. |
| Serial port unavailable | Check the UART device, permissions and cable. Close any other sender before running the serial test. |
| Logger shows the uncertainty as speed | Verify that the logger supports the two-column format. |

## Shared code

The `wind/` package contains the implementation behind the commands.
The package modules are imported by the programs and do not need to be run directly.

| Task | Modules in `wind/` |
| --- | --- |
| Camera and startup alignment | `camera_config`, `startup` |
| Colour controls, masks and storage | `colour_controls`, `colour_processing`, `marker_profiles` |
| Geometry, assembly identity and detection | `geometry`, `assembly`, `tracking`, `bounding_marker`, `rectangular_marker` |
| Observation stream and drawing | `sensor_runtime`, `preview` |
| Record calibration windows | `calibration_recording`, `calibration_preview`, `calibration_timing` |
| Analyse, fit and report | `window_analysis`, `calibration_stats`, `plate_calibration`, `calibration_review`, `calibration_report` |
| Performance and output | `live_performance`, `sensor_serial` |
| Paths, file formats and fingerprints | `sensor_config`, `sensor_io` |

## Development checks

Run the tests from the same directory as the programs. The tests use camera
and serial doubles, so they also run on a development computer.

```bash
cd ~/Wind-Speed-Sensor/Part-2
python3 -B -m unittest discover -s tests -q
python3 -m compileall -q wind *.py
```

## On-device checks

- Inspect the masks with the paddle at rest and through the full swing.
  Check the pivot position and make sure the crop leaves clearance.
- Test zero with airflow off. Compare several known speeds against VDAS,
  including a return to rest. A zero correction cannot fix perspective
  distortion or a change in the paddle's mechanical response.
- Verify the serial test on the laptop. During a real run, compare the
  received rate with the Pi performance log and check for held readings.
- Preserve the camera run, matching VDAS export, selected roles and
  calibration report together. Record temporary HSV edits separately
  if you need to reproduce the exact live masks.
