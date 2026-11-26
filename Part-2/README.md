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
