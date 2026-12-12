"""Map-linked responses and explicit, portable analysis provenance."""
import json
from pathlib import Path
import numpy as np
from PySide6 import QtWidgets as Q
from .qt_common import XYPlot, button, label
from .analysis_core import PLOT_COLORS, AnalysisError
from .analysis_frames import cv_leg, it_surface_rows, interpolate


def save_report(w):
    """Export the current workspace recipe, diagnostics and quantitative summaries."""
    try:
        payload = w.workspace.snapshot()
        payload.update(recording=w.subtitle_label.text(), processing=w.context_label.text(),
                       summary={k:v.text() for k,v in w.metric_labels.items()},
                       map_context=getattr(w.map_panel.map,"export_context",{}),
                       selected_pixels=sorted(w.linked.ids), map_points=w.map_panel.points,
                       results=getattr(getattr(w,"science",None),"report",{}))
        target,_=Q.QFileDialog.getSaveFileName(w,"Save analysis report","","Report (*.json)")
        if not target: return
        path=Path(target).with_suffix(".json")
        if path.exists(): raise ValueError("Choose a new report filename.")
        data=json.dumps(payload,indent=2,allow_nan=False,default=str)
        with path.open("x",encoding="utf-8") as stream: stream.write(data)
    except (ValueError,OSError) as exc: Q.QMessageBox.warning(w,"Report unavailable",str(exc))


class LinkedTraces(Q.QWidget):
    """Inspect map cells or compute mean and sample SD over the visible crop."""
    def __init__(self,w):
        super().__init__()
        self.owner=w
        self.ids=set()
        row=Q.QHBoxLayout(self)
        row.setContentsMargins(0,0,0,0)
        self.enabled=Q.QCheckBox("Link traces")
        self.add=Q.QCheckBox("Overlay")
        self.mode=Q.QComboBox()
        self.mode.addItems(["Surface","Approach","Retraction","Whole hop"])
        self.region=button("Average visible region",self._region)
        self.region.setToolTip("Use Crop XY to define a rectangular region. Averages use the selected CV leg or surface I–t.")
        self.clear_button=button("Clear",self.reset)
        row.addWidget(self.enabled)
        self.extra=(self.add,self.mode,self.region,self.clear_button)
        for obj in self.extra: row.addWidget(obj)
        row.addStretch()
        self.split=Q.QSplitter()
        self.split.addWidget(w.map_panel.map)
        self.detail=Q.QWidget()
        layout=Q.QVBoxLayout(self.detail)
        layout.setContentsMargins(0,0,0,0)
        self.plot=XYPlot("Potential (V)","Current (nA)")
        self.note=label("","muted",word_wrap=True)
        layout.addWidget(self.plot,1)
        layout.addWidget(self.note)
        self.split.addWidget(self.detail)
        self.enabled.toggled.connect(self._toggle)
        self.mode.currentIndexChanged.connect(self._draw)
        self._toggle(False)
        for combo in (w.map_panel.cycle,w.map_panel.direction,w.map_panel.channel):
            combo.currentIndexChanged.connect(self.reset)

    def _toggle(self,on):
        for widget in self.extra+(self.detail,): widget.setVisible(on)
        if on: self.split.setSizes([400,400])
        self.reset()

    def reset(self,*_):
        """Clear dependent data when a different condition or channel is loaded."""
        self.ids.clear()
        self.note.clear()
        self.plot.set_message("Click a map cell")

    def select(self,pixel):
        """Add or replace the active selection without changing the map tab."""
        if not self.add.isChecked(): self.ids.clear()
        self.ids.symmetric_difference_update([pixel])
        self._draw()

    def _region(self):
        self.ids={p["scan_pixel"] for p in self.owner.map_panel.points}
        self.mode.setCurrentIndex(0)
        self._draw(average=True)

    def _draw(self,*_,average=False):
        w=self.owner
        m=w.map_panel
        if not self.ids or not w.dataset: return self.reset()
        channel=m.channel.currentData()
        if not channel or not channel.startswith("current"): channel="current1_na"
        if channel not in w.dataset.columns: return self.reset()
        mode=self.mode.currentIndex()
        groups=m.cv_groups if mode==0 and m.cv_groups else m.hop_groups
        curves=[]
        for g in groups:
            if g.pixel not in self.ids: continue
            rows=g.rows
            xkey="elapsed_s"
            if mode==0 and m.cv_groups:
                if g.cycle!=(m.cycle.currentData() or 1): continue
                try: rows=cv_leg(w.dataset,g,m.direction.currentIndex())
                except AnalysisError: continue
                xkey="voltage1_v"
            elif mode==0:
                match=it_surface_rows(w.dataset,g)
                if match is None: continue
                rows=match[0]
            elif mode in (1,2):
                if "z_um" not in rows.columns: continue
                xkey="z_um"
                surface=[s.rows for s in m.cv_groups if s.pixel==g.pixel]
                if not surface:
                    match=it_surface_rows(w.dataset,g)
                    if match: surface=[match[0]]
                if not surface: continue
                t=rows.matrix[:,rows.columns.index("elapsed_s")]
                rows=rows[:np.searchsorted(t,surface[0][0]["elapsed_s"])] if mode==1 else rows[np.searchsorted(t,surface[-1][-1]["elapsed_s"],side="right"):]
            if len(rows)<2: continue
            x=rows.matrix[:,rows.columns.index(xkey)]
            if xkey=="elapsed_s": x=x-x[0]
            curves.append((f"Hop {g.pixel+1}",x,rows.matrix[:,rows.columns.index(channel)],PLOT_COLORS[len(curves)%len(PLOT_COLORS)]))
        if not curves:
            self.note.clear()
            return self.plot.set_message("No matching response")
        from .analysis_tools import signal_label
        self.plot.x_label=signal_label(xkey)
        self.plot.y_label=signal_label(channel)
        self.plot.export_context=dict(selected_pixels=sorted(self.ids),average=average,mode=self.mode.currentText(),
            cycle=m.cycle.currentData() or 1,leg=m.direction.currentText(),channel=channel,crop=m.crop_bounds)
        self.note.setText(f"{len(curves)} responses · cycle {m.cycle.currentData() or 1} · up to 12 overlays" if mode==0 else "Whole intervals before/after the surface program can include holds and travel.")
        if average:
            grid=curves[0][1]
            if len(grid)>5000: grid=grid[np.linspace(0,len(grid)-1,5000).astype(int)]
            mean=np.zeros(len(grid)); variance=mean.copy(); n=0
            for _,x,y,_ in curves:
                v=interpolate(x,y,grid)
                if not np.any(np.isfinite(v)): continue
                n+=1
                delta=v-mean
                mean+=delta/n
                variance+=delta*(v-mean)
            if n<2 or not np.isfinite(mean).any():
                self.note.clear()
                return self.plot.set_message("Need two overlapping responses")
            sd=np.sqrt(np.maximum(0,variance/(n-1)))
            curves=[("Mean",grid,mean,"#008477"),("+SD",grid,mean+sd,"#687aa2"),("−SD",grid,mean-sd,"#687aa2")]
            self.note.setText(f"{n} responses · common range · sample SD · cycle {m.cycle.currentData() or 1}")
        self.plot.set_data(curves[:12])
