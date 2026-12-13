"""Manual SEM registration and reviewed elliptical footprints, in image pixels."""
from pathlib import Path
import json
import numpy as np
from PySide6 import QtGui, QtWidgets as Q
import pyqtgraph as pg


def register(xy,uv):
    """Fit an affine transform from physical scan coordinates to image pixels."""
    design=np.column_stack((xy,np.ones(len(xy))))
    if len(xy)<3 or not np.isfinite(design).all() or not np.isfinite(uv).all():
        raise ValueError('Mark at least three finite, noncollinear pairs.')
    transform,_,rank,_=np.linalg.lstsq(design,uv,rcond=None)
    if rank!=3 or np.linalg.matrix_rank(transform[:2])!=2:
        raise ValueError('Use noncollinear landmarks in both the scan and the image.')
    return transform,float(np.sqrt(np.mean(np.sum((design@transform-uv)**2,axis=1))))


def ellipse_area(size,scale):
    """Projected area of a manually fitted ellipse, for square calibrated pixels."""
    if min(*size,scale)<=0 or not np.isfinite([*size,scale]).all(): raise ValueError('Check pixel calibration and ellipse size.')
    return float(np.pi/4*size[0]*size[1]*scale**2)


def open_image(panel):
    """Display an image locally and require manual acceptance of each area."""
    pixels=((panel.dataset.metadata.get('scan_grid') or {}).get('pixels',[]) if panel.dataset else [])
    xy={p['scan_pixel']:(p['x_um'],p['y_um']) for p in pixels if p['scan_pixel'] in getattr(panel,'_groups',{})}
    if not xy: return Q.QMessageBox.information(panel,'SEM registration','Open a scan with identified landings first.')
    name,_=Q.QFileDialog.getOpenFileName(panel,'SEM image with known pixel size','','Image (*.png *.jpg *.jpeg *.tif *.tiff)')
    if not name: return
    image=QtGui.QImage(name).convertToFormat(QtGui.QImage.Format_RGBA8888)
    if image.isNull(): return Q.QMessageBox.warning(panel,'SEM image','Cannot decode this image. Try PNG.')
    dialog=Q.QDialog(panel)
    dialog.resize(1000,680)
    dialog.setWindowTitle('Register SEM image · experimental')
    layout=Q.QVBoxLayout(dialog)
    prompt=Q.QLabel('Choose each known hop and click its centre on the image. Use at least three noncollinear landmarks. Verify alignment with independent sites. Fit the ellipse to each visible footprint and save only reviewed areas.')
    prompt.setWordWrap(True)
    layout.addWidget(prompt)
    row=Q.QHBoxLayout()
    layout.addLayout(row)
    selector=Q.QComboBox()
    for k,(x,y) in xy.items(): selector.addItem(f'Hop {k+1}   ·   {x:g}, {y:g} µm',k)
    row.addWidget(selector)
    scale=Q.QDoubleSpinBox()
    scale.setRange(0,100000)
    scale.setDecimals(5)
    scale.setSuffix(' nm / pixel')
    scale.setSpecialValueText('Set image calibration')
    row.addWidget(scale)
    canvas=pg.PlotWidget()
    canvas.setAspectLocked(True)
    canvas.invertY()
    layout.addWidget(canvas,1)
    data=np.frombuffer(image.constBits(),dtype=np.uint8).reshape(image.height(),image.width(),4)
    canvas.addItem(pg.ImageItem(data,axisOrder='row-major'))
    marks=canvas.plot(pen=None,symbol='+',symbolPen='y',symbolSize=16)
    predicted=canvas.plot(pen=None,symbol='o',symbolPen='c',symbolBrush=None,symbolSize=10)
    diameter=max(4,image.width()/30)
    ellipse=pg.EllipseROI([0,0],[diameter,diameter],pen='g')
    canvas.addItem(ellipse)
    note=Q.QLabel()
    note.setWordWrap(True)
    layout.addWidget(note)
    controls=Q.QHBoxLayout()
    layout.addLayout(controls)
    landmarks={}
    reviewed={}
    centers={}
    def _select(*_):
        k=selector.currentData()
        pos=landmarks.get(k,centers.get(k))
        if k in reviewed: ellipse.setState(reviewed[k])
        elif pos is not None:
            ellipse.setAngle(0)
            ellipse.setPos(np.asarray(pos)-np.asarray(ellipse.size())/2)
        note.setText(note.text().split('   |')[0]+f'   |   {len(reviewed)} reviewed')
    def _fit():
        centers.clear()
        predicted.clear()
        marks.setData(
            [x for x,y in landmarks.values()],[y for x,y in landmarks.values()])
        try:
            t,rms=register([xy[k] for k in landmarks],list(landmarks.values()))
            centers.update({k:np.array([*coords,1.])@t for k,coords in xy.items()})
            u,v=np.asarray(list(centers.values())).T
            predicted.setData(u,v)
            note.setText(f'{len(landmarks)} yellow landmarks · cyan predictions · residual RMS {rms:.2f} px (three points fit exactly)')
        except ValueError as exc: note.setText(str(exc))
        _select()
    def _click(event):
        if event.isAccepted() or not canvas.getViewBox().sceneBoundingRect().contains(event.scenePos()): return
        pt=canvas.getViewBox().mapSceneToView(event.scenePos())
        if 0<=pt.x()<image.width() and 0<=pt.y()<image.height():
            landmarks[selector.currentData()]=[pt.x(),pt.y()]
            _fit()
    def _add():
        if not centers or not scale.value():
            return Q.QMessageBox.information(dialog,'Footprint','Register landmarks and enter the calibrated nm per pixel first.')
        reviewed[selector.currentData()]=ellipse.saveState()
        _select()
    def _save():
        try:
            if not reviewed or not centers: raise ValueError('Register and review at least one footprint.')
            areas={str(k):ellipse_area(value['size'],scale.value()/1000) for k,value in reviewed.items()}
            payload=dict(units='um2',id_column='scan_pixel',areas=areas,image=Path(name).name,
                         recording_id=panel.dataset.metadata.get('recording_id'),pixel_nm=scale.value(),
                         landmarks=landmarks,ellipses=reviewed,method='manual projected ellipse')
            target,_=Q.QFileDialog.getSaveFileName(dialog,'Save new reviewed areas','','Areas (*.json)')
            if not target: return
            target=Path(target).with_suffix('.json')
            with target.open('x',encoding='utf-8') as stream: json.dump(payload,stream,indent=2,allow_nan=False)
            panel.imported=areas
            panel.imported_source=str(target.resolve())
            panel.source.setCurrentIndex(panel.source.findData('per_landing'))
            panel._changed()
            panel.notice.setText(f'{len(areas)} reviewed areas ready. Check registration, then Detect / apply.')
            dialog.accept()
        except (ValueError,TypeError,OSError) as exc: Q.QMessageBox.warning(dialog,'Areas not saved',str(exc))
    selector.currentIndexChanged.connect(_select)
    canvas.scene().sigMouseClicked.connect(_click)
    for title,callback in [('Remove landmark',lambda:(landmarks.pop(selector.currentData(),None),_fit())),
                           ('Accept ellipse',_add),('Undo area',lambda:(reviewed.pop(selector.currentData(),None),_select())),
                           ('Save and use areas…',_save),('Cancel',dialog.reject)]:
        controls.addWidget(Q.QPushButton(title,clicked=callback))
    _fit()
    dialog.exec()
    dialog.deleteLater()
