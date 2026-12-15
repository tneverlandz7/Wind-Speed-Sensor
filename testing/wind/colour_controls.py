"""Shared controls for saved tuning and temporary startup adjustments."""

import math

import cv2
import numpy as np

from .camera_config import frame_duration_us
from .colour_processing import MAX_CLOSE_GAP, ColourSettings
from .marker_profiles import DISPLAY_COLOURS, ROLES

MASK_WINDOW = 'Run only | 1 Green  2 Orange  3 Red  R Restore'
HEADER = 32
MASK_SLIDERS = [
    ('H low', 179),
    ('S low', 255),
    ('V low', 255),
    ('H high', 179),
    ('S high', 255),
    ('V high', 255),
    ('Min area', 100000),
    ('Cleanup', 1),
    ('Gap close', MAX_CLOSE_GAP),
]


def bar(width, message, colour=(235, 235, 235)):
    strip = np.full((HEADER, width, 3), (34, 28, 23), np.uint8)
    cv2.putText(strip, message, (8, 22), cv2.FONT_HERSHEY_SIMPLEX, 0.5, colour, 1, cv2.LINE_AA)
    return strip


def camera_limits(camera):
    available = getattr(camera, 'camera_controls', {})
    emin, emax, *_ = available.get('ExposureTime', (1, frame_duration_us()))
    gmin, gmax, *_ = available.get('AnalogueGain', (1, 16))
    return (
        (max(1, math.ceil(emin)), min(frame_duration_us(), int(emax))),
        (max(10, math.ceil(10 * gmin)), min(160, int(10 * gmax))),
    )


def controls_applied(requested, metadata):
    # Camera line timing and gain steps can quantise the requested values.
    return (
        math.isclose(
            metadata.get('ExposureTime', 0), requested['ExposureTime'], abs_tol=30, rel_tol=0.01
        )
        and math.isclose(
            metadata.get('AnalogueGain', 0), requested['AnalogueGain'], abs_tol=0.1, rel_tol=0.05
        )
        and np.allclose(
            metadata.get('ColourGains', (0, 0)), requested['ColourGains'], atol=0.05, rtol=0.03
        )
    )


def resize_mask(mask, size):
    return cv2.resize(mask, size, interpolation=cv2.INTER_NEAREST)


def selected_role(key):
    return ROLES[key - ord('1')]


def adjust_area(ui, window, key, settings):
    delta = {'[': -10, ']': 10, '-': -1, '+': 1, '=': 1}[chr(key)]
    ui.setTrackbarPos('Min area', window, min(100000, max(1, settings.min_area + delta)))


def mask_values(setting):
    return (*setting.lower, *setting.upper, setting.min_area, int(setting.cleanup), setting.close_gap)


def create_mask_sliders(ui, window, settings):
    for (name, maximum), value in zip(MASK_SLIDERS, mask_values(settings)):
        ui.createTrackbar(name, window, value, maximum, lambda value: None)


def show_mask_sliders(ui, window, settings):
    for (name, _), value in zip(MASK_SLIDERS, mask_values(settings)):
        ui.setTrackbarPos(name, window, value)


def read_mask_sliders(ui, window):
    values = [ui.getTrackbarPos(name, window) for name, _ in MASK_SLIDERS]
    return ColourSettings(
        tuple(values[:3]), tuple(values[3:6]), max(1, values[6]), bool(values[7]), values[8]
    )


class LiveColourControls:
    def __init__(self, ui, profiles, saved_roles):
        self.ui = ui
        self.profiles = profiles
        self.saved = saved_roles
        self.role = 'green'
        ui.namedWindow(MASK_WINDOW, cv2.WINDOW_AUTOSIZE)
        create_mask_sliders(ui, MASK_WINDOW, profiles.green)
        if hasattr(ui, 'setTrackbarMin'):
            ui.setTrackbarMin('Min area', MASK_WINDOW, 1)

    def read(self):
        setattr(self.profiles, self.role, read_mask_sliders(self.ui, MASK_WINDOW))

    def handle(self, key):
        # OpenCV processes slider events inside waitKey, including the final Enter.
        self.read()
        if key in (ord('1'), ord('2'), ord('3')):
            self.role = selected_role(key)
        elif key in (ord('r'), ord('R')):
            setattr(self.profiles, self.role, self.saved[self.role])
        elif chr(key) in '[]-+=':
            adjust_area(self.ui, MASK_WINDOW, key, self.profiles.roles[self.role])
            return
        else:
            return
        show_mask_sliders(self.ui, MASK_WINDOW, self.profiles.roles[self.role])

    def show(self, masks):
        mask = resize_mask(masks[self.role][1], (480, 330))
        title = DISPLAY_COLOURS[self.role].upper()
        settings = self.profiles.roles[self.role]
        invalid = any(a > b for a, b in zip(settings.lower[1:], settings.upper[1:]))
        label = f'{title} | Run only | 1 Green  2 Orange  3 Red  R Restore'
        if invalid:
            label = f'{title} | Invalid S/V limits'
        self.ui.imshow(MASK_WINDOW, mask)
        return bar(666, label)
