"""Optional operator annotations, separate from verified acquisition settings."""
import json
from PySide6 import QtCore, QtWidgets as Q


FIELDS = {
    'session': 'Session',
    'operator': 'Operator',
    'sample': 'Sample',
    'pipette_id': 'Pipette ID',
    'pipette_diameter_um': 'Pipette opening diameter (µm)',
    'electrolyte': 'Electrolyte',
    'electrodes': 'Electrodes',
    'amplifier_filter': 'Amplifier filter',
    'temperature_c': 'Temperature (°C)',
    'humidity_percent': 'Relative humidity (%)',
    'atmosphere': 'Atmosphere',
}


class DetailsStore:
    """Persist defaults and last accepted annotations independently of hardware."""
    def __init__(self, settings_path):
        self.path = settings_path.with_name('experiment-details.json')

    def load(self):
        """Recover optional annotations without making missing files an error."""
        try:
            result = json.loads(self.path.read_text(encoding='utf-8'))
            return {key: value for key, value in result.items()
                    if key in ('defaults', 'last') and isinstance(value, dict)}
        except (OSError, ValueError, AttributeError):
            return {}

    def save(self, values, *, defaults=False):
        """Atomically remember accepted values; defaults change only explicitly."""
        data = self.load()
        data['last'] = values
        if defaults:
            data['defaults'] = values
        self.path.parent.mkdir(parents=True, exist_ok=True)
        output = QtCore.QSaveFile(str(self.path))
        if not output.open(QtCore.QIODevice.OpenModeFlag.WriteOnly):
            raise OSError(output.errorString())
        payload = (json.dumps(data, indent=2) + '\n').encode()
        if output.write(payload) != len(payload):
            output.cancelWriting()
            raise OSError(output.errorString())
        if not output.commit():
            raise OSError(output.errorString())


class DetailsDialog(Q.QDialog):
    """One compact start dialog with optional notes and an integrated run review."""
    def __init__(self, parent, values, summary='', parameters='', defaults=False, program=None):
        super().__init__(parent)
        self.setWindowTitle('Experiment details defaults' if defaults else 'Review and start experiment')
        self.resize(650, 610)
        layout = Q.QVBoxLayout(self)
        tabs = Q.QTabWidget(); layout.addWidget(tabs)
        form_widget = Q.QWidget(); form = Q.QFormLayout(form_widget)
        hint = Q.QLabel('All fields are optional and operator-entered. Leave unchanged or blank as needed.')
        hint.setWordWrap(True); form.addRow(hint)
        self.barrel = Q.QComboBox(); self.barrel.addItems(['Not specified', 'Single barrel', 'Double barrel'])
        form.addRow('Pipette', self.barrel)
        self.entries = {}
        for key, caption in FIELDS.items():
            if key == 'atmosphere':
                continue
            entry = Q.QLineEdit(); self.entries[key] = entry
            form.addRow(caption, entry)
        self.atmosphere = Q.QComboBox()
        self.atmosphere.addItems(['Air', 'Ar', 'N2', 'O2', 'CO2', 'Other'])
        self.other_atmosphere = Q.QLineEdit()
        self.other_atmosphere.setPlaceholderText('Specify atmosphere (optional)')
        atmosphere_row = Q.QWidget(); atmosphere_layout = Q.QVBoxLayout(atmosphere_row)
        atmosphere_layout.setContentsMargins(0, 0, 0, 0)
        atmosphere_layout.addWidget(self.atmosphere); atmosphere_layout.addWidget(self.other_atmosphere)
        form.addRow('Atmosphere', atmosphere_row)
        self.atmosphere.currentTextChanged.connect(
            lambda text: self.other_atmosphere.setVisible(text == 'Other'))
        previous = str(values.get('atmosphere', '')).strip()
        choices = {self.atmosphere.itemText(i).casefold(): self.atmosphere.itemText(i)
                   for i in range(self.atmosphere.count())}
        selected = choices.get(previous.casefold(), 'Other') if previous else 'Air'
        self.atmosphere.setCurrentText(selected)
        if selected == 'Other' and previous.casefold() != 'other':
            self.other_atmosphere.setText(previous)
        self.other_atmosphere.setVisible(selected == 'Other')
        self.entries['electrolyte'].setPlaceholderText('Redox species, supporting electrolyte, solvent, pH…')
        self.entries['amplifier_filter'].setPlaceholderText('e.g. i1: 1 kHz filtered; i2: 100 Hz')
        self.entries['pipette_diameter_um'].setToolTip('Opening diameter, not the droplet footprint. Descriptive only; does not change normalization.')
        self.notes = Q.QPlainTextEdit(); self.notes.setMaximumHeight(90); form.addRow('Notes', self.notes)
        scroll = Q.QScrollArea(); scroll.setWidgetResizable(True); scroll.setWidget(form_widget)
        tabs.addTab(scroll, 'Experiment details')
        if summary:
            review = Q.QPlainTextEdit(); review.setReadOnly(True)
            tabs.addTab(review, 'Run review')
            if program is not None:
                tabs.addTab(_sequence(program), 'Sequence')
            tabs.setCurrentWidget(review)
            tabs.setTabText(0, "Sample and pipette")
            def _summary():
                current = self.values()
                review.setPlainText(summary + "\n\n" + " · ".join(current[k] for k in
                    ("session", "sample", "pipette_id", "electrolyte", "atmosphere") if current.get(k)))
            tabs.currentChanged.connect(lambda _: _summary() if tabs.currentWidget() == review else None)
            snapshot = Q.QPlainTextEdit(parameters)
            snapshot.setReadOnly(True)
            tabs.addTab(snapshot, "Parameters")
            # Hardware safety information remains visible before accepting.
            warning = Q.QLabel("Confirm wiring, safe travel path and polarity before starting.")
            warning.setWordWrap(True)
            warning_scroll = Q.QScrollArea(); warning_scroll.setWidgetResizable(True)
            warning_scroll.setWidget(warning); warning_scroll.setMaximumHeight(130)
            if "Confirm wiring" in summary:
                layout.insertWidget(0, warning_scroll)
            else:
                warning_scroll.deleteLater()
        self.save_defaults = Q.QCheckBox('Save these values as defaults')
        self.save_defaults.setChecked(defaults); layout.addWidget(self.save_defaults)
        buttons = Q.QDialogButtonBox(Q.QDialogButtonBox.StandardButton.Ok | Q.QDialogButtonBox.StandardButton.Cancel)
        buttons.button(Q.QDialogButtonBox.StandardButton.Ok).setText('Save' if defaults else 'Start experiment')
        buttons.accepted.connect(self.accept); buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.barrel.setCurrentText(values.get('pipette', 'Not specified'))
        for key, entry in self.entries.items(): entry.setText(str(values.get(key, '')))
        self.notes.setPlainText(values.get('notes', ''))
        if summary: _summary()

    def values(self):
        """Return plain descriptive strings; no annotation changes instrument behavior."""
        return {'pipette': self.barrel.currentText(),
                **{key: entry.text().strip() for key, entry in self.entries.items()},
                'atmosphere': (self.other_atmosphere.text().strip() or 'Other')
                    if self.atmosphere.currentText() == 'Other' else self.atmosphere.currentText(),
                'notes': self.notes.toPlainText().strip()}


def request_details(app, summary='', parameters='', *, defaults=False, program=None):
    """Review optional metadata before recording; cancellation has no side effects."""
    store = DetailsStore(app.store.path)
    saved = store.load()
    values = saved.get('defaults', {}) if defaults else saved.get('last', saved.get('defaults', {}))
    dialog = DetailsDialog(app, values, summary, parameters, defaults, program)
    if dialog.exec() != Q.QDialog.DialogCode.Accepted:
        return None
    values = dialog.values()
    try:
        store.save(values, defaults=defaults or dialog.save_defaults.isChecked())
    except OSError as exc:
        Q.QMessageBox.warning(app, 'Could not remember experiment details',
                              f'These values can still be recorded for this run, but could not be saved for next time.\n{exc}')
    return values


def _sequence(program):
    """Show an ordered, untimed diagram of one landing for each program."""
    from copy import copy
    from .program import pulses, sweeps
    panel = Q.QWidget()
    layout = Q.QVBoxLayout(panel)
    hint = Q.QLabel("One program per landing. Steps are in execution order. Widths do not represent duration.")
    hint.setWordWrap(True)
    layout.addWidget(hint)
    recipes = getattr(program, "recipes", [])
    selector = Q.QComboBox()
    selector.addItems([r["name"] for r in recipes])
    selector.setVisible(bool(recipes))
    layout.addWidget(selector)
    scroll = Q.QScrollArea()
    scroll.setWidgetResizable(True)
    layout.addWidget(scroll)

    def _render(index):
        p = copy(program)
        if recipes:
            from .combinatorial import program_fields
            for key in program_fields(p):
                setattr(p, key, recipes[index][key])
        steps = []
        if hasattr(p, "start_z_um"):
            speed = (f"{p.approach_fast_um_s:g} → {p.approach_slow_um_s:g}" if p.approach_profile_enabled
                     else f"{p.approach_rate_um_s:g}")
            steps.append(("Approach", f"Limit {p.end_z_um:g} µm · {speed} µm/s · {p.approach_voltage_v:g} V"))
            if p.settling_time_s:
                steps.append(("Settle", f"{p.settling_time_s:g} s"))
        if getattr(p, "pre_hold_enabled", False):
            steps.append(("Pre-hold", f"{p.pre_hold_v:g} V · {p.pre_hold_s:g} s"))
        if hasattr(p, "it_steps"):
            description = " → ".join(f"{e:g} V ({t:g} s)" for e,t,_ in pulses(p) if t)
            steps.append((f"I–t × {p.cycles}", description))
        elif hasattr(p, "waveform"):
            legs = sweeps(p)
            path = " → ".join(f"{e:g}" for e in [legs[0][0], *[end for _,end in legs]])
            rates = getattr(p, "cv_rates", None) or [getattr(p, "cv_scan_rate_v_s", getattr(p, "scan_rate_v_s", 0))]
            steps.append((f"{p.waveform} × {p.cycles} per rate",
                          f"{path} V · " + ", ".join(f"{r:g}" for r in rates) + " V/s"))
        if getattr(p, "post_hold_enabled", False):
            steps.append(("Post-hold", f"{p.post_hold_v:g} V · {p.post_hold_s:g} s"))
        if hasattr(p,"start_z_um") and getattr(p,"retract_after",True):
            detail = "Return to initial Z" if not hasattr(p,"retract_distance_um") else f"Requested withdrawal {p.retract_distance_um:g} µm"
            if p.retract_profile_enabled:
                detail += f" · {p.retract_slow_um_s:g} → {p.retract_fast_um_s:g} µm/s"
            steps.append(("Retract",detail))
        body = Q.QWidget()
        grid = Q.QGridLayout(body)
        grid.setColumnStretch(1,1)
        for row,(title,detail) in enumerate(steps):
            number = Q.QLabel(str(row+1))
            number.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
            number.setFixedSize(28,28)
            number.setStyleSheet("background: #00796f; color: white; border-radius: 14px; font-weight: bold")
            grid.addWidget(number,2*row,0)
            if row:
                arrow = Q.QLabel("↓")
                arrow.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
                grid.addWidget(arrow,2*row-1,0)
            text = Q.QLabel(title+"   ·   "+detail)
            text.setWordWrap(True)
            grid.addWidget(text,2*row,1)
        grid.setRowStretch(2*len(steps),1)
        scroll.setWidget(body)

    selector.currentIndexChanged.connect(_render)
    _render(0)
    return panel
