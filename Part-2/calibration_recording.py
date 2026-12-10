"""Continuous raw-angle recording and explicit steady measurement windows."""
import csv
import hashlib
import json
import re
import time
import uuid

import cv2

from calibration_preview import TerminalCommands
from calibration_timing import FrameEpochClock, finite_number, pi_identity
from sensor_config import load_setup, write_json
from sensor_runtime import CSV_FIELDS, WINDOW, SensorSession, new_run_folder, render_observation

COMMAND_HELP = 'Use beginzero thin|thick NAME, begincal/beginval thin|thick|both NAME, end, or stop.'


def parse_recording_command(command):
    fields = command.split()
    if fields in (['end'], ['stop']):
        return fields[0], None, None
    starts = {'beginzero': 'zero', 'begincal': 'cal', 'beginval': 'val'}
    if len(fields) == 3 and fields[0] in starts:
        verb, target, name = fields
        if target in ('thin', 'thick') or target == 'both' and verb != 'beginzero':
            return starts[verb], target, name
    raise ValueError(COMMAND_HELP)


def sheet_identity(sheet):
    if not isinstance(sheet, dict) or sheet.get('name') != 'two-plate assembly' or sheet.get('plates') != {'thin':[70,60,1.5],'thick':[70,60,3.0]}:
        raise ValueError('Calibration requires the configured thin/thick two-plate assembly.')
    encoded = json.dumps(sheet, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


class WindowRecorder:
    def __init__(self, stream, enabled=None):
        self.stream = stream
        self.enabled = {'thin': True, 'thick': True} if enabled is None else dict(enabled)
        self.rows = []
        self.active = None
        self._save()

    def _save(self):
        self.stream.seek(0)
        writer = csv.DictWriter(self.stream, fieldnames=('name', 'role', 'target', 'start_epoch', 'end_epoch'))
        writer.writeheader()
        writer.writerows(self.rows)
        self.stream.truncate()
        self.stream.flush()

    def begin(self, role, name, epoch_s, target='both'):
        epoch = finite_number(epoch_s, 'Window time')
        if self.active is not None:
            raise ValueError('End the active window before beginning another.')
        if role not in ('zero', 'cal', 'val') or target not in ('thin', 'thick', 'both'):
            raise ValueError('Choose zero/cal/val and target thin/thick/both.')
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,79}', name) or any(r['name'] == name for r in self.rows):
            raise ValueError('Window names must be unique, up to 80 letters/numbers/dots/dashes/underscores.')
        if role == 'zero' and target == 'both':
            raise ValueError('Record thin and thick zero windows separately.')
        if target != 'both' and not self.enabled[target]:
            raise ValueError(f'The {target} plate is disabled in this recording.')
        if role == 'zero' and any(r['role'] == 'zero' and r['target'] == target for r in self.rows):
            raise ValueError(f'Duplicate zero window for {target}.')
        if self.rows and epoch < self.rows[-1]['end_epoch']:
            raise ValueError('Window clock moved backward.')
        self.active = dict(name=name, role=role, target=target, start_epoch=epoch, end_epoch='')
        self.rows.append(self.active)
        self._save()

    def end(self, epoch_s):
        epoch = finite_number(epoch_s, 'Window time')
        if self.active is None:
            raise ValueError('No active window to end.')
        if epoch <= self.active['start_epoch']:
            raise ValueError('Window end must be after its start.')
        self.active['end_epoch'] = epoch
        self.active = None
        self._save()

    def stop(self):
        self._save()  # An unfinished window deliberately retains a blank end.


def run_recording(camera, setup, sheet_profile, runs_dir, preview=True,
                  command_source=None, epoch_clock=None, identity=None):
    sheet_id = sheet_identity(sheet_profile)
    epoch_clock = FrameEpochClock() if epoch_clock is None else epoch_clock
    identity = pi_identity() if identity is None else identity
    if not identity.get('boot_id'):
        raise ValueError('Recording requires the Pi boot identity.')
    if command_source is None:
        command_source = TerminalCommands().poll
    folder = new_run_folder(runs_dir, 'calibration_capture')
    write_json(folder / 'setup.json', setup)
    # Validate the exact saved snapshot before recording.
    load_setup(folder / 'setup.json')
    metadata = dict(schema_version=2, run_id=uuid.uuid4().hex, state='recording',
                    setup_id=setup['setup_id'], sheet=dict(sheet_profile), sheet_id=sheet_id,
                    calibration_ranges=setup['calibration_ranges'],
                    pi_boot_id=identity['boot_id'], pi_hostname=identity.get('hostname', ''),
                    timing_method='First-row exposure: SensorTimestamp - ExposureTime*1000, CLOCK_BOOTTIME to Pi epoch',
                    clock_anchor=epoch_clock.anchor,
                    started_epoch_s=epoch_clock.anchor['epoch_ns'] / 1e9, sample_count=0)
    write_json(folder / 'run.json', metadata)
    session = SensorSession(camera, setup, epoch_clock=epoch_clock)
    session.report_performance = False
    display_at = check_at = 0.0
    windows = None
    print(f'Continuous camera recording: {folder}')
    print(COMMAND_HELP)
    print('Zeros are recorded separately. Wind windows route after CSV import using the measured reference speed.')
    print('Recording transitions too; only marked windows will be used. q in video stops with partial data retained.')
    try:
        with (folder / 'readings.csv').open('x', newline='') as raw, \
             (folder / 'windows.csv').open('x+', newline='') as markers:
            writer = csv.DictWriter(raw, fieldnames=CSV_FIELDS)
            writer.writeheader()
            windows = WindowRecorder(markers, setup['enabled'])
            while True:
                row, frame, result = session.read()
                writer.writerow(row)
                metadata['sample_count'] += 1
                metadata['last_frame_epoch_s'] = row['frame_epoch_s']
                metadata.setdefault('first_frame_epoch_s', row['frame_epoch_s'])
                metadata['started_epoch_s'] = min(metadata['started_epoch_s'], row['frame_epoch_s'])
                if metadata['sample_count'] % 60 == 0:
                    raw.flush()
                now = time.monotonic()
                if now >= check_at:
                    epoch_clock.sample_anchor()
                    check_at = now + 1
                command = command_source()
                if command and command.strip():
                    try:
                        action, target, name = parse_recording_command(command)
                        if action == 'end':
                            name = windows.active['name'] if windows.active else ''
                            windows.end(row['frame_epoch_s'])
                            print(f'Window {name} saved. Recording continues.')
                        elif action == 'stop':
                            if windows.active:
                                print('Unfinished window retained with no end; it will be excluded.')
                            windows.stop()
                            break
                        else:
                            windows.begin(action, name, row['frame_epoch_s'], target)
                            print(f'Window {name} started. Hold steady, then type end.')
                    except ValueError as error:
                        print(error)
                if preview and now >= display_at:
                    display_at = now + .1
                    if windows.active:
                        elapsed = row['frame_epoch_s'] - windows.active['start_epoch']
                        message = f"Recording {windows.active['role']} {windows.active['target']} / {windows.active['name']} | {elapsed:.1f} s | end"
                        if windows.active['role'] != 'zero':
                            message += ' | plate assigned offline from reference CSV'
                    else:
                        message = 'Continuous recording | terminal: beginzero, begincal, beginval'
                    cv2.imshow(WINDOW, render_observation(frame, result, setup, row, message))
                    if cv2.waitKey(1) & 0xFF == ord('q') or cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) == 0:
                        raise KeyboardInterrupt
            metadata['state'] = 'complete'
    except (KeyboardInterrupt, EOFError):
        metadata['state'] = 'interrupted'
        print('Recording interrupted; completed windows and partial raw data retained.')
    except Exception as error:
        metadata.update(state='failed', error=str(error))
        raise
    finally:
        try:
            final_anchor = epoch_clock.sample_anchor()
            metadata['ended_epoch_s'] = final_anchor['epoch_ns'] / 1e9
            metadata['final_clock_anchor'] = final_anchor
        except ValueError as error:
            metadata.update(state='failed', error=str(error))
        write_json(folder / 'run.json', metadata)
        if preview:
            cv2.destroyAllWindows()
    print(f"Retained {metadata['sample_count']} readings ({metadata['state']}). Next: copy the reference CSV to the Pi, then run calibrate_from_csv.py.")
    return folder
