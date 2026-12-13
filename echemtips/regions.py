"""Independent physical-coordinate regions of interest on a selected map."""
import numpy as np
from PySide6 import QtWidgets as Q
import pyqtgraph as pg
from .qt_common import XYPlot
from .analysis_crop import inside


def summary(points,bounds,excluded):
    """Select by displayed coordinates and compute finite-site descriptive statistics."""
    selected=[p for p in points if p['scan_pixel'] not in excluded and
              inside(p['x_um'],p['y_um'],bounds) and np.isfinite(p['value'])]
    values=np.asarray([p['value'] for p in selected])
    description=f'n = {len(values)}'
    if len(values): description+=f'   Mean {values.mean():.5g}   Median {np.median(values):.5g}'
    if len(values)>1: description+=f'   SD {values.std(ddof=1):.4g}'
    return selected,values,description


def compare(link):
    """Drag two rectangles to compare distributions and average surface responses."""
    panel=link.owner.map_panel
    points=panel.points
    if not points: return
    dialog=Q.QDialog(link)
    dialog.setWindowTitle('Compare regions · '+panel.statistic.currentText())
    dialog.resize(970,610)
    layout=Q.QVBoxLayout(dialog)
    layout.addWidget(Q.QLabel('Drag or resize A and B on the current map. Manual exclusions from Quantify apply to both.'))
    split=Q.QSplitter()
    layout.addWidget(split)
    plot=pg.PlotWidget(background='w')
    plot.setLabel('left','Y (µm)')
    plot.setLabel('bottom','X (µm)')
    plot.setAspectLocked(True)
    split.addWidget(plot)
    x,y,v=np.array([(p['x_um'],p['y_um'],p['value']) for p in points]).T
    colors=pg.colormap.get(panel.palette.currentText()).map((v-v.min())/(np.ptp(v) or 1),mode='qcolor')
    plot.addItem(pg.ScatterPlotItem(x=x,y=y,brush=[pg.mkBrush(c) for c in colors],pen=None,size=12))
    tabs=Q.QTabWidget()
    split.addWidget(tabs)
    hist=pg.PlotWidget(background='w')
    hist.setLabel('bottom',panel.map.base_unit)
    hist.setLabel('left','Landings')
    tabs.addTab(hist,'Distribution')
    curves=XYPlot('','')
    tabs.addTab(curves,'Mean responses')
    info=Q.QLabel()
    info.setWordWrap(True)
    layout.addWidget(info)
    rois=[]
    width,height=np.ptp(x) or 1,np.ptp(y) or 1
    for i,color in enumerate(('#007b71','#b45309')):
        roi=pg.RectROI([x.min()+width*(i*.5-.025),y.min()-.05*height],
                       [width*(.515 if not i else .55),1.1*height],pen=pg.mkPen(color,width=2))
        plot.addItem(roi)
        tag=pg.TextItem('AB'[i],color=color)
        tag.setParentItem(roi)
        rois.append((roi,color))
    def _render():
        hist.clear()
        series=[]
        lines=[]
        bins=np.histogram_bin_edges(v,bins='sturges')
        for i,(roi,color) in enumerate(rois):
            x0,y0=roi.pos()
            dx,dy=roi.size()
            bounds=(*sorted((x0,x0+dx)),*sorted((y0,y0+dy)))
            selected,values,desc=summary(points,bounds,link.owner.science.excluded)
            key='AB'[i]
            lines.append(f'{key}   {desc} {panel.map.base_unit}')
            hist.plot(bins,np.histogram(values,bins)[0],stepMode='center',pen=pg.mkPen(color,width=2))
            if len(selected):
                result=link._draw(average=True,region={p['scan_pixel'] for p in selected})
                if result:
                    xlabel,ylabel,grid,mean,sd=result
                    curves.x_label=xlabel
                    curves.y_label=ylabel
                    series.append((key,grid,mean,color))
        info.setText('\n'.join(lines))
        if series: curves.set_data(series)
        else: curves.set_message('No matching surface responses')
    for roi,_ in rois: roi.sigRegionChangeFinished.connect(_render)
    _render()
    dialog.exec()
