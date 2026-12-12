"""Regression cases for acquisition and quantitative analysis."""
import unittest
from pathlib import Path
from unittest.mock import patch
from tempfile import TemporaryDirectory
import numpy as np

from echemtips.analysis_core import AnalysisDataset, NumericRows, extract_cv_cycles
from echemtips.analysis_conditions import condition_dataset
from echemtips.analysis_reference import convert_dataset
from echemtips.analysis_tools import PROVIDERS, measure
from echemtips.models import AppSettings, ScanHoppingCVParameters, ScanHoppingITParameters, Sample
from echemtips.backends import SimulationBackend
from echemtips.experiments import ScanHoppingCVExperiment


class AuditTests(unittest.TestCase):
    def test_interleaved_charge_and_reference(self):
        cols = ("elapsed_s","current1_na","scan_pixel","voltage1_v")
        samples = [[0,1,0,0],[1,1,0,.1],[2,9,1,0],[10,1,2,0],[11,1,2,.1]]
        recipe = dict(name="A", cv_start_v=0., pre_hold_v=-.1)
        pixels = [dict(scan_pixel=i, condition_id=i%2, measurement_program=dict(recipe)) for i in range(3)]
        data = AnalysisDataset(Path("test"),cols,NumericRows(cols,samples),
                               dict(parameters=dict(recipes=[recipe]),scan_grid=dict(pixels=pixels)))
        selected = condition_dataset(data,0)
        config = dict(mode="custom",enabled=True,input_polarity="IUPAC",custom_offset_v=.5)
        converted = convert_dataset(selected,config)
        program = converted.metadata["scan_grid"]["pixels"][0]["measurement_program"]
        self.assertEqual(program["cv_start_v"],.5)
        self.assertEqual(program["pre_hold_v"],.4)
        selection = PROVIDERS["recording"].extract(converted)[0]
        self.assertEqual(measure(selection,*cols[:2])[2]["charge_nc"],2)

    def test_no_repeated_coordinates(self):
        for cls in (ScanHoppingCVParameters,ScanHoppingITParameters):
            p = cls(x_start_um=40,x_end_um=40,x_points=4,marker_enabled=False)
            self.assertTrue(any("Duplicate" in s for s in p.validate(AppSettings())))

    def test_live_map_cycle_and_leg(self):
        settings = AppSettings()
        e = ScanHoppingCVExperiment(SimulationBackend(settings),settings)
        e.params = ScanHoppingCVParameters(cycles=2,map_cycle=2,map_segment=1)
        for cycle in (1,2):
            for leg,(a,b) in enumerate(zip([-.2,.6,-.4],[.6,-.4,-.2])):
                for v in np.linspace(a,b,101):
                    e._track_current(Sample(0,0,0,0,v,0,cycle*10+leg,0),0)
        self.assertAlmostEqual(e._current_candidate[1],21)

    def test_rejected_landing(self):
        cols = ("elapsed_s","current1_na","scan_pixel","voltage1_v")
        data = AnalysisDataset(Path("test"),cols,NumericRows(cols,[[i,1,0,i/10] for i in range(11)]),
            dict(parameters=dict(waveform="LSV",cv_start_v=0,cv_vertex1_v=1,cv_vertex2_v=-.4,cycles=1),
                 scan_grid=dict(path="adaptive",pixels=[dict(scan_pixel=0,valid=False)])))
        self.assertEqual(extract_cv_cycles(data),[])

    def test_incomplete_tail_only_for_interrupted_native_csv(self):
        import json
        with TemporaryDirectory() as folder:
            path=Path(folder)/"interrupted.csv"
            path.write_text("elapsed_s,current1_na\n0,0.12\n1,0.1")
            self.assertEqual(len(AnalysisDataset.load(path).rows),2)
            path.with_suffix(".json").write_text(json.dumps(dict(recording_schema_version=2,status="running")))
            data=AnalysisDataset.load(path)
            self.assertEqual(len(data.rows),1)
            self.assertIn("unterminated",data.metadata["analysis_warnings"][0])
            self.assertTrue(path.read_text().endswith("1,0.1"))

    def test_native_roundtrip(self):
        from echemtips.data import BackgroundRecorder
        from echemtips.recording_io import export_raw, read_native
        with TemporaryDirectory() as folder:
            for fmt in ("HDF5","CSV + JSON"):
                r = BackgroundRecorder()
                r.start("Scan",AppSettings(save_directory=folder,recording_format=fmt),ScanHoppingCVParameters())
                r.submit([Sample(i*.00257,1,2,3,.5,0,.0001,0,scan_pixel=0 if i<2048 else -2)
                          for i in range(2050)])
                path = r.finish(status="aborted")
                ds = AnalysisDataset.load(path)
                self.assertEqual(len(ds.rows),2048)
                self.assertEqual(ds.metadata["status"],"aborted")
                if fmt=="HDF5":
                    out = export_raw(path,Path(folder)/"recovered.csv")
                    _,rows,meta=read_native(path)
                    self.assertEqual(len(rows),2050)
                    self.assertEqual(meta["sample_count"],2050)
                    np.testing.assert_array_equal(ds.rows.matrix, AnalysisDataset.load(out).rows.matrix)
                    with self.assertRaises(ValueError):export_raw(path,out)

    def test_partial_checkpoint_and_decision_recovery(self):
        import json
        from echemtips.adaptive import AdaptiveParameters
        from echemtips.data import BackgroundRecorder
        with TemporaryDirectory() as folder:
            for fmt in ("CSV + JSON","HDF5"):
                p=AdaptiveParameters()
                r=BackgroundRecorder()
                r.start("Adaptive",AppSettings(save_directory=folder,recording_format=fmt),p)
                path=r.output_path
                try:
                    p.attempts.append(dict(scan_pixel=0,xy=[20,20],valid=False))
                    p.motion_events.append(dict(kind="approach"))
                    r._last=0
                    r.submit([Sample(1,20,20,3,.1,0,1,0,scan_pixel=0)])
                    r._pending[-1][0].result(timeout=5)
                    log=path.with_suffix(".decisions.jsonl")
                    log.write_text(json.dumps(dict(event="landing_result",scan_pixel=0,xy=[20,20],valid=True))+"\n{")
                    ds=AnalysisDataset.load(path)
                    self.assertEqual(ds.metadata["status"],"running")
                    self.assertEqual(ds.metadata["parameters"]["motion_events"],p.motion_events)
                    self.assertTrue(ds.metadata["scan_grid"]["pixels"][0]["valid"])
                    self.assertEqual(ds.metadata["sample_count"],1)
                finally:
                    r.finish(status="aborted")
                self.assertFalse(path.with_suffix(".progress.jsonl").exists())
