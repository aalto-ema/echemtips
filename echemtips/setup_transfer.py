"""Reviewable configuration transfers, independent of hardware commands."""
from copy import deepcopy
from dataclasses import asdict
from PySide6 import QtWidgets as Q
from .navigation import MANAGED, RECORDERS
from .workspace_layout import form_values, restore_form
from .data import DataRecorder

_ALIASES = {
    'cv_start':'cv_start_v', 'start_v':'cv_start_v', 'vertex1':'cv_vertex1_v',
    'vertex2':'cv_vertex2_v', 'rate':'cv_scan_rate_v_s', 'scan_rate':'cv_scan_rate_v_s',
    'scan_rates':'scan_rates_v_s', 'jump':'jump_at_start', 'reset_settling':'reset_settling_s',
    'feedback':'feedback_channel', 'threshold':'feedback_threshold_na',
    'approach_v':'approach_voltage_v', 'potential':'approach_voltage_v',
    'approach_voltage':'approach_voltage_v', 'settling_time':'settling_time_s',
    'retract':'retract_after', 'x_position':'x_um', 'y_position':'y_um',
    'approval':'approve_each', 'line_retract':'raster_line_retract_um',
    'xy_rate':'lateral_rate_um_s', 'map_v':'map_potential_v',
    **{k+'_rate':k+'_rate_um_s' for k in ('approach','retract','lateral')},
    **{k:k+'_um' for k in ('start_z','end_z','retract_distance','x_start','x_end','y_start','y_end','marker_x','marker_y')},
    **{k+'_v':k+'_potential_v' for k in ('initial','step','return')},
    **{k+'_t':k+'_hold_s' for k in ('initial','step','return')},
}
_COMMON = {'feedback_channel','feedback_threshold_na','approach_voltage_v','approach_rate_um_s',
           'retract_rate_um_s','settling_time_s'}
_CV = {'cv_start_v','cv_vertex1_v','cv_vertex2_v','cv_scan_rate_v_s','waveform','cycles','reset_settling_s'}
_IT = {k+s for k in ('initial','step','return') for s in ('_potential_v','_hold_s')} | {'cycles'}


def transferred(page, params, *, repeat=False):
    """Match by scientific quantity, never by widget position or label."""
    values = deepcopy(form_values(page))
    p = dict(params)
    for k in ('start_v','vertex1_v','vertex2_v','scan_rate_v_s'):
        if k in p: p['cv_'+k] = p[k]
    if 'feedback_threshold' in p: p['feedback_threshold_na'] = p['feedback_threshold']
    if p.get('feedback_mode','magnitude') != 'magnitude':
        raise ValueError('This recording used directional feedback. Reconfigure contact detection manually.')
    source_cv = 'cv_start_v' in p
    allowed = _COMMON.copy()
    if source_cv and 'waveform' in values: allowed |= _CV
    if 'step_hold_s' in p and 'waveform' not in values: allowed |= _IT
    for group in (values, values.get('fields',{})):
        for name in group:
            key = _ALIASES.get(name,name)
            if key not in p or not (repeat or key in allowed): continue
            v = p[key]
            if key=='feedback_threshold_na': v = float(v)*1000
            if name=='scan_rates' and not v: continue
            group[name] = '' if v is None else v
    for name in ('motion_profile','conditioning'):
        if name in values:
            values[name].update({k:p[k] for k in values[name] if k in p})
    if repeat:
        for name,key in [('map_leg','map_segment'),('segment','objective_segment'),('scan_pattern','serpentine')]:
            if name in values and key in p:
                index = int(not p[key]) if key=='serpentine' else int(p[key])
                values[name] = getattr(page,name).itemText(index)
        if 'recipe_plan' in values:
            d = p.get('recipe_design',{})
            values['recipe_plan'] = [p['recipes'],p['recipe_assignment'],(p['x_points'],p['y_points'])]
            values['recipe_options'] = (d.get('assignment','Interleaved'),d.get('rows_per_recipe',1),d.get('seed',0))
    elif 'recipe_plan' in values:
        values['recipe_plan'] = None
    if not repeat and source_cv and 'scan_rates' in values:
        values['scan_rates'] = [p['cv_scan_rate_v_s']]
    return values


def _diff(old,new):
    for k,v in new.items():
        prev=old.get(k)
        if isinstance(v,dict) and isinstance(prev,dict):
            yield from _diff(prev,v)
        elif str(prev)!=str(v):
            yield f"{k.replace('_',' ')}   {str(prev)[:90]} → {str(v)[:90]}"


def apply_setup(app, key, meta, *, repeat=True):
    """Preview differences, reset approvals and apply to an editable page only."""
    if app.any_experiment_active or app.recorder.active:
        app.show_error('Finish recording before loading a setup.')
        return False
    try:
        page = app.pages[MANAGED[key].name]
        before = form_values(page)
        settings = meta.get('settings') or {}
        if settings.get('polarity_convention') != app.settings.polarity_convention:
            raise ValueError('Unknown or different recorded polarity. Review signs manually before reuse.')
        params = meta.get('parameters')
        if not isinstance(params,dict) or not params: raise ValueError('Recording has no usable setup.')
        new = transferred(page,params,repeat=repeat)
        changes = list(_diff(before,new))
        current = DataRecorder._reproduction_settings(app.settings)
        differences = list(_diff(settings,{k:v for k,v in current.items() if k in settings}))
        dialog=Q.QDialog(app)
        dialog.setWindowTitle('Review setup · '+MANAGED[key].name)
        box=Q.QVBoxLayout(dialog)
        note=Q.QLabel(('Review recorded geometry before starting. ' if repeat else
                       'Only compatible parameters transfer. Review target geometry, map selection and recipes. ')+
                      'Instrument settings and operator approvals are never copied.')
        note.setWordWrap(True)
        box.addWidget(note)
        details=Q.QPlainTextEdit('\n'.join(['Instrument differences (recorded → current)',*(differences or ['None among saved settings']),
                                 '', 'Setup changes',*(changes or ['No changes'])]))
        details.setReadOnly(True)
        box.addWidget(details)
        buttons=Q.QDialogButtonBox(Q.QDialogButtonBox.Ok|Q.QDialogButtonBox.Cancel)
        buttons.button(Q.QDialogButtonBox.Ok).setText('Load for editing')
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        box.addWidget(buttons)
        dialog.resize(620,460)
        if not dialog.exec(): return False
        try:
            restore_form(page,new)
            if repeat: page.parameters()
        except Exception:
            restore_form(page,before)
            raise
        app.show_page(MANAGED[key].name)
        if page.setup_toggle.isChecked(): page.setup_toggle.click()
        if hasattr(page,'setup_ui'): page.setup_ui.refresh()
        return True
    except (ValueError,TypeError,KeyError,AttributeError,IndexError,OverflowError) as exc:
        app.show_error(f'Could not load setup. {exc}')
        return False


def _snapshot(page):
    return dict(experiment=page.recording_name,parameters=asdict(page.parameters()),
                settings=DataRecorder._reproduction_settings(page.app.settings))


def transfer(page):
    """Offer destinations that share at least one experiment phase."""
    try: meta=_snapshot(page)
    except ValueError as exc: return page.app.show_error(str(exc))
    choices={e.name:k for k,e in MANAGED.items() if k!=page.experiment_key and
             (('cv' not in (k,page.experiment_key)) or 'CV/LSV' in set(e.capabilities)&set(MANAGED[page.experiment_key].capabilities))}
    choice,ok=Q.QInputDialog.getItem(page,'Use setup for…','Target experiment',list(choices),0,False)
    if ok: apply_setup(page.app,choices[choice],meta,repeat=False)


def install_queue(app,menu):
    """Queue editable drafts for explicit review and start, never unattended motion."""
    app.drafts=[]
    action=menu.addAction('Experiment queue…')
    def _review():
        dialog=Q.QDialog(app)
        dialog.setWindowTitle('Experiment queue · review each setup before starting')
        box=Q.QVBoxLayout(dialog)
        queue=Q.QListWidget()
        queue.addItems([str(i+1)+'   '+m['experiment'] for i,m in enumerate(app.drafts)])
        queue.setCurrentRow(0)
        box.addWidget(queue)
        box.addWidget(Q.QLabel('Add setups from Preset. This queue lasts until Control closes.'))
        row=Q.QHBoxLayout()
        box.addLayout(row)
        for label,code in [('Load selected…',1),('Remove',2),('Close',0)]:
            b=Q.QPushButton(label)
            row.addWidget(b)
            b.setEnabled(not code or bool(app.drafts))
            b.clicked.connect(lambda _,n=code:dialog.done(n))
        code=dialog.exec()
        index=queue.currentRow()
        if index>=0 and code:
            m=app.drafts[index]
            if code==2 or apply_setup(app,RECORDERS[m['experiment']],m): app.drafts.pop(index)
    action.triggered.connect(_review)
    menu.aboutToShow.connect(lambda:action.setText(f'Experiment queue ({len(app.drafts)})…'))


def enqueue(page):
    """Freeze parameter values without storing a previous motion approval."""
    try: meta=_snapshot(page)
    except ValueError as exc: return page.app.show_error(str(exc))
    meta['parameters'].pop('region_confirmed',None)
    page.app.drafts.append(meta)
    page.app.toast(f"Added to session queue · {len(page.app.drafts)} setups")
