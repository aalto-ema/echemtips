"""PySide6/PyQtGraph recording-analysis window."""

from __future__ import annotations

import json
import math
import numpy as np
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from .analysis_core import AnalysisDataset, CVCycle, CURRENT_COLUMNS, PLOT_COLORS
from .analysis_jobs import LoadRecording
from .analysis_views import ExplorerPanel, MapPanel, RecordingTableModel
from .models import SettingsStore
from .branding import application_icon, logo_label
from .qt_common import COLORS, Card, XYPlot, application_stylesheet, button, label, scroll_area, configure_pyqtgraph


class AnalysisWindow(QtWidgets.QMainWindow):
    """Browse recordings, inspect raw data, separate CVs, and export cycles."""
    def __init__(self, initial_path: Path | str | None = None, *, data_folder: Path | str | None = None) -> None:
        super().__init__()
        configure_pyqtgraph()
        self.setWindowTitle("eChemTips — Data Analysis")
        self.setWindowIcon(application_icon())
        self.resize(1440, 900)
        self.setMinimumSize(960, 640)
        self.dataset: AnalysisDataset | None = None
        self.source_dataset: AnalysisDataset | None = None
        self.reference_config = {}
        self.area_config = {}
        self._applied_area_config = {}
        self.cycles: list[CVCycle] = []
        self.original_cycles = []
        self.model_cycles = []
        self.data_folder = Path(data_folder).expanduser().resolve() if data_folder else self._default_data_folder()
        self.file_paths: list[Path] = []
        self._load_token = 0
        self._load_tasks = {}
        self.loading = False
        self._pool = QtCore.QThreadPool(self)
        self._pool.setMaxThreadCount(1)
        self._build_ui()
        from .analysis_export import install_map_export
        for plot in (self.map_panel.map, self.movie_panel.map):
            install_map_export(plot)
        preferences = SettingsStore().load()
        self.setStyleSheet(application_stylesheet(preferences.font_size_pt))
        for plot in self.findChildren(XYPlot):
            plot.current_display_unit = preferences.current_display_unit
            plot.font_size_pt = preferences.font_size_pt
            plot.trace_width_px = preferences.trace_width_px
            plot.redraw()
        from .analysis_workspace import AnalysisWorkspace
        self.workspace = AnalysisWorkspace(self)
        from .recent_recordings import RecentRecordings
        file_menu = self.menuBar().addMenu('File')
        file_menu.addAction('Open recording…', self.open_file).setShortcut(QtGui.QKeySequence.StandardKey.Open)
        from .synthetic import example
        file_menu.addAction("Create synthetic scan…",lambda:example(self))
        from .run_browser import Browser
        file_menu.addAction("Recording browser…", lambda:Browser(self,self.data_folder).exec()).setShortcut("Ctrl+Shift+O")
        self.native_action=file_menu.addAction("Export full HDF5 recording as CSV + JSON…", self._export_native)
        self.native_action.setEnabled(False)
        self._native_job=None
        self.recent_recordings = RecentRecordings(self, file_menu, self.load_recording)
        self.refresh_files()
        from .seccm_model_dialog import open_model_dialog
        self.menuBar().addMenu("Models").addAction("SECCM models…",
            lambda: open_model_dialog(self, self.source_dataset, self.model_cycles))
        from .about import install_help_menu
        install_help_menu(self)
        if initial_path:
            self.load_recording(Path(initial_path))

    @staticmethod
    def _default_data_folder() -> Path:
        return Path(SettingsStore().load().save_directory).expanduser().resolve()

    def _build_ui(self) -> None:
        root = QtWidgets.QWidget()
        root.setObjectName("window")
        self.setCentralWidget(root)
        shell = QtWidgets.QHBoxLayout(root)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(0)

        sidebar = QtWidgets.QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setMinimumWidth(190)
        sidebar.setMaximumWidth(300)
        side = QtWidgets.QVBoxLayout(sidebar)
        side.setContentsMargins(18, 22, 18, 18)
        side.setSpacing(8)
        brand_row = QtWidgets.QWidget(); brand_layout = QtWidgets.QHBoxLayout(brand_row)
        brand_layout.setContentsMargins(0, 0, 0, 0)
        brand_layout.addWidget(logo_label()); brand_layout.addWidget(label("eChemTips", "brand")); brand_layout.addStretch(1)
        side.addWidget(brand_row)
        side.addWidget(label("DATA ANALYSIS", "sidebarMuted"))
        side.addSpacing(14)
        side.addWidget(label("RECORDINGS", "sidebarMuted"))
        self.folder_label = label("", "sidebarMuted", word_wrap=True)
        self.folder_label.setToolTip(str(self.data_folder))
        side.addWidget(self.folder_label)
        self.file_filter = QtWidgets.QLineEdit()
        self.file_filter.setPlaceholderText("Filter recordings…")
        self.file_filter.textChanged.connect(self._filter_files)
        side.addWidget(self.file_filter)
        self.file_list = QtWidgets.QListWidget()
        self.file_list.setAccessibleName("Available recordings")
        self.file_list.currentRowChanged.connect(self._load_selected_file)
        side.addWidget(self.file_list, 1)
        self.file_details = label("", "sidebarMuted", word_wrap=True); side.addWidget(self.file_details)
        side.addWidget(button("Open recording…", self.open_file, "primary"))
        side.addWidget(button("Choose folder…", self.choose_folder))
        side.addWidget(button("Refresh", self.refresh_files))
        self.browser = sidebar
        splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(sidebar)
        shell.addWidget(splitter)

        main = QtWidgets.QWidget()
        main_layout = QtWidgets.QVBoxLayout(main)
        main_layout.setContentsMargins(12, 8, 12, 8)
        main_layout.setSpacing(5)
        self.condition_selector = QtWidgets.QComboBox()
        self.condition_selector.setToolTip("Analyze one measurement condition at a time; raw source data remain unchanged.")
        self.condition_selector.currentIndexChanged.connect(self._condition_changed)
        main_layout.addWidget(self.condition_selector)
        self.condition_selector.hide()
        self.title_label = label("Select a recording", "pageTitle")
        self.subtitle_label = label("Raw traces and separately extracted voltammograms", "pageDescription", word_wrap=True)
        main_layout.addWidget(self.title_label)
        main_layout.addWidget(self.subtitle_label)
        browse_toggle = button("Recordings", lambda: sidebar.setVisible(not sidebar.isVisible()))
        main_layout.removeWidget(self.title_label)
        title_row = QtWidgets.QHBoxLayout()
        title_row.addWidget(self.title_label, 1)
        title_row.addWidget(browse_toggle)
        self.processing_dock = QtWidgets.QDockWidget("Processing and recording",self)
        self.processing_dock.setAllowedAreas(QtCore.Qt.DockWidgetArea.RightDockWidgetArea)
        self.addDockWidget(QtCore.Qt.DockWidgetArea.RightDockWidgetArea,self.processing_dock)
        panel = QtWidgets.QWidget()
        self.processing_dock.setWidget(scroll_area(panel,minimum_width=225))
        self.processing_dock.hide()
        title_row.addWidget(button("Processing…",lambda: self.processing_dock.setVisible(not self.processing_dock.isVisible())))
        side_layout = QtWidgets.QVBoxLayout(panel)
        side_layout.addWidget(self.subtitle_label)
        main_layout.insertLayout(0, title_row)
        self.recording_info = label("", "muted", word_wrap=True)
        self.recording_info.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        main_layout.addWidget(self.recording_info)
        metrics = QtWidgets.QGridLayout()
        metrics.setSpacing(8)
        self.metric_labels: dict[str, QtWidgets.QLabel] = {}
        for index, (key, caption) in enumerate((("samples", "Samples"), ("duration", "Duration"), ("voltage", "E1 range"), ("z", "Z range"), ("cycles", "CV cycles"))):
            value = label("—", "muted")
            value.setToolTip(caption)
            self.metric_labels[key] = value
            metrics.addWidget(value,index,0)
        side_layout.addLayout(metrics)
        processing = QtWidgets.QVBoxLayout()
        self.smoothing_enabled = QtWidgets.QCheckBox("Smooth currents")
        self.smoothing_method = QtWidgets.QComboBox()
        self.smoothing_method.addItem("Savitzky–Golay", "savitzky_golay")
        self.smoothing_method.addItem("Moving average", "centered_moving_average")
        self.smoothing_order = QtWidgets.QSpinBox()
        self.smoothing_order.setRange(1, 5)
        self.smoothing_order.setValue(2)
        self.smoothing_order.setPrefix("Order ")
        self.smoothing_order.setToolTip("Local polynomial order; must be smaller than the sample window. Usually 2 or 3.")
        self.smoothing_method.currentIndexChanged.connect(
            lambda: self.smoothing_order.setEnabled(self.smoothing_method.currentData() == "savitzky_golay"))
        self.smoothing_window = QtWidgets.QSpinBox()
        self.smoothing_window.setRange(3, 10001)
        self.smoothing_window.setSingleStep(2)
        self.smoothing_window.setValue(11)
        self.smoothing_window.setSuffix(" samples")
        self.smoothing_window.setToolTip("Odd sample-count window. Large windows can suppress real peaks. Savitzky–Golay fits in sample order, not potential or time; use care with irregular sampling. Applies to currents in traces, measurements, CVs and maps. Originals are unchanged.")
        self.smoothing_apply = button("Apply", self._apply_smoothing)
        processing.addWidget(self.smoothing_enabled)
        processing.addWidget(self.smoothing_method)
        processing.addWidget(self.smoothing_window)
        processing.addWidget(self.smoothing_order)
        processing.addWidget(self.smoothing_apply)
        processing.addStretch(1)
        from .analysis_reference import edit_reference
        processing.addWidget(button('Potential reference…', lambda: edit_reference(self)))
        side_layout.addLayout(processing)
        side_layout.addWidget(button("Area and detachment…",lambda: self.tabs.setCurrentWidget(self.area_panel)))
        side_layout.addWidget(button("Reset processing",self._reset_processing))
        self.context_label = label("No recording selected", "muted", word_wrap=True)
        side_layout.addWidget(self.context_label)
        self.history=label("", "muted", word_wrap=True)
        side_layout.addWidget(self.history)
        self.processing_dock.visibilityChanged.connect(self._history)
        side_layout.addStretch()
        self.processing_pending = label("", "muted")
        side_layout.insertWidget(1,self.processing_pending)
        for widget, signal in ((self.smoothing_enabled, 'toggled'), (self.smoothing_method, 'currentIndexChanged'),
                               (self.smoothing_window, 'valueChanged'), (self.smoothing_order, 'valueChanged')):
            getattr(widget, signal).connect(lambda *_: self.processing_pending.setText('Processing changes not applied — press Apply'))
        self.cancel_load = button('Cancel loading', self._cancel_loading)
        self.cancel_load.hide(); main_layout.addWidget(self.cancel_load)
        self.tabs = QtWidgets.QTabWidget()
        main_layout.addWidget(self.tabs, 1)
        splitter.addWidget(main)
        splitter.setStretchFactor(1, 1)
        self._build_raw_tab()
        self._build_cv_tab()
        self.map_panel = MapPanel()
        self.map_panel.hop_selected.connect(self._inspect_hop)
        self.tabs.addTab(self.map_panel, "Hop maps")
        from .analysis_movie import MoviePanel
        self.movie_panel = MoviePanel()
        self.tabs.addTab(self.movie_panel, "Map movie")
        from .analysis_area_ui import AreaPanel
        self.area_panel = AreaPanel(self._apply_area)
        self.tabs.addTab(self.area_panel, 'Area / detachment')
        self._build_table_tab()
        self._build_metadata_tab()
        from .science_ui import SciencePanel
        self.science=SciencePanel(self)
        self.tabs.addTab(self.science,"Quantify")
        from .analysis_link import LinkedTraces, save_report
        self.linked = LinkedTraces(self)
        self.map_panel.layout().addWidget(self.linked)
        self.map_panel.layout().addWidget(self.linked.split,1)
        export_menu=self.menuBar().addMenu("Export")
        export_menu.addAction("Analysis report (JSON)…",lambda:save_report(self))
        from .report_ui import Reports
        self.reports=Reports(self,export_menu)
        self.tabs.currentChanged.connect(self._lazy_metadata)
        self.map_panel.changed.connect(self._history)
        self.statusBar().showMessage("Open a recording. Source files are never edited by analysis.")

    def _build_raw_tab(self) -> None:
        self.explorer = ExplorerPanel()
        self.explorer.setMinimumHeight(380)
        self.raw_current_plot = self.explorer.plot
        self.explorer_tab = scroll_area(self.explorer)
        self.tabs.addTab(self.explorer_tab, "Explore and measure")

    def _build_cv_tab(self) -> None:
        tab = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(tab)
        controls = QtWidgets.QHBoxLayout()
        controls.addWidget(label("Current channel", "muted"))
        self.cv_current = QtWidgets.QComboBox()
        self.cv_current.addItems(tuple(CURRENT_COLUMNS))
        self.cv_current.currentTextChanged.connect(self._refresh_cv_view)
        controls.addWidget(self.cv_current)
        self.cv_view = QtWidgets.QComboBox(); self.cv_view.addItems(("i vs E", "E vs t", "i vs t"))
        self.cv_view.currentIndexChanged.connect(self._refresh_cv_plot)
        controls.addWidget(self.cv_view)
        self.overlay_original = QtWidgets.QCheckBox('Overlay original')
        self.overlay_original.setToolTip('Compare unsmoothed currents with the processed CV; source files are unchanged.')
        self.overlay_original.toggled.connect(self._refresh_cv_plot)
        controls.addWidget(self.overlay_original)
        controls.addWidget(button("Set CV program…", self._edit_cv_program))
        controls.addStretch(1)
        self.export_button = button("Export all separated CVs…", self.export_cycles, "primary")
        self.export_button.hide()
        controls.addWidget(self.export_button)
        layout.addLayout(controls)
        splitter = QtWidgets.QSplitter(QtCore.Qt.Orientation.Horizontal)
        summary = Card("Detected cycles")
        summary.setMinimumWidth(285)
        summary.setMaximumWidth(380)
        summary_layout = QtWidgets.QVBoxLayout(summary.body)
        summary_layout.setContentsMargins(0, 4, 0, 0)
        self.cycle_tree = QtWidgets.QTreeWidget()
        self.cycle_tree.setHeaderLabels(("Cycle", "Max / nA", "Min / nA"))
        self.cycle_tree.setRootIsDecorated(True)
        self.cycle_tree.setSelectionMode(QtWidgets.QAbstractItemView.SelectionMode.ExtendedSelection)
        self.cycle_tree.itemSelectionChanged.connect(self._refresh_cv_plot)
        self.cycle_search = QtWidgets.QLineEdit(); self.cycle_search.setPlaceholderText('Filter hop / rate / cycle…')
        self.cycle_search.textChanged.connect(self._filter_cycles)
        summary_layout.addWidget(self.cycle_search)
        self.cycle_page = QtWidgets.QSpinBox()
        self.cycle_page.setPrefix("Page ")
        self.cycle_page.hide()
        self.cycle_page.valueChanged.connect(self._populate_cycles)
        summary_layout.addWidget(self.cycle_page)
        summary_layout.addWidget(self.cycle_tree, 1)
        self.cv_detail = label("", "muted", word_wrap=True)
        summary_layout.addWidget(self.cv_detail)
        splitter.addWidget(summary)
        self.cv_plot = XYPlot("Potential E1 (V)", "Current (nA)")
        splitter.addWidget(self.cv_plot)
        splitter.setStretchFactor(1, 1)
        layout.addWidget(splitter, 1)
        self.cv_tab = tab
        self.tabs.addTab(tab, "CV / LSV")

    def _build_table_tab(self) -> None:
        tab = QtWidgets.QWidget()
        layout = QtWidgets.QVBoxLayout(tab)
        self.table_original = QtWidgets.QCheckBox("Original measurement values (all conditions; marker excluded)")
        self.table_original.setChecked(True)
        self.table_original.toggled.connect(self._refresh_table)
        layout.addWidget(self.table_original)
        self.table_status = label("", "muted")
        layout.addWidget(self.table_status)
        self.data_table = QtWidgets.QTableView()
        self.data_table.setEditTriggers(QtWidgets.QAbstractItemView.EditTrigger.NoEditTriggers)
        self.data_table.setAlternatingRowColors(True)
        self.data_table.setSortingEnabled(False)
        layout.addWidget(self.data_table, 1)
        self.tabs.addTab(tab, "Data table")

    def _build_metadata_tab(self) -> None:
        self.metadata_text = QtWidgets.QPlainTextEdit()
        self.metadata_text.setReadOnly(True)
        self.metadata_text.setFont(QtGui.QFont("Menlo", 10))
        self.tabs.addTab(self.metadata_text, "Metadata")

    def refresh_files(self) -> None:
        """Rescan the selected folder for supported recording formats."""
        self.folder_label.setText(str(self.data_folder))
        self.folder_label.setToolTip(str(self.data_folder))
        supported = {".h5", ".hdf5", ".csv", ".tdms", ".tsv", ".set"}
        try:
            self.file_paths = sorted(
                (path for path in self.data_folder.iterdir() if path.is_file() and path.suffix.casefold() in supported),
                key=lambda path: path.stat().st_mtime, reverse=True,
            ) if self.data_folder.exists() else []
        except OSError as exc:
            self.file_paths = []
            self.statusBar().showMessage(f"Could not browse folder: {exc}")
        self.file_list.blockSignals(True)
        self.file_list.clear()
        self.file_list.addItems(path.stem.replace("_", " ") for path in self.file_paths)
        self.file_list.blockSignals(False)
        self._filter_files()

    def _filter_files(self, *_args) -> None:
        term = self.file_filter.text().casefold()
        for index in range(self.file_list.count()):
            self.file_list.item(index).setHidden(term not in self.file_list.item(index).text().casefold())

    def choose_folder(self) -> None:
        """Prompt for a recording folder and refresh its file list."""
        chosen = QtWidgets.QFileDialog.getExistingDirectory(self, "Choose eChemTips data folder", str(self.data_folder))
        if chosen:
            self.data_folder = Path(chosen).resolve()
            self.refresh_files()

    def _export_native(self):
        from .recording_io import export_raw
        if self.loading or not self.source_dataset or self.source_dataset.path.suffix.lower() not in (".h5",".hdf5"):
            self.statusBar().showMessage("Open an HDF5 recording first.")
            return
        source = self.source_dataset.path
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Export raw recording", str(source.with_suffix(".csv")), "CSV (*.csv)")
        if path and self._native_job is None:
            from .analysis_movie import Task
            self.native_action.setEnabled(False)
            self.statusBar().showMessage("Exporting all recorded samples…")
            self._native_job=Task(0,lambda _:export_raw(source,path))
            self._native_job.signals.done.connect(self._native_done)
            self._pool.start(self._native_job)

    @QtCore.Slot(int,object,str)
    def _native_done(self,token,path,error):
        self._native_job=None
        self.native_action.setEnabled(bool(self.source_dataset and self.source_dataset.path.suffix.lower() in (".h5",".hdf5")))
        if error:
            QtWidgets.QMessageBox.warning(self,"Recording export",error)
        else:
            self.statusBar().showMessage(f"Exported {path} and JSON metadata")

    def open_file(self) -> None:
        """Prompt for one recording and load it into every analysis tab."""
        chosen, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Open eChemTips recording", str(self.data_folder),
            "eChemTips recordings (*.h5 *.hdf5 *.csv *.tdms *.tsv *.set);;All files (*)",
        )
        if chosen:
            self.load_recording(Path(chosen))

    def _load_selected_file(self, row: int) -> None:
        if 0 <= row < len(self.file_paths):
            path = self.file_paths[row]
            detail = path.name
            try:
                detail = f'{path.stat().st_size / 1e6:.2f} MB'
                metadata_path = path.with_suffix('.json')
                if path.suffix.lower()==".csv" and metadata_path.stat().st_size < 1_000_000:
                    metadata = json.loads(metadata_path.read_text())
                    detail += f" · {metadata.get('experiment', 'Unknown experiment')} · {metadata.get('status', 'unknown status')}"
            except (OSError, ValueError): pass
            self.file_details.setText(detail)
            self.load_recording(self.file_paths[row])

    def load_recording(self, path: Path, *, source=None) -> None:
        """Queue a background import; only the newest selection may update views."""
        if source is None and not (hasattr(self, 'workspace') and self.workspace.pending):
            self.reference_config = {}
            self.area_config = {}
        if (self.smoothing_enabled.isChecked() and self.smoothing_method.currentData() == "savitzky_golay"
                and self.smoothing_order.value() >= self.smoothing_window.value()):
            QtWidgets.QMessageBox.warning(self, "Smoothing settings", "Use a sample window larger than the polynomial order.")
            return
        self._load_token += 1
        for previous in self._load_tasks.values():
            previous.cancelled = True
        self.loading = True
        self.cancel_load.show()
        self.tabs.setEnabled(False)
        self.context_label.setText(f"Loading {Path(path).name} — previous plots are inactive until complete")
        self.statusBar().showMessage(f"Loading {Path(path).name}…")
        window = self.smoothing_window.value() if self.smoothing_enabled.isChecked() else 1
        if window % 2 == 0:
            window += 1
            self.smoothing_window.setValue(window)
        task = LoadRecording(self._load_token, path, source=source, smoothing_window=window,
                             smoothing_method=self.smoothing_method.currentData(), polynomial_order=self.smoothing_order.value(),
                             condition=self.condition_selector.currentData() if source is not None else None,
                             reference_config=self.reference_config, area_config=self.area_config)
        task.signals.finished.connect(self._loaded)
        self._load_tasks[self._load_token] = task
        self._pool.start(task)

    def _restore_condition(self):
        if self.dataset:
            index = self.condition_selector.findData(self.dataset.metadata.get("analysis_condition", {}).get("id"))
            self.condition_selector.blockSignals(True)
            self.condition_selector.setCurrentIndex(index)
            self.condition_selector.blockSignals(False)

    def _cancel_loading(self):
        """Invalidate a pending load while preserving the previously displayed data."""
        self._load_token += 1
        if hasattr(self, "workspace"): self.workspace.pending = None
        for task in self._load_tasks.values(): task.cancelled = True
        self.loading = False
        self.cancel_load.hide(); self.tabs.setEnabled(True)
        self._restore_condition()
        self.context_label.setText('Load cancelled; previous recording remains displayed')
        self.reference_config = dict(self.dataset.metadata.get('analysis_reference') or {}) if self.dataset else {}
        self.area_config = dict(self._applied_area_config)

    def _condition_changed(self, *_):
        """Rebuild all views off-thread with one comparable condition."""
        if self.source_dataset is not None and self.condition_selector.currentIndex() >= 0:
            self.load_recording(self.source_dataset.path, source=self.source_dataset)

    def _apply_smoothing(self):
        if self.source_dataset is not None and not self.loading:
            self.load_recording(self.source_dataset.path, source=self.source_dataset)

    def _apply_area(self, config):
        """Reprocess off-thread, estimating geometry only from original samples."""
        if self.source_dataset is not None and not self.loading:
            self.area_config = config
            self.load_recording(self.source_dataset.path, source=self.source_dataset)

    def _loaded(self, token, bundle, error):
        task = self._load_tasks.pop(token, None)
        if token != self._load_token:
            return
        self.loading = False
        self.cancel_load.hide(); self.tabs.setEnabled(True)
        if error:
            self.area_config = dict(self._applied_area_config)
            self.reference_config = dict(self.dataset.metadata.get('analysis_reference') or {}) if self.dataset else {}
            if hasattr(self, 'workspace'): self.workspace.pending = None
            self._restore_condition()
            self.context_label.setText('Loading failed; displayed data belong to the previous recording')
            self.statusBar().showMessage(error)
            QtWidgets.QMessageBox.warning(self, "Recording could not be loaded", error)
            return
        self.dataset, self.cycles, self.groups = bundle
        self.native_action.setEnabled(self._native_job is None and task.source.path.suffix.lower() in (".h5",".hdf5"))
        self._peaks = getattr(task,"peaks",{})
        self.source_dataset = task.source
        self.recent_recordings.remember(self.source_dataset.path)
        self.reference_config = dict(task.reference_config)
        self.area_config = dict(task.area_config)
        self._applied_area_config = dict(task.area_config)
        self.raw_condition=task.area_source
        self.area_panel.set_dataset(task.area_source, task.area_results, task.area_config)
        self.original_cycles = getattr(task, "original_cycles", [])
        self.model_cycles = getattr(task, 'model_cycles', self.original_cycles)
        if not task.reprocessing:
            with QtCore.QSignalBlocker(self.cycle_search), QtCore.QSignalBlocker(self.cv_view):
                self.cycle_search.clear()
                self.cv_view.setCurrentIndex(0)
            recipes = (task.source.metadata.get("parameters") or {}).get("recipes", [])
            self.condition_selector.blockSignals(True)
            self.condition_selector.clear()
            for index, recipe in enumerate(recipes):
                self.condition_selector.addItem(f"Condition {index+1}: {recipe['name']}", index)
            self.condition_selector.setCurrentIndex(self.dataset.metadata.get("analysis_condition", {}).get("id", 0))
            self.condition_selector.setVisible(bool(recipes))
            self.condition_selector.blockSignals(False)
        controls = (self.explorer.provider, self.explorer.selection, self.explorer.x_signal,
                    self.explorer.y_signal, self.map_panel.channel, self.cv_current,
                    self.map_panel.direction, self.map_panel.cycle,
                    self.movie_panel.kind, self.movie_panel.channel, self.movie_panel.cycle, self.movie_panel.leg)
        previous_leg = self.map_panel.direction.currentIndex()
        previous_map = (self.map_panel.statistic.currentText(), self.map_panel.potential.value())
        old_ref = getattr(self, "_map_reference", {})
        self._map_reference = self.dataset.metadata.get("analysis_reference") or {}
        previous = [control.currentText() for control in controls] if task.reprocessing else []
        bounds, baseline = self.explorer.bounds, self.explorer.baseline
        if task.reprocessing:
            self.explorer.reference = None
        self._refresh_all()
        self.science.attach(self,not task.reprocessing)
        self._history()
        for control, text in zip(controls, previous):
            control.setCurrentText(text)
        if task.reprocessing:
            if 0 <= previous_leg < self.map_panel.direction.count():
                self.map_panel.direction.setCurrentIndex(previous_leg)
            self.map_panel.statistic.setCurrentText(previous_map[0])
            native = (previous_map[1] - old_ref.get("offset_v", 0)) / old_ref.get("sign", 1)
            self.map_panel.potential.setValue(native*self._map_reference.get("sign",1) + self._map_reference.get("offset_v",0))
            self.explorer.bounds, self.explorer.baseline = bounds, baseline
            self.explorer.refresh()
        mode = self.dataset.metadata.get("analysis_processing", {})
        method_label = "Savitzky–Golay" if mode.get("method") == "savitzky_golay" else "Moving average"
        description = (f"Smoothed currents · {method_label} · {mode['window_samples']} samples"
                       if mode else "Original currents · smoothing off")
        if mode and task.sample_interval_s is not None:
            span_ms = (mode['window_samples'] - 1) * task.sample_interval_s * 1000
            description += f" · approx. {span_ms:g} ms span"
            if task.irregular_sampling: description += ' · irregular timing: sample-based smoothing'
        self.statusBar().showMessage(f"{len(self.dataset.rows):,} samples · {description}")
        condition = self.dataset.metadata.get('analysis_condition', {}).get('name', 'All conditions')
        self.context_label.setText(f"{self.dataset.path.name} · {condition} · {description} · source status: {self.dataset.metadata.get('status', 'unknown')}")
        reference = self.dataset.metadata.get('analysis_reference')
        if reference:
            self.context_label.setText(self.context_label.text() + f" · E1 vs {reference['target_label']} ({reference['offset_v']:+.6g} V offset; IUPAC E1, current sign unchanged)")
            self.map_panel.potential.setToolTip(f"Potential vs {reference['target_label']}; converted scale")
        else: self.map_panel.potential.setToolTip('Potential in the recorded reference scale')
        self.processing_pending.clear()
        if self.area_config.get('mode', 'none') != 'none':
            self.context_label.setText(self.context_label.text() + ' · Density channels: ' + self.area_config['mode'] + ' area (endpoint normalization)')
        warnings = self.dataset.metadata.get("analysis_warnings") or []
        self.context_label.setToolTip("\n".join(map(str,warnings)))
        if warnings:
            self.context_label.setText(self.context_label.text() + " · " + str(warnings[0]))
        meta = self.source_dataset.metadata
        p = meta.get("parameters") or {}
        status = meta.get("status", "unknown")
        items = [self.dataset.path.stem, str(status).capitalize()]
        if p.get("attempts"):
            attempts = p["attempts"]
            valid = sum(bool(a.get("valid")) for a in attempts)
            items.append(f"{valid}/{len(attempts)} valid · {len(attempts)-valid} to review")
        elif meta.get("scan_grid"):
            items.append(f"{len(self.groups.get('hops', []))} recorded sites in selection")
        items.append("Smoothed" if mode else "Original currents")
        items.append(str((meta.get("settings") or {}).get("polarity_convention", "Legacy polarity")))
        if reference: items.append(reference["target_label"])
        if warnings: items.append("Review recording warnings")
        self.recording_info.setText("  ·  ".join(items))
        self.recording_info.setToolTip(self.context_label.text())
        self.recording_info.setStyleSheet("color:#b45309;" if warnings or status not in ("complete","unknown") else "")
        if not task.reprocessing:
            from .science_ui import COMPARE
            view = self.explorer_tab
            if p.get("recipes") and self.science.mode.findText(COMPARE)>=0:
                view = self.science
                self.science.mode.setCurrentText(COMPARE)
                if not self.workspace.pending: self.science.run()
            elif meta.get("scan_grid"): view = self.map_panel
            elif self.cycles: view = self.cv_tab
            elif self.groups.get("surface_it"):
                self.explorer.provider.setCurrentIndex(self.explorer.provider.findData("surface_it"))
            elif self.dataset.experiment.lower() == "watch position" and "z_um" in self.dataset.columns:
                self.explorer.y_signal.setCurrentIndex(self.explorer.y_signal.findData("z_um"))
            elif self.dataset.experiment.lower() == "approach":
                self.explorer.x_signal.setCurrentIndex(self.explorer.x_signal.findData("z_um"))
            self.tabs.setCurrentWidget(view)
        if hasattr(self, "workspace"): self.workspace.loaded()

    def _reset_processing(self):
        if not self.source_dataset or self.loading: return
        self.science.excluded.clear()
        self.map_panel.crop_bounds = self.movie_panel.crop_bounds = None
        self.smoothing_enabled.setChecked(False)
        self.reference_config = {}
        self.explorer.bounds, self.explorer.baseline = None, 0
        self._apply_area({})

    def _inspect_hop(self, pixel):
        if self.linked.enabled.isChecked():
            self.linked.select(pixel)
            return
        self.tabs.setCurrentWidget(self.explorer_tab)
        self.explorer.provider.setCurrentIndex(self.explorer.provider.findData("hops"))
        selections = self.groups.get("hops", [])
        index = next((i for i, group in enumerate(selections) if group.pixel == pixel), -1)
        self.explorer.selection.setCurrentIndex(index)
        if self.cycles:
            index = next((i for i,c in enumerate(self.cycles) if c.pixel==pixel),None)
            if index is not None:
                self.cycle_search.clear()
                self.cycle_page.setValue(index//500+1)
        self.cycle_tree.clearSelection()
        iterator = QtWidgets.QTreeWidgetItemIterator(self.cycle_tree)
        while iterator.value():
            item = iterator.value(); iterator += 1
            cycle_index = item.data(0, QtCore.Qt.ItemDataRole.UserRole)
            if isinstance(cycle_index, int) and cycle_index >= 0 and self.cycles[cycle_index].pixel == pixel:
                item.setSelected(True)
        self.context_label.setText(self.context_label.text().split(' · Selected hop')[0] + f' · Selected hop {pixel + 1}')

    def closeEvent(self, event):
        """Discard stale load results when closing; never terminate worker I/O."""
        if hasattr(self, "workspace"): self.workspace.close()
        self._load_token += 1
        self.loading = False
        self.science.playing=False
        self.science.token+=1
        self.movie_panel.shutdown()
        super().closeEvent(event)

    def _refresh_all(self) -> None:
        assert self.dataset is not None
        dataset = self.dataset
        self.title_label.setText("Recording analysis")
        self.subtitle_label.setText(f"{dataset.path.name} · {dataset.experiment} · {dataset.metadata.get('status', 'status unknown')}")
        convention = (dataset.metadata.get("settings") or {}).get("polarity_convention", "Not specified (legacy eChemTips: instrument-native)")
        self.subtitle_label.setText(self.subtitle_label.text() + f" · Polarity: {convention}")
        processing = dataset.metadata.get("analysis_processing")
        if processing:
            method = "Savitzky–Golay" if processing['method'] == 'savitzky_golay' else "Moving average"
            order = f", order {processing['polynomial_order']}" if 'polynomial_order' in processing else ""
            self.subtitle_label.setText(self.subtitle_label.text() + f" · SMOOTHED: {method} ({processing['window_samples']} samples{order})")
        self.subtitle_label.setToolTip(str(dataset.path))
        voltage, z_values = (dataset.column(key) if key in dataset.columns else np.array([])
                             for key in ("voltage1_v","z_um"))
        self.metric_labels["samples"].setText(f"Samples: {len(dataset.rows):,}")
        self.metric_labels["duration"].setText(f"Duration: {dataset.duration_s:.2f} s")
        self.metric_labels["voltage"].setText(f"E1: {np.min(voltage):.3g} to {np.max(voltage):.3g} V" if voltage.size else "E1: —")
        self.metric_labels["z"].setText(f"Z: {np.min(z_values):.3g} to {np.max(z_values):.3g} µm" if z_values.size else "Z: —")
        self.metric_labels["cycles"].setText(f"Complete CVs: {len(self.cycles)}")
        self.explorer.set_dataset(dataset, self.groups)
        self.linked.reset()
        self.map_panel.set_dataset(dataset, self.groups.get("cv", []), self.groups.get("hops", []))
        self.movie_panel.set_dataset(dataset, self.groups)
        self.cv_current.blockSignals(True); self.cv_current.clear()
        self.cv_current.addItems([name for name, column in CURRENT_COLUMNS.items() if column in dataset.columns])
        self.cv_current.blockSignals(False)
        self._refresh_cv_view()
        self._refresh_table()
        self.metadata_text.clear()
        self._lazy_metadata()

    def _lazy_metadata(self,*_):
        if self.dataset and self.tabs.currentWidget()==self.metadata_text and self.metadata_text.document().isEmpty():
            self.metadata_text.setPlainText(json.dumps(self.dataset.metadata,indent=2,default=str) if self.dataset.metadata else "No matching metadata found.")

    def _history(self,*_):
        if self.dataset is None or not hasattr(self,"science"): return
        meta=self.dataset.metadata
        steps=["Original recording"]
        if meta.get("analysis_condition"): steps.append(meta["analysis_condition"]["name"])
        ref=meta.get("analysis_reference")
        if ref: steps.append(f"{ref['target_label']} ({ref['offset_v']:+g} V)")
        proc=meta.get("analysis_processing")
        if proc:
            steps.append(f"{proc['method'].replace('_',' ')} · {proc['window_samples']} points"+
                         (f" · order {proc['polynomial_order']}" if "polynomial_order" in proc else ""))
        if self.area_config.get("mode","none")!="none": steps.append("Density · "+self.area_config["mode"])
        if self.map_panel.crop_bounds: steps.append("Map XY crop (µm) "+str(self.map_panel.crop_bounds))
        if self.movie_panel.crop_bounds: steps.append("Movie XY crop (µm) "+str(self.movie_panel.crop_bounds))
        if self.science.excluded: steps.append(f"{len(self.science.excluded)} excluded from metrics")
        self.history.setText("\n→ ".join(steps))

    def _refresh_raw_plot(self, *_args: object) -> None:
        self.explorer.refresh()

    def _refresh_cv_view(self, *_args: object) -> None:
        with QtCore.QSignalBlocker(self.cycle_tree): self.cycle_tree.clear()
        self.cycle_page.hide()
        if not self.cycles or not self.cv_current.currentText():
            self.cv_plot.set_message("No complete CV cycles detected in this recording")
            self.cv_detail.setText("Raw traces remain available. Add the voltage program for legacy files without CV metadata.")
            self.export_button.setEnabled(False)
            self.export_button.hide()
            return
        self.export_button.setEnabled(True)
        self.export_button.show()
        column = CURRENT_COLUMNS[self.cv_current.currentText()]
        from .analysis_tools import signal_label, SIGNALS
        unit = SIGNALS[column][1]
        self.cycle_tree.setHeaderLabels(('Cycle', 'Max / ' + unit, 'Min / ' + unit))
        self._filter_cycles()

    def _populate_cycles(self,*_):
        with QtCore.QSignalBlocker(self.cycle_tree): self.cycle_tree.clear()
        if not self.cycles or not self.cv_current.currentText(): return
        column = CURRENT_COLUMNS[self.cv_current.currentText()]
        peaks = getattr(self,"_peaks",{}).get(column)
        offset = (self.cycle_page.value()-1)*500
        all_item = QtWidgets.QTreeWidgetItem(("All matches" if self.cycle_search.text() else "All", "", ""))
        all_item.setData(0, QtCore.Qt.ItemDataRole.UserRole, -1)
        self.cycle_tree.addTopLevelItem(all_item)
        parents = {}
        for index in self._matches[offset:offset+500]:
            cycle = self.cycles[index]
            maximum, _max_v, minimum, _min_v = peaks[index] if peaks is not None else cycle.peak_summary(column)
            item = QtWidgets.QTreeWidgetItem((cycle.label, f"{maximum:.3g}", f"{minimum:.3g}"))
            item.setData(0, QtCore.Qt.ItemDataRole.UserRole, index)
            key = f'Hop {cycle.pixel + 1}' if cycle.pixel >= 0 else f'Rate {cycle.rate_index + 1}' if cycle.rate_index >= 0 else 'Single position'
            if key not in parents:
                parent = QtWidgets.QTreeWidgetItem((key, '', '')); parent.setData(0, QtCore.Qt.ItemDataRole.UserRole, -2)
                self.cycle_tree.addTopLevelItem(parent); parents[key] = parent
            parents[key].addChild(item)
        if self.cycle_search.text(): self.cycle_tree.expandAll()
        self.cycle_tree.resizeColumnToContents(0)
        self.cycle_tree.setCurrentItem(all_item)

    def _filter_cycles(self, *_):
        """Filter grouped cycles without changing data or extraction results."""
        query = self.cycle_search.text().strip().casefold()
        def _match(c):
            group = f"Hop {c.pixel+1}" if c.pixel>=0 else f"Rate {c.rate_index+1}" if c.rate_index>=0 else "Single position"
            return query in (group+" "+c.label).casefold()
        self._matches = [i for i,c in enumerate(self.cycles) if not query or _match(c)]
        pages = max(1,(len(self._matches)+499)//500)
        self.cycle_page.blockSignals(True)
        self.cycle_page.setRange(1,pages)
        self.cycle_page.setValue(1)
        self.cycle_page.setSuffix(f" of {pages} · {len(self._matches)} cycles")
        self.cycle_page.setVisible(pages>1)
        self.cycle_page.blockSignals(False)
        self._populate_cycles()

    def _refresh_cv_plot(self, *_args: object) -> None:
        if not self.cycles or not self.cv_current.currentText():
            return
        selected = []
        for item in self.cycle_tree.selectedItems():
            index = int(item.data(0, QtCore.Qt.ItemDataRole.UserRole))
            if index == -2:
                selected.extend(int(item.child(i).data(0, QtCore.Qt.ItemDataRole.UserRole)) for i in range(item.childCount()) if not item.child(i).isHidden())
            else: selected.append(index)
        selected = list(dict.fromkeys(selected))
        indices = getattr(self,"_matches",range(len(self.cycles))) if not selected or -1 in selected else selected
        indices = [i for i in indices if 0<=i<len(self.cycles)]
        if not indices:
            self.cv_plot.set_message("No matching cycles")
            self.cv_detail.clear()
            return
        cycles = [self.cycles[i] for i in indices]
        total = len(cycles)
        if total > 50:
            cycles = [cycles[round(i * (total - 1) / 49)] for i in range(50)]
        column = CURRENT_COLUMNS[self.cv_current.currentText()]
        view = self.cv_view.currentText()
        self.cv_plot.x_label = "Potential E1 (V)" if view == "i vs E" else "Time from cycle start (s)"
        from .analysis_tools import signal_label, SIGNALS
        unit = SIGNALS[column][1]
        self.cv_plot.y_label = "Potential E1 (V)" if view == "E vs t" else signal_label(column) if column.startswith('current_density') else "Current (nA)"
        series=[]
        for i, cycle in enumerate(cycles):
            def _column(key):
                return cycle.rows.matrix[:,cycle.rows.columns.index(key)] if hasattr(cycle.rows,"matrix") else np.array([row[key] for row in cycle.rows])
            times = _column("elapsed_s")
            x = _column("voltage1_v") if view=="i vs E" else times-times[0]
            y = _column("voltage1_v" if view=="E vs t" else column)
            series.append((cycle.label,x,y,PLOT_COLORS[i % len(PLOT_COLORS)]))
            if self.overlay_original.isChecked() and self.dataset.metadata.get('analysis_processing') and view != 'E vs t' and column in ('current1_na', 'current2_na'):
                original = next((c for c in self.original_cycles if (c.pixel, c.number, c.rate_index) == (cycle.pixel, cycle.number, cycle.rate_index)), None)
                if original is not None:
                    ts = [row['elapsed_s'] for row in original.rows]
                    series.append((cycle.label + ' · original', original.potential_v if view == 'i vs E' else [t-ts[0] for t in ts], original.current_na(column), '#a0a8b2'))
        self.cv_plot.set_data(series)
        self.cv_plot.export_context = {'normalization': self.dataset.metadata.get('analysis_normalization')}
        if len(cycles) == 1:
            maximum, max_v, minimum, min_v = cycles[0].peak_summary(column)
            kind = "Smoothed" if self.dataset.metadata.get("analysis_processing") else "Raw"
            self.cv_detail.setText(f"Maximum\n{maximum:+.4g} {unit} at {max_v:+.4g} V\n\nMinimum\n{minimum:+.4g} {unit} at {min_v:+.4g} V\n\n{kind} extrema; no peak fitting or baseline correction.")
        else:
            self.cv_detail.setText(f"Overlaying {len(cycles)} of {total} selected cycles (up to 50 evenly spaced selections; plot exports include visible curves only).\nCtrl/Cmd-click to select cycles. Export separated CVs includes all cycles.")

    def _refresh_table(self) -> None:
        if self.dataset is None:
            return
        old = self.data_table.model()
        shown = self.source_dataset if self.table_original.isChecked() and self.source_dataset is not None else self.dataset
        self.data_table.setModel(RecordingTableModel(shown, self.data_table))
        if old is not None:
            old.deleteLater()
        self.data_table.horizontalHeader().setDefaultSectionSize(145)
        kind = "smoothed currents" if shown.metadata.get("analysis_processing") else "original values"
        self.table_status.setText(f"All {len(shown.rows):,} rows · {kind} · native units · read-only")

    def _edit_cv_program(self) -> None:
        if self.dataset is None:
            QtWidgets.QMessageBox.information(self, "eChemTips Data Analysis", "Open a recording before setting its CV program.")
            return
        existing = (self.source_dataset or self.dataset).metadata.get("parameters")
        existing = existing if isinstance(existing, dict) else {}
        dialog = QtWidgets.QDialog(self)
        dialog.setWindowTitle("Set CV program · original recorded potential scale")
        form = QtWidgets.QFormLayout(dialog)
        fields = (("Start voltage", "cv_start_v", "V"), ("First vertex", "cv_vertex1_v", "V"), ("Second vertex", "cv_vertex2_v", "V"), ("Approach voltage", "approach_voltage_v", "V"), ("Number of cycles", "cycles", ""))
        edits: dict[str, QtWidgets.QLineEdit] = {}
        for caption, key, unit in fields:
            value = existing.get(key, existing.get("cv_start_v", "") if key == "approach_voltage_v" else "")
            edit = QtWidgets.QLineEdit(str(value))
            edits[key] = edit
            form.addRow(f"{caption} ({unit})" if unit else caption, edit)
        status = label("", "muted", word_wrap=True)
        status.setStyleSheet(f"color:{COLORS['danger']}")
        form.addRow(status)
        actions = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Cancel | QtWidgets.QDialogButtonBox.StandardButton.Apply)
        form.addRow(actions)

        def apply_values() -> None:
            """Validate the manual legacy waveform and rerun cycle extraction."""
            try:
                values = {key: float(edits[key].text().strip()) for _caption, key, _unit in fields if key != "cycles"}
                cycle_value = float(edits["cycles"].text().strip())
                if not all(math.isfinite(value) for value in values.values()) or not math.isfinite(cycle_value) or not cycle_value.is_integer() or cycle_value < 1:
                    raise ValueError
            except ValueError:
                status.setText("Enter finite voltages and a positive whole number of cycles.")
                return
            values["cycles"] = int(cycle_value)
            assert self.dataset is not None
            self.dataset.metadata["parameters"] = {**existing, **values}
            self.dataset.metadata.setdefault("experiment", "Manual CV")
            if self.source_dataset is not None:
                self.source_dataset.metadata["parameters"] = {**existing, **values}
            dialog.accept()
            self._apply_smoothing()

        actions.rejected.connect(dialog.reject)
        actions.button(QtWidgets.QDialogButtonBox.StandardButton.Apply).clicked.connect(apply_values)
        dialog.exec()

    def export_cycles(self) -> None:
        """Export every separated CV row with explicit pixel/cycle/point IDs."""
        if self.dataset is None or not self.cycles:
            return
        from .analysis_views import export_result
        columns = ("pixel", "cycle", "point", *self.dataset.columns)
        rows = ((cycle.pixel, cycle.number, point, *(row[name] for name in self.dataset.columns))
                for cycle in self.cycles for point, row in enumerate(cycle.rows))
        export_result(self, self.dataset, rows, columns,
                      {"scope": "All complete CV cycles", "cycles": len(self.cycles)}, "_separated_cvs")
