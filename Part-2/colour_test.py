"""Live marker-colour tuning. Run on the Pi desktop: python colour_test.py.

q: quit, s: save HSV tuning, p: snapshot, l: freeze current automatic controls, a: auto.
No video is recorded. Defaults start at green; use the HSV sliders for your tape.
"""

from dataclasses import dataclass
from pathlib import Path
import time

from sensor_io import UnsupportedFormatError

import cv2
import numpy as np

from camera_config import frame_duration_us, capture_frame, configure_camera, lock_current_controls
from colour_processing import MAX_CLOSE_GAP, ColourSettings, analyse_colour, overlay_candidates
from marker_profiles import DISPLAY_COLOURS, MarkerProfiles, ROLES, load_marker_profiles, save_marker_profiles, save_diagnostics

ROOT = Path(__file__).resolve().parent
PREVIEW = 'Original | HSV mask | Candidates'
CONTROLS = 'Colour controls'
PREVIEW_FPS = 30
SLIDERS = [('H low', 179), ('S low', 255), ('V low', 255),
           ('H high', 179), ('S high', 255), ('V high', 255),
           ('Min area', 100000), ('Cleanup', 1), ('Gap close', MAX_CLOSE_GAP),
           ('Exposure us', frame_duration_us()), ('Gain x10', 160)]


@dataclass
class FrameStats:
    started: float
    received_start: int
    processed: int = 0
    one_candidate: int = 0
    skipped: int = 0
    processing_seconds: float = 0
    last_timestamp: int = None

    def add(self, metadata, status, processing_seconds):
        timestamp = metadata['SensorTimestamp']
        if self.last_timestamp is not None:
            period_ns = metadata['FrameDuration'] * 1000
            self.skipped += max(0, round((timestamp - self.last_timestamp) / period_ns) - 1)
        self.last_timestamp = timestamp
        self.processed += 1
        self.one_candidate += status == 'one candidate'
        self.processing_seconds += processing_seconds

    def report(self, now, received):
        elapsed = max(now - self.started, 1e-9)
        return (f'Received: {(received - self.received_start) / elapsed:.1f} fps  '
                f'Processed: {self.processed / elapsed:.1f} fps  Skipped: {self.skipped}  '
                f'One candidate: {self.one_candidate / max(self.processed, 1):.0%}  '
                f'Mask: {1000 * self.processing_seconds / max(self.processed, 1):.1f} ms')


def build_preview(frame, result, status, panel_width=444):
    height = max(1, round(frame.shape[0] * panel_width / frame.shape[1]))
    size = (panel_width, height)
    original = cv2.resize(frame, size, interpolation=cv2.INTER_AREA)
    mask = cv2.resize(result.mask, size, interpolation=cv2.INTER_NEAREST)
    mask = cv2.cvtColor(mask, cv2.COLOR_GRAY2BGR)
    overlay = cv2.resize(overlay_candidates(frame, result), size, interpolation=cv2.INTER_AREA)
    image_row = np.hstack((original, mask, overlay))
    heading = np.zeros((32, image_row.shape[1], 3), np.uint8)
    footer = np.zeros_like(heading)
    candidate_label = f'{result.status} | groups {len(result.tentative_groups)}'
    for index, label in enumerate(('Original', 'HSV mask', candidate_label)):
        cv2.putText(heading, label, (index * panel_width + 8, 23),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1)
    cv2.putText(footer, status, (8, 23), cv2.FONT_HERSHEY_SIMPLEX, 0.43,
                (255, 255, 255), 1)
    return np.vstack((heading, image_row, footer))


def _create_controls(ui, settings):
    ui.namedWindow(CONTROLS, cv2.WINDOW_NORMAL)
    initial = (*settings.lower, *settings.upper, settings.min_area, int(settings.cleanup),
               settings.close_gap, 1000, 10)
    for (name, maximum), value in zip(SLIDERS, initial):
        ui.createTrackbar(name, CONTROLS, value, maximum, lambda value: None)
    ui.namedWindow(PREVIEW, cv2.WINDOW_AUTOSIZE)


def _read_controls(ui):
    values = [ui.getTrackbarPos(name, CONTROLS) for name, _ in SLIDERS]
    settings = ColourSettings(tuple(values[:3]), tuple(values[3:6]),
                              max(1, values[6]), bool(values[7]), close_gap=values[8])
    # Zero slider positions are clamped to supported settings for manual operation.
    return settings, max(1, values[9]), max(1.0, values[10] / 10)


def _show_role_sliders(ui, settings):
    values = (*settings.lower, *settings.upper, settings.min_area, int(settings.cleanup), settings.close_gap)
    for (name, _), value in zip(SLIDERS, values):
        ui.setTrackbarPos(name, CONTROLS, value)


def run_colour_test(camera, settings_path, snapshots_dir, ui=cv2, clock=time.monotonic):
    settings_path = Path(settings_path)
    try:
        profiles = load_marker_profiles(settings_path)
    except FileNotFoundError:
        profiles = MarkerProfiles()
    except UnsupportedFormatError as error:
        if type(error.version) is not int or error.version not in (1, 2):
            raise
        print('Previous tuning format. Starting with fresh defaults for the green thick plate. Press s to replace the old tuning.')
        profiles = MarkerProfiles()
    active = 'green'
    settings = profiles.green
    locked = False
    last_manual = None
    controls_settle_until = 0
    started = False
    total_skipped = 0
    try:
        _create_controls(ui, settings)
        camera.start()
        started = True
        stats = FrameStats(clock(), camera.frames)
        next_display = 0
        performance = 'Waiting for first performance report'
        print('Wait for exposure/white balance to settle, then tune HSV. H low > high wraps red.')
        print('1 green/thick | 2 orange/pivot | 3 red/reference')
        print('q quit | s save ALL roles | p snapshots | l freeze actual controls | a auto')
        while True:
            frame, metadata = capture_frame(camera)
            now = clock()
            show = now >= next_display
            if show:
                settings, exposure, gain = _read_controls(ui)
                setattr(profiles, active, settings)
                manual = (exposure, gain)
                if locked and manual != last_manual:
                    updates = {}
                    if exposure != last_manual[0]:
                        updates['ExposureTime'] = exposure
                    if gain != last_manual[1]:
                        updates['AnalogueGain'] = gain
                    camera.set_controls(updates)
                    last_manual = manual
                    controls_settle_until = now + 1
            before = clock()
            result = analyse_colour(frame, settings)
            stats.add(metadata, result.status, clock() - before)
            if now - stats.started >= 1:
                received = camera.frames
                performance = stats.report(now, received)
                print(performance)
                total_skipped += stats.skipped
                # Keep timestamp continuity across reporting intervals.
                stats = FrameStats(now, received, last_timestamp=stats.last_timestamp)
            if not show:
                continue
            next_display = now + 1 / PREVIEW_FPS
            mode = 'LOCKED' if locked else 'AUTO'
            actual_exposure = metadata.get('ExposureTime', '?')
            actual_gain = metadata.get('AnalogueGain', '?')
            colour = DISPLAY_COLOURS[active]
            ui.imshow(PREVIEW, build_preview(frame, result,
                      f'{colour.upper()} colour candidates | {mode} Exposure {actual_exposure} us Gain {actual_gain} | {performance}'))
            key = ui.waitKey(1) & 0xFF
            if key == ord('q'):
                break
            # -1 means unsupported on some backends; keep q/Ctrl+C available.
            if ui.getWindowProperty(PREVIEW, cv2.WND_PROP_VISIBLE) == 0:
                break
            if ui.getWindowProperty(CONTROLS, cv2.WND_PROP_VISIBLE) == 0:
                break
            if key in tuple(map(ord, '123')):
                active = ROLES[key - ord('1')]
                settings = profiles.roles[active]
                _show_role_sliders(ui, settings)
                print(f'Tuning {DISPLAY_COLOURS[active]}: colour candidates only; templates are learned during setup.')
            elif key == ord('l'):
                try:
                    controls = lock_current_controls(camera, metadata)
                except ValueError as error:
                    print(error)
                    continue
                # Align sliders to the frozen settings. Gain has only 0.1x resolution;
                # remember its displayed value so rounding does not change the camera.
                ui.setTrackbarPos('Exposure us', CONTROLS, controls['ExposureTime'])
                ui.setTrackbarPos('Gain x10', CONTROLS,
                                  min(160, max(10, round(controls['AnalogueGain'] * 10))))
                _, displayed_exposure, displayed_gain = _read_controls(ui)
                locked, last_manual = True, (displayed_exposure, displayed_gain)
                controls_settle_until = now + 1
                print('Frozen current exposure, gain and white balance. Moving sliders now makes manual changes.')
            elif key == ord('a'):
                camera.set_controls({'AeEnable': True, 'AwbEnable': True})
                locked = False
                print('Automatic exposure and white balance restored.')
            elif key in (ord('s'), ord('p')):
                try:
                    if key == ord('s'):
                        if locked and now < controls_settle_until:
                            print('Camera controls are settling; wait one second and press s again.')
                            continue
                        save_marker_profiles(settings_path, profiles, metadata, locked)
                        print(f'Saved tuning: {settings_path}')
                    else:
                        destination = save_diagnostics(snapshots_dir, frame, profiles, active, metadata, locked)
                        print(f'Saved snapshot: {destination}')
                except (OSError, ValueError, cv2.error) as error:
                    print(f'Could not save: {error}')
    except KeyboardInterrupt:
        print('\nColour test stopped.')
    finally:
        try:
            if started:
                camera.stop()
        finally:
            ui.destroyAllWindows()
        if 'stats' in locals():
            print(f'Estimated skipped frames: {total_skipped + stats.skipped}')


def main():
    # Picamera2 is only available on the Pi; processing tests run on a laptop.
    from picamera2 import Picamera2

    with Picamera2() as camera:
        configure_camera(camera)
        run_colour_test(camera, ROOT / 'colour_settings.json', ROOT / 'colour_snapshots')


if __name__ == '__main__':
    main()
