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

    def test_it_surface_requires_unambiguous_program(self):
        from echemtips.analysis_tools import PROVIDERS
        from echemtips.analysis_core import AnalysisDataset
        from echemtips.synthetic import generate
        with tempfile.TemporaryDirectory() as root:
            data = AnalysisDataset.load(generate(root,'I–t',2))
            data.metadata.pop('scan_grid')
            provider = PROVIDERS['surface_it']
            self.assertTrue(provider.supports(data))
            self.assertFalse(provider.extract(data))
            data.rows = PROVIDERS['hops'].extract(data)[0].rows
            selected = provider.extract(data)
            self.assertEqual(len(selected),1)
            self.assertLess(len(selected[0].rows),len(data.rows))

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

    def test_native_fallback_and_repeated_landing(self):
        from echemtips.recording_io import H5Stream, native_landing, _library
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/'sample.h5'
            stream=H5Stream(path,('elapsed_s','scan_pixel'))
            for i,k in enumerate([0,1,1,0,-2]):
                stream.writerow(dict(elapsed_s=i,scan_pixel=k))
            stream.checkpoint(dict(status='aborted'))
            stream.data.resize(20,axis=0)
            stream.close()
            self.assertEqual(native_landing(path,0)[1][:,0].tolist(),[0,3])
            with _library().File(path,'r+') as f: del f['landing_ranges']
            self.assertEqual(native_landing(path,0)[1][:,0].tolist(),[0,3])
            with self.assertRaises(ValueError): native_landing(path,-2)

    def test_sem_geometry_and_regions(self):
        import numpy as np
        from echemtips.sem import register,ellipse_area
        from echemtips.regions import summary
        xy=np.array([[0,0],[10,0],[0,10],[5,5]])
        t,rms=register(xy,xy*[2,-2]+50)
        self.assertAlmostEqual(rms,0.)
        self.assertAlmostEqual(ellipse_area([10,20],.1),np.pi/2)
        with self.assertRaises(ValueError): register(xy[:2],xy[:2])
        points=[dict(x_um=x,y_um=y,scan_pixel=i,value=i) for i,(x,y) in enumerate(xy)]
        _,values,_=summary(points,[0,6,0,10],{2})
        self.assertEqual(values.tolist(),[0,3])

    def test_recipe_output_matches_display(self):
        import time,csv
        from echemtips.analysis_window import AnalysisWindow
        from echemtips.synthetic import generate
        from echemtips.reports import capture,portable,generate as report
        app=create_application()
        with tempfile.TemporaryDirectory() as root:
            path=generate(root,'CV',2)
            w=AnalysisWindow(path)
            self.addCleanup(w.close)
            deadline=time.monotonic()+20
            while w.loading and time.monotonic()<deadline:
                app.processEvents()
                time.sleep(.01)
            self.assertEqual(len(w.map_panel.points),4)
            self.assertEqual(w.map_panel.selection_status.text(),'Recorded selection')
            w.map_panel.potential.setValue(.1111)
            self.assertEqual(w.map_panel.selection_status.text(),'Custom selection')
            w.map_panel.restore_acquired()
            self.assertEqual(w.map_panel.selection_status.text(),'Recorded selection')
            from echemtips.map_values import calculate_map
            _,_,_,channel,_=calculate_map(w.dataset,w.groups['cv'],w.groups['hops'],
                statistic='Contact Z (surface estimate)',channel='current1_na',cycle=1,leg=0,potential=0,height=True)
            self.assertEqual(channel,'z_um')
            recipe=portable(capture(w))
            folder=Path(root)/'report'
            self.assertEqual(report(path,folder,recipe,manual=[1]),[])
            with (folder/'selection.csv').open() as stream:
                values={int(r['scan_pixel']):float(r['value']) for r in csv.DictReader(stream)}
            self.assertEqual(values,{p['scan_pixel']:p['value'] for p in w.map_panel.points if p['scan_pixel']!=1})
            self.assertTrue((folder/'report.pdf').read_bytes().startswith(b'%PDF'))
            with self.assertRaises(ValueError): portable(dict(recipe,area_config={'mode':'per_landing'}))
            with self.assertRaises(ValueError): report(path,folder,dict(recipe,polarity='other'))
