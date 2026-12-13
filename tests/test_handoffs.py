"""Cross-page handoffs use parameter data without sending device commands."""
from dataclasses import asdict
from pathlib import Path
import tempfile
import unittest
from echemtips.ui import create_application, EChemTipsApp
from echemtips.navigation import MANAGED
from echemtips.setup_transfer import transferred, restore_form
from echemtips.run_browser import _index
from echemtips.models import AppSettings
from echemtips.data import DataRecorder


class Handoffs(unittest.TestCase):
    def test_round_trip(self):
        app=create_application()
        w=EChemTipsApp()
        self.addCleanup(w.close)
        for key,e in MANAGED.items():
            if key.startswith("combinatorial"): continue
            page=w.pages[e.name]
            p=asdict(page.parameters())
            restore_form(page,transferred(page,p,repeat=True))
            self.assertEqual(p,asdict(page.parameters()),key)
        p=asdict(w.pages["Approach + CV"].parameters())
        p.update(feedback_threshold_na=.022,cv_start_v=-.37,start_z_um=83)
        target=w.pages["Adaptive hopping + CV / LSV"]
        target.confirm.setChecked(True)
        restore_form(target,transferred(target,p))
        self.assertFalse(target.confirm.isChecked())
        self.assertEqual(target.parameters().cv_start_v,-.37)
        self.assertEqual(target.parameters().feedback_threshold_na,.022)
        self.assertNotEqual(target.parameters().start_z_um,83)

    def test_index(self):
        with tempfile.TemporaryDirectory() as root:
            for fmt in ("CSV + JSON","HDF5"):
                recorder=DataRecorder()
                recorder.operator_details={"sample":"Au","session":"Session 1"}
                settings=AppSettings(save_directory=root,recording_format=fmt)
                recorder.start("Watch Current",settings)
                recorder.finish(settings,status="aborted")
            rows=_index(Path(root))
            self.assertEqual(len(rows),2)
            for path,fields,meta in rows:
                self.assertEqual(fields[1:5],["Au","Watch Current","aborted","Session 1"])
