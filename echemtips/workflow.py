"""Review and compare settings without commanding a device."""
import math
from statistics import mean, pstdev


def baseline_report(samples, p):
    """Check both polarities of measured current against the configured magnitude."""
    if p.feedback_channel not in ("Current 1", "Current 2"):
        return "Select a current channel for baseline diagnostics."
    key = "current1_na" if p.feedback_channel == "Current 1" else "current2_na"
    threshold = abs(getattr(p, "feedback_threshold_na", getattr(p,"feedback_threshold",0)))*1000
    values = []
    for sample in reversed(samples):
        if samples[-1].elapsed_s - sample.elapsed_s > 5:
            break
        if not math.isfinite(sample.voltage1_v) or abs(sample.voltage1_v-p.approach_voltage_v) > .002:
            break
        value = getattr(sample,key)*1000
        if not math.isfinite(value):
            break
        values.append(value)
    if len(values) < 10:
        return f"Insufficient idle samples near {p.approach_voltage_v:g} V. Verify E1 in Watch current."
    hits = sum(abs(i) >= threshold for i in values)
    return (f"{p.feedback_channel} at {p.approach_voltage_v:g} V · mean {mean(values):+.3g} pA · "
            f"AC RMS {pstdev(values):.3g} pA · range {min(values):+.3g} to {max(values):+.3g} pA"
            f"\n{hits}/{len(values)} samples at or beyond ±{threshold:g} pA. Verify amplifier gain and filter.")
