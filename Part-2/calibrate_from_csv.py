"""Fit and inspect saved camera/reference CSVs: python calibrate_from_csv.py."""
import csv
from dataclasses import asdict, replace
import fcntl
import hashlib
import json
import math
from pathlib import Path

from calibrate import write_points
from plate_calibration import fit_plate_curve, save_bundle, load_bundle, write_plate_plot
from calibration_report import write_timeline
from calibration_timing import RecordedTimestampAlignment
from reference_calibration import AnalysisSettings, provenance, read_capture, summarise_windows
from reference_config import validate_calibration_transfer
from sensor_config import MODEL_PATH, SETUP_PATH, load_setup, write_json
from sensor_io import FORMAT_VERSION, fingerprint
from sensor_runtime import new_run_folder


def prepare_fit_points(points, settings):
    """Cluster one plate's training repeats; retain validation rows unchanged."""
    calibration = [p for p in points if p['role'] == 'calibration']
    validation = [p for p in points if p['role'] == 'validation']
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
    return fitted + validation


def validation_report(points, curves):
    validation={}
    for plate in ('thick',):
        errors=[]; rejected=0
        curve=curves.get(plate)
        for point in points:
            if point.get('plate')!=plate or point.get('role')!='validation': continue
            speed=point['reference_speed_m_s']
            predicted=None if curve is None else curve.predict(point['mean_angle_deg'], measured_only=True)
            if point.get('selected_plate')!=plate or predicted is None:
                rejected+=1
                continue
            if not curve.speed_min <= speed <= curve.speed_max or speed <= 0:
                rejected += 1
                continue
            errors.append(predicted-speed)
        count=len(errors)
        validation[plate]=dict(count=count,rejected_count=rejected,
            rmse_m_s=math.sqrt(math.fsum(value*value for value in errors)/count) if count else None,
            bias_m_s=math.fsum(errors)/count if count else None,
            max_abs_error_m_s=max(map(abs,errors)) if count else None)
    return validation


def analyse_run(run_dir, reference_path, settings=None):
    run_dir = Path(run_dir)
    settings = AnalysisSettings() if settings is None else settings
    folder = new_run_folder(run_dir, 'analysis')
    sources = {'inputs/' + name: run_dir / name for name in ('run.json', 'setup.json', 'readings.csv', 'windows.csv')}
    sources['inputs/reference.csv'] = Path(reference_path)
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
    metadata, recorded_setup, rows = capture
    start = min(metadata['started_epoch_s'], rows[0]['frame_epoch_s'])
    end = max(metadata['ended_epoch_s'], rows[-1]['frame_epoch_s'])
    alignment = RecordedTimestampAlignment(start, end, metadata['pi_boot_id'])
    alignment_info = dict(method='recorded_epoch_assumed_aligned', verified=False, offset_s=0.0)
    result = summarise_windows(inputs, inputs / 'reference.csv', alignment, settings, capture=capture)
    result['clock_alignment'] = alignment_info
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
    setup = result['setup']
    fit_errors={};curves={}
    for plate in ('thick',):
        selected=[point for point in result['points'] if point.get('plate')==plate]
        try:
            grouped=prepare_fit_points(selected,settings)
            curves[plate]=fit_plate_curve(plate,grouped,result['baseline_angle'][plate],setup['calibration_ranges'])
            curves[plate]=replace(curves[plate], calibration_profile_id=setup['plate_ids'][plate])
        except (ValueError,KeyError) as error:
            fit_errors[plate]=str(error)
    bundle=dict(version=FORMAT_VERSION,setup_id=metadata['setup_id'],plate_ids=setup['plate_ids'],
                ranges=setup['calibration_ranges'],curves=curves,
                zero_evidence={
                    row['selected_plate']: dict(
                        setup_id=metadata['setup_id'], mean_angle_deg=row['mean_raw_angle_deg'],
                        alignment_id=recorded_setup['alignment_id'],
                        measured_at_epoch_s=row['end_epoch'],
                        supersedes_zero_check=fingerprint(
                            recorded_setup.get('zero_checks', {}).get(row['selected_plate'])),
                        valid_count=row['valid_count'], valid_fraction=row['valid_fraction'],
                        std_angle_deg=row['std_angle_deg'])
                    for row in result['windows']
                    if row['role']=='zero' and row['accepted'] and row['selected_plate'] in curves
                })
    if curves: save_bundle(folder/'calibration.json',bundle)
    for plate,curve in curves.items():
        write_plate_plot(folder/f'{plate}_calibration.svg',plate,result['points'],curve)
    validation = validation_report(result['points'], curves)
    write_json(folder/'validation.json',validation)
    files={str(path.relative_to(folder)):provenance(path)['sha256'] for path in sorted(folder.rglob('*')) if path.is_file()}
    ready={plate:plate in curves for plate in ('thick',)}
    coverage = {plate: [curve.speed_min, curve.speed_max] for plate, curve in curves.items()}
    uncovered = []
    policy = setup['calibration_ranges']
    covered_through = policy['overall_min_mps']
    for start_speed, end_speed in sorted(coverage[plate] for plate in coverage if ready[plate]):
        if start_speed > covered_through:
            uncovered.append([covered_through, start_speed])
        covered_through = max(covered_through, end_speed)
    if covered_through < policy['overall_max_mps']:
        uncovered.append([covered_through, policy['overall_max_mps']])
    write_json(folder/'analysis.json',dict(schema_version=FORMAT_VERSION,run_id=metadata['run_id'],setup_id=metadata['setup_id'],
        plate_ids=setup['plate_ids'],calibration_ranges=setup['calibration_ranges'],fit_errors=fit_errors,
        activation_ready=ready,coverage_mps=coverage,uncovered_mps=uncovered,
        settings=asdict(settings),clock_alignment=alignment_info,files=files))

    return folder


def analyse_validation_run(run_dir, reference_path, model_path, settings=None):
    """Evaluate the selected model with held-out windows and archive the exact inputs."""
    run_dir = Path(run_dir)
    folder = new_run_folder(run_dir, 'validation')
    inputs = folder / 'inputs'
    inputs.mkdir()
    sources = {name: run_dir / name for name in ('run.json', 'setup.json', 'readings.csv', 'windows.csv')}
    sources.update({'reference.csv': Path(reference_path), 'calibration.json': Path(model_path)})
    for name, source in sources.items():
        (inputs / name).write_bytes(source.read_bytes())
    capture = read_capture(inputs)
    metadata, setup, _ = capture
    bundle = load_bundle(inputs / 'calibration.json', setup, keep_compatible=True)
    baseline = {plate: curve.baseline_angle for plate, curve in bundle['curves'].items()}
    alignment = RecordedTimestampAlignment(metadata['started_epoch_s'], metadata['ended_epoch_s'],
                                          metadata['pi_boot_id'])
    result = summarise_windows(inputs, inputs / 'reference.csv', alignment, settings, capture=capture,
                               validation_baselines=baseline)
    report = validation_report(result['points'], bundle['curves'])
    write_json(folder / 'validation.json', report)
    write_json(folder / 'windows.json', result['windows'])
    write_points(folder, result['points'])
    write_timeline(folder / 'timeline.svg', result)
    return folder


def activate_analysis(analysis_dir,current_model_path,setup_path=SETUP_PATH):
    folder=Path(analysis_dir);manifest=json.loads((folder/'analysis.json').read_text())
    if manifest.get('schema_version')!=FORMAT_VERSION:raise ValueError('Unsupported analysis; rerun CSV analysis.')
    if not any(manifest.get('activation_ready',{}).values()):raise ValueError('No plate curve is available to activate.')
    setup=load_setup(setup_path)
    if manifest.get('calibration_ranges') != setup['calibration_ranges']:
        raise ValueError('Calibration range changed. Record a new calibration run.')
    for rel,digest in manifest['files'].items():
        path=folder/rel
        if not path.resolve().is_relative_to(folder.resolve()) or provenance(path)['sha256']!=digest:
            raise ValueError(f'Analysis file changed: {rel}')
    changed_profile = manifest.get('plate_ids') != setup['plate_ids']
    source_setup = setup
    if changed_profile:
        if 'inputs/setup.json' not in manifest['files']:
            raise ValueError('Missing verified setup snapshot. Rerun CSV analysis on the original recording.')
        source_setup = load_setup(folder / 'inputs' / 'setup.json')
        if source_setup['plate_ids'] != manifest.get('plate_ids'):
            raise ValueError('Recorded setup disagrees with the analysis. Rerun CSV analysis.')
        validate_calibration_transfer(source_setup, setup)
    candidate=load_bundle(folder/'calibration.json',source_setup)
    candidate['curves'] = {plate: curve for plate, curve in candidate['curves'].items()
                           if manifest['activation_ready'].get(plate)}
    candidate['zero_evidence'] = {plate: evidence for plate, evidence in candidate['zero_evidence'].items()
                                  if plate in candidate['curves']}
    if not candidate['curves']:
        raise ValueError('No fitted plate curve in the candidate bundle.')
    if changed_profile:
        candidate['plate_ids'] = setup['plate_ids']
        candidate['curves'] = {plate: replace(curve, calibration_profile_id=setup['plate_ids'][plate])
                               for plate, curve in candidate['curves'].items()}
        candidate['zero_evidence'] = {}
    destination=Path(current_model_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.with_name(f'.{destination.name}.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if destination.exists():
            current = json.loads(destination.read_text())
            if not isinstance(current, dict) or type(current.get('version')) is not int:
                raise ValueError('Current calibration file is malformed.')
            if current['version'] > FORMAT_VERSION:
                raise ValueError('Current calibration uses a newer format.')
            if current['version'] >= 2 and (
                not isinstance(current.get('ranges'), dict) or not isinstance(current.get('curves'), dict)
            ):
                raise ValueError('Current calibration bundle is incomplete.')
            if current['version'] == FORMAT_VERSION:
                load_bundle(destination, dict(setup, plate_ids=current.get('plate_ids')))
        save_bundle(destination, candidate)
    return candidate


def main():
    print('Offline calibration: select the Pi run and the reference laptop export from the SAME experiment.')
    print('Using recorded timestamps directly; the Pi and reference recorder clocks are assumed aligned.')
    run = Path(input('Camera run folder: ').strip()).expanduser()
    reference = Path(input('Reference CSV: ').strip()).expanduser()
    settings_path = input('Analysis settings JSON [Enter for defaults]: ').strip()
    settings = AnalysisSettings(**json.loads(Path(settings_path).expanduser().read_text())) if settings_path else AnalysisSettings()
    model = input('Saved calibration JSON for validation only [Enter to fit new curves]: ').strip()
    if model:
        folder = analyse_validation_run(run, reference, Path(model).expanduser(), settings)
        print(f'Validation results saved to {folder / "validation.json"}')
        return folder
    folder = analyse_run(run, reference, settings=settings)
    manifest = json.loads((folder / 'analysis.json').read_text())
    summary = json.loads((folder / 'summary.json').read_text())
    print(f"Source run: {manifest['run_id']}; candidate: {folder / 'calibration.json'}")
    print(f'Diagnostics saved to {folder}; inspect timeline.svg and windows_summary.csv.')
    for row in summary['windows']:
        if row['accepted']:
            print(f"  {row['name']} ({row['role']}, {row.get('selected_plate') or 'unassigned'}): "
                  f"{row['mean_angle_deg']:+.3f} deg; reference mean {row['reference_speed_m_s']:.3f} m/s")
        else:
            print(f"  EXCLUDED {row['name']}: {row['reason']}")
    if manifest['fit_errors']:
        for plate,error in manifest['fit_errors'].items(): print(f'{plate}: cannot fit: {error}')
    report = json.loads((folder / 'validation.json').read_text())
    for plate in ('thick',):
        result = report[plate]
        bounds = manifest['coverage_mps'].get(plate)
        if bounds:
            print(f'{plate} fitted coverage: {bounds[0]:.3g} to {bounds[1]:.3g} m/s')
        print(f"{plate} independent validation windows: {result['count']}; rejected: {result['rejected_count']}")
        if result['count']:
            print(f"  RMSE {result['rmse_m_s']:.3f} m/s; max error {result['max_abs_error_m_s']:.3f} m/s")
    if manifest['uncovered_mps']:
        gaps = ', '.join(f'{low:g}–{high:g}' for low, high in manifest['uncovered_mps'])
        print(f'Gaps in measured calibration coverage: {gaps} m/s.')
    if not any(manifest['activation_ready'].values()):
        print('No plate curve could be fitted from the accepted calibration windows.')
        return folder
    print('Confirm the same plate, hinge, and physical markers are installed and the camera view is comparable.')
    if report['thick']['count']:
        print('Review the validation results against your required accuracy.')
    else:
        print('No usable independent validation. This curve is available for testing.')
    if input('Type yes to replace the active calibration; Enter keeps it unchanged: ').strip().lower() == 'yes':
        active = activate_analysis(folder, MODEL_PATH, setup_path=SETUP_PATH)
        if active['plate_ids'] != manifest['plate_ids']:
            print('Matched the recorded marker geometry to the current setup. Check the zero before measuring.')
        print(f'Activated {MODEL_PATH}. Run python wind_sensor.py on the Pi.')
    else:
        print('Candidate retained in the analysis folder. Active calibration unchanged.')
    return folder


if __name__ == '__main__':
    try:
        main()
    except (ValueError, TypeError, KeyError, OSError, EOFError, KeyboardInterrupt) as error:
        print(f'CSV calibration stopped: {error}')
