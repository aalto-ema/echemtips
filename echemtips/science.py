"""Quantitative analysis on complete programs and explicit sample windows."""
import numpy as np
from scipy.integrate import trapezoid
from scipy.optimize import curve_fit
from scipy.signal import welch

from .analysis_core import AnalysisError
from .analysis_tools import cv_selections, hop_selections, Selection
from .analysis_frames import cv_leg, it_surface_rows
from .program import pulses


def _column(rows,key):
    return rows.matrix[:,rows.columns.index(key)]


def _continuous(t,y):
    if len(t)<3 or not np.isfinite([t,y]).all(): return False
    dt=np.diff(t)
    return dt.min()>0 and dt.max()<=3*np.median(dt)


def voltammetry(rows, channel="current1_na", bounds=None, baseline=0., plateau=False):
    """Signed extrema and integrals over contiguous intervals only. Units V, nA, nC."""
    e,t,i=(_column(rows,k) for k in ("voltage1_v","elapsed_s",channel))
    if not _continuous(t,i) or not np.isfinite(e).all(): return {}
    mask=np.ones(len(e),bool) if not bounds else (e>=bounds[0])&(e<=bounds[1])
    if mask.sum()<3: return {}
    y=i-baseline
    pairs=mask[1:]&mask[:-1]
    result={}
    for name,signal in (("positive",y),("negative",-y)):
        j=int(np.argmax(np.where(mask,signal,-np.inf)))
        if signal[j]<=0: continue
        result[name+"_maximum_na" if name=="positive" else "negative_minimum_na"]=float(i[j])
        # Do not call a window endpoint or a vertex reversal an interior peak.
        distance=max(2,len(e)//100)
        if (distance<=j<len(y)-distance and mask[j-distance:j+distance+1].all() and
            (e[j]-e[j-distance])*(e[j+distance]-e[j])>0 and
            signal[j]>max(signal[j-distance],signal[j+distance])):
            result[name+"_peak_v"]=float(e[j])
            result[name+"_peak_na"]=float(y[j])
        # For opposite signs, integrate only up to the interpolated zero crossing.
        part=np.maximum(signal,0.)
        avg=.5*(part[1:]+part[:-1])
        crossed=signal[1:]*signal[:-1]<0
        avg[crossed]*=2*avg[crossed]/np.abs(np.diff(signal)[crossed])
        result[name+"_charge_nc"]=float(np.sum((avg*np.diff(t))[pairs]))
        result[name+"_area_na_v"]=float(np.sum((avg*abs(np.diff(e)))[pairs]))
    if "positive_peak_v" in result and "negative_peak_v" in result:
        result.update(delta_ep_v=abs(result["positive_peak_v"]-result["negative_peak_v"]),
                      peak_ratio=abs(result["positive_peak_na"]/result["negative_peak_na"]))
    result["net_charge_nc"]=float(np.sum(((y[1:]+y[:-1])*.5*np.diff(t))[pairs]))
    if plateau and mask.sum()>=30:
        x,v=e[mask],y[mask]
        n=max(4,len(v)//10)
        low,high=np.median(v[:n]),np.median(v[-n:])
        span=abs(high-low)
        if span>0 and (np.all(np.diff(x)>=0) or np.all(np.diff(x)<=0)) and max(np.ptp(v[:n]),np.ptp(v[-n:]))<.15*span:
            half=v-(low+high)/2
            j=np.flatnonzero((half[:-1]*(high-low)<0)&(half[1:]*(high-low)>=0))
            if len(j)==1:
                k=j[0]
                result.update(terminal_plateau_na=float(high),
                    half_wave_v=float(x[k]-half[k]*(x[k+1]-x[k])/(half[k+1]-half[k])))
    return result


def transient(t,i, bounds=None, at=0.,baseline=0.,fit=True):
    """Measure an isolated pulse in seconds. Fit a bounded single exponential."""
    t,i=np.asarray(t),np.asarray(i)-baseline
    mask=np.ones(len(t),bool) if not bounds else (t>=bounds[0])&(t<=bounds[1])
    t,i=t[mask],i[mask]
    if not _continuous(t,i): return {}
    result=dict(mean_na=float(i.mean()),final_na=float(i[-1]),tail_mean_na=float(i[-max(1,len(i)//10):].mean()),
                decay_na=float(i[0]-i[-1]),charge_nc=float(trapezoid(i,t)),
                first_sample_s=float(t[0]),last_sample_s=float(t[-1]))
    if t[0]<=at<=t[-1]: result["at_time_na"]=float(np.interp(at,t,i))
    if fit and len(t)>=10 and np.ptp(i)>1e-12:
        x=t-t[0]
        def _decay(x,offset,amplitude,tau):
            return offset+amplitude*np.exp(-x/tau)
        try:
            dt=float(np.median(np.diff(t)))
            params,_=curve_fit(_decay,x,i,p0=(i[-1],i[0]-i[-1],x[-1]/3),
                bounds=([-np.inf,-np.inf,dt/2],[np.inf,np.inf,10*x[-1]]),max_nfev=500)
            r2=1-np.sum((i-_decay(x,*params))**2)/np.sum((i-i.mean())**2)
            result["fit_r_squared"]=float(r2)
            if r2>=.9 and dt<=params[2]<=x[-1]: result["tau_s"]=float(params[2])
        except (ValueError,RuntimeError,FloatingPointError): pass
    return result


def measurements(ds,*,cycle=1,leg=-1,pulse=1,bounds=None,at=0.,baseline=0.,channel="current1_na",fit=True):
    """One row per selected cycle and location, including unresolved measurements."""
    p=ds.metadata.get("parameters") or {}
    it="step_hold_s" in p
    if it:
        groups=hop_selections(ds) or ([] if (ds.metadata.get("scan_grid") or {}).get("pixels") else [Selection("Single",ds.rows,"recording")])
        steps=pulses(p)
        period=sum(v[1] for v in steps)
    else:
        groups=[g for g in cv_selections(ds) if g.cycle==cycle]
    records=[]
    for group in groups:
        result={}
        if it:
            match=it_surface_rows(ds,group)
            if match is None and pulse==1 and p.get("cycles",1)==cycle==1:
                from .analysis_surface_z import stationary_pulse_rows
                rows=stationary_pulse_rows(ds,group)
                if rows is not None:
                    time=_column(rows,"elapsed_s")
                    time=time-time[0]
                    if time[-1]>=.95*steps[1][1]:
                        result=transient(time,_column(rows,channel),bounds,at,baseline,fit)
                        if result: result["timing"]="Observed stationary pulse only"
            if match and cycle<=p.get("cycles",1):
                rows,start=match
                time=_column(rows,"elapsed_s")-start-(cycle-1)*period
                duration=period if pulse<0 else steps[pulse][1]
                if pulse>=0: time=time-sum(s[1] for s in steps[:pulse])
                keep=(time>=-1e-10)&(time<duration-1e-10)
                result=transient(time[keep],_column(rows,channel)[keep],bounds,at,baseline,fit and pulse>=0)
        else:
            try: rows=group.rows if leg<0 else cv_leg(ds,group,leg)
            except AnalysisError: continue
            result=voltammetry(rows,channel,bounds,baseline,leg>=0 or p.get("waveform")=="LSV")
        records.append(dict(scan_pixel=int(group.pixel),cycle=cycle,trace=group.label,
                            status="measured" if result else "unresolved",**result))
    return records


def quality(ds,channel="current1_na"):
    """Advisory flags based on recorded evidence. Missing data stay unclassified."""
    from .analysis_area import estimate_landings,RetractionConfig
    from .analysis_topography import contact_points
    grid=ds.metadata.get("scan_grid") or {}
    params=ds.metadata.get("parameters") or {}
    attempts={a["scan_pixel"]:a for a in params.get("attempts",[])}
    accepted={e.get("point") for e in params.get("motion_events",[]) if e.get("kind")=="operator_contact"}
    settings=ds.metadata.get("settings") or {}
    sensitivity=settings.get(channel.replace("_na","_v_per_na"))
    limit=10/sensitivity if settings.get("mode")=="NI FPGA" and sensitivity and sensitivity>0 else np.inf
    hops=hop_selections(ds)
    groups={g.pixel:g for g in hops}
    cycles=cv_selections(ds)
    count={}
    for g in cycles: count[g.pixel]=count.get(g.pixel,0)+1
    z={r["scan_pixel"]:r["value"] for r in contact_points(ds,cycles,hops)}
    areas={r["scan_pixel"]:r for r in estimate_landings(ds,RetractionConfig(channel=channel))}
    rows=[]
    for pixel in grid.get("pixels",[]):
        k=pixel["scan_pixel"]
        if k<0 or (k not in groups and k not in attempts and "status" not in pixel): continue
        a=attempts.get(k,{})
        group=groups.get(k)
        flags=[]
        if k in accepted: flags.append("Operator accepted")
        if pixel.get("status")=="no_contact" or pixel.get("contact_detected") is False:
            flags.append("No confirmed contact")
        elif pixel.get("valid") is False: flags.append("Rejected")
        elif not group: flags.append("No recorded samples")
        elif ("step_hold_s" in params and it_surface_rows(ds,group) is None or
              "step_hold_s" not in params and count.get(k,0)<params.get("cycles",1)):
            flags.append("Unverified program timing")
        if group:
            y=_column(group.rows,channel)
            if not np.isfinite(y).all() or np.max(abs(y))>=.999*limit: flags.append("Abnormal current")
        if (k in z and "start_z_um" in params and abs(z[k]-params["start_z_um"])<.1) or a.get("quality_warning") or (a.get("contact_z_um") is not None and
            abs(a["contact_z_um"]-a.get("travel_z_um",params.get("start_z_um",0)))<.1):
            flags.append("Check early contact")
        area=areas.get(k,{})
        if area and area.get("status")!="estimated": flags.append("Uncertain detachment")
        rows.append(dict(scan_pixel=k,flags=len(flags),review=" · ".join(flags) or "No flags",
                         contact_z_um=z.get(k),diameter_um=area.get("diameter_um"),
                         reason=a.get("reason",""),detachment=area.get("reason","")))
    return rows


def noise(t,i,threshold_pa=5.):
    """Estimate baseline and PSD on one uniformly sampled quiet interval."""
    t,i=np.asarray(t),np.asarray(i)
    dt=np.diff(t)
    if len(t)<16 or not np.isfinite([t,i]).all() or dt.min()<=0 or np.max(abs(dt/np.median(dt)-1))>.05:
        raise ValueError("Select at least 16 contiguous samples with uniform time spacing.")
    x=t-t[0]
    slope,offset=np.polyfit(x,i,1)
    residual=i-offset-slope*x
    f,power=welch(residual,fs=1/np.median(dt),nperseg=min(8192,len(t)))
    above=abs(i)*1000>=threshold_pa
    threshold=max(abs(offset),abs(offset+slope*x[-1]))+6*residual.std()
    return dict(mean_na=float(i.mean()),std_na=float(i.std()),rms_noise_na=float(np.sqrt(np.mean(residual**2))),
                peak_to_peak_na=float(np.ptp(i)),drift_na_s=float(slope),
                dominant_hz=float(f[1+np.argmax(power[1:])]) if power[1:].max()>0 else None,
                crossings_s=float(np.count_nonzero(~above[:-1]&above[1:])/x[-1]),
                suggested_magnitude_pa=float(threshold*1000)),f,power


def compare_conditions(source, options, excluded=()):
    """Compare raw programmed responses with condition and spatial identities intact."""
    from .analysis_conditions import condition_dataset
    records=[]
    for index,recipe in enumerate(source.metadata["parameters"]["recipes"]):
        try: ds=condition_dataset(source,index)
        except AnalysisError: continue
        for row in measurements(ds,**options):
            if row["scan_pixel"] in excluded: continue
            records.append(dict(row,condition=index+1,recipe=recipe["name"],
                **{"program_"+k:v for k,v in recipe.items() if isinstance(v,(int,float,str))}))
    return records


def statistics(records,metric):
    """Summarize replicates and flag robust outliers without removing them."""
    result=[]
    for k in sorted({r["condition"] for r in records}):
        rows=[r for r in records if r["condition"]==k and r.get(metric) is not None]
        if not rows: continue
        values=np.array([r[metric] for r in rows])
        med=np.median(values)
        mad=1.4826*np.median(abs(values-med))
        flagged=[r["scan_pixel"] for r in rows if len(rows)>=5 and mad>0 and abs(r[metric]-med)>3.5*mad]
        result.append(dict(condition=k,recipe=rows[0]["recipe"],n=len(rows),mean=float(values.mean()),
                           sd=float(values.std(ddof=1)) if len(rows)>1 else None,
                           median=float(med),suspect_pixels=str(flagged)))
    return result


def replay(parameters,step):
    """Reconstruct the GP at a prefix of a saved run using its original objectives."""
    from .adaptive import AdaptiveParameters, propose
    params=AdaptiveParameters(**{k:parameters[k] for k in ("x_min_um","x_max_um","y_min_um","y_max_um",
        "minimum_spacing_um","strategy","survey") if k in parameters})
    attempts=parameters["attempts"][:step]
    valid=[a for a in attempts if a.get("valid") and a.get("objective_na") is not None]
    result=dict(attempts=attempts,measured=[(*a["xy"],a["objective_na"]) for a in valid])
    if len(valid)>=3:
        model=propose(params,attempts,final=True)
        xy=np.array(model["candidate_xy"])
        mean=np.array(model["mean_na"])
        sd=np.array(model["sd_na"])
        mapping=params.strategy=="Mapping" or params.strategy=="Balanced" and len(attempts)%2==0
        scores=sd if mapping else mean+2*sd
        old=np.array([a["xy"] for a in attempts])
        legal=np.min(np.linalg.norm(xy[:,None]-old[None,:],axis=2),axis=1)>=params.minimum_spacing_um
        result.update(predicted=np.column_stack((xy,mean)),uncertainty=np.column_stack((xy,sd)),
                      acquisition=np.column_stack((xy[legal],scores[legal])),
                      criterion="Uncertainty" if mapping else "Mean + 2σ",mean_sd=float(sd.mean()))
    return result


def benchmark(points,budget=30,strategy="Hotspots"):
    """Retrospective fixed-candidate sampling, using only observations already selected."""
    from .adaptive import AdaptiveParameters, propose
    sites=sorted(points,key=lambda p:(p["y_um"],p["x_um"]))
    xy=np.array([(p["x_um"],p["y_um"]) for p in sites])
    y=abs(np.array([p["value"] for p in sites]))
    if len(xy)<5 or np.any(np.ptp(xy,axis=0)<=0) or not np.isfinite(y).all():
        raise ValueError("Select a two-dimensional map with at least five finite sites.")
    if len(xy)>10000: raise ValueError("Crop the benchmark to at most 10,000 sites.")
    class _Grid(AdaptiveParameters):
        def candidates(self):
            """Query only positions with known experimental ground truth."""
            return xy
    params=_Grid(x_min_um=xy[:,0].min(),x_max_um=xy[:,0].max(),y_min_um=xy[:,1].min(),
                 y_max_um=xy[:,1].max(),minimum_spacing_um=1e-10,strategy=strategy)
    attempts=[]
    result=[]
    seeds=params.survey_points()
    remaining=np.ones(len(xy),bool)
    best=raster=0.
    for j in range(min(budget,len(xy))):
        target=seeds[j] if j<len(seeds) else propose(params,attempts)["xy"]
        if target is None: break
        k=int(np.argmin(np.where(remaining,np.linalg.norm(xy-target,axis=1),np.inf)))
        remaining[k]=False
        attempts.append(dict(xy=xy[k].tolist(),valid=True,objective_na=float(y[k])))
        best=max(best,y[k])
        raster=max(raster,y[j])
        result.append(dict(landing=j+1,scan_pixel=sites[k]["scan_pixel"],adaptive_best=float(best),
                           raster_best=float(raster),known_maximum=float(y.max())))
    return result
