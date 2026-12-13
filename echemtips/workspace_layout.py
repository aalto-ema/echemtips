"""Persistent, hardware-independent control layouts and experiment presets."""
import json
from pathlib import Path
from copy import deepcopy
from PySide6 import QtCore, QtWidgets as Q
from .qt_common import Field, Heatmap


def form_values(page):
    """Serialize named form controls only, never runtime or instrument objects."""
    result = {}
    if hasattr(page, "fields") and isinstance(page.fields, dict):
        result["fields"] = {k: v.entry.text() for k,v in page.fields.items() if isinstance(v, Field)}
    for name, widget in vars(page).items():
        if name == "confirm": continue
        if isinstance(widget, Field): result[name] = widget.entry.text()
        elif isinstance(widget, Q.QComboBox): result[name] = widget.currentText()
        elif isinstance(widget, Q.QCheckBox): result[name] = widget.isChecked()
    if hasattr(page, 'rate_editor'): result['scan_rates'] = page.rate_editor.values()
    if hasattr(page,'conditioning'): result['conditioning'] = dict(page.conditioning.values)
    if hasattr(page,'motion_profile'): result['motion_profile'] = dict(page.motion_profile.values)
    if getattr(page, 'combinatorial', False):
        result['recipe_plan'] = deepcopy(page._recipe_plan)
        result['recipe_options'] = getattr(page, '_recipe_options', ('Interleaved',1,0))
    return result


def restore_form(page, values):
    """Restore known fields only; callers validate the complete configuration."""
    if hasattr(page,'conditioning'): page.conditioning.set_values(values.get('conditioning',{}))
    if hasattr(page,'motion_profile'): page.motion_profile.set_values(values.get('motion_profile',{}))
    if hasattr(page, "confirm"):
        page.confirm.setChecked(False)
    for name, value in values.items():
        if name == "confirm": continue
        widget = getattr(page, name, None)
        if isinstance(widget, Field): widget.entry.setText(str(value))
        elif isinstance(widget, Q.QComboBox):
            if widget.findText(str(value)) < 0: raise ValueError(f'Unknown choice for {name}: {value}')
            widget.setCurrentText(str(value))
        elif isinstance(widget, Q.QCheckBox):
            if not isinstance(value, bool): raise ValueError(f'Expected a checkbox value for {name}')
            widget.setChecked(value)
    for key, text in values.get("fields", {}).items():
        if key in page.fields: page.fields[key].entry.setText(str(text))
    if 'scan_rates' in values and hasattr(page, 'rate_editor'): page.rate_editor.set_rates(values['scan_rates'])
    if getattr(page, 'combinatorial', False):
        plan = values.get('recipe_plan')
        page._recipe_plan = (plan[0], plan[1], tuple(plan[2])) if plan else None
        page._recipe_options = values.get('recipe_options') or ('Interleaved', 1, 0)
        if hasattr(page, 'refresh_recipe_summary'): page.refresh_recipe_summary()


def preset(page, save):
    """Save or load a measurement preset, rejecting incompatible conventions."""
    if page.app.any_experiment_active:
        page.app.show_error('Stop the experiment before changing presets.'); return
    dialog = Q.QFileDialog.getSaveFileName if save else Q.QFileDialog.getOpenFileName
    path, _ = dialog(page, 'Save measurement preset' if save else 'Load measurement preset', '', 'Measurement preset (*.json)')
    if not path: return
    before = None
    try:
        before = form_values(page)
        if save:
            params = page.parameters()
            if hasattr(params,"region_confirmed"): params.region_confirmed = True
            errors = params.validate(page.app.settings)
            if errors: raise ValueError('\n'.join(errors))
            payload = dict(schema=1, kind='echemtips-measurement-preset', experiment=page.recording_name,
                           polarity=page.app.settings.polarity_convention, controls=before)
            output = QtCore.QSaveFile(path)
            if not output.open(QtCore.QIODevice.OpenModeFlag.WriteOnly): raise OSError(output.errorString())
            data = json.dumps(payload, indent=2, allow_nan=False).encode()
            if output.write(data) != len(data) or not output.commit(): raise OSError(output.errorString())
        else:
            payload = json.loads(Path(path).read_text())
            if payload.get('kind') != 'echemtips-measurement-preset' or payload.get('schema') != 1: raise ValueError('Not a supported measurement preset.')
            if payload.get('experiment') != page.recording_name: raise ValueError('This preset belongs to a different experiment.')
            if payload.get('polarity') != page.app.settings.polarity_convention: raise ValueError('Preset polarity differs. Review and recreate it in the required convention; signs are not converted automatically.')
            if hasattr(page, "confirm") and "fields" not in payload["controls"]:
                raise ValueError("This legacy adaptive preset lacks numeric settings. Recreate it before use.")
            restore_form(page, payload['controls'])
            candidate = page.parameters()
            if hasattr(candidate, "region_confirmed"):
                candidate.region_confirmed = True  # validate geometry only, never authorize motion
            errors = candidate.validate(page.app.settings)
            if errors: raise ValueError('\n'.join(errors))
        if hasattr(page,'setup_ui'): page.setup_ui.remember()
        page.app.toast('Preset saved' if save else 'Preset loaded and validated; no movement commanded', 'success')
    except (OSError, ValueError, TypeError, KeyError, IndexError) as exc:
        if before is not None: restore_form(page, before)
        page.app.show_error(str(exc))


class LayoutWorkspace(QtCore.QObject):
    """Remember layout choices independently from experimental parameters."""
    def __init__(self, app):
        super().__init__(app); self.app = app
        self.store = QtCore.QSettings(str(app.store.path.with_name('workspace.ini')), QtCore.QSettings.Format.IniFormat)
        self.splitters = {}
        view = app.menuBar().addMenu('View')
        sidebar = app.findChild(Q.QFrame, 'sidebar')
        toggle = view.addAction('Show sidebar'); toggle.setCheckable(True); toggle.setChecked(self.store.value('sidebar_visible', True, type=bool))
        self.sidebar_toggle = toggle; sidebar.setVisible(toggle.isChecked())
        toggle.setShortcut('Ctrl+B'); toggle.toggled.connect(sidebar.setVisible)
        view.addAction('Experiment library…', app.open_library).setShortcut('Ctrl+K')
        self.running=view.addAction("Switch to monitoring layout on Start")
        self.running.setCheckable(True)
        self.running.setChecked(self.store.value("running",False,type=bool))
        self.running.toggled.connect(lambda checked:self.store.setValue("running",checked))
        self.compact = view.addAction("Compact sidebar")
        self.compact.setCheckable(True)
        def _compact(enabled):
            sidebar.setProperty("compact", enabled)
            for i in (0,1): sidebar.layout().itemAt(i).widget().setVisible(not enabled)
            for name,nav in app.nav_buttons.items():
                nav.setText("" if enabled else name.replace("I-t","I–t"))
            app.library_button.setText("" if enabled else "All experiments…")
            sidebar.setFixedWidth(84 if enabled else max(225,max(w.sizeHint().width() for w in app.nav_buttons.values())+28))
        self.compact.toggled.connect(_compact)
        self.compact.setChecked(self.store.value("compact",False,type=bool))
        for name,page in app.pages.loaded.items():
            self.attach(name,page)
        geometry = self.store.value('geometry')
        if geometry: app.restoreGeometry(geometry)

    def attach(self,name,page):
        """Install setup controls and restore layout once per opened experiment."""
        if not getattr(page,"experiment_key",""): return
        app = self.app
        root = page.body.layout()
        if root.count() == 2:
            setup, plots = root.takeAt(0).widget(), root.takeAt(0).widget()
            page.setup_panel = setup
            if isinstance(setup,Q.QScrollArea):
                from .setup_ui import SetupPanel
                page.setup_ui = SetupPanel(page,setup)
            setup.setMaximumWidth(16777215)
            split = Q.QSplitter(); split.setChildrenCollapsible(False)
            split.addWidget(setup); split.addWidget(plots); split.setStretchFactor(1, 1)
            root.addWidget(split); self.splitters[name] = split
            sizes = self.store.value(name + '/sizes')
            split.setSizes([int(x) for x in sizes] if sizes else [400, 650])
        if hasattr(page, 'parameters'):
            menu_button = Q.QToolButton(); menu_button.setText('Preset…'); menu = Q.QMenu(menu_button)
            def _reuse(checked=False, p=page):
                saved = getattr(p,"_last_form",None)
                if app.any_experiment_active or not saved:
                    return app.toast("Run this experiment once before restoring its setup.", "warning")
                if saved[0] != app.settings.polarity_convention:
                    return app.show_error("The previous run used a different polarity convention.")
                restore_form(p,deepcopy(saved[1]))
                if hasattr(p,"setup_ui"): p.setup_ui.remember()
                app.toast("Last setup restored. Review the parameters before starting.")
            from .setup_transfer import transfer, enqueue
            menu.addAction("Use this setup for…",lambda:transfer(page))
            menu.addAction("Add to experiment queue",lambda:enqueue(page))
            menu.addAction("Restore last run settings",_reuse)
            if name != "CV":
                def check_baseline(checked=False, p=page):
                    """Show idle current without changing outputs."""
                    try: text = app.operator_workspace.baseline(p.parameters())
                    except ValueError as exc: text = str(exc)
                    Q.QMessageBox.information(p,"Idle baseline · last five seconds",text)
                menu.addAction("Check idle baseline…",check_baseline)
            menu.addAction('Save preset…', lambda checked=False, p=page: preset(p, True))
            menu.addAction('Load preset…', lambda checked=False, p=page: preset(p, False))
            if hasattr(page, 'x_points'):
                from .scan_geometry_ui import edit_geometry
                geometry = Q.QPushButton("Center, size and hop spacing…")
                geometry.clicked.connect(lambda checked=False,p=page: edit_geometry(p))
                setup.widget().layout().insertWidget(1,geometry)
                menu.addAction('Set scan center / size / spacing…', lambda checked=False, p=page: edit_geometry(p))
            menu_button.setMenu(menu); menu_button.setPopupMode(Q.QToolButton.ToolButtonPopupMode.InstantPopup)
            page.layout().itemAt(0).layout().addWidget(menu_button)
        tabs = page.body.findChild(Q.QTabWidget)
        from .live_overview import attach
        attach(page,tabs)
        if tabs:
            for index in range(tabs.count()):
                panel = tabs.widget(index)
                if tabs.tabText(index) != 'Maps' or not hasattr(panel, '_cards'): continue
                selector = Q.QComboBox(); selector.addItems(['Both maps', 'Contact Z only', 'Current only'])
                selector.setToolTip('Choose one large map or compare both')
                tabs.setCornerWidget(selector)
                def choose(value, panel=panel):
                    """Change map visibility without clearing acquired results."""
                    for n, card in enumerate(panel._cards): card.setVisible(value == 0 or n == value - 1)
                    panel._reflow()
                selector.currentIndexChanged.connect(choose)
                tabs.currentChanged.connect(lambda value, selector=selector, index=index: selector.setVisible(value == index))
                selector.setVisible(tabs.currentIndex() == index)
            tabs.setCurrentIndex(int(self.store.value(name + '/tab', 0)))
        if hasattr(page, 'setup_toggle') and self.store.value(name + '/setup_hidden', False, type=bool): page.setup_toggle.click()
    def save(self):
        """Persist window geometry and per-experiment split/tab choices."""
        self.store.setValue("compact",self.compact.isChecked())
        self.store.setValue('geometry', self.app.saveGeometry())
        self.store.setValue('sidebar_visible', self.sidebar_toggle.isChecked())
        for name, splitter in self.splitters.items():
            self.store.setValue(name + '/sizes', splitter.sizes())
            self.store.setValue(name + '/setup_hidden', self.app.pages[name].setup_toggle.isChecked())
            tabs = self.app.pages[name].body.findChild(Q.QTabWidget)
            if tabs: self.store.setValue(name + '/tab', tabs.currentIndex())
        self.store.sync()
