"""Shared chronological electrochemical program and preview calculations."""
import math

LEG_NAMES = ("Start → Vertex 1", "Vertex 1 → Vertex 2", "Vertex 2 → Start")


def vertices(p):
    """Read standalone and contact-program vertices in the active reference."""
    get = p.get if isinstance(p, dict) else lambda key, default=None: getattr(p, key, default)
    s, a, b = (get("cv_"+k, get(k)) for k in ("start_v", "vertex1_v", "vertex2_v"))
    return float(s), float(a), float(s if b is None and get("waveform")=="LSV" else b)


def sweeps(p):
    """List chronological start and end pairs for one cycle."""
    s, a, b = vertices(p)
    mode = p.get("waveform") if isinstance(p, dict) else p.waveform
    return ((s,a),) if mode == "LSV" else ((s,a),(a,b),(b,s))


def sweep_targets(p):
    """Expand repeated cycles at every rate for stationary or spatial execution."""
    return [end for _,end in sweeps(p)] * getattr(p,"total_cv_cycles",p.cycles)


def timed_steps(p):
    """Compile the shared pulse sequence with conditioning once per landing."""
    return p.conditioning_steps('pre') + list(pulses(p))*p.cycles + p.conditioning_steps('post')


def cycle_seconds(p, rate=None):
    """Return one sweep or CV duration at the selected scan rate."""
    if rate is None:
        rate = getattr(p, "cv_scan_rate_v_s", getattr(p, "scan_rate_v_s", None))
    return sum(abs(a-b) for a,b in sweeps(p))/rate


def pulses(p):
    """Return one I–t cycle, excluding conditioning holds."""
    get = p.__getitem__ if isinstance(p,dict) else lambda key: getattr(p,key)
    return tuple((get(key+"_potential_v"), get(key+"_hold_s"), label)
                 for key,label in (("initial","initial"), ("step","pulse"), ("return","return")))


def preview(p, settings):
    """Return sequence labels and approximate time/storage for operator planning."""
    dt = settings.effective_period_s
    parts, phases = [f"{dt*1000:g} ms/sample"], []
    approach = hasattr(p, "start_z_um")
    if approach:
        phases.append("Approach")
        if getattr(p,"settling_time_s",0): phases.append("Settle")
    if getattr(p,"pre_hold_enabled",False): phases.append("Pre-hold")
    duration = 0.
    if hasattr(p, "it_steps"):
        cycle = sum(step[1] for step in pulses(p))
        duration = cycle*p.cycles
        phases.append(f"I–t × {p.cycles}")
    elif hasattr(p,"waveform"):
        cycle = cycle_seconds(p)
        rates = getattr(p, "cv_rates", None)
        duration = p.cycles * (sum(cycle_seconds(p,r) for r in rates) if rates else cycle)
        phases.append(f"{p.waveform} × {p.cycles}" + (f" × {len(rates)} rates" if rates and len(rates)>1 else ""))
    else:
        cycle = 0
    if cycle and not getattr(p,"recipes",None):
        parts.append(f"≈ {round(cycle/dt):,} samples/cycle" + (" at first rate" if getattr(p,"scan_rates_v_s",None) else ""))
    if getattr(p,"post_hold_enabled",False): phases.append("Post-hold")
    if approach and getattr(p,"retract_after",True): phases.append("Retract")
    duration += getattr(p,"settling_time_s",0) + getattr(p,"conditioning_duration",lambda:0)()
    if hasattr(p,"max_landings"):
        parts.append(f"{len(p.survey_points())} seeds · ≤ {p.max_landings} landings · {p.minimum_spacing_um:g} µm minimum spacing")
        parts.append(f"Seed program ≈ {duration*len(p.survey_points()):.0f} s + travel · budget {p.max_duration_s/60:g} min")
        duration = p.max_duration_s
    elif hasattr(p,"execution_point_count"):
        parts.append(f"{p.point_count} sites + {p.execution_point_count-p.point_count} marker · ΔXY {p.spacing_um[0]:g} × {p.spacing_um[1]:g} µm")
        if p.marker_enabled:
            x,y=p.marker_position()
            xs=(p.x_start_um,p.x_end_um,x)
            ys=(p.y_start_um,p.y_end_um,y)
            parts.append(f"With marker X {min(xs):g}–{max(xs):g}, Y {min(ys):g}–{max(ys):g} µm")
        duration = p.estimated_known_duration_s()
        parts.append((f"≈ {duration:.1f} s" if duration < 60 else f"≈ {duration/60:.1f} min") + " + first move and approach")
    elif duration:
        parts.append(f"Program {duration:g} s" + (" + travel" if approach else ""))
    if duration>0 and math.isfinite(duration):
        parts.append(f"≈ {duration/dt*120/1e6:.2f} MB before compression (estimate)")
    return phases, " · ".join(parts)
