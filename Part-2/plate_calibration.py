"""Thick plate angle-speed curve and immutable bundle IO."""
from bisect import bisect_left
from dataclasses import dataclass
import math
from pathlib import Path
import xml.etree.ElementTree as ET

from sensor_io import FORMAT_VERSION, UnsupportedFormatError, finite, read_versioned, write_json

ANGLE_CONVENTION = 'shared_pivot_reference_v1'

@dataclass(frozen=True)
class PlateCurve:
    plate: str
    calibration_profile_id: str
    baseline_angle: float
    angles: tuple
    speeds: tuple
    speed_min: float
    speed_max: float

    def zero_segment_endpoint(self):
        """Return the first measured point on a one-sided response from zero."""
        if self.angles[0] > 0 and self.speeds[0] < self.speeds[-1]:
            return self.angles[0], self.speeds[0]
        if self.angles[-1] < 0 and self.speeds[-1] < self.speeds[0]:
            return self.angles[-1], self.speeds[-1]
        return None

    def predict(self, angle, *, measured_only=False):
        if angle is None:
            return None
        try: angle=float(angle)
        except (TypeError,ValueError,OverflowError): return None
        if not math.isfinite(angle):
            return None
        if not self.angles[0] <= angle <= self.angles[-1]:
            endpoint = None if measured_only else self.zero_segment_endpoint()
            if endpoint is None:
                return None
            first_angle, first_speed = endpoint
            fraction = angle / first_angle
            return first_speed * math.sqrt(fraction) if 0 <= fraction <= 1 else None
        i=bisect_left(self.angles,angle)
        if i<len(self.angles) and self.angles[i]==angle:return self.speeds[i]
        if i==0 or i==len(self.angles):return None
        t=(angle-self.angles[i-1])/(self.angles[i]-self.angles[i-1])
        speed = math.sqrt((1 - t) * self.speeds[i-1] ** 2 + t * self.speeds[i] ** 2)
        return speed if self.speed_min-1e-9<=speed<=self.speed_max+1e-9 else None


def fit_plate_curve(plate, points, baseline, ranges):
    if plate != 'thick':raise ValueError('Unknown plate.')
    baseline=finite(baseline,'plate zero angle')
    zero=[p for p in points if p.get('role')=='calibration' and p.get('reference_speed_m_s')==0]
    if not zero:raise ValueError(f'{plate} requires an explicit zero window.')
    if any(abs(finite(p.get('mean_raw_angle_deg', p['mean_angle_deg']),'zero angle')-baseline)>max(2,3*finite(p['std_angle_deg'],'zero std')) for p in zero):
        raise ValueError(f'{plate} zero windows are inconsistent.')
    selected=[]
    for p in points:
        if p.get('role')!='calibration' or p.get('reference_speed_m_s')==0:continue
        speed=finite(p.get('reference_speed_m_s'),'reference speed')
        if ranges['overall_min_mps'] < speed <= ranges['overall_max_mps']:selected.append((speed,finite(p.get('mean_angle_deg'),'angle')))
    by_speed={}
    for speed,angle in selected:by_speed.setdefault(speed,[]).append(angle)
    if len(by_speed) < 3:
        raise ValueError(f'{plate} needs at least three distinct in-range calibration levels.')
    means=[]
    for speed,angles in sorted(by_speed.items()):
        if max(angles)-min(angles)>2:raise ValueError(f'{plate} has inconsistent repeat angles at {speed:g} m/s.')
        means.append((math.fsum(angles)/len(angles),speed))
    means.sort()
    angle_steps=[b[0]-a[0] for a,b in zip(means,means[1:])]
    speed_steps=[b[1]-a[1] for a,b in zip(means,means[1:])]
    if not all(step>0 for step in angle_steps) or not (all(step>0 for step in speed_steps) or all(step<0 for step in speed_steps)):
        raise ValueError(f'{plate} signed angle must be a monotonic function of speed.')
    validation=[p for p in points if p.get('plate')==plate and p.get('role')=='validation']
    if not validation:raise ValueError(f'{plate} requires independent validation.')
    angles=tuple(a for a,_ in means);speeds=tuple(v for _,v in means)
    curve=PlateCurve(plate,'',baseline,angles,speeds,min(speeds),max(speeds))
    usable=0
    for p in validation:
        speed=finite(p.get('reference_speed_m_s'),'validation speed')
        angle = finite(p.get('mean_angle_deg'), 'validation angle')
        if ranges['overall_min_mps'] < speed <= ranges['overall_max_mps'] and curve.predict(angle, measured_only=True) is not None:
            usable += 1
    if not usable:raise ValueError(f'{plate} has no usable in-range validation window.')
    return curve


def save_bundle(path,bundle):
    curves={}
    for plate,curve in bundle['curves'].items():
        curves[plate]=dict(profile_id=curve.calibration_profile_id,baseline_angle=curve.baseline_angle,
            angles=list(curve.angles),speeds=list(curve.speeds),speed_min=curve.speed_min,speed_max=curve.speed_max)
    write_json(path,dict(version=FORMAT_VERSION,angle_convention=ANGLE_CONVENTION,
                         setup_id=bundle['setup_id'],plate_ids=bundle['plate_ids'],
                         ranges=bundle['ranges'],curves=curves,zero_evidence=bundle.get('zero_evidence',{})))


def load_bundle(path,setup, *, keep_compatible=False):
    try:
        data = read_versioned(path)
    except UnsupportedFormatError as error:
        raise ValueError('Unsupported calibration format. Record and calibrate the thick plate.') from error
    if (data.get('angle_convention', ANGLE_CONVENTION) != ANGLE_CONVENTION
            or setup.get('angle_convention', ANGLE_CONVENTION) != ANGLE_CONVENTION):
        raise ValueError('Calibration angle convention is incompatible with this setup.')
    if data.get('plate_ids')!=setup['plate_ids'] and not keep_compatible:
        raise ValueError('Calibration bundle does not match this assembly/plate geometry.')
    if data.get('ranges')!=setup['calibration_ranges']:
        raise ValueError('Calibration domain changed. Record and calibrate the thick plate.')
    curves={}
    for plate,item in data.get('curves',{}).items():
        if plate != 'thick':raise ValueError('Unknown plate curve.')
        if item.get('profile_id') != setup['plate_ids'].get(plate):
            if keep_compatible and item.get('profile_id') == data.get('plate_ids', {}).get(plate):
                continue
            raise ValueError(f'{plate} calibration profile does not match its installed marker/geometry.')
        angles=tuple(map(float,item['angles']));speeds=tuple(map(float,item['speeds']))
        if len(angles)<3 or len(angles)!=len(speeds) or not all(math.isfinite(x) for x in angles+speeds):raise ValueError('Malformed plate curve.')
        speed_steps=[b-a for a,b in zip(speeds,speeds[1:])]
        if any(b<=a for a,b in zip(angles,angles[1:])) or not (all(step>0 for step in speed_steps) or all(step<0 for step in speed_steps)):
            raise ValueError('Plate curve must have increasing angles and a monotonic speed branch.')
        speed_min=float(item['speed_min']);speed_max=float(item['speed_max'])
        if speed_min!=min(speeds) or speed_max!=max(speeds):
            raise ValueError(f'{plate} model range metadata does not match its curve coverage.')
        ranges = data['ranges']
        if any(not ranges['overall_min_mps'] < speed <= ranges['overall_max_mps'] for speed in speeds):
            raise ValueError('Thick curve requires positive speeds in the calibration domain.')
        curves[plate]=PlateCurve(plate,item['profile_id'],finite(item['baseline_angle'], 'Zero baseline'),angles,speeds,
                                  speed_min,speed_max)
    return dict(version=FORMAT_VERSION,angle_convention=ANGLE_CONVENTION,
                setup_id=data['setup_id'],plate_ids=setup['plate_ids'],ranges=data['ranges'],
                curves=curves,zero_evidence={plate: evidence for plate, evidence in data.get('zero_evidence',{}).items()
                                            if plate in curves})


def write_plate_plot(path, plate, points, curve):
    """Write a per-plate SVG showing accepted camera summaries and its interpolation."""
    colour='#17823b'
    observed=[p for p in points if p.get('plate')==plate and p.get('role') in ('calibration','validation')
              and p.get('mean_angle_deg') is not None and p.get('reference_speed_m_s') is not None]
    xs=list(curve.angles)+[float(p['mean_angle_deg']) for p in observed]
    ys=list(curve.speeds)+[float(p['reference_speed_m_s']) for p in observed]
    zero_endpoint = curve.zero_segment_endpoint()
    if zero_endpoint is not None:
        xs.append(0)
        ys.append(0)
    xmin,xmax=min(xs),max(xs); ymin,ymax=min(ys),max(ys)
    xpad=max((xmax-xmin)*.08,.5); ypad=max((ymax-ymin)*.08,.2)
    xmin-=xpad;xmax+=xpad;ymin=max(0,ymin-ypad);ymax+=ypad
    left,right,top,bottom=80,690,65,470
    x=lambda value:left+(value-xmin)/(xmax-xmin)*(right-left)
    y=lambda value:bottom-(value-ymin)/(ymax-ymin)*(bottom-top)
    root=ET.Element('svg',xmlns='http://www.w3.org/2000/svg',width='850',height='560',viewBox='0 0 850 560',role='img')
    ET.SubElement(root,'title').text=f'{plate.title()} plate calibration curve'
    ET.SubElement(root,'rect',width='850',height='560',fill='white')
    group=ET.SubElement(root,'g',{'font-family':'sans-serif','font-size':'13','fill':'#17212b'})
    def text(px,py,value,**attrs):ET.SubElement(group,'text',x=str(px),y=str(py),**attrs).text=value
    text(left,28,f'{plate.title()} plate: speed versus signed angle from its own zero',**{'font-size':'18'})
    for i in range(6):
        xv=xmin+(xmax-xmin)*i/5;yv=ymin+(ymax-ymin)*i/5
        ET.SubElement(group,'line',x1=str(x(xv)),y1=str(top),x2=str(x(xv)),y2=str(bottom),stroke='#e5e7eb')
        ET.SubElement(group,'line',x1=str(left),y1=str(y(yv)),x2=str(right),y2=str(y(yv)),stroke='#e5e7eb')
        text(x(xv),bottom+20,f'{xv:.3g}',**{'text-anchor':'middle'})
        text(left-9,y(yv)+4,f'{yv:.3g}',**{'text-anchor':'end'})
    ET.SubElement(group,'line',x1=str(left),y1=str(bottom),x2=str(right),y2=str(bottom),stroke='#17212b')
    ET.SubElement(group,'line',x1=str(left),y1=str(top),x2=str(left),y2=str(bottom),stroke='#17212b')
    text((left+right)/2,525,'Signed angle from zero (degrees)',**{'text-anchor':'middle'})
    text(20,(top+bottom)/2,'Wind speed (m/s)',transform=f'rotate(-90 20 {(top+bottom)/2})',**{'text-anchor':'middle'})
    angles = [a + (b - a) * step / 30 for a, b in zip(curve.angles, curve.angles[1:]) for step in range(30)]
    angles.append(curve.angles[-1])
    ET.SubElement(group,'polyline',points=' '.join(f'{x(a):.2f},{y(curve.predict(a)):.2f}' for a in angles),
                  fill='none',stroke=colour,**{'stroke-width':'2'})
    if zero_endpoint is not None:
        angle, speed = zero_endpoint
        samples = [(angle * (step / 30) ** 2, speed * step / 30) for step in range(31)]
        ET.SubElement(group, 'polyline', points=' '.join(f'{x(a):.2f},{y(s):.2f}' for a, s in samples),
                      fill='none', stroke=colour, **{'stroke-width': '2', 'stroke-dasharray': '5 4'})
    for point in observed:
        role=point['role'];cx,cy=x(float(point['mean_angle_deg'])),y(float(point['reference_speed_m_s']))
        ET.SubElement(group,'circle',cx=str(cx),cy=str(cy),r='4',fill=colour if role=='calibration' else '#d56a12',
                      **{'data-role':role,'data-window':str(point.get('window_name',''))})
    ET.ElementTree(root).write(path,encoding='utf-8',xml_declaration=True)
