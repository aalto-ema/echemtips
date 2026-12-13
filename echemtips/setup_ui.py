"""Responsive parameter cards and non-commanding setup previews."""
from PySide6 import QtCore, QtWidgets as Q
from .qt_common import Card, Field, label
from .program import preview


class SetupPanel(QtCore.QObject):
    """Adapt only the form grids, preserving widget identity and connections."""
    def __init__(self, page, scroll):
        super().__init__(page)
        self.page, self.scroll = page, scroll
        self.grids = []
        self.small = None
        self.summaries = []
        self.reference = {}
        self.problem = ""
        self.baseline_params = None
        self.timer = QtCore.QTimer(self, singleShot=True, interval=350)
        self.timer.timeout.connect(self.refresh)
        for card in scroll.widget().findChildren(Card):
            fields = card.findChildren(Field)
            if not fields: continue
            grid = card.body.layout()
            if isinstance(grid,Q.QGridLayout) and grid.columnCount()==2:
                items = [(grid.itemAt(i).widget(), grid.getItemPosition(i)) for i in range(grid.count())]
                if all(w is not None for w,_ in items):
                    self.grids.append((grid,sorted(items,key=lambda pair:pair[1])))
            self._section(card,fields)
        self.jump = Q.QToolButton()
        self.jump.setText("Review setup")
        self.jump.hide()
        self.jump.clicked.connect(self.reveal)
        if hasattr(page,"status"):
            page.status.action_layout.addWidget(self.jump)
        self.preview = label("", "muted", word_wrap=True)
        layout = scroll.widget().layout()
        if isinstance(layout,Q.QVBoxLayout):
            layout.insertWidget(0,self.preview)
        else:
            self.preview.setParent(scroll.widget())
            self.preview.hide()
        for w in self._widgets(scroll.widget()):
            signal = w.textChanged if isinstance(w,Q.QLineEdit) else w.toggled if isinstance(w,Q.QCheckBox) else w.currentIndexChanged
            signal.connect(self._queue)
        scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.viewport().installEventFilter(self)

    def reveal(self):
        """Reveal the setup, including folded fields, without issuing commands."""
        if self.page.setup_toggle.isChecked():
            self.page.setup_toggle.click()
        if getattr(self.page, "combinatorial", False) and (
            "recipe" in self.problem.lower() or "combinatorial" in self.problem.lower()):
            self.page.edit_recipes.click()
            return
        for button in self.scroll.findChildren(Q.QToolButton):
            if button.accessibleName().startswith("Collapse or expand"):
                button.setChecked(False)
        self.scroll.verticalScrollBar().setValue(0)
        for f in self.scroll.findChildren(Field):
            if f.caption_text.lower() in self.problem.lower() and f.isEnabled():
                self.scroll.ensureWidgetVisible(f)
                f.entry.setFocus()
                break

    def _widgets(self, parent):
        return [w for t in (Q.QLineEdit,Q.QComboBox,Q.QCheckBox) for w in parent.findChildren(t)
                if not isinstance(w.parentWidget(), Q.QAbstractSpinBox)]

    def _queue(self,*args):
        self.timer.start()

    def _section(self,card,fields):
        header = card.layout().itemAt(0).layout()
        fold = Q.QToolButton()
        fold.setCheckable(True)
        fold.setAccessibleName("Collapse or expand " + header.itemAt(0).widget().text())
        fold.setArrowType(QtCore.Qt.ArrowType.DownArrow)
        header.insertWidget(0,fold)
        summary = label("", "muted", word_wrap=True)
        card.layout().addWidget(summary)
        summary.hide()
        self.summaries.append((fields,summary))
        def _fold(collapsed):
            fold.setArrowType(QtCore.Qt.ArrowType.RightArrow if collapsed else QtCore.Qt.ArrowType.DownArrow)
            for i in range(1,card.layout().count()-1):
                card.layout().itemAt(i).widget().setVisible(not collapsed)
            summary.setVisible(collapsed)
            self._queue()
        fold.toggled.connect(_fold)
        defaults = [(w,w.text() if isinstance(w,Q.QLineEdit) else w.isChecked() if isinstance(w,Q.QCheckBox)
                     else w.currentIndex()) for w in self._widgets(card)]
        def _reset():
            for w,value in defaults:
                if isinstance(w,Q.QLineEdit): w.setText(value)
                elif isinstance(w,Q.QCheckBox): w.setChecked(value)
                else: w.setCurrentIndex(value)
        reset = Q.QToolButton()
        reset.setText("↺")
        reset.setToolTip("Restore default fields in this section")
        reset.setAccessibleName(reset.toolTip())
        reset.clicked.connect(_reset)
        header.addWidget(reset)

    def remember(self):
        """Mark the preset values as the reference for subsequent edits."""
        self.reference = {f:f.entry.text() for f in self.scroll.findChildren(Field)}
        self.refresh()

    def refresh(self):
        """Debounce planning calculations so typing does not move keyboard focus."""
        if self.page.experiment.active: return
        for fields,summary in self.summaries:
            summary.setText(" · ".join(f"{f.caption_text} {f.entry.text()} {f.unit_label.text()}" for f in fields
                                       if f.entry.text() and not f.isHidden() and f.isEnabled()) or "Optional")
        for f,old in self.reference.items():
            f.entry.setStyleSheet("border-left: 3px solid #009486" if f.entry.text()!=old else "")
            f.entry.setToolTip("Preset value " + old)
        try:
            fields = self.scroll.findChildren(Field)
            try:
                for f in fields: f._previewing=True
                p = self.page.parameters()
            finally:
                for f in fields: f._previewing=False
            if hasattr(p,"point_count") and p.point_count>100000: raise ValueError("Check grid size")

            errors = p.validate(self.page.app.settings)
            self.baseline_params = p if not errors else None
            self.problem = errors[0] if errors else ""
            phases, note = preview(p,self.page.app.settings)
            self.preview.setText(errors[0] if errors else note + "\n" + " → ".join(phases))
            self.preview.setToolTip(" → ".join(phases))
        except (ValueError,TypeError,ArithmeticError,IndexError) as exc:
            self.baseline_params = None
            self.problem = str(exc) or "Check numeric fields"
            self.preview.setText(self.problem)
        self.jump.setVisible(bool(self.problem))
        self.jump.setToolTip(self.problem)
        self.preview.setStyleSheet("color:#b45309;" if self.problem else "")
        if hasattr(self.page.app, "operator_workspace"):
            self.page.app.operator_workspace.refresh()

    def eventFilter(self, obj, event):
        """Reflow on viewport changes, retaining original spans for wide screens."""
        if event.type() in (QtCore.QEvent.Type.Resize,QtCore.QEvent.Type.Show):
            small = obj.width() < max(390, obj.fontMetrics().averageCharWidth()*51)
            if small != self.small:
                self.small = small
                for grid,items in self.grids:
                    for w,_ in items: grid.removeWidget(w)
                    grid.setColumnStretch(1,0 if small else 1)
                    for i,(w,pos) in enumerate(items):
                        grid.addWidget(w, *((i,0,1,2) if small else pos))
            self._queue()
        return False
