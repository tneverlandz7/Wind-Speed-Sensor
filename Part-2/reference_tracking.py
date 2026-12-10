"""The single same-frame detector used by setup, recording and measurement."""
from dataclasses import dataclass, field
import math

import cv2
import numpy as np

from colour_processing import colour_masks
from marker_profiles import DISPLAY_COLOURS, PLATE_ROLES, ROLES
from rectangular_marker import fit_rectangular_marker, reference_angle


@dataclass
class ReferenceTrackingConfig:
    roi: tuple
    profiles: object
    templates: dict
    enabled: dict
    alignment: dict | None = None
    fixed_area_ratios: dict = field(default_factory=dict)

    def __post_init__(self):
        if set(self.enabled)!=set(PLATE_ROLES) or any(type(v) is not bool for v in self.enabled.values()) or not any(self.enabled.values()):
            raise ValueError('Enable thin, thick or both plates.')
        if len(self.roi)!=4 or any(type(v) is not int for v in self.roi) or min(self.roi[:2])<0 or min(self.roi[2:])<=0:
            raise ValueError('ROI must be nonnegative x/y and positive integer width/height.')


@dataclass
class PlateObservation:
    valid: bool = False
    status: str = 'not_visible'
    reference_angle_deg: float | None = None
    centre: tuple | None = None
    line: tuple | None = None
    fit: object | None = None


@dataclass
class AssemblyObservation:
    status: str
    references: dict
    masks: dict
    raw_masks: dict
    plates: dict
    reference_span: float | None = None

    @property
    def valid(self):
        return any(p.valid for p in self.plates.values())


def reference_geometry(yellow_xy, red_xy, marker_xy):
    span=math.dist(yellow_xy,red_xy)
    radius=math.dist(yellow_xy,marker_xy)
    if span<50 or radius<20: raise ValueError('Degenerate reference geometry.')
    return dict(reference_angle_deg=reference_angle(yellow_xy,red_xy,marker_xy),
                reference_span=span,radius_ratio=radius/span)


def detect_reference_markers(frame, config):
    x,y,w,h=config.roi
    if x+w>frame.shape[1] or y+h>frame.shape[0]: raise ValueError('Crop exceeds frame.')
    masks,raw_masks,refs={}, {}, {}
    for role in ROLES:
        enabled=role not in PLATE_ROLES.values() or config.enabled[next(k for k,v in PLATE_ROLES.items() if v==role)]
        raw=np.zeros(frame.shape[:2],np.uint8); processed=raw.copy()
        if enabled:
            a,b=colour_masks(frame[y:y+h,x:x+w],config.profiles.roles[role])
            raw[y:y+h,x:x+w],processed[y:y+h,x:x+w]=a,b
        raw_masks[role],masks[role]=raw,processed
    error=None
    for role in ('yellow','red'):
        contours,_=cv2.findContours(masks[role],cv2.RETR_EXTERNAL,cv2.CHAIN_APPROX_SIMPLE)
        contours=[c for c in contours if cv2.contourArea(c)>=config.profiles.roles[role].min_area]
        status='ok' if len(contours)==1 else ('not_visible' if not contours else 'ambiguous')
        centre=None; area=None
        if len(contours)==1:
            c=contours[0]; bx,by,bw,bh=cv2.boundingRect(c)
            moments=cv2.moments(c); area=moments['m00']
            if bx<=x or by<=y or bx+bw>=x+w or by+bh>=y+h: status='crop boundary'
            elif area>0: centre=(moments['m10']/area,moments['m01']/area)
            else: status='empty'
        refs[role]=dict(status=status,centre=centre,area=area)
        if status!='ok': error=f'{DISPLAY_COLOURS[role]}: {status}'
    span=None
    if error is None:
        span=math.dist(refs['yellow']['centre'],refs['red']['centre'])
        if span<50: error='reference span too small'
        else:
            for role in ('yellow','red'):
                if role in config.fixed_area_ratios and abs(refs[role]['area']/span**2/config.fixed_area_ratios[role]-1)>.25:
                    error=f'{DISPLAY_COLOURS[role]}: reference area changed'
                if config.alignment and math.dist(refs[role]['centre'],config.alignment[role])>max(2,.01*math.dist(config.alignment['yellow'],config.alignment['red'])):
                    error=f'{DISPLAY_COLOURS[role]}: camera moved; realign'
    plates={}
    for plate,role in PLATE_ROLES.items():
        if not config.enabled[plate]: plates[plate]=PlateObservation(status='disabled'); continue
        if error: plates[plate]=PlateObservation(status=error); continue
        if plate not in config.templates: plates[plate]=PlateObservation(status='template_required'); continue
        fit=fit_rectangular_marker(raw_masks[role],masks[role],refs['yellow']['centre'],refs['red']['centre'],
                                  config.templates[plate],config.roi,{'min_area':config.profiles.roles[role].min_area})
        plates[plate]=PlateObservation(fit.valid,fit.status,fit.angle_deg,fit.centre,
                                      (refs['yellow']['centre'],fit.centre) if fit.valid else None,fit)
    return AssemblyObservation(error or 'ok',refs,masks,raw_masks,plates,span)
