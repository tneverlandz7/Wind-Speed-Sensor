"""HQ Camera capture test. Run on the Pi desktop: python camera_test.py

Requires apt packages python3-picamera2 and python3-opencv.
Use a virtual environment created with --system-site-packages.
Based on COMP0219 Week 6 tutorial 3.1_high_fps_low_res.py.
"""

import time

import cv2
from picamera2 import Picamera2

from wind.camera_config import FRAME_SIZE, capture_frame, configure_camera

SHOW_EVERY = 4  # Capture every frame; display every fourth at half size.

with Picamera2() as camera:
    configure_camera(camera)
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
            frame, metadata = capture_frame(camera)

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
                if cv2.getWindowProperty("Camera test", cv2.WND_PROP_VISIBLE) == 0:
                    break
    except KeyboardInterrupt:
        print("\nCamera test stopped.")
    finally:
        camera.stop()
        cv2.destroyAllWindows()
        print(f"Estimated skipped frames during measurement: {total_skipped}")
