"""Shared quantitative map calculations for interactive and offline use."""
import numpy as np
from .analysis_core import AnalysisError
from .analysis_tools import hop_map
from .analysis_frames import prepare_frames
from .analysis_topography import contact_points, transform_points, scan_origin
from .analysis_crop import inside, grid_spacing


def calculate_map(dataset,cv_groups,hop_groups,*,statistic,channel,cycle,leg,potential,
                  crop=None,relative=False,flatten=False,height=False,cache=None,excluded=()):
    """Return plotted values, selected geometry and provenance without a Qt dependency."""
    objective=statistic=="Recorded adaptive objective"
    cv=statistic=="CV at potential"
    contact=statistic=="Contact Z (surface estimate)"
    points=[]
    if objective:
        p = dataset.metadata["parameters"]
        channel = "current2_na" if p.get("objective_channel") == "Current 2" else "current1_na"
        points = [dict(scan_pixel=a["scan_pixel"], x_um=a["xy"][0], y_um=a["xy"][1],
                            value=a["objective_na"], samples=1)
                       for a in p["attempts"] if a.get("valid") and a.get("objective_na") is not None]
        if not points:
            raise AnalysisError("No valid recorded objectives. Inspect the adaptive decision log.")
    elif contact:
        channel = "z_um"
        if cache is None:
            cache = contact_points(dataset, cv_groups, hop_groups)
        points = list(cache)
    elif cv:
        if channel not in {"current1_na", "current2_na", "current_density1_ma_cm2", "current_density2_ma_cm2"}: raise AnalysisError("Choose a current or current-density channel for CV potential maps.")
        points = prepare_frames(dataset, cv_groups, channel=channel, cycle=cycle,
                                     leg=leg, axis=[potential]).points(0)
    elif statistic in ("Pulse mean", "Surface I–t mean"):
        from .analysis_frames import it_surface_rows
        from .analysis_tools import hop_selections
        coordinates = {p['scan_pixel']: p for p in dataset.metadata.get('scan_grid', {}).get('pixels', [])}
        for group in hop_groups or hop_selections(dataset):
            match = it_surface_rows(dataset, group)
            if match is None or group.pixel not in coordinates: continue
            rows, origin = match
            values = rows.matrix[:, rows.columns.index(channel)]
            if statistic == "Pulse mean":
                from .program import pulses
                steps = pulses(dataset.metadata["parameters"])
                local = (rows.matrix[:, rows.columns.index("elapsed_s")]-origin) % sum(s[1] for s in steps)
                values = values[(local >= steps[0][1]) & (local < steps[0][1]+steps[1][1])]
            values = values[np.isfinite(values)]
            if len(values):
                pixel = coordinates[group.pixel]
                points.append(dict(scan_pixel=group.pixel, x_um=pixel['x_um'], y_um=pixel['y_um'], value=float(np.mean(values)), samples=len(values)))
    else:
        points = hop_map(dataset, channel, statistic, hop_groups)
    if not points:
        from .analysis_surface_z import contact_failure_reason
        raise AnalysisError(contact_failure_reason(dataset, cv_groups, hop_groups) if contact else
                            'No usable hops for this selection. CV maps need complete cycles crossing the selected potential.')
    pixels=dataset.metadata["scan_grid"]["pixels"]
    spacing=grid_spacing((p["x_um"],p["y_um"]) for p in pixels)
    points=[p for p in points if p["scan_pixel"] not in excluded]
    if not points: raise AnalysisError("All usable sites were excluded from this map.")
    points = [p for p in points if inside(p['x_um'], p['y_um'], crop)]
    pixels = [p for p in pixels if inside(p['x_um'], p['y_um'], crop)]
    if not points: raise AnalysisError('No usable hops inside the XY crop; reset or adjust Crop XY.')
    origin = scan_origin(dataset, coordinates=[(p['x_um'],p['y_um']) for p in pixels],
                         spacing=spacing) if relative else (0., 0.)
    points, transforms = transform_points(points, origin=origin,
        flatten=contact and flatten, height=contact and height)
    pixels = [dict(p, x_um=p['x_um']-origin[0], y_um=p['y_um']-origin[1]) for p in pixels]
    return points,pixels,transforms,channel,cache
