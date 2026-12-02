"""Texture browser window: every image in the library, by category (and bike part), in a paged grid.
Click a texture to pick it for its category, choose the variant number it should be saved as, then build the
picks into a new pack."""
from __future__ import annotations

import re
from collections import Counter

from PySide6.QtCore import QEvent, QObject, QRunnable, QSize, Qt, QThreadPool, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QIcon, QImage, QImageReader, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QButtonGroup, QCheckBox, QComboBox, QDialog, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QListView, QListWidget, QListWidgetItem,
                               QMenu, QMessageBox, QPushButton, QScrollArea, QSpinBox, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

import switcher_core as core

KIND_FILTERS = [("All types", None), ("Diffuse (D)", "D"), ("Metallic/Smooth (MS)", "MS"),
                ("Normal (N)", "N"), ("Icons", "icon"), ("Other", "other")]
THUMB_SIZES = [("Small", 96), ("Medium", 144), ("Large", 208)]
PICK_BG = QColor(34, 197, 94, 110)
BAD_NAME = re.compile(r'[\\/:*?"<>|]')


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
        sc = QScrollArea()
        sc.setWidget(lab)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(f"{path}   ({pm.width()} × {pm.height()})"))
        lay.addWidget(sc)
        self.resize(min(1100, pm.width() + 40 if pm.width() else 600),
                    min(900, pm.height() + 90 if pm.height() else 400))


class TextureBrowser(QDialog):
    show_in_3d = Signal(str, str, int)             # slot, pack, variant index
    preview_build = Signal(object)                 # {slot: {texture key: Path}}
    pack_built = Signal(str, list, bool, bool)     # name, slots written, equip now, save loadout

    def __init__(self, lib: core.Library, parent=None, start_slot: str | None = None):
        super().__init__(parent)
        self.setWindowTitle("Texture Browser")
        self.resize(1560, 900)
        self.lib = lib
        self.slot = start_slot if start_slot in lib.slots else lib.slots[0]
        self.sub: str | None = None                # selected bike part (None = all)
        self.entries: list[core.TexEntry] = []
        self.filtered: list[core.TexEntry] = []
        self.sel: dict[tuple, core.BuildSel] = {}  # (slot, part) -> pick; ONE per category / bike part
        self.page, self.page_size, self.thumb, self.gen = 0, 20, 144, 0
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(4)
        self.sig = _Signals()
        self.sig.done.connect(self._thumb_ready)
        self.cache: dict[tuple, tuple] = {}
        self.items: dict[str, QListWidgetItem] = {}

        root = QVBoxLayout(self)

        # --- category buttons ---------------------------------------------------------
        self.cat_row = QHBoxLayout()
        self.cat_buttons: dict[str, QPushButton] = {}
        cat_group = QButtonGroup(self)
        for slot in lib.slots:
            b = QPushButton(slot.replace("_", " "))
            b.setCheckable(True)
            b.setFocusPolicy(Qt.NoFocus)
            col = core.slot_color(slot)
            b.setStyleSheet(
                f"QPushButton {{ background: #1e293b; color: white; font-weight: 700; padding: 9px 14px; "
                f"border: none; border-bottom: 4px solid {col}; }}"
                f"QPushButton:hover {{ background: #334155; }}"
                f"QPushButton:checked {{ background: {col}; }}")
            b.clicked.connect(lambda _=False, s=slot: self.select_slot(s))
            cat_group.addButton(b)
            self.cat_row.addWidget(b)
            self.cat_buttons[slot] = b
        root.addLayout(self.cat_row)

        # --- sub-category bar (Bike: frame / gear / handlebar / wheels) --------------------
        self.sub_bar = QWidget()
        self.sub_lay = QHBoxLayout(self.sub_bar)
        self.sub_lay.setContentsMargins(0, 0, 0, 0)
        self.sub_buttons: dict[str, QPushButton] = {}
        self.sub_group = QButtonGroup(self)
        root.addWidget(self.sub_bar)

        # --- filters --------------------------------------------------------------------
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
        root.addLayout(fr)

        # --- body: grid (left) + build panel (right) ----------------------------------------
        body = QHBoxLayout()
        left = QVBoxLayout()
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
        self.grid.viewport().installEventFilter(self)
        self.grid.itemClicked.connect(self._item_clicked)
        self.grid.setContextMenuPolicy(Qt.CustomContextMenu)
        self.grid.customContextMenuRequested.connect(self._grid_menu)
        self.grid.itemSelectionChanged.connect(self._selection_changed)
        left.addWidget(self.grid, 1)

        ft = QHBoxLayout()
        self.b_prev, self.b_next = QPushButton("◀  PREV"), QPushButton("NEXT  ▶")
        for b in (self.b_prev, self.b_next):
            b.setStyleSheet("QPushButton{background:#3b82f6} QPushButton:disabled{background:#94a3b8}")
            b.setFocusPolicy(Qt.NoFocus)
        self.b_prev.clicked.connect(lambda: self.go(self.page - 1))
        self.b_next.clicked.connect(lambda: self.go(self.page + 1))
        self.lbl_page = QLabel("")
        self.lbl_page.setMinimumWidth(220)
        self.lbl_page.setAlignment(Qt.AlignCenter)
        self.lbl_info = QLabel("")
        self.b_3d = QPushButton("SHOW PACK IN 3D")
        self.b_3d.setStyleSheet("QPushButton{background:#7c3aed} QPushButton:disabled{background:#94a3b8}")
        self.b_3d.setFocusPolicy(Qt.NoFocus)
        self.b_3d.setEnabled(False)
        self.b_3d.clicked.connect(self._emit_3d)
        ft.addWidget(self.lbl_info, 1)
        ft.addWidget(self.b_prev)
        ft.addWidget(self.lbl_page)
        ft.addWidget(self.b_next)
        ft.addWidget(self.b_3d)
        left.addLayout(ft)
        body.addLayout(left, 1)
        body.addWidget(self._build_panel())
        root.addLayout(body, 1)

        self.select_slot(self.slot)

    # ------------------------------------------------------------------ build panel
    def _build_panel(self):
        p = QWidget()
        p.setFixedWidth(430)
        v = QVBoxLayout(p)
        v.setContentsMargins(8, 0, 0, 0)
        t = QLabel("BUILD A NEW PACK")
        t.setStyleSheet("font-weight:800; font-size:12pt;")
        v.addWidget(t)
        h = QLabel("Click a texture to pick it for its category (click it again to un-pick). One pick per "
                   "category / bike part - the whole set (D, MS, N, icon) comes with it. Set the variant "
                   "number each pick will be saved as.")
        h.setWordWrap(True)
        v.addWidget(h)
        self.tbl = QTableWidget(0, 4)
        self.tbl.setHorizontalHeaderLabels(["Category", "Picked", "Save as #", ""])
        hh = self.tbl.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tbl.setSelectionMode(QAbstractItemView.NoSelection)
        self.tbl.setFocusPolicy(Qt.NoFocus)
        v.addWidget(self.tbl, 1)
        row = QHBoxLayout()
        self.lbl_count = QLabel("Nothing picked yet.")
        b_clear = QPushButton("CLEAR ALL")
        b_clear.setStyleSheet("QPushButton{background:#64748b;padding:4px 10px}")
        b_clear.setFocusPolicy(Qt.NoFocus)
        b_clear.clicked.connect(self._clear_all)
        row.addWidget(self.lbl_count, 1)
        row.addWidget(b_clear)
        v.addLayout(row)

        v.addWidget(QLabel("New pack name:"))
        self.ed_name = QLineEdit()
        self.ed_name.setPlaceholderText("e.g. My Custom DH")
        v.addWidget(self.ed_name)
        self.chk_equip = QCheckBox("Equip the new pack(s) after building")
        self.chk_loadout = QCheckBox("Also save a loadout with this name")
        for c in (self.chk_equip, self.chk_loadout):
            c.setFocusPolicy(Qt.NoFocus)
            v.addWidget(c)
        self.b_preview = QPushButton("PREVIEW BUILD IN 3D")
        self.b_preview.setStyleSheet("QPushButton{background:#7c3aed} QPushButton:disabled{background:#94a3b8}")
        self.b_build = QPushButton("BUILD PACK")
        self.b_build.setStyleSheet("QPushButton{background:#059669} QPushButton:disabled{background:#94a3b8}")
        for b in (self.b_preview, self.b_build):
            b.setFocusPolicy(Qt.NoFocus)
        self.b_preview.clicked.connect(self._emit_preview)
        self.b_build.clicked.connect(self._do_build)
        v.addWidget(self.b_preview)
        v.addWidget(self.b_build)
        self._refresh_build()
        return p

    def _order_key(self, k):
        slot, part = k
        si = self.lib.slots.index(slot) if slot in self.lib.slots else 99
        pi = core.BIKE_PARTS.index(part) if part in core.BIKE_PARTS else 0
        return si, pi

    def _refresh_build(self):
        keys = sorted(self.sel, key=self._order_key)
        self.tbl.setRowCount(len(keys))
        for r, k in enumerate(keys):
            s = self.sel[k]
            cat = QTableWidgetItem(s.slot.replace("_", " ") + (f" › {s.part}" if s.part else ""))
            cat.setForeground(QBrush(QColor(core.slot_color(s.slot))))
            src = QTableWidgetItem(f"{s.pack}  •  #{s.index}")
            src.setToolTip("\n".join(str(f.path) for f in s.files))
            self.tbl.setItem(r, 0, cat)
            self.tbl.setItem(r, 1, src)
            spin = QSpinBox()
            spin.setRange(0, 99)
            spin.setValue(s.target)
            spin.setFocusPolicy(Qt.ClickFocus)
            spin.valueChanged.connect(lambda v, key=k: self._target_changed(key, v))
            self.tbl.setCellWidget(r, 2, spin)
            x = QPushButton("✕")
            x.setStyleSheet("QPushButton{background:#dc2626;padding:2px 8px}")
            x.setFocusPolicy(Qt.NoFocus)
            x.clicked.connect(lambda _=False, key=k: QTimer.singleShot(0, lambda: self._remove(key)))
            self.tbl.setCellWidget(r, 3, x)
        n = len(keys)
        self.lbl_count.setText(f"{n} pick{'s' if n != 1 else ''}" if n else "Nothing picked yet.")
        self.b_build.setEnabled(n > 0)
        self.b_preview.setEnabled(n > 0)

    def sel_slots(self):
        return {k[0] for k in self.sel}

    def _target_changed(self, key, value):
        if key in self.sel:
            self.sel[key].target = value
            self._refresh_marks()

    def _remove(self, key):
        self.sel.pop(key, None)
        self._after_pick_change()

    def _clear_all(self):
        self.sel.clear()
        self._after_pick_change()

    def _after_pick_change(self):
        self._refresh_build()
        self._refresh_marks()
        self._update_labels()

    # ------------------------------------------------------------------ picking
    def _is_picked(self, e: core.TexEntry):
        s = self.sel.get((e.slot, e.part))
        return s if (s and core.is_pickable(e) and s.pack == e.pack and s.index == e.index) else None

    def _mark(self, it: QListWidgetItem, e: core.TexEntry):
        s = self._is_picked(e)
        it.setText(f"{'✔ → #' + str(s.target) + ' · ' if s else ''}{e.pack}\n{e.path.name}")
        it.setBackground(QBrush(PICK_BG) if s else QBrush())

    def _refresh_marks(self):
        for it in self.items.values():
            self._mark(it, it.data(Qt.UserRole))

    def _item_clicked(self, item):
        e = item.data(Qt.UserRole)
        if not core.is_pickable(e):
            self.lbl_info.setText("Can't pick that file - its name needs to look like 3_3_D.png "
                                  "(or 3_frame_3_D.png for bikes).")
            return
        key = (e.slot, e.part)
        cur = self.sel.get(key)
        if cur and cur.pack == e.pack and cur.index == e.index:
            del self.sel[key]
        else:
            target = e.index
            if e.slot == "Bike":                        # keep the 4 bike parts together on one variant
                others = [s.target for k, s in self.sel.items() if k[0] == "Bike"]
                if others:
                    target = others[0]
            self.sel[key] = core.BuildSel(e.slot, e.part, e.pack, e.index,
                                          core.texture_set(self.entries, e), target)
            rival = core.rival_of(e.slot)              # Jersey Long/Short and Pants/Shorts: last pick wins
            if rival and (rival, "") in self.sel:
                del self.sel[(rival, "")]
                self.lbl_info.setText(f"{e.slot.replace('_', ' ')} replaces your {rival.replace('_', ' ')} pick "
                                      f"(only one of the two can be worn).")
        self._after_pick_change()

    def _update_labels(self):
        picks = Counter(k[0] for k in self.sel)
        for s, b in self.cat_buttons.items():
            txt = s.replace("_", " ")
            if s == self.slot:
                txt += f"  ({len(self.entries)})"
            if picks[s]:
                txt += f"  ✔{picks[s]}"
            b.setText(txt)
        for part, b in self.sub_buttons.items():
            n = sum(1 for e in self.entries if not part or e.part == part)
            label = "All parts" if not part else part.title()
            mark = "  ✔" if part and (self.slot, part) in self.sel else ""
            b.setText(f"{label}  ({n}){mark}")

    # ------------------------------------------------------------------ actions
    def _emit_preview(self):
        mapping: dict = {}
        for (slot, part), s in self.sel.items():
            d = next((f.path for f in s.files if f.kind == "D"), None)
            if d is None:
                continue
            mapping.setdefault(slot, {})[part if slot == "Bike" else "D"] = d
        if mapping:
            self.preview_build.emit(mapping)

    def _do_build(self):
        name = self.ed_name.text().strip()
        if not name or BAD_NAME.search(name) or name.lower() == core.ORIGINAL.lower() or name.startswith("."):
            QMessageBox.warning(self, "Pack name", "Enter a pack name (no \\ / : * ? \" < > |, and not 'Original').")
            return
        for slot in list(self.sel_slots()):             # safety net: never build both of a pair
            r = core.rival_of(slot)
            if r and r in self.sel_slots():
                QMessageBox.warning(self, "Pick conflict", f"{slot} and {r} can't both be picked.")
                return
        sels = list(self.sel.values())
        slots = sorted({s.slot for s in sels}, key=lambda s: self.lib.slots.index(s) if s in self.lib.slots else 99)
        exists = [s for s in slots if (self.lib.slot_lib_dir(s) and (self.lib.slot_lib_dir(s) / name).exists())]
        if exists and QMessageBox.question(
                self, "Pack exists",
                f"'{name}' already exists in: {', '.join(exists)}.\n\nMerge into it (files with the same name "
                f"are overwritten)?") != QMessageBox.Yes:
            return
        try:
            written = self.lib.build_pack(name, sels)
        except Exception as e:
            QMessageBox.critical(self, "Build failed", str(e))
            return
        lines = [f"{slot}: {len(files)} files  →  {files[0].parent}" for slot, files in written.items()]
        QMessageBox.information(self, "Pack built", "\n".join(lines))
        self.pack_built.emit(name, list(written), self.chk_equip.isChecked(), self.chk_loadout.isChecked())

    # ------------------------------------------------------------------ data
    def select_slot(self, slot, keep=False):
        old_page = self.page
        old_pack = self.cmb_pack.currentText() if keep else ""
        old_sub = self.sub if keep and slot == self.slot else None
        self.slot = slot
        self.cat_buttons[slot].setChecked(True)
        self.entries = self.lib.all_textures(slot)          # rescanned every time -> new folders show up
        self._build_sub_bar(old_sub)
        self.cmb_pack.blockSignals(True)
        self.cmb_pack.clear()
        self.cmb_pack.addItem("All packs")
        seen = []
        for e in self.entries:
            if e.pack not in seen:
                seen.append(e.pack)
        self.cmb_pack.addItems(seen)
        if old_pack in seen:
            self.cmb_pack.setCurrentText(old_pack)
        self.cmb_pack.blockSignals(False)
        self.apply_filters()
        if keep:
            self.go(old_page)

    def rescan(self):
        self.select_slot(self.slot, keep=True)

    def _build_sub_bar(self, keep_sub):
        while self.sub_lay.count():
            w = self.sub_lay.takeAt(0).widget()
            if w:
                self.sub_group.removeButton(w)
                w.deleteLater()
        self.sub_buttons = {}
        subs = core.SUBCATS.get(self.slot)
        self.sub = None
        if not subs:
            self.sub_bar.setVisible(False)
            self._update_labels()
            return
        parts = [""] + list(subs)
        if any(e.part == "other" for e in self.entries):
            parts.append("other")
        self.sub = keep_sub if keep_sub in parts else None
        col = core.slot_color(self.slot)
        for part in parts:
            b = QPushButton()
            b.setCheckable(True)
            b.setFocusPolicy(Qt.NoFocus)
            b.setStyleSheet(
                f"QPushButton {{ background: #334155; color: white; font-weight: 700; padding: 6px 16px; "
                f"border: none; border-bottom: 3px solid {col}; }}"
                f"QPushButton:hover {{ background: #475569; }} QPushButton:checked {{ background: {col}; }}")
            b.clicked.connect(lambda _=False, p=part: self._select_sub(p))
            self.sub_group.addButton(b)
            self.sub_lay.addWidget(b)
            self.sub_buttons[part] = b
        self.sub_lay.addStretch(1)
        self.sub_buttons[self.sub or ""].setChecked(True)
        self.sub_bar.setVisible(True)
        self._update_labels()

    def _select_sub(self, part):
        self.sub = part or None
        self.apply_filters()

    def apply_filters(self, *_):
        pack = None if self.cmb_pack.currentIndex() <= 0 else self.cmb_pack.currentText()
        kind = KIND_FILTERS[self.cmb_kind.currentIndex()][1]
        q = self.search.text().strip().lower()
        self.filtered = [e for e in self.entries
                         if (pack is None or e.pack == pack) and (kind is None or e.kind == kind)
                         and (self.sub is None or e.part == self.sub)
                         and (not q or q in e.path.name.lower() or q in e.pack.lower())]
        self.page = 0
        self._recalc_page_size()
        self.show_page()
        self._update_labels()

    # ------------------------------------------------------------------ paging
    def _cell(self):
        return QSize(self.thumb + 16, self.thumb + 54)

    def _recalc_page_size(self):
        cell, vp = self._cell(), self.grid.viewport().size()
        cols = max(1, (vp.width() - 8) // (cell.width() + 4))
        rows = max(1, (vp.height() - 8) // (cell.height() + 4))
        self.page_size = cols * rows

    def _size_changed(self, i):
        old = self.page_size
        first = self.page * old
        self.thumb = THUMB_SIZES[i][1]
        self._recalc_page_size()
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
            first = self.page * old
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
            it = QListWidgetItem(QIcon(blank), "")
            it.setData(Qt.UserRole, e)
            it.setToolTip(str(e.path))
            it.setSizeHint(self._cell())
            self._mark(it, e)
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

    # ------------------------------------------------------------------ selection / misc
    def _selected(self):
        it = self.grid.currentItem()
        return it.data(Qt.UserRole) if it and it.isSelected() else None

    def _selection_changed(self):
        e = self._selected()
        if e is None:
            self.lbl_info.setText("Click = pick for the new pack  •  right-click = view full size")
            self.b_3d.setEnabled(False)
            return
        part = f" ({e.part})" if e.part else ""
        extra = f"   variant {e.index}" if e.index is not None else ""
        self.lbl_info.setText(f"{e.pack}  ›  {e.path.name}{part}{extra}")
        self.b_3d.setEnabled(e.index is not None and e.kind != "other" and e.pack in self.lib.packs(self.slot))

    def _grid_menu(self, pos):
        it = self.grid.itemAt(pos)
        if it is None:
            return
        e = it.data(Qt.UserRole)
        m = QMenu(self)
        a_full = m.addAction("View full size")
        a_3d = None
        if e.index is not None and e.kind != "other" and e.pack in self.lib.packs(self.slot):
            a_3d = m.addAction(f"Show '{e.pack}' variant {e.index} in 3D preview")
        chosen = m.exec(self.grid.mapToGlobal(pos))
        if chosen is a_full:
            ImageViewer(e.path, self).exec()
        elif a_3d is not None and chosen is a_3d:
            self.show_in_3d.emit(e.slot, e.pack, e.index)

    def _emit_3d(self):
        e = self._selected()
        if e is not None and e.index is not None:
            self.show_in_3d.emit(e.slot, e.pack, e.index)
