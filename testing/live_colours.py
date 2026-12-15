"""Startup-only controls over a fresh, in-memory set of marker profiles."""
import cv2

from colour_processing import ColourSettings
from colour_test import SLIDERS, bar
from marker_profiles import DISPLAY_COLOURS, ROLES

MASK_WINDOW = 'Run only | 1 Green  2 Orange  3 Red  R Restore'
MASK_SLIDERS = SLIDERS[:9]


class LiveColourControls:
    def __init__(self, ui, profiles, saved_roles):
        self.ui = ui
        self.profiles = profiles
        self.saved = saved_roles
        self.role = 'green'
        ui.namedWindow(MASK_WINDOW, cv2.WINDOW_AUTOSIZE)
        for (name, maximum), value in zip(MASK_SLIDERS, self.values()):
            ui.createTrackbar(name, MASK_WINDOW, value, maximum, lambda value: None)
        if hasattr(ui, 'setTrackbarMin'):
            ui.setTrackbarMin('Min area', MASK_WINDOW, 1)

    def values(self):
        setting = self.profiles.roles[self.role]
        return (*setting.lower, *setting.upper, setting.min_area, int(setting.cleanup), setting.close_gap)

    def read(self):
        values = [self.ui.getTrackbarPos(name, MASK_WINDOW) for name, _ in MASK_SLIDERS]
        setting = ColourSettings(tuple(values[:3]), tuple(values[3:6]), max(1, values[6]),
                                 bool(values[7]), values[8])
        setattr(self.profiles, self.role, setting)

    def handle(self, key):
        # OpenCV processes slider events inside waitKey, including the final Enter.
        self.read()
        if key in (ord('1'), ord('2'), ord('3')):
            self.role = ROLES[key - ord('1')]
        elif key in (ord('r'), ord('R')):
            setattr(self.profiles, self.role, self.saved[self.role])
        elif chr(key) in '[]-+=':
            delta = {'[':-10, ']':10, '-':-1, '+':1, '=':1}[chr(key)]
            area = self.profiles.roles[self.role].min_area
            self.ui.setTrackbarPos('Min area', MASK_WINDOW, min(100000, max(1, area+delta)))
            return
        else:
            return
        for (name, _), value in zip(MASK_SLIDERS, self.values()):
            self.ui.setTrackbarPos(name, MASK_WINDOW, value)

    def show(self, masks):
        mask = cv2.resize(masks[self.role][1], (480, 330), interpolation=cv2.INTER_NEAREST)
        title = DISPLAY_COLOURS[self.role].upper()
        settings = self.profiles.roles[self.role]
        invalid = any(a > b for a, b in zip(settings.lower[1:], settings.upper[1:]))
        label = f'{title} | Run only | 1 Green  2 Orange  3 Red  R Restore'
        if invalid:
            label = f'{title} | Invalid S/V limits'
        self.ui.imshow(MASK_WINDOW, mask)
        return bar(666, label)
