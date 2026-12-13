"""Opt-in, one-way heartbeat for an operator-managed shared directory."""
import json
from pathlib import Path
import time
import uuid


def snapshot(app):
    """Return only state and progress, without filenames, parameters or sample data."""
    from .navigation import MANAGED, RECORDERS
    r=app.recorder
    entry=MANAGED.get(RECORDERS.get(r.name))
    page=app.pages.loaded.get(entry.name) if entry else None
    status='Disconnected' if not app.backend.connected else 'Idle'
    if r.active or app.any_experiment_active: status='Running'
    if getattr(app,'operator_paused',False): status='Paused'
    if app.operator_workspace.recovery_required: status='Recovery required'
    progress=None
    if r.active and page:
        bar=page.progress
        if bar.maximum()>bar.minimum() and bar.value()>=bar.minimum():
            progress=round(100*(bar.value()-bar.minimum())/(bar.maximum()-bar.minimum()),1)
    return dict(schema=1,updated=time.time(),state=status,recording=bool(r.active),
                experiment=entry.name if r.active and entry else None,progress_percent=progress,
                samples=int(r.sample_count) if r.active else None,simulation=app.settings.mode=='Simulation')


def install(app):
    """Publish to a unique file only for this process and only on explicit request."""
    from PySide6 import QtCore as C, QtWidgets as Q
    from concurrent.futures import ThreadPoolExecutor
    action=app.session_menu.addAction('Publish read-only status…')
    action.setCheckable(True)
    timer=C.QTimer(app)
    timer.setInterval(3000)
    pool=future=path=None
    def _write(target,payload):
        temp=target.with_suffix('.tmp')
        with temp.open('x') as out: json.dump(payload,out)
        try:
            temp.replace(target)
        finally: temp.unlink(missing_ok=True)
    def _stop():
        nonlocal pool,future
        timer.stop()
        if pool:
            pool.submit(path.unlink,missing_ok=True)
            pool.shutdown(wait=False)
        pool=future=None
        action.setChecked(False)
    def _tick():
        nonlocal future
        if future and not future.done(): return
        if future and future.exception():
            app.toast('Status publishing failed. Check folder access.','warning')
            _stop()
            return
        future=pool.submit(_write,path,snapshot(app))
    def _toggle(on):
        nonlocal path,pool
        if not on: return _stop()
        folder=Q.QFileDialog.getExistingDirectory(app,'Choose trusted folder for experiment name, simulation state and progress')
        if not folder: return _stop()
        path=Path(folder)/('echemtips-status-'+uuid.uuid4().hex[:12]+'.json')
        pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix='status')
        action.setToolTip(str(path))
        app.toast('Publishing '+path.name)
        timer.start()
        _tick()
    timer.timeout.connect(_tick)
    action.triggered.connect(_toggle)
    app.end_monitor=_stop


def main():
    """Read one snapshot from a local or shared file and flag a stale heartbeat."""
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('file',type=Path)
    args=parser.parse_args()
    data=json.loads(args.file.read_text())
    age=time.time()-data['updated']
    print(('STALE · ' if age>12 or age< -3 else '')+f'{age:.1f} s ago')
    print(json.dumps(data,indent=2))


if __name__=='__main__':
    main()
