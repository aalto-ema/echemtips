"""Acquisition batch boundary shared by graphical and headless workflows."""
from dataclasses import dataclass, field
from .experiments import ExperimentState as State


@dataclass
class Batch:
    """One state update plus acquisition-time sample context."""
    update: object = None
    stages: list = field(default_factory=list)


def advance(key, experiment, samples, previous=None):
    """Advance exactly once, retaining the stage at acquisition for rendering."""
    e = experiment
    if not e.active:
        return None
    if key in ("adaptive","adaptive_it","cv"):
        return Batch(e.tick_samples(samples))
    if key in ("approach_cv","approach_cv_series"):
        if not samples:
            if previous is not None and e.backend.hardware_approach_cv_required:
                return Batch(e.tick(previous))
            return None
        stages = []
        for sample in samples:
            stage = e.backend.hardware_approach_context(sample.line_number) if e._hardware_sequence else ""
            if key == "approach_cv_series":
                e.tag_cv_sample(sample)
            stages.append((e.state,stage))
        return Batch(e.tick(samples[-1]), stages)
    if key in ("scan_cv","combinatorial_cv"):
        if not samples:
            return None
        if e._hardware:
            update = e.tick_samples(samples)
            return Batch(update,[e.backend.hardware_scan_context(s.line_number) for s in samples])
        point, state = e.point_index, e.state
        for sample in samples:
            e._tag(sample,point)
        stages = [(point,"approach" if state == State.APPROACHING else
                   "cv" if state == State.CV and s is samples[-1] else "") for s in samples]
        return Batch(e.tick_samples([samples[-1]]),stages)
    if key not in ("approach","approach_it","scan_it","combinatorial_it"):
        raise ValueError(f"No sample handler for {key}")
    scan = key in ("scan_it","combinatorial_it")
    batch = Batch()
    for s in samples:
        if e._hardware:
            batch.stages.append(e.backend.hardware_program_context(s.line_number))
            continue
        state = e.state
        point = e.point_index if scan else -1
        batch.update = e.tick_samples([s])
        stage = "it" if State.IT in (state,e.state) else "approach" if state == State.APPROACHING else ""
        batch.stages.append((s.scan_pixel if s.scan_pixel >= 0 else point,stage))
    if e._hardware or (not samples and key=="approach_it"):
        batch.update = e.tick_samples(samples)
    return batch


def tag_tail(recorder, experiments, backend, samples):
    """Preserve marker and rate identities even when a final drain follows completion."""
    # Final drains can arrive after the experiment becomes inactive. Keep
    # their marker tags too, so no tail samples leak into analysis plots.
    if recorder.active and recorder.name in {"Scan Hopping CV", "Scan Hopping IT", "Combinatorial Scan Hopping CV", "Combinatorial Scan Hopping IT"}:
        scan_cv = recorder.name.endswith("Scan Hopping CV")
        prefix = "combinatorial_" if recorder.name.startswith("Combinatorial") else "scan_"
        experiment = experiments[prefix + ("cv" if scan_cv else "it")]
        for sample in samples:
            if sample.scan_pixel != -1:
                continue
            if experiment._hardware:
                context = backend.hardware_scan_context if scan_cv else backend.hardware_program_context
                point = context(sample.line_number)[0]
            else:
                point = min(experiment.point_index, len(experiment._grid) - 1)
            if 0 <= point < len(experiment._grid):
                experiment._tag(sample, point)
    if recorder.active and recorder.name == "Approach + CV scan-rate series" and backend.hardware_approach_cv_required:
        for sample in samples:
            context = backend.hardware_approach_context(sample.line_number)
            if context.startswith("cv:"):
                sample.cv_rate_index = int(context.split(":")[1])
