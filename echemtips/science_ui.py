"""On-demand scientific tools. All numerical jobs run outside the GUI thread."""
from PySide6 import QtCore as C, QtWidgets as Q
import numpy as np
import pyqtgraph as pg
from .qt_common import Heatmap, XYPlot, label, button, scroll_area
from .analysis_export import install_map_export
from .analysis_views import export_result

METRICS="CV / LSV metrics"
IT="I–t metrics"
QUALITY="Landing quality"
COMPARE="Compare conditions"
REPLAY="Adaptive replay"
BENCH="Benchmark current map"
NOISE="Noise spectrum"


def _label(key):
    units={"na":"nA","v":"V","s":"s","um":"µm","nc":"nC","hz":"Hz","pa":"pA"}
    name=key.removeprefix("program_")
    for suffix,unit in (("_na_v","nA V"),("_v_s","V/s"),("_na_s","nA/s")):
        if name.endswith(suffix): return name[:-len(suffix)].replace("_"," ").capitalize()+f" ({unit})"
    stem,_,unit=name.rpartition("_")
    return (stem.replace("_"," ").capitalize()+f" ({units[unit]})" if unit in units else name.replace("_"," ").capitalize())


class _Signal(C.QObject):
    done=C.Signal(int,object,str)


class _Task(C.QRunnable):
    def __init__(self,token,fn):
        super().__init__()
        self.token,self.fn,self.signal=token,fn,_Signal()

    def run(self):
        """Return pure numerical data to a queued Qt receiver."""
        try: result=self.fn()
        except Exception as exc:
            self.signal.done.emit(self.token,None,str(exc))
        else: self.signal.done.emit(self.token,result,"")


def _calculate(mode,ds,options,pixels,points,threshold,step,strategy):
    from . import science as s
    if mode==COMPARE: return s.compare_conditions(ds,options,pixels),{}
    if mode==QUALITY: return s.quality(ds,options["channel"]),{}
    if mode==NOISE:
        x=ds.column("elapsed_s")
        bounds=options["bounds"]
        use=(x>=bounds[0])&(x<=bounds[1]) if bounds else slice(None)
        metrics,f,power=s.noise(x[use],ds.column(options["channel"])[use],threshold)
        return [metrics],dict(spectrum=(f,power))
    if mode==REPLAY:
        result=s.replay(ds.metadata["parameters"],step)
        rows=[]
        best=None
        for j,a in enumerate(result["attempts"]):
            value=a.get("objective_na") if a.get("valid") else None
            if value is not None: best=max(best,value) if best is not None else value
            rows.append(dict(landing=j+1,scan_pixel=a["scan_pixel"],objective_na=value,best_na=best,
                             reason=a.get("reason",""),selection=a.get("selection_reason","")))
        if rows: rows[-1]["mean_sd_na"]=result.get("mean_sd")
        return rows,result
    if mode==BENCH:
        return s.benchmark([p for p in points if p["scan_pixel"] not in pixels],step,strategy),{}
    return [r for r in s.measurements(ds,**options) if r["scan_pixel"] not in pixels],{}


class _Rows(C.QAbstractTableModel):
    def __init__(self,rows,parent):
        super().__init__(parent)
        self.rows=rows
        self.keys=list(dict.fromkeys(k for r in rows for k in r))

    def rowCount(self,parent=C.QModelIndex()):
        """Return current result count."""
        return len(self.rows)

    def columnCount(self,parent=C.QModelIndex()):
        """Return union of computed metrics."""
        return len(self.keys)

    def data(self,index,role=C.Qt.ItemDataRole.DisplayRole):
        """Keep missing values visibly distinct from zero."""
        if index.isValid() and role in (C.Qt.ItemDataRole.DisplayRole,C.Qt.ItemDataRole.ToolTipRole):
            v=self.rows[index.row()].get(self.keys[index.column()])
            return "—" if v is None else f"{v:.6g}" if isinstance(v,float) else str(v)

    def headerData(self,section,orientation,role=C.Qt.ItemDataRole.DisplayRole):
        """Retain the same units in table and CSV."""
        if role==C.Qt.ItemDataRole.DisplayRole:
            return _label(self.keys[section]) if orientation==C.Qt.Orientation.Horizontal else str(section+1)


class SciencePanel(Q.QWidget):
    """Analysis with explicit scope, repeatable processing and physical maps."""
    def __init__(self,window):
        super().__init__()
        self.owner=window
        self.token=0
        self.tasks={}
        self.excluded=set()
        self.quality_by_pixel={}
        self.report={}
        self.replay_sd={}
        layout=Q.QVBoxLayout(self)
        top=Q.QHBoxLayout()
        layout.addLayout(top)
        self.mode=Q.QComboBox()
        self.mode.setMinimumWidth(160)
        self.channel=Q.QComboBox()
        self.calculate=button("Calculate",self.run,"primary")
        self.save=button("Export results…",self._export)
        top.addWidget(self.mode)
        top.addWidget(self.channel)
        top.addWidget(self.calculate)
        top.addStretch()
        top.addWidget(self.save)
        main=Q.QSplitter()
        layout.addWidget(main,1)
        options=Q.QWidget()
        form=Q.QVBoxLayout(options)
        self.cycle=Q.QSpinBox()
        self.cycle.setRange(1,10000)
        self.cycle.setPrefix("Cycle ")
        self.segment=Q.QComboBox()
        self.bounds=Q.QCheckBox("Limit window")
        def _spin(value,suffix):
            w=Q.QDoubleSpinBox()
            w.setDecimals(5)
            w.setRange(-1e7,1e7)
            w.setValue(value)
            w.setSuffix(suffix)
            return w
        self.low=_spin(0,"")
        self.high=_spin(1,"")
        self.at=_spin(.1," s")
        self.at.setPrefix("Read at ")
        self.baseline=_spin(0," nA")
        self.baseline.setPrefix("Subtract ")
        self.threshold=_spin(5," pA")
        self.threshold.setMinimum(.00001)
        self.threshold.setPrefix("Threshold ")
        self.fit=Q.QCheckBox("Fit exponential")
        self.step=Q.QSpinBox()
        self.step.setRange(1,500)
        self.play=button("Play",self._play)
        self.strategy=Q.QComboBox()
        self.strategy.addItems(["Hotspots","Mapping","Balanced"])
        self.advice=label("","muted",word_wrap=True)
        self.exclude=button("Toggle selected exclusions",self._exclude)
        self.clear=button("Restore all",self._restore)
        self.omitted=label("","muted",word_wrap=True)
        for w in (self.cycle,self.segment,self.bounds,self.low,self.high,self.at,self.baseline,self.fit,
                  self.threshold,self.strategy,self.step,self.play,self.advice,self.exclude,self.clear,self.omitted):
            form.addWidget(w)
        form.addStretch()
        tools=scroll_area(options,minimum_width=220)
        tools.setMaximumWidth(285)
        main.addWidget(tools)
        right=Q.QWidget()
        output=Q.QVBoxLayout(right)
        output.setContentsMargins(0,0,0,0)
        self.note=label("","muted",word_wrap=True)
        output.addWidget(self.note)
        selectors=Q.QHBoxLayout()
        self.view,self.metric,self.x,self.y=[Q.QComboBox() for _ in range(4)]
        for w in (self.view,self.metric,self.x,self.y):
            w.setSizeAdjustPolicy(Q.QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            w.setMinimumContentsLength(8)
            selectors.addWidget(w,1)
            w.currentIndexChanged.connect(self._render)
        output.addLayout(selectors)
        self.stack=Q.QStackedWidget()
        self.table=Q.QTableView()
        self.table.setSelectionBehavior(Q.QAbstractItemView.SelectionBehavior.SelectRows)
        self.chart=XYPlot("","")
        self.map=Heatmap("","")
        self.trajectory=self.map.plot_item.plot(pen=pg.mkPen("#546b89",width=1))
        self.trajectory.setZValue(5)
        install_map_export(self.map)
        for w in (self.table,self.chart,self.map): self.stack.addWidget(w)
        output.addWidget(self.stack,1)
        main.addWidget(right)
        main.setStretchFactor(1,1)
        self.mode.currentIndexChanged.connect(self._configure)
        self.bounds.toggled.connect(self._limits)
        for w in (self.low,self.high,self.at,self.baseline,self.cycle,self.step,self.threshold):
            w.valueChanged.connect(self._invalidate)
        for w in (self.channel,self.segment,self.strategy): w.currentIndexChanged.connect(self._invalidate)
        self.fit.toggled.connect(self._invalidate)
        self.rows=[]
        self.playing=False
        self.stack.hide()
        self.calculate.setEnabled(False)
        self._invalidate()

    def attach(self,w,changed):
        """Choose only applicable analyses when a recording finishes loading."""
        self.playing=False
        self.replay_sd={}
        self.quality_by_pixel.clear()
        if changed: self.excluded.clear()
        ds=w.dataset
        p=ds.metadata.get("parameters") or {}
        self.it="step_hold_s" in p
        modes=[]
        if self.it: modes.append(IT)
        elif w.cycles: modes.append(METRICS)
        if ds.metadata.get("scan_grid"):
            modes.append(QUALITY)
            if p.get("recipes"): modes.append(COMPARE)
            if p.get("attempts"): modes.append(REPLAY)
            elif not p.get("recipes"): modes.append(BENCH)
        modes.append(NOISE)
        self.mode.blockSignals(True)
        self.mode.clear()
        self.mode.addItems(modes)
        self.mode.blockSignals(False)
        self.channel.clear()
        for i in (1,2):
            key=f"current{i}_na"
            if key in ds.columns: self.channel.addItem(f"Current {i}",key)
        self.calculate.setEnabled(bool(self.channel.count()))
        self._configure()

    def _configure(self,*_):
        mode=self.mode.currentText()
        wave=mode in (IT,METRICS,COMPARE)
        it=wave and self.it
        self.cycle.setVisible(wave)
        self.segment.setVisible(wave)
        self.segment.clear()
        self.segment.addItems(["Full cycle","Initial","Pulse","Return"] if it else
                              ["Full sweep / cycle","Start → Vertex 1","Vertex 1 → 2","Vertex 2 → Start"])
        if it: self.segment.setCurrentIndex(2)
        self.bounds.setVisible(wave or mode==NOISE)
        self.bounds.setChecked(False)
        self.bounds.setText("Time window (s)" if it or mode==NOISE else "Potential window (V)")
        self.baseline.setVisible(wave)
        self.fit.setVisible(it)
        self.at.setVisible(it)
        self.threshold.setVisible(mode==NOISE)
        self.step.setVisible(mode in (REPLAY,BENCH))
        self.strategy.setVisible(mode==BENCH)
        self.channel.setVisible(mode not in (REPLAY,BENCH))
        self.play.setVisible(mode==REPLAY)
        self.step.setPrefix("Through landing " if mode==REPLAY else "Budget ")
        self.step.setMaximum(len(self.owner.dataset.metadata["parameters"]["attempts"]) if mode==REPLAY else 100)
        self.step.setValue(self.step.maximum() if mode==REPLAY else 30)
        self.fit.setChecked(False)
        self.baseline.setValue(0)
        self.exclude.setVisible(mode==QUALITY)
        for w in (self.clear,self.omitted): w.setVisible(wave or mode in (QUALITY,BENCH))
        self.advice.setText({
            IT:"Time from selected hold or cycle start. Fit uses a single exponential. τ requires R² ≥ 0.9 and a resolved timescale.",
            METRICS:"Signed extrema and interior peak candidates. Select a single leg for plateau and half-wave estimates. Charges use nC.",
            QUALITY:"Raw condition. Flags are advisory. Select rows to exclude from metrics, comparisons and benchmarks only.",
            COMPARE:"Original potentials and currents across all recipes. Equal-weight replicates. Inspect distributions before pooling.",
            REPLAY:"Original objectives. Refits the model through the selected landing. Scores exclude previously visited sites and their clearance.",
            BENCH:"Uses the absolute current in the current Hop maps selection. Five seed sites, then model proposals. Raster starts at lower left.",
            NOISE:"Use a quiet interval of the original recording. Threshold advice uses drift + six standard deviations and never changes control settings."
        }.get(mode,""))
        self._limits()

    def _limits(self,*_):
        for w in (self.low,self.high): w.setVisible(self.bounds.isChecked())
        self._invalidate()

    def _invalidate(self,*_):
        self.token+=1
        self.report={}
        self.rows=[]
        self.playing=False
        self.play.setText("Play")
        self.save.setEnabled(False)
        self.stack.hide()
        for w in (self.view,self.metric,self.x,self.y): w.hide()
        self.note.setText("Choose settings and calculate." if self.channel.count() else "No current channel available.")
        if hasattr(self.owner,"science"): self.owner._history()
        self.omitted.setText("Excluded scan_pixel IDs · "+(", ".join(map(str,sorted(self.excluded))) or "none"))

    def _exclude(self):
        if not self.rows or self.stack.currentWidget()!=self.table or not self.table.selectionModel(): return
        for index in self.table.selectionModel().selectedRows():
            self.excluded.symmetric_difference_update([self.displayed[index.row()]["scan_pixel"]])
        self.owner.linked.reset()
        self._invalidate()

    def _restore(self):
        self.excluded.clear()
        self.owner.linked.reset()
        self._invalidate()

    def _play(self):
        if self.playing:
            self.playing=False
            self.play.setText("Play")
            return
        if self.step.value()==self.step.maximum(): self.step.setValue(1)
        self.playing=True
        self.play.setText("Pause")
        self.run()

    def _next(self):
        if not self.playing or self.mode.currentText()!=REPLAY: return
        if self.step.value()==self.step.maximum():
            self.playing=False
            self.play.setText("Play")
            return
        self.step.blockSignals(True)
        self.step.setValue(self.step.value()+1)
        self.step.blockSignals(False)
        self.playing=True
        self.play.setText("Pause")
        self.run()

    def run(self):
        """Capture immutable options and run the numerical work in the background."""
        w=self.owner
        mode=self.mode.currentText()
        ds=w.source_dataset if mode in (NOISE,COMPARE,REPLAY) else w.dataset
        if mode==QUALITY: ds=w.raw_condition
        points=list(w.map_panel.points)
        if mode==BENCH and (not points or w.map_panel.map.base_unit!="nA" or w.map_panel.map.quantity.startswith("Contact")):
            self._invalidate()
            self.note.setText("Select a current map with usable data under Hop maps first.")
            return
        options=dict(channel=self.channel.currentData(),cycle=self.cycle.value(),leg=self.segment.currentIndex()-1,
            pulse=self.segment.currentIndex()-1,fit=self.fit.isChecked(),at=self.at.value(),baseline=self.baseline.value(),
            bounds=(self.low.value(),self.high.value()) if self.bounds.isChecked() else None)
        step,strategy,threshold=self.step.value(),self.strategy.currentText(),self.threshold.value()
        excluded=sorted(self.excluded)
        self.token+=1
        self.recipe=dict(mode=mode,options=options,excluded=excluded,step=step,threshold_pa=threshold,strategy=strategy)
        if mode==BENCH: self.recipe["map"]=w.map_panel.map.export_context
        self.dataset=ds
        self.report={}
        if not self.playing: self.stack.hide()
        self.note.setText("Calculating…")
        self.save.setEnabled(False)
        task=_Task(self.token,lambda:_calculate(mode,ds,options,excluded,points,threshold,step,strategy))
        self.tasks[self.token]=task
        task.signal.done.connect(self._done)
        w._pool.start(task)

    @C.Slot(int,object,str)
    def _done(self,token,data,error):
        self.tasks.pop(token,None)
        if token!=self.token: return
        if error or not data or not data[0]:
            self._invalidate()
            self.note.setText(error or "No matching measurements. Check the cycle, window and program.")
            return
        self.rows,self.extra=data
        mode=self.mode.currentText()
        self.report=dict(self.recipe,rows=self.rows)
        if mode==QUALITY:
            self.quality_by_pixel={r["scan_pixel"]:r["review"] for r in self.rows}
            self.owner.linked.reset()
        self.stack.show()
        self.save.setEnabled(True)
        choices=["Results"]
        if mode==COMPARE: choices+=["Replicates","By condition","Spatial map","Two factors"]
        elif mode==REPLAY:
            choices=["Measured","Predicted","Uncertainty","Acquisition","Best so far","Mean uncertainty","Results"]
            if "mean_sd" in self.extra: self.replay_sd[self.step.value()]=self.extra["mean_sd"]
        elif mode==NOISE: choices+=["Spectrum"]
        elif mode==BENCH: choices=["Best so far","Results"]
        elif self.dataset.metadata.get("scan_grid"): choices+=["Spatial map"]
        keys=list(dict.fromkeys(k for r in self.rows for k,v in r.items() if isinstance(v,(float,int))
                               and k not in ("scan_pixel","cycle") and not k.startswith("program_")))
        factors=[k for k,v in self.rows[0].items() if k.startswith("program_") and isinstance(v,(float,int))]
        for w,values in ((self.view,choices),(self.metric,keys),(self.x,factors),(self.y,factors[1:]+factors[:1])):
            old=w.currentText() if self.playing else ""
            w.blockSignals(True)
            w.clear()
            for key in values:
                w.addItem(key if w==self.view else _label(key),key)
                w.setItemData(w.count()-1,w.itemText(w.count()-1),C.Qt.ItemDataRole.ToolTipRole)
            if old in values: w.setCurrentText(old)
            w.blockSignals(False)
        if mode==COMPARE:
            for i,combo in enumerate((self.x,self.y)):
                varying=[k for k in factors if len({r.get(k) for r in self.rows})>1]
                if i<len(varying): combo.setCurrentIndex(combo.findData(varying[i]))
        self.view.show()
        self._render()
        if self.playing: C.QTimer.singleShot(450,self,self._next)

    def _render(self,*_):
        if not self.rows: return
        from .science import statistics
        view=self.view.currentText()
        metric=self.metric.currentData()
        self.note.setText(f"{len(self.rows)} records · missing estimates are blank")
        for w in (self.x,self.y): w.setVisible(view=="Two factors")
        self.metric.setVisible(view in ("Spatial map","Replicates","By condition","Two factors"))
        self.stack.show()
        self.displayed=self.rows
        if self.metric.isVisibleTo(self) and metric is None:
            self.stack.setCurrentWidget(self.chart)
            self.chart.set_message("No numerical estimates for this selection")
            return
        if view in ("Results","By condition"):
            if view=="By condition": self.displayed=statistics(self.rows,metric)
            old=self.table.model()
            self.table.setModel(_Rows(self.displayed,self.table))
            if old: old.deleteLater()
            self.table.horizontalHeader().setSectionResizeMode(Q.QHeaderView.ResizeMode.ResizeToContents)
            self.stack.setCurrentWidget(self.table)
            return
        self.chart.export_context=self.map.export_context=dict(self.recipe,view=view,metric=metric,
            factors=[self.x.currentData(),self.y.currentData()])
        self.stack.setCurrentWidget(self.chart)
        if view=="Spectrum":
            f,power=self.extra["spectrum"]
            self.chart.x_label,self.chart.y_label="Frequency (Hz)","PSD (nA²/Hz)"
            self.chart.set_data([("Welch",f,power,"#008477")])
            return
        if view=="Replicates":
            rows=sorted((r for r in self.rows if r.get(metric) is not None),key=lambda r:r["condition"])
            self.chart.x_label,self.chart.y_label="Condition",_label(metric)
            self.chart.set_data([("Replicates",[r["condition"] for r in rows],[r[metric] for r in rows],"#008477")])
            for item in self.chart.graph.listDataItems():
                item.setSymbol("o"); item.setPen(None)
            return
        if view in ("Best so far","Mean uncertainty"):
            self.chart.x_label,self.chart.y_label="Landing","Current (nA)"
            if view=="Mean uncertainty":
                self.note.setText("Mean posterior SD at replayed steps. Use Play to populate the full trajectory.")
                xs=sorted(self.replay_sd)
                self.chart.set_data([("SD",xs,[self.replay_sd[k] for k in xs],"#008477")])
                return
            keys=["adaptive_best","raster_best","known_maximum"] if self.mode.currentText()==BENCH else ["best_na"]
            self.chart.set_data([(k,[r["landing"] for r in self.rows],[np.nan if r[k] is None else r[k] for r in self.rows],color)
                                 for k,color in zip(keys,("#008477","#bc5225","#76859a"))])
            return
        axes=("X position (µm)","Y position (µm)")
        if view=="Spatial map":
            coords={p["scan_pixel"]:(p["x_um"],p["y_um"]) for p in self.dataset.metadata["scan_grid"]["pixels"]}
            data=[(*coords[r["scan_pixel"]],r[metric]) for r in self.rows if r.get(metric) is not None and r["scan_pixel"] in coords]
        elif view=="Two factors":
            axes=(self.x.currentData(),self.y.currentData())
            cells={}
            for r in self.rows:
                if r.get(metric) is not None and all(k in r for k in axes):
                    cells.setdefault((r[axes[0]],r[axes[1]]),[]).append(r[metric])
            data=[(*xy,float(np.mean(vals))) for xy,vals in cells.items()]
            self.note.setText("Cell means across all matching replicates. Other factors may vary.")
        else:
            data=self.extra.get(view.lower(),[])
            metric=view+" (nA)"
            self.note.setText(f"Through landing {self.step.value()} · {self.extra.get('criterion','At least three usable objectives required for predictions')}")
        if not len(data):
            self.chart.set_message("No estimates for this selection")
            return
        xs,ys=(sorted({float(p[i]) for p in data}) for i in (0,1))
        xi,yi=({v:j for j,v in enumerate(axis)} for axis in (xs,ys))
        cells={(yi[y],xi[x]):float(v) for x,y,v in data}
        path=self.extra.get("attempts",[]) if view=="Measured" else []
        self.trajectory.setData([a["xy"][0] for a in path],[a["xy"][1] for a in path])
        if path: self.map.export_context["trajectory"]=[a["xy"] for a in path]
        if view=="Two factors": axes=tuple(map(_label,axes))
        title=_label(metric) if metric and "_" in metric else metric
        self.map.quantity,_,unit=title.partition(" (")
        self.map.base_unit=unit.rstrip(")") or "count"
        self.map.plot_item.getViewBox().setAspectLocked(view!="Two factors")
        self.map.xy_labels=axes
        self.map.plot_item.setLabel("bottom",axes[0])
        self.map.plot_item.setLabel("left",axes[1])
        if view=="Two factors":
            self.map.xy_labels=axes
            for side,values in (("bottom",xs),("left",ys)):
                self.map.plot_item.getAxis(side).setTicks([[(i,f"{v:g}") for i,v in enumerate(values)]])
            self.map.export_context.update(factor_levels=[xs,ys])
            self.map.set_data(cells,len(ys),len(xs),view_mode="square")
        else:
            for side in ("bottom","left"): self.map.plot_item.getAxis(side).setTicks(None)
            sparse=(self.dataset.metadata["scan_grid"].get("path")=="adaptive" or
                    any(len(axis)>2 and not np.allclose(np.diff(axis),axis[1]-axis[0]) for axis in (xs,ys)))
            diameter=max(.1,min(np.ptp(xs),np.ptp(ys))/32) if sparse else 1.
            self.map.set_data(cells,len(ys),len(xs),x_values=xs,y_values=ys,
                              view_mode="circular" if sparse else "square",footprint_diameter_um=diameter)
            if sparse:
                self.map.summary.setText(f"{len(cells)} locations · symbols indicate positions only")
        self.map.hover.setVisible(view!="Two factors")
        self.stack.setCurrentWidget(self.map)

    def _export(self):
        if not self.rows: return
        rows=self.displayed
        if not rows: return
        keys=list(dict.fromkeys(k for row in rows for k in row))
        export_result(self,self.dataset,([r.get(k) for k in keys] for r in rows),keys,
                      dict(self.recipe,view=self.view.currentText(),metric=self.metric.currentData()),"_metrics")
