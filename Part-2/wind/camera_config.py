"""Shared HQ Camera configuration for capture and colour-isolation tests."""

import math
import os
from numbers import Real

FRAME_SIZE = (1332, 990)
SENSOR_MODE = {"output_size": FRAME_SIZE, "bit_depth": 10}
TARGET_FPS = 120
FRAME_DURATION_US = int(1_000_000 / TARGET_FPS)
FLICKER_50HZ = os.environ.get('WIND_SENSOR_FLICKER_50HZ') == '1'
FLICKER_EXPOSURE_US = 10_000
FLICKER_FRAME_DURATION_US = 12_500
LONG_EXPOSURE = os.environ.get('WIND_SENSOR_LONG_EXPOSURE') == '1'
LONG_EXPOSURE_FRAME_DURATION_US = 25_000
SUPPORTED_FRAME_DURATIONS_US = (
    FRAME_DURATION_US,
    FLICKER_FRAME_DURATION_US,
    LONG_EXPOSURE_FRAME_DURATION_US,
)


def frame_duration_us():
    if LONG_EXPOSURE:
        return LONG_EXPOSURE_FRAME_DURATION_US
    return FLICKER_FRAME_DURATION_US if FLICKER_50HZ else FRAME_DURATION_US


def require_frame_period(saved_period):
    if saved_period != frame_duration_us():
        raise ValueError(
            f'Saved camera frame period is {saved_period} us, but this run uses '
            f'{frame_duration_us()} us. Match WIND_SENSOR_FLICKER_50HZ and '
            'WIND_SENSOR_LONG_EXPOSURE to the saved '
            'setup, or save new colour tuning and rerun setup.'
        )


def configure_camera(camera):
    # sensor_modes must be read before configure(): querying it changes the mode.
    modes = camera.sensor_modes
    print('Camera properties:', getattr(camera, 'camera_properties', {}))
    print('Sensor modes:')
    for mode in modes:
        print(f"  {mode['size']}  {mode['bit_depth']} bits  up to {mode['fps']:.1f} fps")
    period = frame_duration_us()
    target_fps = round(1_000_000 / period)
    if not any(
        tuple(m['size']) == FRAME_SIZE and m['bit_depth'] == 10 and m['fps'] >= target_fps - 1
        for m in modes
    ):
        raise RuntimeError(f'Camera does not advertise a 1332x990 10-bit mode at {target_fps} fps.')
    camera.configure(
        camera.create_video_configuration(
            main={'size': FRAME_SIZE, 'format': 'RGB888'},
            sensor=dict(SENSOR_MODE),
            controls={'FrameDurationLimits': (period, period)},
        )
    )
    selected = camera.camera_configuration()['sensor']
    print('Sensor mode in use:', selected)
    if tuple(selected['output_size']) != FRAME_SIZE or selected['bit_depth'] != 10:
        raise RuntimeError(f'Requested {SENSOR_MODE}, but selected {selected}.')
    print(f'Target capture: {target_fps} fps ({period} us/frame)')
    if FLICKER_50HZ:
        available = camera.camera_controls
        if {'AeFlickerMode', 'AeFlickerPeriod'} <= available.keys():
            from libcamera import controls

            flicker_enum = getattr(controls, 'AeFlickerModeEnum', None)
            if flicker_enum is not None:
                camera.set_controls(
                    {'AeFlickerMode': flicker_enum.FlickerManual, 'AeFlickerPeriod': FLICKER_EXPOSURE_US}
                )
                print('50 Hz lighting trial: requested 10,000 us flicker avoidance in auto exposure.')
                return
        print('Automatic flicker control unavailable. You can try 10,000 us in the locked colour tuner.')


def capture_frame(camera):
    """Copy the BGR array and get metadata from one request, releasing its buffer."""
    request = camera.capture_request()
    try:
        # make_array returns a copy, safe to use after request.release().
        return request.make_array('main'), request.get_metadata()
    finally:
        request.release()


def camera_controls_from_metadata(metadata, *, max_frame_duration_us=None):
    """Extract the actual settings of a captured frame, never trial manual defaults."""
    if not isinstance(metadata, dict):
        raise ValueError('Camera metadata is unavailable; wait for the image to settle.')
    exposure = metadata.get('ExposureTime')
    gain = metadata.get('AnalogueGain')
    colours = metadata.get('ColourGains')
    if not isinstance(colours, (tuple, list)) or len(colours) != 2:
        raise ValueError('White-balance gains unavailable; wait and try again.')
    values = (exposure, gain, *colours)
    if any(
        isinstance(v, bool) or not isinstance(v, Real) or not math.isfinite(v) or v <= 0 for v in values
    ):
        raise ValueError('Exposure/gain metadata unavailable or invalid; wait and try again.')
    max_exposure = frame_duration_us() if max_frame_duration_us is None else max_frame_duration_us
    if int(exposure) != exposure or exposure > max_exposure or gain > 64 or max(colours) > 32:
        raise ValueError('Saved camera controls are outside the supported setup range.')
    return {
        'ExposureTime': int(exposure),
        'AnalogueGain': float(gain),
        'ColourGains': tuple(float(v) for v in colours),
    }


def lock_current_controls(camera, metadata):
    controls = camera_controls_from_metadata(metadata)
    camera.set_controls(dict(controls, AeEnable=False, AwbEnable=False))
    return controls
