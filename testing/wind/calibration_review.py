"""Review the analysis copy of a recording and explain validation coverage."""

import math


def window_table(result):
    settings = result['settings']
    rows = result['windows']
    accepted = [r['role'] for r in rows if r['accepted']]
    lines = [
        f"Accepted windows    CAL {accepted.count('cal')}    VAL {accepted.count('val')}"
        f"    ZERO {accepted.count('zero')}    Excluded {len(rows)-len(accepted)}",
        'ID  Window           Role  Usable   Ref m/s  Ref SD  Defl deg  SD deg   Valid  Skips',
    ]

    def number(value, spec='.3f'):
        return '--' if value is None else format(value, spec)

    for i, row in enumerate(rows, 1):
        name = row['name']
        role = row['role']
        duration = None
        if row.get('aligned_end_epoch') is not None:
            duration = max(0, row['aligned_end_epoch'] - row['aligned_start_epoch'])
        usable = '--' if duration is None else f'{duration:.2f}s'
        # Excluded rows may contain a raw angle instead of deflection.
        angle = row.get('mean_angle_deg') if row['accepted'] else None
        line = (
            f"{i:2}  {name:<16} {role:4} {usable:>7} {number(row.get('reference_speed_m_s')):>8}"
            f" {number(row.get('reference_std_m_s')):>7} {number(angle, '+.3f'):>9}"
            f" {number(row.get('std_angle_deg')):>7} {number(row.get('valid_fraction'), '.1%'):>7}"
            f" {row.get('skipped_frames', '--'):>6}"
        )
        if not row['accepted']:
            lines.append(f"{line}  EXCLUDED  {row['reason']}")
            continue
        lines.append(line)
        if role == 'zero':
            lines.append(f"    Rest angle {row['mean_raw_angle_deg']:+.3f} deg, assigned speed 0 m/s")
        if duration < settings['min_duration_s']:
            lines.append(f"    WARNING  short window under {settings['min_duration_s']:g} s, included")
        if row['std_angle_deg'] > settings['max_angle_std_deg']:
            lines.append(
                f"    WARNING  unstable angle above {settings['max_angle_std_deg']:g} deg SD, included"
            )
        if row['reference_unsteady']:
            lines.append('    WARNING  variable reference speed, included')
    return '\n'.join(lines)


def review_roles(result, settings, prepare_fit_points):
    """Only change roles in memory. Keep the immutable snapshot for reproduction."""
    rows = result['windows']
    points = {p['window_name']: p for p in result['points']}
    while True:
        print(window_table(result))
        try:
            grouped = prepare_fit_points(result['points'], settings)
            levels = [p for p in grouped if p['role'] == 'calibration' and p['reference_speed_m_s'] > 0]
            print(f'{len(levels)} distinct positive calibration levels')
            if len(levels) < 3:
                print('WARNING  Need at least three distinct positive calibration levels.')
            if levels:
                speeds = [p['reference_speed_m_s'] for p in levels]
                angles = [p['mean_angle_deg'] for p in levels]
                print(f'Measured range {min(speeds):.3f} to {max(speeds):.3f} m/s')
                for p in grouped:
                    if p['role'] != 'validation':
                        continue
                    if not (
                        min(speeds) <= p['reference_speed_m_s'] <= max(speeds)
                        and min(angles) <= p['mean_angle_deg'] <= max(angles)
                    ):
                        print(f"WARNING  {p['window_name']} outside calibration range.")
        except ValueError as error:
            print(f'WARNING  {error}')
        answer = input('Window ID to switch CAL/VAL, or Enter to finish review: ').strip()
        if not answer:
            return
        if not answer.isdecimal() or len(answer) > 9 or not 1 <= int(answer) <= len(rows):
            print('Choose an ID shown in the table.')
            continue
        row = rows[int(answer) - 1]
        if row['role'] == 'zero' or not row['accepted']:
            print('Zero and excluded windows cannot be switched.')
            continue
        row['role'] = 'val' if row['role'] == 'cal' else 'cal'
        points[row['name']]['role'] = 'validation' if row['role'] == 'val' else 'calibration'


def validation_details(points, curves):
    details = []
    curve = curves.get('thick')
    for point in points:
        if point.get('plate') != 'thick' or point.get('role') != 'validation':
            continue
        speed = point['reference_speed_m_s']
        angle = point['mean_angle_deg']
        prediction = None
        if point.get('selected_plate') != 'thick':
            status = 'unassigned plate'
        elif curve is None:
            status = 'missing calibration curve'
        else:
            prediction = curve.predict(angle, measured_only=True)
            if prediction is None:
                prediction = curve.predict(angle)
                if prediction is None:
                    status = 'angle outside coverage'
                elif curve.above_high_endpoint(angle):
                    status = 'extrapolated'
                else:
                    status = 'low-speed estimate'
            else:
                status = 'measured'
            if not curve.speed_min <= speed <= curve.speed_max or speed <= 0:
                reason = 'reference outside coverage'
                status = reason if status == 'measured' else f'{status}, {reason}'
        details.append(
            dict(
                name=point.get('window_name', '?'),
                speed=speed,
                prediction=prediction,
                status=status,
                error=None if prediction is None else prediction - speed,
            )
        )
    return details


def metrics(details):
    errors = [d['error'] for d in details if d['status'] == 'measured']
    n = len(errors)
    return {
        'thick': dict(
            count=n,
            rejected_count=len(details) - n,
            rmse_m_s=math.sqrt(math.fsum(e * e for e in errors) / n) if n else None,
            bias_m_s=math.fsum(errors) / n if n else None,
            max_abs_error_m_s=max(map(abs, errors)) if n else None,
        )
    }


def validation_report(points, curves):
    return metrics(validation_details(points, curves))


def save_review(folder, result, curves, changes=(), fit_errors=None):
    details = validation_details(result['points'], curves)
    report = metrics(details)
    stats = report['thick']
    lines = [
        f"Camera frames {len(result['camera'])}    Windows {len(result['windows'])}"
        f"    Excluded {len(result['excluded'])}",
        window_table(result),
    ]
    if changes:
        lines.append('Retrospective role changes. Treat validation as exploratory.')
        lines.extend(changes)
    if fit_errors:
        lines.extend(f'Cannot fit {plate}  {reason}' for plate, reason in fit_errors.items())
    curve = curves.get('thick')
    if curve:
        lines.extend(
            [
                '',
                'Squared-speed interpolation, monotonic',
                f'{len(curve.angles)} levels, measured range {curve.speed_min:.3f} to {curve.speed_max:.3f} m/s',
            ]
        )
        if curve.zero_segment_endpoint() is not None:
            lines.append(f'Estimated region 0 to {curve.speed_min:.3f} m/s')
    lines.extend(
        [
            '',
            'Validation in m/s. Only measured rows contribute to accuracy statistics.',
            'Window             Actual Predicted   Error  Absolute   Abs %   Status',
        ]
    )
    for d in details:
        error = d['error']
        values = '       --      --        --      --'
        if error is not None:
            pct = f"{100*abs(error)/d['speed']:.1f}%" if d['speed'] > 0 else '--'
            values = f"{d['prediction']:9.3f} {error:+7.3f} {abs(error):9.3f} {pct:>7}"
        lines.append(f"{d['name']:<17} {d['speed']:7.3f} {values}   {d['status']}")
    estimated = sum(d['status'].startswith('low-speed estimate') for d in details)
    extrapolated = sum(d['status'].startswith('extrapolated') for d in details)
    lines.append(
        f"Measured {stats['count']}    Estimated {estimated}    Extrapolated {extrapolated}"
        f"    Other unscored {stats['rejected_count']-estimated-extrapolated}"
    )
    if stats['count']:
        lines.append(
            f"RMSE {stats['rmse_m_s']:.3f}    Bias {stats['bias_m_s']:+.3f}"
            f"    Maximum absolute error {stats['max_abs_error_m_s']:.3f} m/s"
        )
    else:
        lines.append('WARNING  No usable validation within measured coverage.')
    (folder / 'review.txt').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return report
