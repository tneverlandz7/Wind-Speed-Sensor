# Part 2 — two-plate camera wind sensor

Part 2 tracks rectangular colour markers on two acrylic plates that swing beside
each other around overlapping hinges. The thin plate is green (70 × 60 × 1.5 mm)
and is intended for the lower wind speeds. The thick plate is blue (70 × 60 × 3 mm)
and is intended for higher speeds. Those speed ranges are selected from measured
reference-sensor data during calibration; they are not inferred from colour or
from the tunnel fan setting.

The detector finds an orange marker at the projected shared hinge, a fixed red
backplate marker, and each enabled moving plate marker. It measures both plates
independently. A hidden, uncertain, disabled or out-of-calibration plate has no
speed value; the other plate can still report. A missing fixed reference invalidates
both plate measurements.

## Programs

| File | Purpose |
| --- | --- |
| `camera_test.py` | Check the camera and view its live image. |
| `colour_test.py` | Tune the green, blue, orange and red colour profiles. |
| `sensor_setup.py` | Learn marker shapes, choose the processing crop, and verify the shared reference and each enabled plate. |
| `calibrate.py` | Record timestamped camera observations and mark zero, calibration and validation windows. |
| `calibrate_from_csv.py` | Import the reference sensor CSV, route windows by their measured mean speeds, fit and validate the plate curves, and optionally activate them. |
| `wind_sensor.py` | Measure each enabled plate using its own calibration curve and save a CSV log. |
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

## 1. Tune all four colours

With the intended lighting and camera position, run:

```bash
python colour_test.py
```

Switch through the four roles with **1** green thin plate, **2** blue thick plate,
**3** orange shared pivot and **4** red fixed reference. Tune each colour so the
intended marker is visible in its mask and competing scene colours are mostly
black. For the two plate colours, tune against the actual tape/marker attached
to each plate. Save with **s**; the settings are written to
`colour_settings.json`. Magenta outlines show raw colour fragments and cyan
boxes show tentative groups. The tuner labels these as colour candidates.
The group count tracks clusters of nearby fragments in the raw mask. It can
change while the processed mask continues to show one candidate. Check that
the green outline stays on the intended marker and its centre stays steady.

If switching from yellow tape with existing saved tuning, press **3** and start
with **H low 11** and **H high 24**. Adjust the sliders until only the orange pivot
is picked up, then press **s**. Check key **4** to verify the red mask excludes the
orange pivot. Rerun setup, then recalibrate because the shared tuning is part of
the saved calibration identity. Existing JSON and CSV files use `yellow` for the
pivot field name.

The saved tuning includes the camera exposure, analogue gain and white-balance
gains read from the camera. Setup reuses these values. If you want to lock the
current automatic camera settings in `colour_test.py`, press **l** in the video
window. **a** restores automatic exposure and white balance. HSV edits apply
immediately; saving persists them for the next program run.

**Gap close** has a range of **0–12** and is saved per colour. Increase it
while the marker is at the clear support edge until nearby fragments form one
green candidate box that follows the marker. Use the lowest setting that
closes the seam without including other objects. The raw colour mask is kept
for the geometry checks.

## 2. Create or repeat the sensor setup

```bash
python sensor_setup.py
```

The terminal asks whether to enable thin and thick tracking, which speed
separates their ranges, and which plate owns a reading exactly at that speed.
Enter both choices on first setup. **4 m/s** is a trial crossover to evaluate
in the tunnel. The settings are stored in
`sensor_setup.json` and can be edited there under `calibration_ranges` and
`enabled` (keep at least one plate enabled). To track only thin, for example,
set `enabled.thin` to `true` and `enabled.thick` to `false`.

Setup requires a stable, locked camera image. It then:

1. Checks the full frame for a complete, unambiguous orange pivot and red reference
   over two seconds. Keep them unobstructed and at least 50 native pixels apart.
   The check requires at least 30 stable frames and 75% of the sampled frames
   to pass.
2. Lets you select whether cropping is enabled. If enabled, draw a fixed crop
   containing the orange pivot, red reference and the complete movement of
   both plate markers, with margin. Cropping only limits where pixels are
   processed; it does not move to follow the plate or reconstruct a marker
   cut off by the crop.
3. Asks you to hold each enabled marker fully visible for two seconds so it
   can learn the rectangle's apparent shape. Each capture requires at least
   30 stable frames and a 75% pass rate. The 10 × 5 mm marker
   dimensions in the setup are placeholders; image geometry is learned from
   these full views.
4. Asks you to confirm that both hinges overlap at the same projected pivot
   from the side. Then it shows the live detector while you move each enabled
   plate through its sweep. Press **g** at each end of the thin plate's sweep
   and **b** at each end of the thick plate's sweep. Move slowly and expose
   the marker through the middle as well. Press **f** to confirm the sweep.
   Press
   **s** only after each marker is verified and the sweep is confirmed; **q** cancels.

Setup reuses learned geometry when camera controls and fixed-reference tuning
match. Changing the settings for one moving marker asks you to relearn that
marker's template. You can also explicitly ask setup to relearn a template.
Changing shared camera controls or fixed-reference tuning requires redoing both
enabled templates. If you enable a plate whose template has never been learned,
rerun setup so that plate can start reporting.

The image view draws colour matches in magenta, the accepted plate marker and
its hinge line in green/blue, the shared pivot in orange, the fixed reference
in red, a white line between the fixed markers, and the crop boundary.
An amber box identifies a reconstructed rectangle. A repaired narrow seam uses the direct full
rectangle measurement. If one plate partly covers the other, the detector
tries to reconstruct a full rectangle only when the visible edge evidence
identifies one centre and angle. Ambiguous fragments give no measurement.
The fit ranks candidates by how much of the observed marker lies inside the
rectangle, how close the visible edges are, and how much of the outer boundary
is supported. It skips the reading when competing fits disagree.
A one-pixel image error can exceed one degree when the marker is closer than
about 58 native pixels to the pivot. Tracking rejects detections at those
radii. Increase the projected radius by moving the marker or adjusting the
camera framing.

The `enabled` JSON setting controls tracking; it does not mean the other plate
has been physically removed. During calibration, only the plate assigned to a
window’s measured speed range contributes to that curve. Each plate still
needs its own zero window and calibration points before its speed is available.

## 3. Record camera data and mark windows

Start saving the reference wind sensor’s CSV on the separate laptop. Copy that
CSV onto the Pi after the experiment. Run the camera recording on the Pi:

```bash
python calibrate.py
```

The Pi records timestamped camera detections continuously. In the **Pi
terminal**, mark intervals with commands; they do not go in the video window.
Use a unique name each time:

```text
beginzero thin zero_thin
end
beginzero thick zero_thick
end
begincal both thin_2ms
end
begincal both thin_3ms
end
begincal both thin_3p8ms
end
beginval both thin_validation
end
begincal both thick_5ms
end
begincal both thick_7ms
end
begincal both thick_9ms
end
beginval both thick_validation
end
stop
```

For each zero window, turn the tunnel off and wait for the plate to reach its
natural rest position before starting the window. Each plate has its own zero;
do not assume that a hidden marker is at zero. If necessary, move the other
plate enough to expose the marker while keeping the airflow off. Record zeros
only for enabled plates. For each
calibration or validation window, set the tunnel condition, wait for the
reference reading and sheet to settle, then type `begincal` or `beginval`. Keep the condition
steady for at least six seconds before you type `end`. Analysis trims half a
second from each end and requires five usable seconds. `stop` ends the camera recording. Pressing **q**
in the preview interrupts the recording and leaves completed data available;
unfinished windows are excluded.

`both` means the window may be routed to one plate later. It does not combine
the two plate angles. The offline analysis uses the reference CSV’s trimmed,
stable mean for the interval:

- Speeds below the configured crossover are assigned to thin.
- Speeds above the crossover are assigned to thick.
- A speed exactly on the crossover goes to `calibration_ranges.boundary_owner`.
- The plate selected by that rule alone can contribute; the other plate never
  substitutes when the selected marker is missing.

With the provisional 4 m/s split, thin needs three distinct accepted calibration
levels, including its accepted zero. A reading exactly at the crossover goes
to the plate selected during setup. Thick needs three nonzero levels in its range.
Each curve also needs its own zero and independent validation. A thick zero is
only its baseline; it does not create an artificial 0 m/s point on the thick
curve. The program reports each curve’s actual calibrated coverage and does
not extrapolate beyond it. The intended overall range is 0–10 m/s, but its
actual low-speed and high-speed performance must be established experimentally.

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
results, exclusions, a two-plate timeline and a candidate v2 calibration
bundle. Review the reported speed ranges, rejected windows, validation errors
and coverage. Type **yes** only if the mounted sensor matches and the held-out
validation is acceptable. Otherwise leave the candidate archived and adjust
the experiment or setup before analysing again.

The active model contains independent thin and thick curves. Updating one
curve preserves the other compatible curve. Changes to colour/marker geometry
or the selected speed-range policy require a new analysis; daily pixel
alignment changes preserve the physical plate calibration identities.

To check an existing calibration, make a new recording with only `beginval both NAME`
windows. In `calibrate_from_csv.py`, enter the saved calibration JSON at the
validation-only prompt. The report uses the archived curves and leaves the active
calibration file untouched.

## 5. Measure wind speed

```bash
python wind_sensor.py
```

The preview and CSV report each enabled plate’s reference angle, deflection
from its own zero, status and speed separately. The CSV also includes fit
source and quality metrics. A hidden or uncertain marker, a missing fixed reference, a disabled
plate, or an angle outside that plate’s learned calibration range produces a
blank speed for that plate. The other plate can remain valid. Press **q** in
the preview or **Ctrl+C** in the terminal to stop; the run is saved under
`sensor_runs/`.
An observation at the no-wind angle shows `no measurable deflection` and a
blank speed. The plate can sit at its rest angle in light airflow too.

After moving the camera, rerun setup. With airflow off, expose each enabled
plate at its natural rest position when prompted. A passing zero check lets
that plate reuse its curve. If the check fails or is skipped, the plate can
still log angles for calibration.
On the same alignment, changing only the other plate's tracking flag preserves
valid zero evidence. A newer accepted calibration zero can replace an earlier
failed check. Recheck both fixed references after changing camera position.

## Saved and generated files

`colour_settings.json`, `sensor_setup.json`, `calibration.json`, `sensor_runs/`
and colour diagnostic snapshots are local Pi data and are ignored by Git. Keep
the reference CSV and analysis folders with the experiment records. Do not
delete raw recordings when changing a crossover; they can be re-analysed under
a different explicit policy. Set the new policy in `sensor_setup.json` and
choose the current crossover at the offline fitting prompt.

For this rebuild, record calibration with the current two-plate CSV header.
Older captures with only `thin_angle_deg` and `thick_angle_deg` remain archived
and require a new recording for the current offline fitter.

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
3. Verify both natural rest positions with airflow off, including when one
   marker is behind the other. Repeat with each tracking flag disabled and
   after moving the camera. Check that the plate without a passing zero has
   blank speed values.
4. With both plates installed, compare fitted coverage, repeated sweeps and
   held-out reference speed errors near 4–5 m/s before choosing a crossover.
   Test the low-speed response and coverage separately before relying on an
   estimate below 2 m/s.
5. Record actual processed frames per second, dropped frames and the fractions
   of full, split, partial and missing detections on the Pi during a tunnel run.
