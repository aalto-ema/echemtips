"""Session, provenance and original-data UX regression tests."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from echemtips.ui import create_application
from echemtips.analysis_window import AnalysisWindow
from tests.test_analysis_workbench import write_scan


class AnalysisSessionTests(unittest.TestCase):
    """Ensure saved sessions reproduce choices without editing recordings."""
    @classmethod
    def setUpClass(cls):
        """Create the Qt event loop."""
        cls.qt = create_application([])

    def wait(self, window):
        """Process worker results with a bounded timeout."""
        deadline = time.monotonic() + 15
        while window.loading and time.monotonic() < deadline:
            self.qt.processEvents(); time.sleep(.01)
        self.assertFalse(window.loading)
        self.assertIsNotNone(window.dataset)

    def test_report_menu_actions(self):
        """Each Export action should start its own report workflow."""
        window = AnalysisWindow()
        self.addCleanup(window.close)
        menu = next(a.menu() for a in window.menuBar().actions() if a.text() == "Export")
        actions = {a.text(): a for a in menu.actions()}
        for title, mode in (("PDF report, figures and tables…", "single"),
                            ("Save reusable analysis recipe…", "save"),
                            ("Batch reports from recipe…", "batch")):
            with self.subTest(title=title), patch.object(window.reports, "_start") as start:
                actions[title].trigger()
                start.assert_called_once_with(mode)

    def test_acquired_selection_and_status(self):
        import json
        with tempfile.TemporaryDirectory() as folder:
            path = write_scan(folder)
            sidecar = path.with_suffix(".json")
            meta = json.loads(sidecar.read_text())
            meta["status"] = "aborted"
            meta["parameters"].update(map_potential_v=.2, map_segment=1, map_cycle=1)
            sidecar.write_text(json.dumps(meta))
            window = AnalysisWindow(path)
            try:
                self.wait(window)
                panel = window.map_panel
                self.assertIs(window.tabs.currentWidget(), panel)
                self.assertIn("Aborted", window.recording_info.text())
                self.assertEqual(panel.direction.currentIndex(), 1)
                self.assertAlmostEqual(panel.points[0]["value"], .4)
                panel.potential.setValue(.3)
                panel.restore_acquired()
                self.assertEqual(panel.potential.value(), .2)
            finally:
                window.close()

    def test_original_table_and_session(self):
        """Retain source table and restore smoothing/map/movie settings."""
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {'ECHEMTIPS_SETTINGS_PATH': str(Path(folder)/'settings.json')}):
            path = write_scan(folder); original = path.read_bytes()
            window = AnalysisWindow(path)
            try:
                self.wait(window)
                self.assertEqual(window.map_panel.statistic.currentText(), 'CV at potential')
                self.assertIs(window.data_table.model().dataset, window.source_dataset)
                window.smoothing_enabled.setChecked(True)
                with self.assertRaisesRegex(ValueError, 'Apply'): window.workspace.snapshot()
                window._apply_smoothing(); self.wait(window)
                self.assertIs(window.data_table.model().dataset, window.source_dataset)
                window.table_original.setChecked(False)
                self.assertIs(window.data_table.model().dataset, window.dataset)
                window.map_panel.potential.setValue(.3)
                saved = Path(folder)/'test.session.json'
                with patch('echemtips.analysis_workspace.Q.QFileDialog.getSaveFileName', return_value=(str(saved), '')):
                    window.workspace.save()
                self.assertTrue(saved.exists())
                window.map_panel.potential.setValue(.1)
                with patch('echemtips.analysis_workspace.Q.QFileDialog.getOpenFileName', return_value=(str(saved), '')):
                    window.workspace.open()
                self.wait(window)
                self.assertEqual(window.map_panel.potential.value(), .3)
                self.assertEqual(path.read_bytes(), original)
                self.assertGreater(window.cycle_tree.topLevelItem(1).childCount(), 0)
                window._inspect_hop(2)
                self.assertTrue(window.cycle_tree.selectedItems())
            finally: window.close()

    def test_large_cycle_pages_and_irregular_selection(self):
        from dataclasses import replace
        with tempfile.TemporaryDirectory() as folder:
            window = AnalysisWindow(write_scan(folder))
            try:
                self.wait(window)
                first=window.cycles[0]
                window.cycles=[replace(first,pixel=i) for i in range(1200)]
                window._peaks={}
                window._refresh_cv_view()
                self.assertEqual(window.cycle_page.maximum(),3)
                window.cycle_page.setValue(3)
                self.assertEqual(window.cycle_tree.topLevelItemCount(),201)
                window.cycle_search.setText("Hop 1200")
                self.assertEqual(window._matches,[1199])
                window.cycle_search.clear()
                window.cycles=[first]
                window._refresh_cv_view()
                plot=window.map_panel.map
                plot.set_data({(0,0):1,(1,1):2,(2,2):3},3,3,x_values=[20,48,80],y_values=[20,34,80],
                              view_mode="circular",footprint_diameter_um=2)
                self.assertEqual(plot.cell_at(48,34),(1,1))
                self.assertIsNone(plot.cell_at(36.39,24.59))
            finally: window.close()

    def test_linked_cycle_mean_and_metadata(self):
        from dataclasses import replace
        from echemtips.analysis_core import NumericRows
        with tempfile.TemporaryDirectory() as folder:
            window = AnalysisWindow(write_scan(folder))
            try:
                self.wait(window)
                panel = window.map_panel
                link = window.linked
                first = panel.cv_groups[0]
                rows = first.rows
                matrix = rows.matrix.copy()
                matrix[:,rows.columns.index("current1_na")] += 4
                panel.cv_groups = [first,replace(first,cycle=2,rows=NumericRows(rows.columns,matrix))]
                panel.cycle.setCurrentIndex(panel.cycle.count()-1)
                link.enabled.setChecked(True)
                link.select(first.pixel)
                self.assertEqual(len(link.plot.series),1)
                _,x,y,_ = link.plot.series[0]
                self.assertAlmostEqual(y[5],2*x[5]+first.pixel+2)
                self.assertIn("Contact Z",link.note.text())
                self.assertIsNone(link.plot.export_context["cycle"])
                panel.refresh()
                self.assertFalse(link.ids)
            finally: window.close()

    def test_geometry_rounding(self):
        """Center/size entry preserves requested bounds and reports usable counts."""
        from echemtips.scan_geometry_ui import grid_geometry
        result = grid_geometry(50, 50, 30, 0, 8)
        self.assertEqual((result['x_start'], result['x_end']), (35,65))
        self.assertEqual(result['y_points'],1)
        self.assertEqual(result['x_points'],5)
        with self.assertRaises(ValueError): grid_geometry(0,0,100,100,.001)
        with self.assertRaises(ValueError): grid_geometry(0,0,10,10,0)
