"""Fit and inspect saved camera/reference CSVs: python calibrate_from_csv.py."""
import csv
from dataclasses import asdict
import hashlib
import json
import math
from pathlib import Path

from calibrate import write_points
from calibration_model import build_model, load_model, save_model, save_model_payload, validation_report, write_plot
from calibration_recording import sheet_identity
from calibration_report import write_timeline
from calibration_timing import RecordedTimestampAlignment, load_alignment
from reference_calibration import AnalysisSettings, provenance, read_capture, summarise_windows
from sensor_config import MODEL_PATH, SETUP_PATH, load_setup, write_json
from sensor_runtime import new_run_folder


def prepare_fit_points(points, settings):
    """Cluster only training windows by bounded speed span; never round a measured speed."""
    calibration = [p for p in points if p['role'] == 'calibration']
    zeros = [p for p in calibration if p['reference_speed_m_s'] == 0]
    nonzero = sorted((p for p in calibration if p['reference_speed_m_s'] > 0),
                     key=lambda p: p['reference_speed_m_s'])
    groups = []
    for point in nonzero:
        if not groups or point['reference_speed_m_s'] - groups[-1][0]['reference_speed_m_s'] > settings.repeat_speed_tolerance_m_s + 1e-9:
            groups.append([])
        groups[-1].append(point)
    fitted = list(zeros)
    for group in groups:
        angles = [p['mean_angle_deg'] for p in group]
        tolerance = max(2.0, 3 * max(p['std_angle_deg'] for p in group))
        if max(angles) - min(angles) > tolerance:
            raise ValueError('Nearby repeated speeds show hysteresis or inconsistent angles; inspect repeats.')
        fitted.append(dict(group[0],
                      mean_angle_deg=math.fsum(angles) / len(group),
                      reference_speed_m_s=math.fsum(p['reference_speed_m_s'] for p in group) / len(group),
                      std_angle_deg=max(p['std_angle_deg'] for p in group),
                      valid_fraction=min(p['valid_fraction'] for p in group),
                      repeat_count=len(group), repeat_angle_span_deg=max(angles) - min(angles),
                      window_names=[p.get('window_name') for p in group]))
    return fitted


def analyse_run(run_dir, reference_path, before_clock_path=None, after_clock_path=None, settings=None):
    run_dir = Path(run_dir)
    settings = AnalysisSettings() if settings is None else settings
    if (before_clock_path is None) != (after_clock_path is None):
        raise ValueError('Optional clock evidence needs both before and after files.')
    folder = new_run_folder(run_dir, 'analysis')
    sources = {'inputs/' + name: run_dir / name for name in ('run.json', 'setup.json', 'readings.csv', 'windows.csv')}
    sources['inputs/reference.csv'] = Path(reference_path)
    if before_clock_path is not None:
        sources.update({'inputs/before_clock.json': Path(before_clock_path),
                        'inputs/after_clock.json': Path(after_clock_path)})
    # Snapshot first, then parse only these immutable copies. A reference export
    # still being saved/replaced cannot make the archive disagree with the fit.
    snapshot_hashes = {}
    for relative, source in sources.items():
        data = source.read_bytes()
        snapshot_hashes[relative] = hashlib.sha256(data).hexdigest()
        destination = folder / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
    inputs = folder / 'inputs'
    capture = read_capture(inputs)
    metadata, _, rows = capture
    start = min(metadata['started_epoch_s'], rows[0]['frame_epoch_s'])
    end = max(metadata['ended_epoch_s'], rows[-1]['frame_epoch_s'])
    if before_clock_path is None:
        alignment = RecordedTimestampAlignment(start, end, metadata['pi_boot_id'])
        alignment_info = dict(method='recorded_epoch_assumed_aligned', verified=False, offset_s=0.0)
    else:
        alignment = load_alignment(inputs / 'before_clock.json', inputs / 'after_clock.json', start, end,
                                   pi_boot_id=metadata['pi_boot_id'])
        alignment_info = dict(method='measured_clock_offset', verified=True)
    result = summarise_windows(inputs, inputs / 'reference.csv', alignment, settings, capture=capture)
    result['clock_alignment'] = alignment_info
    if before_clock_path is not None:
        result['inputs']['before_clock'] = provenance(inputs / 'before_clock.json')
        result['inputs']['after_clock'] = provenance(inputs / 'after_clock.json')
    for relative, expected in snapshot_hashes.items():
        if provenance(folder / relative)['sha256'] != expected:
            raise ValueError('Archived input changed during analysis: ' + relative)
    write_points(folder, result['points'])
    summary = {k: v for k, v in result.items() if k not in ('camera', 'reference', 'setup')}
    write_json(folder / 'summary.json', summary)
    write_json(folder / 'setup.json', result['setup'])
    fields = sorted({key for row in result['windows'] for key in row})
    with (folder / 'windows_summary.csv').open('x', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(result['windows'])
    write_timeline(folder / 'timeline.svg', result)
    fit_error, model, report = None, None, None
    try:
        fit_points = prepare_fit_points(result['points'], settings)
        write_json(folder / 'fit_points.json', fit_points)
        model = build_model(fit_points, metadata['setup_id'], result['baseline_angle'])
    except ValueError as error:
        fit_error = str(error)
    if model is not None:
        save_model(folder / 'calibration.json', model)
        payload = json.loads((folder / 'calibration.json').read_text())
        payload.update(sheet=metadata['sheet'], sheet_id=metadata['sheet_id'], source_run_id=metadata['run_id'])
        write_json(folder / 'calibration.json', payload)
        report = validation_report(model, result['points'])
        report['quality_excluded_count'] = sum(row['role'] == 'val' for row in result['excluded'])
        report['unscored_count'] = report['rejected_count'] + report['quality_excluded_count']
        write_json(folder / 'validation.json', report)
        write_plot(folder / 'calibration.svg', result['points'], model)
    files = {str(path.relative_to(folder)): provenance(path)['sha256']
             for path in sorted(folder.rglob('*')) if path.is_file()}
    write_json(folder / 'analysis.json', dict(schema_version=1, run_id=metadata['run_id'],
               setup_id=metadata['setup_id'], sheet_id=metadata['sheet_id'], sheet=metadata['sheet'],
               fit_error=fit_error, activation_ready=model is not None and report['count'] > 0,
               settings=asdict(settings), clock_alignment=alignment_info, files=files))
    return folder


def activate_analysis(analysis_dir, current_model_path, setup_path=SETUP_PATH):
    folder = Path(analysis_dir)
    manifest = json.loads((folder / 'analysis.json').read_text())
    if not isinstance(manifest, dict) or manifest.get('schema_version') != 1:
        raise ValueError('Unsupported analysis manifest.')
    if manifest.get('fit_error'):
        raise ValueError('Calibration fit failed: ' + manifest['fit_error'])
    files = manifest.get('files')
    required = {'calibration.json', 'points.json', 'validation.json', 'setup.json',
                'inputs/run.json', 'inputs/setup.json', 'inputs/readings.csv', 'inputs/windows.csv',
                'inputs/reference.csv'}
    if not isinstance(files, dict) or not required.issubset(files):
        raise ValueError('Analysis is missing model, validation or input evidence.')
    for relative, expected in files.items():
        path = folder / relative
        if not path.resolve().is_relative_to(folder.resolve()) or provenance(path)['sha256'] != expected:
            raise ValueError(f'Analysis file changed or hash mismatch: {relative}')
    archived = load_setup(folder / 'setup.json')
    current = load_setup(setup_path)
    if archived['setup_id'] != current['setup_id'] or manifest.get('setup_id') != current['setup_id']:
        raise ValueError('Calibration does not match the current sensor setup. Use its matching setup or recalibrate.')
    run = json.loads((folder / 'inputs/run.json').read_text())
    if sheet_identity(run['sheet']) != manifest.get('sheet_id') or run['run_id'] != manifest.get('run_id'):
        raise ValueError('Analysis sheet/run identity changed.')
    candidate = folder / 'calibration.json'
    payload = json.loads(candidate.read_text())
    if payload.get('sheet_id') != manifest['sheet_id'] or payload.get('sheet') != run['sheet']:
        raise ValueError('Candidate belongs to a different sheet.')
    if payload.get('source_run_id') != run['run_id']:
        raise ValueError('Candidate belongs to a different source run.')
    model = load_model(candidate, current['setup_id'])
    points = json.loads((folder / 'points.json').read_text())
    report = validation_report(model, points)
    if not manifest.get('activation_ready') or report['count'] < 1:
        raise ValueError('Need at least one usable independent validation window before activation.')
    # The metadata extension is ignored by older model readers, but survives activation.
    save_model_payload(current_model_path, payload, current['setup_id'])
    return model


def main():
    print('Offline calibration: select the Pi run and the reference laptop export from the SAME experiment.')
    print('Using recorded timestamps directly; Pi and reference-recorder clocks are assumed aligned. No SSH needed.')
    run = Path(input('Camera run folder: ').strip()).expanduser()
    reference = Path(input('Reference CSV: ').strip()).expanduser()
    settings_path = input('Analysis settings JSON [Enter for defaults]: ').strip()
    settings = AnalysisSettings(**json.loads(Path(settings_path).expanduser().read_text())) if settings_path else AnalysisSettings()
    folder = analyse_run(run, reference, settings=settings)
    manifest = json.loads((folder / 'analysis.json').read_text())
    summary = json.loads((folder / 'summary.json').read_text())
    print(f"Sheet: {manifest['sheet']['name']} / {manifest['sheet']['thickness_mm']:g} mm")
    print(f"Source run: {manifest['run_id']}; candidate: {folder / 'calibration.json'}")
    print(f'Diagnostics saved to {folder}; inspect timeline.svg and windows_summary.csv.')
    for row in summary['windows']:
        if row['accepted']:
            print(f"  {row['name']} ({row['role']}): {row['mean_angle_deg']:+.3f} deg; "
                  f"reference mean {row['reference_speed_m_s']:.3f} m/s")
        else:
            print(f"  EXCLUDED {row['name']}: {row['reason']}")
    if manifest['fit_error']:
        print('Cannot fit: ' + manifest['fit_error'])
        return folder
    report = json.loads((folder / 'validation.json').read_text())
    if report['count']:
        print(f"Held-out validation: {report['count']} windows; RMSE {report['rmse_m_s']:.3f} m/s; "
              f"bias {report['bias_m_s']:+.3f} m/s; max error {report['max_abs_error_m_s']:.3f} m/s.")
    print(f"Unscored validation windows: {report['unscored_count']} "
          f"({report['quality_excluded_count']} excluded by quality); review calibration.svg too.")
    if not manifest['activation_ready']:
        print('Candidate archived but cannot activate without usable independent validation.')
        return folder
    print('Confirm the mounted sheet matches this calibration and judge validation against your required accuracy.')
    if input('Type yes to replace the active calibration; Enter keeps it unchanged: ').strip().lower() == 'yes':
        activate_analysis(folder, MODEL_PATH)
        print(f'Activated {MODEL_PATH}. Run python wind_sensor.py on the Pi.')
    else:
        print('Candidate retained in the analysis folder. Active calibration unchanged.')
    return folder


if __name__ == '__main__':
    try:
        main()
    except (ValueError, TypeError, KeyError, OSError, EOFError, KeyboardInterrupt) as error:
        print(f'CSV calibration stopped: {error}')
