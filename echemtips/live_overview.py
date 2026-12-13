"""Low-frequency, display-only summaries of existing experiment state."""
import math
import time
from PySide6 import QtCore as C, QtGui, QtWidgets as Q
import pyqtgraph as pg


class Overview(Q.QWidget):
    """Show contact evidence alongside a selectable trace, without consuming samples."""
    def __init__(self,page):
        super().__init__()
        self.page=page
        layout=Q.QVBoxLayout(self)
        layout.setContentsMargins(0,0,0,0)
        row=Q.QHBoxLayout()
        layout.addLayout(row)
        self.mode=Q.QComboBox()
        self.mode.addItems(['Landing quality','Contact Z','Objective' if hasattr(page,'lsv') else 'Mapped current'])
        row.addWidget(self.mode)
        self.trace=Q.QComboBox()
        self.sources=[getattr(page,name) for name in ('lsv','it_plot','cv_plot','z_trace','z_plot','i_trace','current_plot') if hasattr(page,name)]
        self.trace.addItems(['Latest response','Z vs time','Current vs time'])
        row.addWidget(self.trace)
        split=Q.QSplitter()
        layout.addWidget(split,1)
        self.map=pg.PlotWidget(background='w')
        self.map.setLabel('left','Y (µm)')
        self.map.setLabel('bottom','X (µm)')
        self.map.setAspectLocked(True)
        self.dots=pg.ScatterPlotItem(pen=None,size=12)
        self.map.addItem(self.dots)
        self.line=pg.PlotWidget(background='w')
        self.curve=self.line.plot(pen=pg.mkPen('#00847c',width=1.5))
        self.curve.setDownsampling(auto=True,method='peak')
        for widget in (self.map,self.line):
            split.addWidget(widget)
            widget.showGrid(x=True,y=True,alpha=.12)
        self.summary=Q.QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.key=None
        self.mode.currentIndexChanged.connect(self.refresh)
        self.trace.currentIndexChanged.connect(self.refresh)

    def refresh(self,*_):
        """Use completed map entries and preserve zoom between landings."""
        if not self.isVisible(): return
        src=self.sources[self.trace.currentIndex()]
        if self.line.property('trace')!=self.trace.currentIndex():
            self.line.setLabel('bottom',src.x_label)
            self.line.setLabel('left',src.y_label)
            self.line.setProperty('trace',self.trace.currentIndex())
            self.line.enableAutoRange()
        self.curve.setData(src.x_values,src.series[0])
        page=self.page
        p=page.experiment.params
        index=self.mode.currentIndex()
        key=(id(p),index,getattr(page,'_map_key',None))
        if hasattr(page,'z_map'): key+=(len(page.z_map.values),len(page.current_map.values))
        if key==self.key: return
        self.key=key
        if hasattr(page,'z_map'):
            grid=page.z_map
            rows=[((grid.x_values[c],grid.y_values[r]),z,page.current_map.values.get((r,c)),
                   abs(z-p.start_z_um)<.1) for (r,c),z in grid.values.items()]
        else:
            rows=[(a['xy'],a.get('contact_z_um'),a.get('objective_na'),
                   not a.get('valid') or a.get('quality_warning')) for a in p.attempts]
        zs=[z for _,z,_,_ in rows if z is not None and math.isfinite(z)]
        colors=[]
        if index:
            values=[r[index] for r in rows]
            valid=[v for v in values if v is not None and math.isfinite(v)]
            if valid:
                lo,hi=min(valid),max(valid)
                palette=pg.colormap.get('viridis')
                colors=[palette.map((v-lo)/(hi-lo or 1),mode='qcolor') if v is not None and math.isfinite(v)
                        else '#cccccc' for v in values]
                legend=f'Purple → yellow   {lo:.4g} to {hi:.4g} '+('µm' if index==1 else 'nA')+'   ·   Grey unavailable'
            else: legend='Waiting for values'
        else:
            colors=['#d4780d' if flag else '#9eabb6' if i is None or not math.isfinite(i) else '#00847c'
                    for _,z,i,flag in rows]
            legend='Teal recorded   ·   Orange review (early contact or flagged attempt)   ·   Grey pending or unavailable'
        self.dots.setData(pos=[r[0] for r in rows],brush=[pg.mkBrush(c) for c in colors]) if colors else self.dots.clear()
        if len(zs)>1: legend+=f'   ·   First to latest contact ΔZ {zs[-1]-zs[0]:+.3g} µm (includes topography)'
        if hasattr(page,'lsv'):
            baselines=[a['baseline_na'] for a in p.attempts if a.get('baseline_na') is not None]
            if len(baselines)>1:
                legend+=f'   ·   Baseline change {(baselines[-1]-baselines[0])*1000:+.3g} pA'
        self.summary.setText(legend)


def attach(page,tabs):
    """Add monitoring and results without expanding setup forms."""
    if tabs and (hasattr(page,'z_map') or hasattr(page,'lsv')):
        page.overview=Overview(page)
        tabs.addTab(page.overview,'Overview')
        tabs.currentChanged.connect(page.overview.refresh)
        if hasattr(page,'lsv'):
            for i,text in enumerate(('Measured','Predicted','Uncertainty','Z','Response','Traces','Log')):
                tabs.setTabToolTip(i,tabs.tabText(i))
                tabs.setTabText(i,text)
    button=Q.QToolButton()
    button.setText('Results…')
    page.results_button=button
    button.hide()
    page.status.layout().itemAt(0).layout().addWidget(button)
    button.clicked.connect(lambda:_results(page))


def started(page):
    """Remember the operator's previous layout only if switched automatically."""
    page.results_button.hide()
    page.auto_hidden=False
    if not page.app.layout_workspace.running.isChecked(): return
    if not page.setup_toggle.isChecked():
        page.setup_toggle.click()
        page.auto_hidden=True
    if hasattr(page,'overview'):
        tabs=page.body.findChild(Q.QTabWidget)
        page.previous_tab=tabs.currentIndex()
        tabs.setCurrentWidget(page.overview)


def finished(app,name,path,status):
    """Keep the saved path attached to this page across later recordings."""
    from .navigation import MANAGED,RECORDERS
    if name not in RECORDERS: return
    page=app.pages.loaded.get(MANAGED[RECORDERS[name]].name)
    if not page or not hasattr(page,'_run_start'): return
    parts=[status.capitalize(),f'{time.monotonic()-page._run_start:.1f} s',f'{app.recorder.sample_count:,} samples']
    if hasattr(page,'z_map'):
        contacts=len(page.z_map.values)
        parts.extend([f'{contacts} contacts',f'{len(page.current_map.values)} mapped values'])
    elif hasattr(page,'lsv'):
        attempts=page.experiment.params.attempts
        parts.append(f'{sum(bool(a.get("valid")) for a in attempts)} valid of {len(attempts)} attempts')
    if status!='complete': parts.append('Review partial data and instrument state before repeating')
    page.result_path=path
    page.result_text=' · '.join(parts)
    page.results_button.setToolTip(page.result_text)
    page.results_button.show()
    restore_layout(page)


def restore_layout(page):
    """Undo an automatic layout switch even when the operator discards the data."""
    if getattr(page,'auto_hidden',False) and page.setup_toggle.isChecked(): page.setup_toggle.click()
    page.auto_hidden=False
    if hasattr(page,'previous_tab'):
        tabs=page.body.findChild(Q.QTabWidget)
        if tabs.currentWidget()==page.overview: tabs.setCurrentIndex(page.previous_tab)
        del page.previous_tab


def _results(page):
    box=Q.QMessageBox(page)
    box.setWindowTitle('Recording summary')
    box.setTextFormat(C.Qt.PlainText)
    box.setText(page.result_text)
    path=page.result_path
    box.setInformativeText(str(path))
    analyse=box.addButton('Analyse',Q.QMessageBox.ActionRole)
    repeat=box.addButton('Repeat with changes',Q.QMessageBox.ActionRole)
    files=box.addButton('Show files',Q.QMessageBox.ActionRole)
    box.addButton(Q.QMessageBox.Close)
    box.exec()
    if box.clickedButton()==analyse: page.app.launch_analysis(path=path)
    elif box.clickedButton()==files: QtGui.QDesktopServices.openUrl(C.QUrl.fromLocalFile(str(path.parent.resolve())))
    elif box.clickedButton()==repeat:
        from .run_browser import repeat_setup
        repeat_setup(page.app,path,page.recording_name)
