"""Launch sequential report rendering off the Qt event loop."""
from pathlib import Path
import json
from PySide6 import QtWidgets as Q, QtCore as C
from .reports import capture, portable, generate
from .science_ui import _Task


def _options(w,recipe):
    dialog=Q.QDialog(w)
    dialog.setWindowTitle('Report settings')
    box=Q.QVBoxLayout(dialog)
    m=recipe['map']
    title=Q.QLabel(f"{recipe['experiment']}   ·   {m['statistic']}\nMap and metric selections are independent. Check the recipe below.")
    title.setWordWrap(True)
    box.addWidget(title)
    summary=Q.QPlainTextEdit(json.dumps({k:v for k,v in recipe.items() if k!='area_config'},indent=2,ensure_ascii=False))
    summary.setReadOnly(True)
    box.addWidget(summary)
    box.addWidget(Q.QLabel('Area normalization   ·   '+recipe['area_config'].get('mode','none')))
    row=Q.QHBoxLayout()
    box.addLayout(row)
    fixed=Q.QCheckBox('Fixed map range (native units)')
    row.addWidget(fixed)
    limits=[]
    for value in (recipe.get('limits') or [0.,1.]):
        widget=Q.QDoubleSpinBox()
        widget.setDecimals(8)
        widget.setRange(-1e9,1e9)
        widget.setValue(value)
        widget.setEnabled(False)
        fixed.toggled.connect(widget.setEnabled)
        row.addWidget(widget)
        limits.append(widget)
    fixed.setChecked(bool(recipe.get('limits')))
    box.addWidget(Q.QLabel('Optional exclusions from report maps, metrics and example traces'))
    flags=Q.QGridLayout()
    box.addLayout(flags)
    checks=[]
    for i,flag in enumerate(('Operator accepted','No confirmed contact','Rejected','No recorded samples',
                             'Unverified program timing','Abnormal current','Check early contact','Uncertain detachment')):
        check=Q.QCheckBox(flag)
        check.setChecked(flag in recipe['exclude_flags'])
        flags.addWidget(check,i//2,i%2)
        checks.append(check)
    buttons=Q.QDialogButtonBox(Q.QDialogButtonBox.Ok|Q.QDialogButtonBox.Cancel)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    box.addWidget(buttons)
    dialog.resize(640,590)
    if not dialog.exec(): return False
    recipe['exclude_flags']=[check.text() for check in checks if check.isChecked()]
    recipe['limits']=[v.value() for v in limits] if fixed.isChecked() else None
    if fixed.isChecked() and limits[0].value()>=limits[1].value(): raise ValueError('Minimum must be below maximum.')
    return True


class Reports(C.QObject):
    """Own a single cancellable report queue, processing one file at a time."""
    def __init__(self,w,menu):
        super().__init__(w)
        self.w=w
        self.job=None
        for action,title in [('single','PDF report, figures and tables…'),('save','Save reusable analysis recipe…'),
                             ('batch','Batch reports from recipe…')]:
            menu.addAction(title,lambda _,mode=action:self._start(mode))

    def _start(self,mode):
        if self.job is not None:
            self.dialog.show()
            return
        w=self.w
        try:
            if mode=='batch':
                name,_=Q.QFileDialog.getOpenFileName(w,'Choose saved analysis recipe','','Recipe (*.json)')
                if not name: return
                recipe=portable(json.loads(Path(name).read_text(encoding='utf-8')))
            else:
                recipe=capture(w)
                if mode=='save': recipe=portable(recipe)
            if not _options(w,recipe): return
            if mode=='save':
                name,_=Q.QFileDialog.getSaveFileName(w,'New recipe without manual pixel exclusions','','Recipe (*.json)')
                if name:
                    with Path(name).with_suffix('.json').open('x',encoding='utf-8') as f: json.dump(recipe,f,indent=2)
                return
            if mode=='batch':
                paths,_=Q.QFileDialog.getOpenFileNames(w,'Choose compatible recordings',str(w.data_folder),'Recordings (*.csv *.h5 *.hdf5)')
                if not paths: return
                self.files=list(map(Path,paths))
                self.source=None
                self.excluded=[]
            else:
                self.files=[w.source_dataset.path]
                self.source=w.source_dataset
                self.excluded=sorted(w.science.excluded)
            folder=Q.QFileDialog.getExistingDirectory(w,'Save a new report folder per recording')
            if not folder: return
            self.root=Path(folder)
            self.recipe=recipe
            self.index=0
            self.results=[]
            self.errors=0
            self.dialog=Q.QProgressDialog('Preparing report…','Stop after current recording',0,len(self.files),w)
            self.dialog.setAutoReset(False)
            self.dialog.show()
            self._next()
        except (ValueError,TypeError,OSError,KeyError,AttributeError) as exc:
            Q.QMessageBox.warning(w,'Report unavailable',str(exc))

    def _next(self):
        if self.index==len(self.files) or self.dialog.wasCanceled():
            self.dialog.deleteLater()
            self.source=None
            summary=Q.QMessageBox(self.w)
            summary.setWindowTitle('Report queue')
            summary.setText(f'{self.index} of {len(self.files)} processed · {self.errors} errors\n{self.root}')
            summary.setDetailedText('\n'.join(self.results))
            self.job=None
            summary.exec()
            return
        if not self.index: self.errors=0
        path=self.files[self.index]
        self.dialog.setValue(self.index)
        self.dialog.setLabelText(f'{self.index+1} / {len(self.files)}   ·   {path.name}')
        target=self.root/(path.stem+'-report')
        i=1
        while target.exists():
            i+=1
            target=self.root/f'{path.stem}-report-{i}'
        self.job=_Task(self.index,lambda:generate(path,target,self.recipe,self.excluded,self.source))
        self.job.signal.done.connect(self._done)
        self.w._pool.start(self.job)

    def _done(self,index,notes,error):
        if error: self.errors+=1
        self.results.append(self.files[index].name+'   '+(error or ' · '.join(notes or ['OK'])))
        self.index+=1
        self._next()
