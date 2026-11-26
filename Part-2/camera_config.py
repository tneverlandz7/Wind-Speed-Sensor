"""Shared HQ Camera configuration for capture and colour-isolation tests."""

FRAME_SIZE = (1332, 990)
SENSOR_MODE = {"output_size": FRAME_SIZE, "bit_depth": 10}
TARGET_FPS = 120
FRAME_DURATION_US = int(1_000_000 / TARGET_FPS)


def configure_camera(camera):
    # sensor_modes must be read before configure(): querying it changes the mode.
    modes = camera.sensor_modes
    print('Camera properties:', getattr(camera, 'camera_properties', {}))
    print('Sensor modes:')
    for mode in modes:
        print(f"  {mode['size']}  {mode['bit_depth']} bits  up to {mode['fps']:.1f} fps")
    if not any(tuple(m['size']) == FRAME_SIZE and m['bit_depth'] == 10
               and m['fps'] >= 119 for m in modes):
        raise RuntimeError('Camera does not advertise the required 1332x990 10-bit 120 fps mode.')
    camera.configure(camera.create_video_configuration(
        main={'size': FRAME_SIZE, 'format': 'RGB888'},
        sensor=dict(SENSOR_MODE),
        controls={'FrameDurationLimits': (FRAME_DURATION_US, FRAME_DURATION_US)},
    ))
    selected = camera.camera_configuration()['sensor']
    print('Sensor mode in use:', selected)
    if tuple(selected['output_size']) != FRAME_SIZE or selected['bit_depth'] != 10:
        raise RuntimeError(f'Requested {SENSOR_MODE}, but selected {selected}.')


def capture_frame(camera):
    """Copy the BGR array and get metadata from one request, releasing its buffer."""
    request = camera.capture_request()
    try:
        # make_array returns a copy, safe to use after request.release().
        return request.make_array('main'), request.get_metadata()
    finally:
        request.release()
