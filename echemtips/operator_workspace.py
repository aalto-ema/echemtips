"""Operator-facing readiness, event history and run review; no device commands."""
from collections import deque
from datetime import datetime
import json
import time
from pathlib import Path
from PySide6 import QtCore, QtGui, QtWidgets as Q


class OperatorWorkspace(QtCore.QObject):
    """Observe control state without owning acquisition or FPGA execution."""
    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.events = deque(maxlen=2000)
        self.recent = deque(maxlen=20000)
        self.baseline_time = 0.
        self.last_sample = None
        self.last_update = None
        self.recovery_required = False
        self.state = app.mode_badge
        self.state.setAccessibleName('Instrument readiness and recording status')
        app.execution_label.hide()
        menu = app.menuBar().addMenu('Instrument')
        menu.addAction('Event history / support report…', self.history)
        menu.addAction('Measured / commanded position details…', self.readback_details)
        menu.addAction('Show current recording in folder', self.show_recording)
        menu.addAction('Open data folder', lambda: QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(Path(app.settings.save_directory).expanduser().resolve()))))
        advanced = menu.addMenu('Advanced controls')
        action = advanced.addAction('End current waypoint', app.end_current_waypoint)
        menu.aboutToShow.connect(lambda: action.setEnabled(app.next_waypoint_button.isEnabled()))
        app.next_waypoint_button.hide()
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(300)
        self.refresh()

    def record(self, message, level='info'):
        """Retain bounded diagnostic history; disk failure never interrupts motion."""
        event = dict(time=datetime.now().astimezone().isoformat(timespec='seconds'), level=level, message=str(message))
        self.events.append(event)
        try:
            path = self.app.store.path.with_name('operator-events.jsonl')
            if path.exists() and path.stat().st_size > 2_000_000:
                path.replace(path.with_suffix('.previous.jsonl'))
            with path.open('a', encoding='utf-8') as stream:
                stream.write(json.dumps(event) + '\n')
        except OSError:
            pass

    def reason(self):
        """Return the current reason a new experiment cannot start."""
        a = self.app
        if not a.backend.connected: return 'Connect the instrument'
        if self.recovery_required: return 'Recovery required: disconnect and reconnect the FPGA'
        if a.any_experiment_active: return 'An experiment is running'
        if a.recorder.active: return 'Finish the active recording'
        return ''

    def refresh(self):
        """Keep controls consistent with execution ownership and readback freshness."""
        a = self.app
        reason = self.reason()
        state = ('Disconnected' if not a.backend.connected else 'Recovery required' if self.recovery_required
                 else 'Paused' if a.any_experiment_active and 'paused' in a.execution_label.text().lower() else 'Running' if a.any_experiment_active else 'Recording' if a.recorder.active else 'Ready')
        recording = a.recorder.output_path
        suffix = (' · Recording: ' + recording.name) if a.recorder.active and recording else ''
        recording_state = f' · REC {a.recorder.sample_count:,} samples' if a.recorder.active else ''
        if a.recorder.active:
            pending = getattr(a.recorder,"backlog",0)
            suffix += f" · {pending:,} samples queued"
            if pending>4096: recording_state += f" · {pending:,} queued"
            if recording:
                try: suffix += f" · {recording.stat().st_size/1e6:.2f} MB"
                except OSError: pass
        self.state.setText(f'{state}{recording_state}' if a.backend.connected else "")
        a.connection_label.setToolTip(a.execution_label.text())
        paused = "paused" in a.execution_label.text().lower() or getattr(a,"operator_paused",False)
        a.pause_button.setVisible(not paused and a.backend.capabilities.pause_resume)
        a.resume_button.setVisible(paused and a.backend.capabilities.pause_resume)
        self.state.setToolTip((reason or 'Ready for a new experiment') + suffix)
        self.state.setStyleSheet('padding: 1px 5px; font-weight: bold;' + ('color: #a95e06;' if a.settings.mode == 'Simulation' else ''))
        for page in a.pages.loaded.values():
            if hasattr(page, 'experiment_key') and page.experiment_key:
                if hasattr(page,"overview") and page.overview.isVisible():
                    page.overview.refresh()
                layout = page.body.layout()
                setup = getattr(page, "setup_panel", None) or (layout.itemAt(0).widget() if layout and layout.count() else None)
                if setup: setup.setEnabled(not page.experiment.active)
                if hasattr(page, 'start_button'):
                    issue = getattr(getattr(page,"setup_ui",None),"problem","")
                    problem = reason or issue
                    if getattr(page, 'combinatorial', False) and not page._recipe_plan:
                        problem = problem or 'Configure the recipe plan first'
                    params = getattr(getattr(page,"setup_ui",None),"baseline_params",None)
                    warning = "" if problem else self._idle_warning(params)
                    if page.state_label.text() in ("Ready","Check setup","Unavailable","Check baseline"):
                        page.state_label.setText("Check setup" if issue else "Unavailable" if problem
                                                 else "Check baseline" if warning else "Ready")
                        page.state_label.setToolTip(problem or warning)
                    page.start_button.setEnabled(not problem)
                    page.start_button.setToolTip(problem or warning or 'Start the configured experiment')
        sample = a._sample
        if sample is not None and sample is not self.last_sample:
            self.last_sample, self.last_update = sample, time.monotonic()
        age = time.monotonic() - self.last_update if self.last_update is not None else None
        stale = not a.backend.connected or age is None or age > 2
        a.instrument_readout.setToolTip('No current readback' if age is None else f'Last received {age:.1f} s ago. Values are measured, not commanded.')
        a.instrument_readout.setEnabled(not stale)
        a.instrument_readout.freshness_label.setText('STALE' if stale and age is not None else 'NO DATA' if age is None else 'LIVE')

    def show_recording(self):
        """Open the recording directory without trying to launch an incomplete CSV."""
        path = self.app.recorder.output_path
        if path is None:
            Q.QMessageBox.information(self.app, 'Recording', 'No recording has been created in this session.'); return
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(path.parent.resolve())))
        self.app.toast(f'Recording: {path.name}', 'info')

    def history(self):
        """Open a searchable, copyable report without dismissing stored events."""
        dialog = Q.QDialog(self.app); dialog.setWindowTitle('Operator event history'); dialog.resize(800, 500)
        layout = Q.QVBoxLayout(dialog)
        search = Q.QLineEdit(); search.setPlaceholderText('Filter events…'); layout.addWidget(search)
        text = Q.QPlainTextEdit(); text.setReadOnly(True); layout.addWidget(text)
        def update():
            """Filter in-memory events without modifying the journal."""
            text.setPlainText('\n'.join(f"{e['time']} [{e['level']}] {e['message']}" for e in self.events if search.text().casefold() in e['message'].casefold()))
        search.textChanged.connect(update); update()
        copy = Q.QPushButton('Copy report'); copy.clicked.connect(lambda: Q.QApplication.clipboard().setText(text.toPlainText())); layout.addWidget(copy)
        dialog.exec()

    def readback_details(self):
        """Explain the latest cached readback without issuing a hardware request."""
        sample = self.app._sample
        if sample is None:
            Q.QMessageBox.information(self.app, 'Position readback', 'No acquired samples yet.'); return
        import math
        lines = []
        for axis in 'xyz':
            measured = getattr(sample, axis + '_um')
            commanded = getattr(sample, 'commanded_' + axis + '_um')
            command = f'{commanded:.4g} µm; difference {measured-commanded:+.4g} µm' if math.isfinite(commanded) else 'unavailable in latest sample'
            lines.append(f'{axis.upper()}: measured {measured:.4g} µm; commanded {command}')
        Q.QMessageBox.information(self.app, 'Latest position snapshot', '\n'.join(lines) + '\n\nA difference is not automatically a fault; check calibration and settling. This is a snapshot, not a live control.')

    def observe(self, samples):
        """Only collect recent idle measurements. Never set outputs for diagnostics."""
        if self.app.any_experiment_active or self.app.recorder.active:
            self.recent.clear()
        elif samples:
            self.recent.extend(samples)
            self.baseline_time = time.monotonic()

    def _idle_warning(self, p):
        channel = getattr(p, "feedback_channel", None)
        if channel not in ("Current 1", "Current 2") or not self.recent or time.monotonic()-self.baseline_time > 2:
            return ""
        sample = self.recent[-1]
        threshold = getattr(p,"feedback_threshold_na",getattr(p,"feedback_threshold",None))
        current = sample.current1_na if channel == "Current 1" else sample.current2_na
        if (threshold is not None and abs(sample.voltage1_v-p.approach_voltage_v) <= .002
                and abs(current) >= abs(threshold)):
            return f"Idle {channel} reached ±{abs(threshold)*1000:g} pA. Check idle baseline under Preset."
        return ""

    def baseline(self, p):
        """Describe only recent idle data at the requested potential."""
        from .workflow import baseline_report
        if not hasattr(p,"feedback_channel"): return ""
        if time.monotonic()-self.baseline_time > 2:
            return "No recent idle baseline."
        return baseline_report(self.recent, p)

    def review(self, page, params):
        """Review optional annotations and hardware safety in one start dialog."""
        if self.recovery_required: raise ValueError(self.reason())
        from dataclasses import asdict
        values = asdict(params)
        summary = f'{page.recording_name}\n{self.app.backend.label} · {self.app.settings.polarity_convention}\nData folder: {self.app.settings.save_directory}\n'
        captions = {'start_z_um': 'Initial Z (µm)', 'end_z_um': 'Approach limit Z (µm)',
                    'feedback_channel': 'Feedback current', 'retract_distance_um': 'Contact-relative retract (µm)',
                    'marker_enabled': 'Orientation marker landing', 'retract_after': 'Retract after measurement'}
        for key, caption in captions.items():
            if key in values: summary += f"\n{caption}: {values[key]}"
        if "feedback_threshold" in values:
            values["feedback_threshold_na"] = values["feedback_threshold"]
        if 'feedback_threshold_na' in values:
            summary += f"\nContact threshold: {values['feedback_threshold_na'] * 1000:g} pA"
        from .program import preview
        phases, estimate = preview(params,self.app.settings)
        summary += "\n" + " → ".join(phases) + "\n" + estimate
        if self.app.settings.mode != 'Simulation':
            summary += '\n\nConfirm wiring, safe travel path and polarity before starting.'
        baseline = self.baseline(params)
        if baseline: summary += "\n\n" + baseline
        last = getattr(page,"last_parameters",{})
        if last:
            changes = [k.replace("_"," ") for k,v in values.items() if last.get(k)!=v and k in last]
            if changes: summary += "\nChanged since last run · " + ", ".join(changes)
        from .experiment_details import request_details
        details = request_details(self.app, summary, json.dumps(values, indent=2, default=str), program=params)
        if details is None: return False
        self.app.recorder.operator_details = details
        return True
