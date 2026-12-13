"""Deterministic, hardware-free training fixtures in the real recording format."""
from pathlib import Path
import math
import numpy as np
from .data import DataRecorder
from .models import AppSettings, ScanHoppingCVParameters, ScanHoppingITParameters, Sample
from .program import pulses,sweeps


def generate(folder,mode='CV',size=4,seed=12,fmt='HDF5'):
    """Write a labelled synthetic scan with known geometry and simulated noise."""
    if mode not in ('CV','LSV','I–t') or not 2<=size<=64: raise ValueError('Choose a supported grid and program')
    settings=AppSettings(save_directory=str(folder),sample_time_us=10,samples_per_point=249,recording_format=fmt)
    options=dict(x_points=size,y_points=size,marker_enabled=False,feedback_mode='magnitude')
    it=mode=='I–t'
    p=ScanHoppingITParameters(**options) if it else ScanHoppingCVParameters(**options,waveform=mode)
    rng=np.random.default_rng(seed)
    dt=settings.effective_period_s
    recorder=DataRecorder()
    recorder.operator_details=dict(sample='SYNTHETIC · training only',notes=f'Illustrative signals. Random seed {seed}')
    recorder.start('Scan Hopping IT' if it else 'Scan Hopping CV',settings,p)
    n=0
    try:
        for i,(_,_,x,y) in enumerate(p.grid()):
            z=66+.07*(x-50)+.04*(y-50)
            scale=.08+.27*math.exp(-((x-55)**2+(y-55)**2)/125)
            def _add(v,current,height=z):
                nonlocal n
                recorder.append(Sample(n*dt,x,y,height,v,0.,current+rng.normal(0,.00035),rng.normal(0,.0002),scan_pixel=i))
                n+=1
            for j in range(150):
                _add(.1,0.,z-6+j*.04)
            _add(.1,.45)
            if it:
                for v,duration,label in pulses(p):
                    for j in range(round(duration/dt)):
                        _add(v,scale*(.2+math.exp(-j*dt/.12)) if label=='pulse' else -.01)
            else:
                for a,b in sweeps(p):
                    for v in np.linspace(a,b,1+round(abs(b-a)/p.cv_scan_rate_v_s/dt)):
                        sign=1 if b>a else -1
                        _add(v,sign*scale*math.exp(-((v-.12-sign*.09)/.09)**2))
            for j in range(180):
                _add(p.return_potential_v if it else v,.025 if j<40 else 0.,z-.05*j)
        return recorder.finish(settings,p)
    except Exception:
        if recorder.active: recorder.finish(settings,p,status='error')
        raise


def example(window):
    """Offer short offline recordings directly from Analysis."""
    from PySide6 import QtWidgets as Q
    mode,ok=Q.QInputDialog.getItem(window,'Create training recording','Synthetic 4 × 4 scan',('CV','LSV','I–t'),0,False)
    if not ok: return
    folder=Q.QFileDialog.getExistingDirectory(window,'Save synthetic HDF5 recording',str(window.data_folder))
    if folder:
        try: window.load_recording(generate(Path(folder),mode))
        except (ValueError,OSError) as exc: Q.QMessageBox.warning(window,'Training recording',str(exc))
