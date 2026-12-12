"""Known signals and deterministic spatial reference cases."""
import unittest
import numpy as np
from echemtips.analysis_core import NumericRows
from echemtips import science


class ScienceTests(unittest.TestCase):
    def cv(self,e,i,**opts):
        return science.voltammetry(NumericRows(("elapsed_s","voltage1_v","current1_na"),
            np.column_stack((np.arange(len(i)),e,i))),**opts)

    def test_cv_signed_peaks_and_partial_charge(self):
        x=np.linspace(-1,1,201)
        y=np.exp(-((x-.3)/.1)**2)
        r=self.cv(np.r_[x,x[::-1]],np.r_[y,-y[::-1]*.5])
        self.assertAlmostEqual(r["peak_ratio"],2)
        r=self.cv([0,1,2],[-1,1,1])
        self.assertAlmostEqual(r["positive_charge_nc"],1.25)
        self.assertAlmostEqual(r["negative_charge_nc"],.25)
        self.assertAlmostEqual(r["net_charge_nc"],1)

    def test_plateau_requires_resolved_halves(self):
        x=np.linspace(-1,1,201)
        r=self.cv(x,2/(1+np.exp(-15*x)),plateau=True)
        self.assertAlmostEqual(r["terminal_plateau_na"],2,places=4)
        self.assertAlmostEqual(r["half_wave_v"],0,places=4)
        self.assertNotIn("half_wave_v",self.cv(x,x**3,plateau=True))

    def test_window_and_decay(self):
        x=np.linspace(0,2,1001)
        r=science.transient(x,3*np.exp(-x/.2)+.5,baseline=.5,at=.2)
        self.assertAlmostEqual(r["tau_s"],.2,places=5)
        self.assertAlmostEqual(r["at_time_na"],3/np.e)
        self.assertAlmostEqual(r["charge_nc"],.6,places=4)
        self.assertEqual(science.transient([0,1,2,30],[1,1,1,1]),{})

    def test_noise_and_gaps(self):
        t=np.arange(4096)/1024
        r,_,_=science.noise(t,.01*np.sin(2*np.pi*50*t))
        self.assertAlmostEqual(r["dominant_hz"],50.)
        self.assertAlmostEqual(r["crossings_s"],100,delta=1)
        with self.assertRaises(ValueError): science.noise(t**2,t)

    def test_retrospective_sampling_and_replay(self):
        sites=[dict(x_um=k%3,y_um=k//3,value=k,scan_pixel=k) for k in range(9)]
        rows=science.benchmark(sites,9)
        self.assertEqual(len({r["scan_pixel"] for r in rows}),9)
        self.assertEqual(rows[-1]["adaptive_best"],8)
        params=dict(attempts=[dict(xy=[x,y],valid=True,objective_na=k)
            for k,(x,y) in enumerate([(20,20),(80,20),(80,80),(20,80)])])
        r=science.replay(params,3)
        self.assertEqual(len(r["measured"]),3)
        self.assertLess(len(r["acquisition"]),len(r["predicted"]))
        self.assertNotIn("predicted",science.replay(params,2))
