"""HQ Camera capture test. Run on the Pi desktop: python camera_test.py

Requires apt packages python3-picamera2 and python3-opencv.
Use a virtual environment created with --system-site-packages.
Based on COMP0219 Week 6 tutorial 3.1_high_fps_low_res.py.
"""

import time

import cv2
from picamera2 import Picamera2

# Use these same capture settings in the detection code.
FRAME_SIZE = (1332, 990)
SENSOR_MODE = {"output_size": FRAME_SIZE, "bit_depth": 10}
TARGET_FPS = 120
FRAME_DURATION_US = int(1_000_000 / TARGET_FPS)
SHOW_EVERY = 4  # Capture every frame; display every fourth at half size.

with Picamera2() as camera:
    print("Camera properties:", camera.camera_properties)
    # Read modes before configure(): querying them changes the configuration.
    modes = camera.sensor_modes
    print("Sensor modes:")
    for mode in modes:
        print(f"  {mode['size']}  {mode['bit_depth']} bits  up to {mode['fps']:.1f} fps")

    if not any(mode["size"] == FRAME_SIZE and mode["bit_depth"] == 10
               and mode["fps"] >= 119 for mode in modes):
        raise RuntimeError("Camera does not advertise the required 1332x990 10-bit 120 fps mode.")

    config = camera.create_video_configuration(
        main={"size": FRAME_SIZE, "format": "RGB888"},
        sensor=SENSOR_MODE,
        controls={"FrameDurationLimits": (FRAME_DURATION_US, FRAME_DURATION_US)},
    )
    camera.configure(config)
    selected = camera.camera_configuration()["sensor"]
    print("Sensor mode in use:", selected)
    if any(selected[key] != value for key, value in SENSOR_MODE.items()):
        raise RuntimeError(f"Requested {SENSOR_MODE}, but selected {selected}.")
    camera.start()
    total_skipped = 0
    try:
        time.sleep(0.5)
        display_size = (FRAME_SIZE[0] // 2, FRAME_SIZE[1] // 2)
        # Create the window before measuring: opening it can delay capture.
        frame = camera.capture_array("main")
        cv2.imshow("Camera test", cv2.resize(frame, display_size))
        cv2.waitKey(1)
        print("Click the video window and press q to quit, or use Ctrl+C.")
        started = time.perf_counter()
        received_start = camera.frames
        captured = skipped = frame_count = 0
        last_timestamp = None
        while True:
            # Capture the image and metadata together. RGB888 uses BGR order.
            request = camera.capture_request()
            try:
                frame = request.make_array("main")
                metadata = request.get_metadata()
            finally:
                request.release()

            timestamp = metadata["SensorTimestamp"]
            period_ns = metadata["FrameDuration"] * 1000
            if last_timestamp is not None:
                missed = max(0, round((timestamp - last_timestamp) / period_ns) - 1)
                skipped += missed
                total_skipped += missed
            last_timestamp = timestamp
            captured += 1
            frame_count += 1
            # Detection will process the full-resolution `frame` here.

            elapsed = time.perf_counter() - started
            if elapsed >= 1:
                print(
                    f"Camera set to: {1_000_000 / metadata['FrameDuration']:.1f} fps  "
                    f"Received: {(camera.frames - received_start) / elapsed:.1f} fps  "
                    f"Captured: {captured / elapsed:.1f} fps  Skipped: {skipped}"
                )
                started = time.perf_counter()
                received_start = camera.frames
                captured = skipped = 0

            if frame_count % SHOW_EVERY == 0:
                cv2.imshow("Camera test", cv2.resize(frame, display_size))
                if cv2.waitKey(1) & 0xFF == ord("q"):
                    break
                if cv2.getWindowProperty("Camera test", cv2.WND_PROP_VISIBLE) < 1:
                    break
    except KeyboardInterrupt:
        print("\nCamera test stopped.")
    finally:
        camera.stop()
        cv2.destroyAllWindows()
        print(f"Estimated skipped frames during measurement: {total_skipped}")
