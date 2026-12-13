"""Repeatable, per-recording numerical results and vector reports."""
from pathlib import Path
import csv
import json
import textwrap
import numpy as np
from .analysis_core import AnalysisDataset, AnalysisError
from .analysis_jobs import LoadRecording
from .analysis_tools import signal_label
from .map_values import calculate_map
from . import science


def capture(w):
    """Freeze applied processing and independent map and quantification selections."""
    state=w.workspace.snapshot()
    m=w.map_panel
    q=w.science
    p=w.dataset.metadata.get("parameters") or {}
    condition=(w.dataset.metadata.get('analysis_condition') or {}).get('id')
    it='step_hold_s' in p
    specific=q.mode.currentText()==('I–t metrics' if it else 'CV / LSV metrics')
    recipe=dict(kind='echemtips-analysis-recipe',schema=1,experiment=w.source_dataset.experiment,
        waveform=p.get('waveform'),polarity=(w.source_dataset.metadata.get('settings') or {}).get('polarity_convention'),
        condition=condition,condition_program=(w.source_dataset.metadata['parameters']['recipes'][condition]
                                               if condition is not None else None),
        condition_name=(w.dataset.metadata.get('analysis_condition') or {}).get('name'),
        smoothing_window=w.smoothing_window.value() if w.smoothing_enabled.isChecked() else 1,
        smoothing_method=w.smoothing_method.currentData(),polynomial_order=w.smoothing_order.value(),
        reference_config=state['reference_config'],area_config=state['area_config'],
        map=dict(statistic=m.statistic.currentText(),channel=m.channel.currentData(),cycle=m.cycle.currentData(),
                 leg=m.direction.currentIndex(),potential=m.potential.value(),crop=m.crop_bounds,
                 relative=m.relative_xy.isChecked(),flatten=m.flatten.isChecked(),height=m.height.isChecked()),
        palette=m.palette.currentText(),limits=None,exclude_flags=[],
        metrics=dict(channel=q.channel.currentData() or 'current1_na',cycle=q.cycle.value() if specific else 1,
                     leg=q.segment.currentIndex()-1 if specific else -1,pulse=q.segment.currentIndex()-1 if specific else 1,
                     bounds=[q.low.value(),q.high.value()] if specific and q.bounds.isChecked() else None,
                     at=q.at.value(),baseline=q.baseline.value() if specific else 0.,fit=q.fit.isChecked()))
    return json.loads(json.dumps(recipe,allow_nan=False))


def portable(recipe):
    """Reject recording-bound areas and remove inactive imported areas and paths."""
    out=json.loads(json.dumps(recipe,allow_nan=False))
    if out.get('kind')!='echemtips-analysis-recipe' or out.get('schema')!=1:
        raise ValueError('Choose an eChemTips analysis recipe.')
    area=out['area_config']
    if area.get('mode')=='per_landing':
        raise ValueError('Per-landing areas belong to one recording. Use a single report or select another area source.')
    for key in ('areas_um2','import_source','registration'): area.pop(key,None)
    if not 1<=int(out['smoothing_window'])<=10001: raise ValueError('Invalid smoothing window')
    return out


def _csv(folder,name,rows):
    if not rows: return
    with (folder/(name+'.csv')).open('x',encoding='utf-8',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=list(dict.fromkeys(k for row in rows for k in row)))
        writer.writeheader()
        writer.writerows(rows)


def _figure():
    from matplotlib.figure import Figure
    return Figure(figsize=(6.6,4.7),layout='constrained')


def _save(fig,folder,pdf,name):
    fig.savefig(folder/(name+'.svg'),format='svg')
    fig.savefig(folder/(name+'.png'),dpi=350)
    pdf.savefig(fig)
    fig.clear()


def _map(folder,pdf,name,rows,title,unit,palette,limits,relative):
    fig=_figure()
    ax=fig.subplots()
    values=np.asarray([r['value'] for r in rows])
    opts={} if not limits else dict(vmin=limits[0],vmax=limits[1])
    points=ax.scatter([r['x_um'] for r in rows],[r['y_um'] for r in rows],c=values,
                      s=max(3,min(85,30000/len(rows))),cmap=palette,**opts)
    fig.colorbar(points,ax=ax,label=unit)
    prefix='Relative ' if relative else ''
    ax.set(title=title,xlabel=prefix+'X (µm)',ylabel=prefix+'Y (µm)',aspect='equal')
    _save(fig,folder,pdf,name)
    fig=_figure()
    ax=fig.subplots()
    ax.hist(values,bins='sturges',color='#087e78')
    ax.set(xlabel=unit,ylabel='Landings',title=f'n = {len(rows)}    Mean {values.mean():.5g}    '+
           (f'Sample SD {values.std(ddof=1):.4g}' if len(rows)>1 else ''))
    _save(fig,folder,pdf,name+'-distribution')


def _summary(pdf,lines):
    text=[line for part in lines for line in textwrap.wrap(str(part),92) or ['']]
    for start in range(0,len(text),46):
        from matplotlib.figure import Figure
        fig=Figure(figsize=(8.27,11.69))
        fig.text(.07,.94,'eChemTips    /    Measurement report',fontsize=17,color='#006d67')
        for i,line in enumerate(text[start:start+46]):
            fig.text(.07,.89-i*.018,line,fontsize=9,parse_math=False)
        pdf.savefig(fig)


def generate(path,folder,recipe,manual=(),source=None):
    """Generate an independent bundle. Refuse mismatched conditions and polarity."""
    from matplotlib.backends.backend_pdf import PdfPages
    source=source if source is not None else AnalysisDataset.load(path)
    meta=source.metadata
    if (source.experiment!=recipe['experiment'] or
        (meta.get('settings') or {}).get('polarity_convention')!=recipe['polarity']):
        raise ValueError('Different experiment or polarity')
    condition=recipe['condition']
    if condition is not None:
        programs=(meta.get('parameters') or {}).get('recipes',[])
        if not (isinstance(condition,int) and 0 <= condition < len(programs)
                and programs[condition] == recipe.get('condition_program')):
            raise ValueError('Different combinatorial measurement program')
    opts={k:recipe[k] for k in ('condition','smoothing_method','smoothing_window','polynomial_order','area_config','reference_config')}
    job=LoadRecording(0,path,source=source,**opts)
    ds,cycles,groups=job.prepare()
    p=ds.metadata.get('parameters') or {}
    if (p.get('waveform')!=recipe['waveform'] or
        (ds.metadata.get('analysis_condition') or {}).get('name')!=recipe['condition_name']):
        raise ValueError('Different waveform or recipe condition')
    grid=ds.metadata.get('scan_grid') or {}
    pixels=grid.get('pixels',[])
    opts=recipe['metrics']
    channel=opts['channel']
    issues=science.quality(job.area_source,channel) if pixels else []
    excluded=set(manual)
    for row in issues:
        if set(row['review'].split(' · ')).intersection(recipe['exclude_flags']): excluded.add(row['scan_pixel'])
        row['excluded']=row['scan_pixel'] in excluded
    metrics=[]
    if channel in ds.columns and (cycles or 'step_hold_s' in p):
        metrics=[r for r in science.measurements(ds,**opts) if r['scan_pixel'] not in excluded]
    notes=[]
    maps={}
    transforms={}
    if pixels:
        for name in ('selection','topography'):
            options=dict(recipe['map'])
            if name=='topography': options.update(statistic='Contact Z (surface estimate)',height=True)
            try:
                rows,_,info,key,_=calculate_map(ds,groups.get('cv',[]),groups.get('hops',[]),excluded=excluded,**options)
                title=options['statistic']
                if title.startswith('Contact'): title='Height above minimum' if options['height'] else 'Contact Z'
                if title=='CV at potential': title+=f" {options['potential']:g} V"
                if title=='Recorded adaptive objective': unit='Original objective (nA)'
                elif key=='z_um': unit='Height (µm)' if options['height'] else 'Contact Z (µm)'
                else: unit=signal_label(key)
                maps[name]=(rows,title,unit)
                transforms[name]=info
            except (AnalysisError,ValueError,KeyError) as exc: notes.append(f'{name} unavailable — {exc}')
    if pixels and 'selection' not in maps: notes.append('No selected map was exported. Check coverage and cycle.')
    folder=Path(folder)
    folder.mkdir(exist_ok=False)
    payload=dict(recipe=recipe,source=path.name,recording_id=meta.get('recording_id'),status=meta.get('status'),
                 settings=meta.get('settings'),operator_metadata=meta.get('operator_metadata'),
                 parameters=p,orientation=grid.get('orientation_marker'),excluded=sorted(excluded),
                 manual=sorted(manual),notes=notes,transforms=transforms)
    (folder/'processing.json').write_text(json.dumps(payload,indent=2,default=str),encoding='utf-8')
    _csv(folder,'quality',issues)
    _csv(folder,'metrics',metrics)
    _csv(folder,'geometry',pixels)
    _csv(folder,'detachment',job.area_results)
    with PdfPages(folder/'report.pdf') as pdf:
        lines=[path.name,source.experiment+'   ·   '+str(meta.get('status','Unknown status')),
               f'{len(ds.rows):,} samples in selection   ·   {len(pixels)} planned or attempted sites',
               f'{len(excluded)} exclusions   ·   {sum(r["flags"]>0 for r in issues)} flagged sites',
               'XY crop affects maps only. Metrics use the selected condition and cycle.',
               *notes,'','Experiment details',json.dumps(meta.get('operator_metadata',{}),ensure_ascii=False),
               'Geometry and orientation',str(grid.get('path','Single measurement')),str(grid.get('orientation_marker') or 'No marker'),
               'Measurement parameters',str({k:v for k,v in p.items() if not isinstance(v,(dict,list))}),
               'Instrument',str(meta.get('settings',{})),'Processing',
               str({k:v for k,v in recipe.items() if k!='area_config'}),
               str({k:v for k,v in recipe['area_config'].items() if k not in ('areas_um2','registration')}),
               'Excluded pixel IDs',str(sorted(excluded))]
        _summary(pdf,lines)
        for name,(rows,title,unit) in maps.items():
            _csv(folder,name,rows)
            _map(folder,pdf,name,rows,title,unit,recipe['palette'],recipe['limits'] if name=='selection' else None,recipe['map']['relative'])
        if channel in ds.columns:
            fig=_figure()
            ax=fig.subplots()
            wave=bool(cycles)
            traces=groups.get('cv' if wave else 'hops',[])
            used=0
            for g in traces:
                if g.pixel in excluded or (wave and g.cycle!=opts['cycle']): continue
                x=science._column(g.rows,'voltage1_v' if wave else 'elapsed_s')
                ax.plot(x if wave else x-x[0],science._column(g.rows,channel),label=g.label,lw=1.2)
                used+=1
                if used==3: break
            if not traces and not pixels:
                ax.plot(ds.column('elapsed_s'),ds.column(channel),lw=1)
                used=1
            if used:
                if traces: ax.legend(fontsize=8)
                ax.set(title='Example cycles' if wave else 'Recorded response including travel',
                       xlabel='E1 (V)' if wave else 'Time (s)',ylabel=signal_label(channel))
                _save(fig,folder,pdf,'responses')
    return notes
