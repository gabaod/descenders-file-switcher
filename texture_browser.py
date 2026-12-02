"""Texture browser window: every image in the library, by category, in a paged grid."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QRunnable, QSize, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QIcon, QImage, QImageReader, QPixmap
from PySide6.QtWidgets import (QButtonGroup, QComboBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QListView,
                               QListWidget, QListWidgetItem, QPushButton, QScrollArea, QVBoxLayout)

import switcher_core as core

KIND_FILTERS = [("All types", None), ("Diffuse (D)", "D"), ("Metallic/Smooth (MS)", "MS"),
                ("Normal (N)", "N"), ("Icons", "icon"), ("Other", "other")]
THUMB_SIZES = [("Small", 96), ("Medium", 144), ("Large", 208)]


class _Signals(QObject):
    done = Signal(int, str, QImage, int, int)     # generation, path, thumbnail, full width, full height


class _ThumbJob(QRunnable):
    def __init__(self, gen, path, size, sig):
        super().__init__()
        self.gen, self.path, self.size, self.sig = gen, path, size, sig

    def run(self):
        r = QImageReader(self.path)
        r.setAutoTransform(True)
        full = r.size()
        if full.isValid():
            sz = QSize(full)
            sz.scale(self.size, self.size, Qt.KeepAspectRatio)
            r.setScaledSize(sz)
        img = r.read()
        self.sig.done.emit(self.gen, self.path, img, full.width(), full.height())


class ImageViewer(QDialog):
    def __init__(self, path, parent=None):
        super().__init__(parent)
        self.setWindowTitle(str(path))
        pm = QPixmap(str(path))
        lab = QLabel()
        if pm.isNull():
            lab.setText("Could not load image.")
        else:
            lab.setPixmap(pm)
            lab.setToolTip(f"{pm.width()} × {pm.height()}")
        sc = QScrollArea()
        sc.setWidget(lab)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(f"{path}   ({pm.width()} × {pm.height()})"))
        lay.addWidget(sc)
        self.resize(min(1100, pm.width() + 40 if pm.width() else 600), min(900, pm.height() + 90 if pm.height() else 400))


class TextureBrowser(QDialog):
    """Emits show_in_3d(slot, pack, variant_index) when the user asks to preview a texture on the models."""
    show_in_3d = Signal(str, str, int)

    def __init__(self, lib: core.Library, parent=None, start_slot: str | None = None):
        super().__init__(parent)
        self.setWindowTitle("Texture Browser")
        self.resize(1240, 860)
        self.lib = lib
        self.slot = start_slot if start_slot in lib.slots else lib.slots[0]
        self.entries: list[core.TexEntry] = []
        self.filtered: list[core.TexEntry] = []
        self.page = 0
        self.page_size = 20
        self.thumb = 144
        self.gen = 0
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(4)
        self.sig = _Signals()
        self.sig.done.connect(self._thumb_ready)
        self.cache: dict[tuple, tuple] = {}        # (path, size) -> (QPixmap, w, h)
        self.items: dict[str, QListWidgetItem] = {}

        lay = QVBoxLayout(self)

        # category buttons
        self.cat_row = QHBoxLayout()
        self.cat_group = QButtonGroup(self)
        self.cat_group.setExclusive(True)
        self.cat_buttons: dict[str, QPushButton] = {}
        for slot in lib.slots:
            b = QPushButton(slot.replace("_", " "))
            b.setCheckable(True)
            b.setFocusPolicy(Qt.NoFocus)
            col = core.slot_color(slot)
            b.setStyleSheet(
                f"QPushButton {{ background: #1e293b; "
                f"color: white; font-weight: 700; padding: 9px 14px; border: none; border-bottom: 4px solid {col}; }}"
                f"QPushButton:hover {{ background: #334155; }}"
                f"QPushButton:checked {{ background: {col}; border-bottom: 4px solid {col}; }}")
            b.clicked.connect(lambda _=False, s=slot: self.select_slot(s))
            self.cat_group.addButton(b)
            self.cat_row.addWidget(b)
            self.cat_buttons[slot] = b
        lay.addLayout(self.cat_row)

        # filters
        fr = QHBoxLayout()
        fr.addWidget(QLabel("Pack:"))
        self.cmb_pack = QComboBox()
        self.cmb_pack.setMinimumWidth(180)
        self.cmb_pack.currentIndexChanged.connect(self.apply_filters)
        fr.addWidget(self.cmb_pack)
        fr.addWidget(QLabel("Type:"))
        self.cmb_kind = QComboBox()
        for label, _ in KIND_FILTERS:
            self.cmb_kind.addItem(label)
        self.cmb_kind.currentIndexChanged.connect(self.apply_filters)
        fr.addWidget(self.cmb_kind)
        fr.addWidget(QLabel("Search:"))
        self.search = QLineEdit()
        self.search.setPlaceholderText("file or pack name…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.apply_filters)
        fr.addWidget(self.search, 1)
        fr.addWidget(QLabel("Size:"))
        self.cmb_size = QComboBox()
        for label, _ in THUMB_SIZES:
            self.cmb_size.addItem(label)
        self.cmb_size.setCurrentIndex(1)
        self.cmb_size.currentIndexChanged.connect(self._size_changed)
        fr.addWidget(self.cmb_size)
        lay.addLayout(fr)

        # grid
        self.grid = QListWidget()
        self.grid.setViewMode(QListView.IconMode)
        self.grid.setResizeMode(QListView.Adjust)
        self.grid.setMovement(QListView.Static)
        self.grid.setWrapping(True)
        self.grid.setWordWrap(True)
        self.grid.setUniformItemSizes(True)
        self.grid.setSpacing(4)
        self.grid.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.grid.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.grid.setFocusPolicy(Qt.NoFocus)
        self.resize_timer = QTimer(self, singleShot=True, interval=80)
        self.resize_timer.timeout.connect(self._relayout)
        self.grid.viewport().installEventFilter(self)        # re-fit the page size whenever the grid resizes
        self.grid.itemDoubleClicked.connect(self._open_full)
        self.grid.itemSelectionChanged.connect(self._selection_changed)
        lay.addWidget(self.grid, 1)

        # footer
        ft = QHBoxLayout()
        self.b_prev, self.b_next = QPushButton("◀  PREV"), QPushButton("NEXT  ▶")
        for b, c in ((self.b_prev, "#3b82f6"), (self.b_next, "#3b82f6")):
            b.setStyleSheet(f"QPushButton{{background:{c}}} QPushButton:disabled{{background:#94a3b8}}")
            b.setFocusPolicy(Qt.NoFocus)
        self.b_prev.clicked.connect(lambda: self.go(self.page - 1))
        self.b_next.clicked.connect(lambda: self.go(self.page + 1))
        self.lbl_page = QLabel("")
        self.lbl_page.setMinimumWidth(220)
        self.lbl_page.setAlignment(Qt.AlignCenter)
        self.lbl_info = QLabel("Click a texture to select it, double-click to view full size.")
        self.b_3d = QPushButton("SHOW IN 3D PREVIEW")
        self.b_3d.setStyleSheet("QPushButton{background:#7c3aed} QPushButton:disabled{background:#94a3b8}")
        self.b_3d.setFocusPolicy(Qt.NoFocus)
        self.b_3d.setEnabled(False)
        self.b_3d.clicked.connect(self._emit_3d)
        ft.addWidget(self.lbl_info, 1)
        ft.addWidget(self.b_prev)
        ft.addWidget(self.lbl_page)
        ft.addWidget(self.b_next)
        ft.addWidget(self.b_3d)
        lay.addLayout(ft)

        self.select_slot(self.slot)

    # ---- data -------------------------------------------------------------------------
    def select_slot(self, slot):
        self.slot = slot
        self.cat_buttons[slot].setChecked(True)
        self.entries = self.lib.all_textures(slot)          # rescanned each time -> new folders show up
        for b_slot, b in self.cat_buttons.items():
            if b_slot == slot:
                b.setText(f"{slot.replace('_', ' ')}  ({len(self.entries)})")
            else:
                b.setText(b_slot.replace("_", " "))
        self.cmb_pack.blockSignals(True)
        self.cmb_pack.clear()
        self.cmb_pack.addItem("All packs")
        seen = []
        for e in self.entries:
            if e.pack not in seen:
                seen.append(e.pack)
        self.cmb_pack.addItems(seen)
        self.cmb_pack.blockSignals(False)
        self.apply_filters()

    def apply_filters(self, *_):
        pack = None if self.cmb_pack.currentIndex() <= 0 else self.cmb_pack.currentText()
        kind = KIND_FILTERS[self.cmb_kind.currentIndex()][1]
        q = self.search.text().strip().lower()
        self.filtered = [e for e in self.entries
                         if (pack is None or e.pack == pack) and (kind is None or e.kind == kind)
                         and (not q or q in e.path.name.lower() or q in e.pack.lower())]
        self.page = 0
        self._recalc_page_size()
        self.show_page()

    # ---- paging -----------------------------------------------------------------------
    def _cell(self):
        return QSize(self.thumb + 16, self.thumb + 54)

    def _recalc_page_size(self):
        cell, vp = self._cell(), self.grid.viewport().size()
        cols = max(1, (vp.width() - 8) // (cell.width() + 4))
        rows = max(1, (vp.height() - 8) // (cell.height() + 4))
        self.page_size = cols * rows

    def _size_changed(self, i):
        self.thumb = THUMB_SIZES[i][1]
        self._recalc_page_size()
        first = self.page * self.page_size
        self.page = first // self.page_size
        self.show_page()

    def eventFilter(self, obj, ev):
        if obj is self.grid.viewport() and ev.type() == QEvent.Resize:
            self.resize_timer.start()
        return super().eventFilter(obj, ev)

    def _relayout(self):
        old = self.page_size
        self._recalc_page_size()
        if self.page_size != old:
            first = self.page * old                    # keep the first visible texture on screen
            self.page = first // self.page_size
            self.show_page()

    def go(self, page):
        pages = max(1, -(-len(self.filtered) // self.page_size))
        self.page = max(0, min(pages - 1, page))
        self.show_page()

    def keyPressEvent(self, e):
        k = e.key()
        if k in (Qt.Key_Right, Qt.Key_PageDown):
            self.go(self.page + 1)
        elif k in (Qt.Key_Left, Qt.Key_PageUp):
            self.go(self.page - 1)
        else:
            super().keyPressEvent(e)

    def show_page(self):
        self.gen += 1
        self.grid.clear()
        self.items.clear()
        pages = max(1, -(-len(self.filtered) // self.page_size))
        self.page = min(self.page, pages - 1)
        start = self.page * self.page_size
        chunk = self.filtered[start:start + self.page_size]
        self.grid.setIconSize(QSize(self.thumb, self.thumb))
        self.grid.setGridSize(self._cell())
        blank = QPixmap(self.thumb, self.thumb)
        blank.fill(Qt.transparent)
        if len(self.cache) > 800:
            self.cache.clear()
        for e in chunk:
            it = QListWidgetItem(QIcon(blank), f"{e.pack}\n{e.path.name}")
            it.setData(Qt.UserRole, e)
            it.setToolTip(str(e.path))
            it.setSizeHint(self._cell())
            self.grid.addItem(it)
            self.items[str(e.path)] = it
            hit = self.cache.get((str(e.path), self.thumb))
            if hit:
                it.setIcon(QIcon(hit[0]))
                it.setToolTip(f"{e.path}\n{hit[1]} × {hit[2]}")
            else:
                self.pool.start(_ThumbJob(self.gen, str(e.path), self.thumb, self.sig))
        self.lbl_page.setText(f"Page {self.page + 1} / {pages}   ({len(self.filtered)} textures)"
                              if self.filtered else "No textures match")
        self.b_prev.setEnabled(self.page > 0)
        self.b_next.setEnabled(self.page < pages - 1)
        self._selection_changed()

    def _thumb_ready(self, gen, path, img, w, h):
        if img.isNull():
            return
        pm = QPixmap.fromImage(img)
        self.cache[(path, self.thumb)] = (pm, w, h)
        it = self.items.get(path)
        if it is not None and gen == self.gen:
            it.setIcon(QIcon(pm))
            it.setToolTip(f"{path}\n{w} × {h}")

    # ---- selection --------------------------------------------------------------------
    def _selected(self):
        it = self.grid.currentItem()
        return it.data(Qt.UserRole) if it and it.isSelected() else None

    def _selection_changed(self):
        e = self._selected()
        if e is None:
            self.lbl_info.setText("Click a texture to select it, double-click to view full size.")
            self.b_3d.setEnabled(False)
            return
        extra = f"   (variant {e.index})" if e.index is not None else ""
        self.lbl_info.setText(f"{e.pack}  ›  {e.path.name}{extra}")
        self.b_3d.setEnabled(e.index is not None and e.kind != "other" and e.pack in self.lib.packs(self.slot))

    def _open_full(self, item):
        e = item.data(Qt.UserRole)
        ImageViewer(e.path, self).exec()

    def _emit_3d(self):
        e = self._selected()
        if e is not None and e.index is not None:
            self.show_in_3d.emit(e.slot, e.pack, e.index)
