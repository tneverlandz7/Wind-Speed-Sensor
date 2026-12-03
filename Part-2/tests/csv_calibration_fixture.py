"""Explicitly synthetic camera/reference logs for offline calibration tests only."""
import csv
import json
from pathlib import Path

from calibration_recording import sheet_identity
from sensor_config import write_json
from sensor_runtime import CSV_FIELDS
from test_sensor_runtime import setup_fixture
from test_calibration_timing import clock_check


def write_csv(path, fields, rows):
    with Path(path).open('w', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def synthetic_run(root):
    run = Path(root) / 'synthetic_camera_run'
    run.mkdir()
    setup = setup_fixture()
    write_json(run / 'setup.json', setup)
    windows = [dict(name=name, role=role, start_epoch=start, end_epoch=start + 10)
               for name, role, start in [('rest', 'zero', 1000), ('low', 'cal', 1020),
                                         ('high', 'cal', 1040), ('check', 'val', 1060)]]
    write_csv(run / 'windows.csv', ('name', 'role', 'start_epoch', 'end_epoch'), windows)
    def condition(epoch):
        for start, angle, speed in ((1000, 5, 0), (1020, 15, 2), (1040, 25, 4), (1060, 20, 3.2)):
            if start <= epoch < start + 10:
                return angle, speed
        return 90, 9  # Transitions are deliberately unsuitable for calibration.
    rows = []
    for i in range(1501):
        epoch = 1000 + i / 20
        angle, _ = condition(epoch)
        row = {key: '' for key in CSV_FIELDS}
        row.update(sensor_timestamp_ns=i * 50_000_000 + 1_000_000, exposure_us=1000, time_s=i / 20,
                   frame_epoch_s=epoch, host_epoch_s=epoch + .02, raw_angle_deg=angle,
                   detection_valid=True, status='ok', skipped_frames=0, processing_ms=1)
        rows.append(row)
    write_csv(run / 'readings.csv', CSV_FIELDS, rows)
    sheet = dict(name='SYNTHETIC thin acrylic', width_mm=70, height_mm=60, thickness_mm=1.5)
    write_json(run / 'run.json', dict(schema_version=1, run_id='synthetic-test-run', state='complete',
               setup_id=setup['setup_id'], sheet=sheet, sheet_id=sheet_identity(sheet), pi_boot_id='test-pi-boot',
               started_epoch_s=1000, ended_epoch_s=1075, sample_count=len(rows),
               clock_anchor=dict(epoch_ns=1_000_000_000_000, boot_ns=0, offset_ns=1_000_000_000_000,
                                 uncertainty_s=0),
               final_clock_anchor=dict(epoch_ns=1_075_000_000_000, boot_ns=75_000_000_000,
                                       offset_ns=1_000_000_000_000, uncertainty_s=0)))
    reference = Path(root) / 'synthetic_reference.csv'
    ref_rows = []
    for i in range(301):
        epoch = 1000 + i / 4
        _, speed = condition(epoch)
        ref_rows.append(dict(timestamp_epoch=epoch - 2, value_raw_mps=speed,
                             value_clipped_mps=999, device_name='SYNTHETIC TEST'))
    write_csv(reference, ref_rows[0].keys(), ref_rows)
    before, after = Path(root) / 'before.json', Path(root) / 'after.json'
    write_json(before, clock_check(990))
    write_json(after, clock_check(1080))
    return run, reference, before, after


def edit_csv(path, transform):
    with Path(path).open() as stream:
        reader = csv.DictReader(stream)
        fields = reader.fieldnames
        rows = list(reader)
    result = transform(rows)
    write_csv(path, fields, rows if result is None else result)


def edit_json(path, **updates):
    value = json.loads(Path(path).read_text())
    value.update(updates)
    write_json(path, value)
