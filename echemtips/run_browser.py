"""Session actions and background metadata browsing for both applications."""
from pathlib import Path
import json
from PySide6 import QtCore as C, QtGui, QtWidgets as Q
from .experiment_details import DetailsStore
from .navigation import RECORDERS
from .qt_common import XYPlot
from .science_ui import _Task


def annotations(app):
    """Read the same optional metadata used by the start dialog."""
    saved=DetailsStore(app.store.path).load()
    return saved.get('last',saved.get('defaults',{}))


def install_sessions(app):
    """Keep optional sample changes out of the main acquisition form."""
    menu=app.session_menu
    def _change(key,label):
        values=annotations(app)
        text,ok=Q.QInputDialog.getText(app,label,'Name or ID (blank clears it)')
        if not ok: return
        if key=='session': values={k:v for k,v in values.items() if k=='operator'}
        if key=='pipette_id':
            for k in ('pipette','pipette_diameter_um'): values.pop(k,None)
        values.update({key:text.strip()},notes='')
        try: DetailsStore(app.store.path).save(values)
        except OSError as exc: return app.show_error(str(exc))
        profile=app.pages.loaded.get("Characterize pipette")
        if key in ("pipette_id","session") and profile and not profile.is_busy:
            if profile.report["results"]:
                app.toast("Previous pipette profile kept. Review its ID before measuring again.", "warning")
                return
            profile.pipette_id.entry.setText(values.get("pipette_id") or "")
        app.toast('Updated details for future recordings')
    for key,label in [('session','New session'),('sample','Change sample'),('pipette_id','Change pipette')]:
        menu.addAction(label + '…', lambda checked=False, k=key, l=label: _change(k, l))
    menu.addSeparator()
    for title,key in [('Recording browser / repeat…',''),('Open session in Analysis…','session'),('Pipette history…','pipette_id')]:
        menu.addAction(title, lambda checked=False, k=key:
                       Browser(app, app.settings.save_directory, True, k).exec())


def _index(folder):
    result=[]
    if not folder.is_dir(): return []
    for path in sorted(folder.iterdir(),reverse=True):
        suffix=path.suffix.lower()
        if suffix not in ('.csv','.h5','.hdf5','.json'): continue
        if suffix=='.json' and not ('_pipette_characterization' in path.name or '_guided_preflight' in path.name): continue
        try:
            if suffix in ('.h5','.hdf5'):
                from .recording_io import _read_header,_library
                with _library().File(path,'r') as f: meta=_read_header(f)[2]
            else: meta=json.loads(path.with_suffix('.json').read_text(encoding='utf-8'))
            if not isinstance(meta,dict): raise ValueError()
            d=meta.get('operator_metadata') or {}
            p=meta.get('parameters') or {}
            fields=(meta.get('started_at',path.stem[:15]),d.get('sample',''),meta.get('experiment',meta.get('workflow','')),
                    meta.get('status',''),d.get('session',''),meta.get('pipette_id') or d.get('pipette_id',''),
                    d.get('electrolyte',''),meta.get('sample_count',''),path.name)
            info={k:v for k,v in meta.items() if k in ('operator_metadata','results','settings','status','sample_count','experiment','started_at')}
            info['parameters']={k:v for k,v in p.items() if k not in ('attempts','recipe_assignment','recipes')}
            if p.get('attempts'): info['adaptive_attempts']=len(p['attempts'])
            result.append((path,list(map(str,fields)),info))
        except Exception as exc:
            result.append((path,['','','','No metadata','','','','',path.name],{'warning':str(exc)}))
    return result


def _preview(paths):
    import numpy as np
    from .analysis_core import AnalysisDataset,PLOT_COLORS
    lines=[]
    for i,path in enumerate(paths):
        ds=AnalysisDataset.load(path)
        x=ds.column('elapsed_s')
        y=ds.column('current1_na')
        step=max(1,len(x)//3000)
        lines.append((path.stem,x[::step].copy(),y[::step].copy(),PLOT_COLORS[i%len(PLOT_COLORS)]))
    return lines


class Browser(Q.QDialog):
    """Read metadata once per folder. Load traces only at the operator's request."""
    def __init__(self,parent,folder,control=False,filter_key=''):
        super().__init__(parent)
        self.setAttribute(C.Qt.WA_DeleteOnClose)
        self.control=control
        self.setWindowTitle('Recording browser')
        self.resize(1040,620)
        self.folder=Path(folder).expanduser()
        box=Q.QVBoxLayout(self)
        row=Q.QHBoxLayout()
        box.addLayout(row)
        row.addWidget(Q.QPushButton('Choose folder…',clicked=self._choose))
        self.search=Q.QLineEdit()
        self.search.setPlaceholderText('Filter by session, sample, experiment, pipette, electrolyte or filename')
        self.search.textChanged.connect(self._filter)
        if filter_key: self.search.setText(annotations(parent).get(filter_key,''))
        row.addWidget(self.search)
        self.status=Q.QLabel()
        box.addWidget(self.status)
        split=Q.QSplitter(C.Qt.Vertical)
        self.table=Q.QTreeWidget()
        self.table.setHeaderLabels(['Date','Sample','Experiment','Status','Session','Pipette','Electrolyte','Samples','File'])
        self.table.setRootIsDecorated(False)
        self.table.setSelectionMode(Q.QAbstractItemView.ExtendedSelection)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(0,C.Qt.DescendingOrder)
        self.table.itemSelectionChanged.connect(self._selected)
        self.table.itemDoubleClicked.connect(lambda *_:self._open())
        split.addWidget(self.table)
        self.tabs=Q.QTabWidget()
        self.details=Q.QPlainTextEdit()
        self.details.setReadOnly(True)
        self.tabs.addTab(self.details,'Recording details')
        self.plot=XYPlot('Elapsed time (s)','Current 1 (nA)')
        self.tabs.addTab(self.plot,'Raw preview · subsampled')
        split.addWidget(self.tabs)
        box.addWidget(split)
        row=Q.QHBoxLayout()
        box.addLayout(row)
        row.addWidget(Q.QPushButton('Show folder',clicked=lambda:QtGui.QDesktopServices.openUrl(C.QUrl.fromLocalFile(str(self.folder.resolve())))))
        row.addStretch()
        self.preview=Q.QPushButton('Preview / compare',clicked=self._compare)
        row.addWidget(self.preview)
        self.repeat=Q.QPushButton('Repeat setup…',clicked=self._repeat)
        if control: row.addWidget(self.repeat)
        self.open_button=Q.QPushButton('Open in Analysis',clicked=self._open)
        row.addWidget(self.open_button)
        self.token=0
        self._refresh()

    def _choose(self):
        path=Q.QFileDialog.getExistingDirectory(self,'Browse recordings',str(self.folder))
        if path:
            self.folder=Path(path)
            self._refresh()

    def _filter(self):
        if not hasattr(self,'table'): return
        term=self.search.text().casefold()
        for i in range(self.table.topLevelItemCount()):
            item=self.table.topLevelItem(i)
            item.setHidden(term not in ' '.join(item.text(j) for j in range(9)).casefold())
        if self.table.topLevelItemCount(): self._selected()

    def _selected(self):
        self.token+=1
        self.chosen=[item.record for item in self.table.selectedItems() if not item.isHidden()]
        single=len(self.chosen)==1
        data=bool(self.chosen) and all(t[0].suffix.lower()!='.json' for t in self.chosen)
        self.open_button.setEnabled(single and data)
        self.repeat.setEnabled(single and self.chosen[0][1][2] in RECORDERS)
        self.preview.setEnabled(data and len(self.chosen)<=6)
        self.tabs.setCurrentIndex(0)
        self.plot.set_message('Select 1–6 recordings and click Preview / compare')
        self.details.setPlainText('\n'.join(str(t[0]) for t in self.chosen)+
            ('\n'+json.dumps(self.chosen[0][2],ensure_ascii=False,indent=2) if single else ''))
        self.status.setText(f'{self.folder}   ·   {len(self.chosen)} selected')

    def _refresh(self):
        self.table.clear()
        self._selected()
        self.status.setText('Reading recording metadata…')
        folder=self.folder
        self.task=_Task(self.token,lambda:_index(folder))
        self.task.signal.done.connect(self._indexed)
        C.QThreadPool.globalInstance().start(self.task)

    def _indexed(self,token,rows,error):
        if token!=self.token: return
        self.table.setSortingEnabled(False)
        for record in rows or ():
            item=Q.QTreeWidgetItem(record[1])
            item.record=record
            self.table.addTopLevelItem(item)
        self.table.setSortingEnabled(True)
        for j in range(8): self.table.resizeColumnToContents(j)
        self._filter()
        if error: self.status.setText(error)

    def _compare(self):
        paths=[row[0] for row in self.chosen]
        self.tabs.setCurrentIndex(1)
        self.plot.set_message('Loading current traces…')
        self.preview.setEnabled(False)
        self.task=_Task(self.token,lambda:_preview(paths))
        self.task.signal.done.connect(self._draw)
        C.QThreadPool.globalInstance().start(self.task)

    def _draw(self,token,curves,error):
        if token!=self.token: return
        self.preview.setEnabled(True)
        if error: self.plot.set_message(error)
        else: self.plot.set_data(curves)

    def _open(self):
        if not self.open_button.isEnabled(): return
        path=self.chosen[0][0]
        if self.control: self.parent().launch_analysis(path=path)
        else: self.parent().load_recording(path)
        self.accept()

    def _repeat(self):
        path,fields,meta=self.chosen[0]
        if repeat_setup(self.parent(),path,fields[2]): self.accept()


def repeat_setup(app,path,name):
    """Read the complete parameter set only for a selected recording."""
    from .setup_transfer import apply_setup
    try:
        if path.suffix.lower()=='.csv': meta=json.loads(path.with_suffix('.json').read_text(encoding='utf-8'))
        else:
            from .recording_io import _read_header,_library
            with _library().File(path,'r') as f: meta=_read_header(f)[2]
        if name!=meta["experiment"]: raise ValueError("Recording changed. Refresh the browser.")
        return apply_setup(app,RECORDERS[name],meta)
    except (ValueError,OSError,KeyError) as exc: app.show_error(str(exc))
