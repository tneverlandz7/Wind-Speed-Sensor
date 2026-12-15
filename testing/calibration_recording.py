"""Continuous raw-angle recording and explicit steady measurement windows."""

import csv
import hashlib
import json
import re
import time
import uuid

import cv2

from calibration_preview import TerminalCommands, recording_preview
from calibration_stats import WindowStats
from calibration_timing import FrameEpochClock, finite_number, pi_identity
from sensor_io import FORMAT_VERSION
from reference_config import THICK_PLATE_MM
from sensor_config import load_setup, write_json
from sensor_runtime import CSV_FIELDS, WINDOW, SensorSession, new_run_folder, render_observation

COMMAND_HELP = """Pi terminal commands
  zero       Start the fan-off resting window
  cal NAME   Start calibration (e.g. cal 4)
  val NAME   Start validation (e.g. val 3)
  end        Save the active window
  cancel     Discard only the active marker, keeping all frames
  status     Show saved and active windows
  help       Show these commands
  stop       Finish the recording (end first to include the last window)"""


def parse_recording_command(command):
    fields = command.split()
    if fields == ['zero']:
        return 'zero', 'thick', 'zero'
    if len(fields) == 2 and fields[0] in ('cal', 'val'):
        return fields[0], 'thick', fields[1]
    if len(fields) == 1 and fields[0] in ('end', 'stop', 'status', 'cancel', 'help'):
        return fields[0], None, None
    starts = {'beginzero': 'zero', 'begincal': 'cal', 'beginval': 'val'}
    if len(fields) == 3 and fields[0] in starts:
        verb, target, name = fields
        if target == 'thick':
            return starts[verb], target, name
    raise ValueError('Unknown or incomplete command.\n' + COMMAND_HELP)


def sheet_identity(sheet):
    if (
        not isinstance(sheet, dict)
        or sheet.get('name') != 'thick plate'
        or sheet.get('plates') != {'thick': list(THICK_PLATE_MM)}
    ):
        raise ValueError('Calibration requires the configured thick plate assembly.')
    encoded = json.dumps(sheet, sort_keys=True, separators=(',', ':'), allow_nan=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


class WindowRecorder:
    def __init__(self, stream):
        self.stream = stream
        self.rows = []
        self.active = None
        self.stats = {}
        self._save()

    def _save(self):
        self.stream.seek(0)
        writer = csv.DictWriter(self.stream, fieldnames=('name', 'role', 'target', 'start_epoch', 'end_epoch'))
        writer.writeheader()
        writer.writerows(self.rows)
        self.stream.truncate()
        self.stream.flush()

    def begin(self, role, name, epoch_s, target='thick'):
        epoch = finite_number(epoch_s, 'Window time')
        if self.active is not None:
            raise ValueError('End the active window before beginning another.')
        if role not in ('zero', 'cal', 'val') or target != 'thick':
            raise ValueError('Choose zero/cal/val and target thick.')
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,79}', name) or any(
            r['name'] == name for r in self.rows
        ):
            raise ValueError('Window names must be unique, up to 80 letters/numbers/dots/dashes/underscores.')
        if role == 'zero' and any(r['role'] == 'zero' and r['target'] == target for r in self.rows):
            raise ValueError(f'Duplicate zero window for {target}.')
        if self.rows and epoch < self.rows[-1]['end_epoch']:
            raise ValueError('Window clock moved backward.')
        self.active = dict(name=name, role=role, target=target, start_epoch=epoch, end_epoch='')
        self.stats[name] = WindowStats()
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

    def cancel(self):
        if self.active is None:
            raise ValueError('No active window to cancel.')
        self.stats.pop(self.active['name'])
        self.rows.pop()
        self.active = None
        self._save()

    def unique_name(self, base):
        if base not in self.stats:
            return base
        number = 2
        while True:
            suffix = f'_{number}'
            candidate = base[: 80 - len(suffix)] + suffix
            if candidate not in self.stats:
                return candidate
            number += 1

    def describe(self, window, epoch):
        end = window['end_epoch'] or epoch
        name = window['name']
        return (
            f"{window['role'].upper()} {name} | {end-window['start_epoch']:.2f} s | "
            f"{self.stats[name].text()}"
        )

    def summary(self, epoch, *, finished=False):
        counts = dict(zero=0, cal=0, val=0)
        for window in self.rows:
            if window is self.active:
                label = 'Unfinished' if finished else 'Active'
            else:
                counts[window['role']] += 1
                label = 'Saved'
            print(label, self.describe(window, epoch))
        print(
            f"Completed windows | Zero {counts['zero']} | Calibration {counts['cal']} | Validation {counts['val']}"
        )

    def command(self, command, epoch):
        action, target, name = parse_recording_command(command)
        if action == 'stop':
            if self.active:
                print('Unfinished window retained with no end. It will be excluded.')
            self.stop()
            return True
        if action == 'help':
            print(COMMAND_HELP)
        elif action == 'status':
            self.summary(epoch)
        elif action == 'cancel':
            self.cancel()
            print('Window cancelled. Raw frames retained.')
        elif action == 'end':
            self.end(epoch)
            print('Saved', self.describe(self.rows[-1], epoch))
        else:
            if command.split()[0] in ('zero', 'cal', 'val'):
                name = self.unique_name(name)
            self.begin(action, name, epoch, target)
            print(f'Window {name} started. Type end to save or cancel to discard the marker.')
        return False

    def stop(self):
        self._save()  # An unfinished window deliberately retains a blank end.


def run_recording(
    camera,
    setup,
    sheet_profile,
    runs_dir,
    preview=True,
    command_source=None,
    epoch_clock=None,
    identity=None,
    *,
    fixed_references=False,
):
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
    metadata = dict(
        schema_version=FORMAT_VERSION,
        run_id=uuid.uuid4().hex,
        state='recording',
        setup_id=setup['setup_id'],
        sheet=dict(sheet_profile),
        sheet_id=sheet_id,
        calibration_ranges=setup['calibration_ranges'],
        pi_boot_id=identity['boot_id'],
        pi_hostname=identity.get('hostname', ''),
        timing_method='First-row exposure: SensorTimestamp - ExposureTime*1000, CLOCK_BOOTTIME to Pi epoch',
        clock_anchor=epoch_clock.anchor,
        started_epoch_s=epoch_clock.anchor['epoch_ns'] / 1e9,
        sample_count=0,
    )
    write_json(folder / 'run.json', metadata)
    session = SensorSession(camera, setup, epoch_clock=epoch_clock, fixed_references=fixed_references)
    session.report_performance = False
    display_at = check_at = 0.0
    windows = None
    rate_start = time.monotonic()
    rate_count = 0
    fps = 0.0
    print(f'Continuous camera recording: {folder}')
    print(COMMAND_HELP)
    print('For calibration, start with zero at rest. For validation-only runs, use val windows only.')
    print('Window names are labels. Reference speeds come from the imported CSV.')
    print(
        'Recording transitions too; only marked windows will be used. q in video stops with partial data retained.'
    )
    try:
        with (folder / 'readings.csv').open('x', newline='') as raw, (folder / 'windows.csv').open(
            'x+', newline=''
        ) as markers:
            writer = csv.DictWriter(raw, fieldnames=CSV_FIELDS)
            writer.writeheader()
            windows = WindowRecorder(markers)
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
                epoch = row['frame_epoch_s']
                command = command_source()
                if command and command.strip():
                    try:
                        if windows.command(command, epoch):
                            break
                    except ValueError as error:
                        print(error)
                # Include the start frame and exclude the end frame as in CSV import.
                active = windows.active
                stats = windows.stats[active['name']] if active else None
                if stats is not None:
                    stats.add(row)
                if preview and now >= display_at:
                    display_at = now + 0.1
                    if now - rate_start >= 0.5:
                        fps = (metadata['sample_count'] - rate_count) / (now - rate_start)
                        rate_count = metadata['sample_count']
                        rate_start = now
                    message = 'Continuous recording | Enter commands in the terminal'
                    if active:
                        elapsed = epoch - active['start_epoch']
                        message = f"{active['role'].upper()} {active['name']} | {elapsed:.2f} s | end | cancel | status"
                    view = render_observation(frame, result, setup, row, message)
                    cv2.imshow(
                        WINDOW, recording_preview(view, stats, fps, row['processing_ms'], session.total_skipped)
                    )
                    if (
                        cv2.waitKey(1) & 0xFF in (ord('q'), ord('Q'))
                        or cv2.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) == 0
                    ):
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
    end = metadata.get('last_frame_epoch_s', metadata['started_epoch_s'])
    first = metadata.get('first_frame_epoch_s', end)
    print(f"Recording {metadata['state']} | {folder}")
    if windows is not None:
        windows.summary(end, finished=True)
    print(f"Duration {end-first:.2f} s | Readings {metadata['sample_count']} | Skipped {session.total_skipped}")
    if metadata['state'] == 'failed':
        print(metadata['error'])
    else:
        print('Files saved: readings.csv, windows.csv, setup.json, run.json')
        print('Next: copy the reference CSV to the Pi, then run calibrate_from_csv.py.')
    return folder
