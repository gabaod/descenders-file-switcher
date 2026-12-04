"""Descenders Simple File Switcher (Python / PySide6 edition) with live 3D pack preview."""
from __future__ import annotations

import sys
import time
from pathlib import Path

import bootstrap

bootstrap.ensure_requirements()          # installs anything from requirements.txt that is missing

from PySide6.QtCore import QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QIcon, QPixmap, QSurfaceFormat
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFileDialog,
                               QFormLayout, QFrame, QGridLayout, QGroupBox, QHBoxLayout, QHeaderView,
                               QInputDialog, QLabel, QLineEdit, QListView, QListWidget, QListWidgetItem,
                               QMainWindow, QMenu, QMessageBox, QPlainTextEdit, QPushButton, QSplitter,
                               QStackedWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

import switcher_core as core
import texture_browser
from switcher_core import ORIGINAL, Config, Library, slot_color

try:
    import viewer3d
    VIEWER_ERROR = ""
except Exception as _e:                      # PyOpenGL / numpy missing
    viewer3d = None
    VIEWER_ERROR = str(_e)

NAVY = "#1e293b"


def style_sheet(dark: bool) -> str:
    bg, fg, panel, border = ("#0f172a", "#e2e8f0", "#1e293b", "#334155") if dark else \
                            ("#f0f2f7", "#0f172a", "#ffffff", "#94a3b8")
    return f"""
    QMainWindow, QDialog, QWidget#root {{ background: {bg}; }}
    QWidget {{ color: {fg}; font-family: 'Segoe UI'; font-size: 10pt; }}
    QGroupBox {{ font-weight: 600; border: 1px solid {border}; margin-top: 10px; padding-top: 8px; }}
    QGroupBox::title {{ subcontrol-origin: margin; left: 8px; padding: 0 3px; }}
    QListWidget, QPlainTextEdit, QLineEdit, QDoubleSpinBox, QSpinBox, QComboBox, QTableWidget {{
        background: {panel}; border: 1px solid {border}; }}
    QHeaderView::section {{ background: {NAVY}; color: white; font-weight: 700; padding: 4px; border: none; }}
    QListWidget::item:selected {{ background: {'#334155' if dark else '#dbeafe'}; }}
    QLabel#colHeader {{ background: {NAVY}; color: white; font-weight: 700; padding: 6px; }}
    QLabel#status {{ background: {'#4d3b00' if dark else '#fef3c7'}; padding: 8px; }}
    QPushButton {{ color: white; font-weight: 700; padding: 8px 14px; border: none; }}
    QPushButton:disabled {{ background: #94a3b8; }}
    """


def btn(text, color):
    b = QPushButton(text)
    b.setStyleSheet(f"QPushButton {{ background: {color}; }} QPushButton:hover {{ background: {color}cc; }}")
    b.setFocusPolicy(Qt.NoFocus)
    b.setCursor(Qt.PointingHandCursor)
    return b


# ------------------------------------------------------------------------------ dialogs
class ExportWorker(QThread):
    line = Signal(str)
    finished_all = Signal(bool)

    def __init__(self, exe, blends, out_dir):
        super().__init__()
        self.exe, self.blends, self.out_dir = exe, blends, out_dir

    def run(self):
        ok = True
        for b in self.blends:
            self.line.emit(f"--- Exporting {Path(b).name}")
            code = 1
            try:
                for item in core.run_blender_export(self.exe, Path(b), self.out_dir):
                    if isinstance(item, int):
                        code = item
                    elif item.startswith(("[export]", "EXPORT_OK", "Error", "Traceback")) or "rror" in item:
                        self.line.emit(item)
            except Exception as e:
                self.line.emit(f"Could not run Blender: {e}")
            ok &= (code == 0)
        self.finished_all.emit(ok)


class SettingsDialog(QDialog):
    models_changed = Signal()

    def __init__(self, cfg: Config, models_dir: Path, slots: list, parent=None):
        super().__init__(parent)
        self.cfg, self.models_dir = cfg, models_dir
        self.setWindowTitle("Settings")
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        title = QLabel("SETTINGS")
        title.setFont(QFont("Segoe UI", 16, QFont.Bold))
        title.setAlignment(Qt.AlignCenter)
        lay.addWidget(title)

        hk = QGroupBox("Hotkeys")
        form = QFormLayout(hk)
        self.hot = {}
        for name in list(slots) + [core.LOADOUT_HOTKEY_KEY]:
            e = QLineEdit(cfg["hotkeys"].get(name, ""))
            e.setMaxLength(1)
            e.setFixedWidth(48)
            e.setAlignment(Qt.AlignCenter)
            self.hot[name] = e
            form.addRow(f"{name}:", e)
        lay.addWidget(hk)

        cs = QGroupBox("Custom Slot Configuration")
        f2 = QFormLayout(cs)
        self.folder = QLineEdit(cfg["custom_slot"]["folder_name"])
        f2.addRow("Library Folder Name:", self.folder)
        row = QHBoxLayout()
        self.target = QLineEdit(cfg["custom_slot"]["target"])
        b1, b2 = QPushButton("Folder…"), QPushButton("File…")
        for b in (b1, b2):
            b.setStyleSheet("QPushButton{background:#64748b;padding:4px 10px}")
        b1.clicked.connect(lambda: self._pick(True))
        b2.clicked.connect(lambda: self._pick(False))
        row.addWidget(self.target, 1)
        row.addWidget(b1)
        row.addWidget(b2)
        f2.addRow("Target (File or Folder):", row)
        lay.addWidget(cs)

        paths = QGroupBox("Game folder and 3D models")
        f3 = QFormLayout(paths)
        self.root = QLineEdit(cfg["root_dir"])
        self.root.setPlaceholderText("Blank = folder this app is in")
        r1 = QHBoxLayout()
        bb = QPushButton("Browse")
        bb.setStyleSheet("QPushButton{background:#64748b;padding:4px 10px}")
        bb.clicked.connect(lambda: self._pick_into(self.root, True))
        r1.addWidget(self.root, 1)
        r1.addWidget(bb)
        f3.addRow("Game root:", r1)
        self.blender = QLineEdit(cfg["blender_exe"] or core.guess_blender_exe())
        r2 = QHBoxLayout()
        bb2 = QPushButton("Browse")
        bb2.setStyleSheet("QPushButton{background:#64748b;padding:4px 10px}")
        bb2.clicked.connect(lambda: self._pick_into(self.blender, False, "Blender (blender.exe)"))
        r2.addWidget(self.blender, 1)
        r2.addWidget(bb2)
        f3.addRow("Blender:", r2)
        self.imp = btn("IMPORT .BLEND MODELS…", "#7c3aed")
        self.imp.clicked.connect(self.import_blends)
        f3.addRow(self.imp)
        self.out = QPlainTextEdit()
        self.out.setReadOnly(True)
        self.out.setFixedHeight(90)
        self.out.setFocusPolicy(Qt.NoFocus)
        f3.addRow(self.out)
        lay.addWidget(paths)

        self.hotkeys_on = QCheckBox("Enable hotkey commands (Keyboard mode)")
        self.hotkeys_on.setChecked(cfg["enable_hotkeys"])
        self.dark = QCheckBox("Enable Dark Mode")
        self.dark.setChecked(cfg["dark_mode"])
        lay.addWidget(self.hotkeys_on)
        lay.addWidget(self.dark)
        save = btn("SAVE SETTINGS", "#10b981")
        save.clicked.connect(self.save)
        lay.addWidget(save, alignment=Qt.AlignCenter)

    def _pick(self, folder):
        self._pick_into(self.target, folder)

    def _pick_into(self, edit, folder, title="Select"):
        if folder:
            p = QFileDialog.getExistingDirectory(self, title)
        else:
            p, _ = QFileDialog.getOpenFileName(self, title)
        if p:
            edit.setText(p)

    def import_blends(self):
        exe = self.blender.text().strip()
        if not exe or not Path(exe).exists():
            QMessageBox.warning(self, "Blender", "Set the path to blender.exe first.")
            return
        files, _ = QFileDialog.getOpenFileNames(self, "Pick the .blend files (bike(s) + character)", "",
                                                "Blender files (*.blend)")
        if not files:
            return
        self.cfg["blender_exe"] = exe
        self.cfg.save()
        self.models_dir.mkdir(parents=True, exist_ok=True)
        self.imp.setEnabled(False)
        self.out.clear()
        self.worker = ExportWorker(exe, files, self.models_dir)
        self.worker.line.connect(self.out.appendPlainText)
        self.worker.finished_all.connect(self._done)
        self.worker.start()

    def _done(self, ok):
        self.imp.setEnabled(True)
        self.out.appendPlainText("Done." if ok else "Finished with errors - see above.")
        self.models_changed.emit()

    def save(self):
        for k, e in self.hot.items():
            self.cfg["hotkeys"][k] = (e.text() or self.cfg["hotkeys"].get(k, "")).upper()
        self.cfg["custom_slot"] = {"folder_name": self.folder.text().strip() or "custom",
                                   "target": self.target.text().strip()}
        self.cfg["root_dir"] = self.root.text().strip()
        self.cfg["blender_exe"] = self.blender.text().strip()
        self.cfg["enable_hotkeys"] = self.hotkeys_on.isChecked()
        self.cfg["dark_mode"] = self.dark.isChecked()
        self.cfg.save()
        self.accept()


class PartMapDialog(QDialog):
    """Tell the app which mesh of the character is the goggles / helmet / jersey ... (saved per model)."""
    GEAR = ["Goggles", "Helmet", "Jersey_Long", "Jersey_Short", "Pants", "Shorts"]

    def __init__(self, model, overrides: dict, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Map parts - {model.key}")
        self.resize(760, 420)
        self.model = model
        lay = QVBoxLayout(self)
        info = QLabel("Each mesh of the character model is listed below. Choose which texture slot it should "
                      "show. \"Auto\" uses the object name; choose \"None\" for body, gloves, shoes and "
                      "anything else that should stay a plain colour.")
        info.setWordWrap(True)
        lay.addWidget(info)
        self.tbl = QTableWidget(len(model.parts), 4)
        self.tbl.setHorizontalHeaderLabels(["Object", "Material", "Triangles", "Shows texture of"])
        hh = self.tbl.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        hh.setSectionResizeMode(1, QHeaderView.Stretch)
        hh.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.tbl.verticalHeader().setVisible(False)
        self.combos = []
        for r, p in enumerate(model.parts):
            for c, txt in enumerate(((p.obj or "(unknown)") + ("   [hidden in Blender]" if p.hidden else ""),
                                     p.material, str(len(p.idx) // 3))):
                it = QTableWidgetItem(txt)
                it.setFlags(Qt.ItemIsEnabled)
                self.tbl.setItem(r, c, it)
            cb = QComboBox()
            cb.addItem(f"Auto ({(p.auto[0] or 'none').replace('_', ' ')})", None)
            cb.addItem("None (plain colour)", "")
            for s in self.GEAR:
                cb.addItem(s.replace("_", " "), s)
            if p.pid in overrides:
                i = cb.findData(overrides[p.pid])
                cb.setCurrentIndex(max(i, 0))
            self.tbl.setCellWidget(r, 3, cb)
            self.combos.append((p.pid, cb))
        lay.addWidget(self.tbl, 1)
        b = btn("SAVE MAPPING", "#10b981")
        b.clicked.connect(self.accept)
        lay.addWidget(b, alignment=Qt.AlignCenter)

    def result_map(self) -> dict:
        return {pid: cb.currentData() for pid, cb in self.combos if cb.currentData() is not None}


class SaveLoadoutDialog(QDialog):
    def __init__(self, snapshot: dict, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Save Loadout")
        self.setMinimumWidth(380)
        lay = QVBoxLayout(self)
        h = QLabel("Current Equipped Items:")
        h.setFont(QFont("Segoe UI", 10, QFont.Bold))
        lay.addWidget(h)
        box = QPlainTextEdit("\n".join(f"{s}: {p}" for s, p in snapshot.items()))
        box.setReadOnly(True)
        box.setFixedHeight(160)
        lay.addWidget(box)
        h2 = QLabel("Enter a name for this loadout:")
        h2.setFont(QFont("Segoe UI", 10, QFont.Bold))
        lay.addWidget(h2)
        self.name = QLineEdit()
        lay.addWidget(self.name)
        b = btn("SAVE LOADOUT", "#2563eb")
        b.clicked.connect(self.accept)
        lay.addWidget(b, alignment=Qt.AlignCenter)


# ------------------------------------------------------------------------------ main window
class MainWindow(QMainWindow):
    def __init__(self, root: Path):
        super().__init__()
        self.setWindowTitle("Descenders Simple File Switcher")
        self.resize(1560, 940)
        self.cfg = Config(core.APP_DIR / "switcher_config.json")
        self.models_dir = core.APP_DIR / "models"
        self.root_path = Path(self.cfg["root_dir"]) if self.cfg["root_dir"] else root
        self.lib = Library(self.root_path, self.cfg, self.models_dir)
        self.slots: list[str] = list(self.lib.slots)
        self.bikes, self.chars, self.char = {}, {}, None
        self.tex_win = None
        self.active: dict[str, str | None] = {}
        self.preview: dict[str, str] = {}
        self.variant_pick: dict[tuple, int] = {}
        self.focus_slot = "Bike"
        self.pending: str | None = None
        self.pending_timer = QTimer(self, singleShot=True, interval=3000)
        self.pending_timer.timeout.connect(self._clear_pending)
        self.lists: dict[str, QListWidget] = {}
        self.headers: dict[str, QLabel] = {}
        self.setFocusPolicy(Qt.StrongFocus)
        self._build()
        self.refresh(first=True)

    # ---- UI --------------------------------------------------------------------------
    def _build(self):
        central = QWidget(objectName="root")
        self.setCentralWidget(central)
        outer = QHBoxLayout(central)
        split = QSplitter(Qt.Horizontal)
        outer.addWidget(split)

        left = QWidget()
        L = QVBoxLayout(left)
        head = QHBoxLayout()
        t = QLabel("DESCENDERS\nSimple File Switcher")
        t.setFont(QFont("Segoe UI", 20, QFont.Bold))
        head.addWidget(t)
        head.addStretch(1)
        b_ref, b_set = btn("⟳  REFRESH", "#3b82f6"), btn("⚙  SETTINGS", "#4b5563")
        b_tex = btn("▦  TEXTURES", "#7c3aed")
        b_ref.clicked.connect(lambda: self.refresh())
        b_set.clicked.connect(self.open_settings)
        b_tex.clicked.connect(self.open_textures)
        head.addWidget(b_tex)
        head.addWidget(b_ref)
        head.addWidget(b_set)
        L.addLayout(head)

        self.status = QLabel("")
        self.status.setObjectName("status")
        self.status.setMinimumHeight(34)
        L.addWidget(self.status)

        cols = QHBoxLayout()
        cols.setSpacing(3)
        vc = QVBoxLayout()
        vh = QLabel("Variant")
        vh.setToolTip("Row number for hotkeys: press a slot letter, then a number from this column "
                      "(e.g. B1 equips row 1 of the Bike column).")
        vh.setObjectName("colHeader")
        vh.setAlignment(Qt.AlignCenter)
        vc.addWidget(vh)
        self.variant_col = QListWidget()
        self.variant_col.setFocusPolicy(Qt.NoFocus)
        self.variant_col.setSelectionMode(QListWidget.NoSelection)
        self.variant_col.setFixedWidth(64)
        for i in range(10):
            it = QListWidgetItem(str(i))
            it.setTextAlignment(Qt.AlignCenter)
            it.setFlags(Qt.NoItemFlags)
            self.variant_col.addItem(it)
        vc.addWidget(self.variant_col)
        cols.addLayout(vc)
        self.cols = cols
        self.slot_cols = []
        self._build_columns()
        L.addLayout(cols, 1)

        hint = QLabel("Press a letter and number on your keyboard (e.g. B1, X2), or double-click a name to equip. "
                      "Single-click previews it in 3D.")
        hint.setAlignment(Qt.AlignCenter)
        hint.setFont(QFont("Segoe UI", 9, QFont.Bold))
        hint.setWordWrap(True)
        L.addWidget(hint)

        self.lo_box = QGroupBox()
        lo = QHBoxLayout(self.lo_box)
        self.loadouts = QListWidget()
        self.loadouts.setFocusPolicy(Qt.NoFocus)
        self.loadouts.setFixedHeight(80)
        self.loadouts.itemDoubleClicked.connect(lambda _: self.load_selected())
        self.loadouts.setContextMenuPolicy(Qt.CustomContextMenu)
        self.loadouts.customContextMenuRequested.connect(self._loadout_menu)
        lo.addWidget(self.loadouts, 1)
        bc = QVBoxLayout()
        b_load, b_save = btn("LOAD SELECTED", "#059669"), btn("SAVE CURRENT AS NEW", "#d97706")
        b_load.clicked.connect(self.load_selected)
        b_save.clicked.connect(self.save_loadout)
        bc.addWidget(b_load)
        bc.addWidget(b_save)
        lo.addLayout(bc)
        L.addWidget(self.lo_box)

        lg = QGroupBox("Log / Status History")
        lgl = QVBoxLayout(lg)
        self.logbox = QPlainTextEdit()
        self.logbox.setReadOnly(True)
        self.logbox.setFocusPolicy(Qt.NoFocus)
        self.logbox.setFont(QFont("Consolas", 9))
        self.logbox.setFixedHeight(110)
        lgl.addWidget(self.logbox)
        L.addWidget(lg)
        split.addWidget(left)

        split.addWidget(self._build_preview())
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)

    def _build_columns(self):
        """(Re)build one column per slot - called again if a new folder shows up in the library."""
        for lay in self.slot_cols:
            while lay.count():
                w = lay.takeAt(0).widget()
                if w:
                    w.deleteLater()
            self.cols.removeItem(lay)
            lay.deleteLater()
        self.slot_cols, self.lists, self.headers = [], {}, {}
        for slot in self.slots:
            c = QVBoxLayout()
            h = QLabel()
            h.setObjectName("colHeader")
            h.setAlignment(Qt.AlignCenter)
            lw = QListWidget()
            lw.setFocusPolicy(Qt.NoFocus)
            lw.setUniformItemSizes(True)
            lw.itemClicked.connect(lambda it, s=slot: self.on_click(s, it))
            lw.itemDoubleClicked.connect(lambda it, s=slot: self.on_double(s, it))
            c.addWidget(h)
            c.addWidget(lw)
            self.cols.addLayout(c, 1)
            self.slot_cols.append(c)
            self.lists[slot], self.headers[slot] = lw, h

    def _build_preview(self):
        w = QWidget()
        V = QVBoxLayout(w)
        V.setContentsMargins(6, 0, 0, 0)
        bar = QGridLayout()
        self.cmb_bike = QComboBox()
        self.cmb_bike.setFocusPolicy(Qt.NoFocus)
        self.cmb_bike.currentTextChanged.connect(self._bike_model_changed)
        self.cmb_jersey = QComboBox()
        self.cmb_jersey.addItems(["Jersey_Long", "Jersey_Short"])
        self.cmb_legs = QComboBox()
        self.cmb_legs.addItems(["Pants", "Shorts"])
        for c in (self.cmb_jersey, self.cmb_legs):
            c.setFocusPolicy(Qt.NoFocus)
            c.currentTextChanged.connect(self._viewer_options)
        self.chk_rider = QCheckBox("Rider")
        self.chk_rider.setChecked(True)
        self.chk_rider.setFocusPolicy(Qt.NoFocus)
        self.chk_rider.toggled.connect(self._viewer_options)
        self.cmb_rider = QComboBox()
        self.cmb_rider.setFocusPolicy(Qt.NoFocus)
        self.cmb_rider.currentTextChanged.connect(self._rider_model_changed)
        self.cmb_skin = QComboBox()
        self.cmb_skin.setFocusPolicy(Qt.NoFocus)
        if viewer3d is not None:
            for name, (r, g, b) in viewer3d.SKIN_TONES:
                pm = QPixmap(18, 18)
                pm.fill(QColor(int(r * 255), int(g * 255), int(b * 255)))
                self.cmb_skin.addItem(QIcon(pm), name)
            self.cmb_skin.setCurrentIndex(min(max(int(self.cfg["skin_tone"]), 0), self.cmb_skin.count() - 1))
        self.cmb_skin.currentIndexChanged.connect(self._skin_changed)
        bar.addWidget(QLabel("Skin tone:"), 2, 0)
        bar.addWidget(self.cmb_skin, 2, 1, 1, 4)
        bar.addWidget(QLabel("Rider model:"), 1, 0)
        bar.addWidget(self.cmb_rider, 1, 1, 1, 4)
        bar.addWidget(QLabel("Bike model:"), 0, 0)
        bar.addWidget(self.cmb_bike, 0, 1)
        bar.addWidget(self.chk_rider, 0, 2)
        bar.addWidget(self.cmb_jersey, 0, 3)
        bar.addWidget(self.cmb_legs, 0, 4)
        V.addLayout(bar)

        pr = QHBoxLayout()
        self.spin = []
        for lbl, lo, hi, step in (("X", -5, 5, 0.05), ("Y", -5, 5, 0.05), ("Z", -5, 5, 0.05), ("Yaw°", -360, 360, 5)):
            pr.addWidget(QLabel(lbl))
            s = QDoubleSpinBox()
            s.setRange(lo, hi)
            s.setSingleStep(step)
            s.setDecimals(2)
            s.setKeyboardTracking(False)
            s.setFocusPolicy(Qt.ClickFocus)
            s.valueChanged.connect(self._rider_changed)
            pr.addWidget(s)
            self.spin.append(s)
        rb = QPushButton("Reset view")
        rb.setStyleSheet("QPushButton{background:#64748b;padding:4px 10px}")
        rb.setFocusPolicy(Qt.NoFocus)
        rb.clicked.connect(lambda: self.viewer and self.viewer.mouseDoubleClickEvent(None))
        pr.addWidget(rb)
        mp = QPushButton("Map parts…")
        mp.setStyleSheet("QPushButton{background:#64748b;padding:4px 10px}")
        mp.setFocusPolicy(Qt.NoFocus)
        mp.setToolTip("Choose which mesh of the character is the goggles, helmet, jersey, pants...")
        mp.clicked.connect(self.open_part_map)
        pr.addWidget(mp)
        V.addLayout(pr)

        self.stack = QStackedWidget()
        self.placeholder = QLabel()
        self.placeholder.setWordWrap(True)
        self.placeholder.setAlignment(Qt.AlignCenter)
        self.stack.addWidget(self.placeholder)
        self.viewer = None
        if viewer3d is not None:
            self.viewer = viewer3d.PreviewGL()
            self.stack.addWidget(self.viewer)
        V.addWidget(self.stack, 1)

        self.prev_label = QLabel("")
        self.prev_label.setFont(QFont("Segoe UI", 10, QFont.Bold))
        V.addWidget(self.prev_label)
        self.var_list = QListWidget()
        self.var_list.setViewMode(QListView.IconMode)
        self.var_list.setFlow(QListView.LeftToRight)
        self.var_list.setWrapping(False)
        self.var_list.setMovement(QListView.Static)
        self.var_list.setIconSize(QSize(64, 64))
        self.var_list.setFixedHeight(118)
        self.var_list.setFocusPolicy(Qt.NoFocus)
        self.var_list.itemClicked.connect(self._variant_clicked)
        V.addWidget(self.var_list)
        row = QHBoxLayout()
        self.b_apply, b_eq = btn("EQUIP THIS PACK", "#059669"), btn("SHOW EQUIPPED", "#64748b")
        self.b_apply.clicked.connect(self._apply_focus)
        b_eq.clicked.connect(self._show_equipped)
        row.addWidget(self.b_apply)
        row.addWidget(b_eq)
        V.addLayout(row)
        return w

    # ---- logging / status ------------------------------------------------------------
    def log(self, msg):
        self.logbox.appendPlainText(f"[{time.strftime('%H:%M:%S')}] {msg}")

    def say(self, msg):
        self.status.setText(msg)

    # ---- data ------------------------------------------------------------------------
    def refresh(self, first=False):
        self.lib = Library(self.root_path, self.cfg, self.models_dir)
        if self.lib.slots != self.slots:
            self.slots = list(self.lib.slots)
            self._build_columns()
        self.setStyleSheet(style_sheet(self.cfg["dark_mode"]))
        if not self.lib.ok():
            self.say(f"'File Switcher Library' not found in {self.root_path}. Put this app in the game folder "
                     f"or set Game root in Settings.")
        else:
            self.say("")
        hk = self.cfg["hotkeys"]
        for slot in self.slots:
            letter = hk.get(slot, "")
            self.headers[slot].setText(f"{slot} ({letter})" if letter else slot)
            self.active[slot] = self.lib.detect_active(slot)
            self.preview.setdefault(slot, self.active[slot] or ORIGINAL)
            if self.preview[slot] not in self.lib.packs(slot):
                self.preview[slot] = ORIGINAL
        self.lo_box.setTitle(f"Saved Loadouts (Full CustomGear) [Hotkey: {hk.get('CustomGear', 'X')}]")
        self.populate()
        self.load_models()
        self.update_preview()
        self._sync_texture_window()
        if first:
            self.log("Program started successfully. Ready to switch.")
        else:
            self.log("Refreshed.")

    def populate(self):
        for slot in self.slots:
            lw = self.lists[slot]
            lw.clear()
            for pack in self.lib.packs(slot):
                star = "★ " if self.active.get(slot) == pack else ""
                it = QListWidgetItem(star + pack)
                it.setData(Qt.UserRole, pack)
                it.setForeground(QBrush(QColor(slot_color(slot))))
                lw.addItem(it)
                if self.preview.get(slot) == pack:
                    lw.setCurrentItem(it)
        self.loadouts.clear()
        for n in self.lib.loadout_names():
            self.loadouts.addItem(n)
        if self.loadouts.count():
            self.loadouts.setCurrentRow(0)

    def load_models(self):
        if self.viewer is None:
            self.placeholder.setText("3D preview unavailable:\n" + VIEWER_ERROR +
                                     "\n\nRun:  pip install PyOpenGL numpy")
            self.stack.setCurrentIndex(0)
            return
        bikes, chars, errs = viewer3d.load_models_dir(self.models_dir, self.cfg["part_map"])
        for e in errs:
            self.log("Model error: " + e)
        self.bikes, self.chars = bikes, chars
        char = chars.get(self.cfg["rider_model"]) or next(iter(chars.values()), None)
        self.char = char
        if not bikes and char is None:
            self.placeholder.setText("No 3D models found yet.\n\nOpen Settings → set the Blender path → "
                                     "IMPORT .BLEND MODELS… and pick your bike(s) and character .blend files.")
            self.stack.setCurrentIndex(0)
            return
        self.stack.setCurrentIndex(1)
        self.viewer.set_models(bikes, char)
        self.cmb_bike.blockSignals(True)
        self.cmb_bike.clear()
        self.cmb_bike.addItems(list(bikes))
        self.cmb_bike.blockSignals(False)
        self.cmb_rider.blockSignals(True)
        self.cmb_rider.clear()
        self.cmb_rider.addItems(list(chars))
        if char is not None:
            self.cmb_rider.setCurrentText(char.key)
        self.cmb_rider.blockSignals(False)
        self.viewer.set_options(dark=self.cfg["dark_mode"], skin=viewer3d.SKIN_TONES[self.cmb_skin.currentIndex()][1])
        self._sync_combos()
        if char is not None:
            miss = [s for s in ("Goggles", "Helmet", "Jersey_Long", "Jersey_Short", "Pants", "Shorts")
                    if s not in char.slots]
            if miss:
                self.log("Character model has no mesh for: " + ", ".join(miss) +
                         "  (use Map parts… if a mesh is mis-detected)")
        for m in chars.values():
            self.log(f"Rider '{m.key}': " + "; ".join(f"{p.obj or p.material} → {p.slot or 'plain'}"
                                                      for p in m.parts))
        self.log(f"Loaded 3D models: {', '.join(list(bikes) + list(chars))}")

    # ---- clicks / hotkeys -------------------------------------------------------------
    def on_click(self, slot, item):
        self.focus_slot = slot
        self.preview[slot] = item.data(Qt.UserRole)
        self.update_preview()
        self.say(f"Previewing {slot}: {self.preview[slot]}" +
                 ("" if self.preview[slot] == self.active.get(slot) else "  (double-click to equip)"))

    def on_double(self, slot, item):
        self.focus_slot = slot
        self.equip(slot, item.data(Qt.UserRole))

    def equip(self, slot, pack):
        try:
            msg = self.lib.apply(slot, pack)
        except Exception as e:
            self.log(f"ERROR {slot}/{pack}: {e}")
            self.say(f"Error: {e}")
            return
        self.active[slot] = pack
        self.preview[slot] = pack
        self.cfg["active_loadout"] = ""
        self.log(msg)
        self.say(msg)
        self.populate()
        self.update_preview()

    def _apply_focus(self):
        self.equip(self.focus_slot, self.preview[self.focus_slot])

    def _show_equipped(self):
        for s in self.slots:
            self.preview[s] = self.active.get(s) or ORIGINAL
        self.populate()
        self.update_preview()

    def _clear_pending(self):
        self.pending = None
        self.say("")

    def keyPressEvent(self, e):
        if not self.cfg["enable_hotkeys"] or e.modifiers() & (Qt.ControlModifier | Qt.AltModifier):
            return super().keyPressEvent(e)
        if e.key() == Qt.Key_Escape:
            return self._clear_pending()
        txt = e.text().upper()
        if not txt:
            return super().keyPressEvent(e)
        hk = self.cfg["hotkeys"]
        if txt.isdigit() and self.pending:
            key, self.pending = self.pending, None
            self.pending_timer.stop()
            n = int(txt)
            if key == core.LOADOUT_HOTKEY_KEY:
                names = self.lib.loadout_names()
                if n < len(names):
                    self.run_loadout(names[n])
                else:
                    self.say(f"No loadout #{n}")
            elif key in self.slots:
                packs = self.lib.packs(key)
                if n < len(packs):
                    self.focus_slot = key
                    self.equip(key, packs[n])
                else:
                    self.say(f"{key} has no variant {n}")
            return
        for name, letter in hk.items():
            if letter and txt == letter.upper():
                self.pending = name
                self.pending_timer.start()
                self.say(f"{letter.upper()}_   ({name}) - now press a number…")
                return
        super().keyPressEvent(e)

    # ---- loadouts ---------------------------------------------------------------------
    def run_loadout(self, name):
        for m in self.lib.apply_loadout(name):
            self.log(m)
        self.say(f"Loadout loaded: {name}")
        self.refresh()
        self._show_equipped()

    def load_selected(self):
        it = self.loadouts.currentItem()
        if it:
            self.run_loadout(it.text())

    def save_loadout(self):
        snap = self.lib.snapshot()
        dlg = SaveLoadoutDialog(snap, self)
        if dlg.exec() and dlg.name.text().strip():
            name = dlg.name.text().strip()
            if name.lower() == ORIGINAL.lower():
                QMessageBox.information(self, "Name", "'Original' is reserved.")
                return
            self.cfg["loadouts"][name] = snap
            self.cfg["active_loadout"] = name
            self.cfg.save()
            self.log(f"Saved loadout '{name}'")
            self.populate()

    def _loadout_menu(self, pos):
        it = self.loadouts.itemAt(pos)
        if not it or it.text() == ORIGINAL:
            return
        m = QMenu(self)
        a = m.addAction(f"Delete '{it.text()}'")
        if m.exec(self.loadouts.mapToGlobal(pos)) == a:
            self.cfg["loadouts"].pop(it.text(), None)
            self.cfg.save()
            self.populate()

    # ---- texture browser ---------------------------------------------------------------
    def open_textures(self):
        w = self.tex_win
        if w is not None and list(w.cat_buttons) != self.slots:      # categories changed -> start fresh
            w.deleteLater()
            w = self.tex_win = None
        if w is None:
            w = self.tex_win = texture_browser.TextureBrowser(self.lib, self, self.focus_slot)
            w.show_in_3d.connect(self._show_from_browser)
            w.preview_build.connect(self._preview_build)
            w.pack_built.connect(self._pack_built)
        else:                                      # re-opened: keep the picks, rescan the library
            w.lib = self.lib
            w.rescan()
        w.show()                                   # non-modal: keep using the main window while it is open
        w.raise_()
        w.activateWindow()

    def _sync_texture_window(self):
        w = self.tex_win
        if w is None or not w.isVisible():
            return
        if list(w.cat_buttons) != self.slots:
            w.close()
        else:
            w.lib = self.lib
            w.rescan()

    def _preview_build(self, mapping: dict):
        """Show the browser's current picks on the 3D models (nothing is written to disk)."""
        if self.viewer is None or self.stack.currentIndex() != 1:
            self.say("3D models are not loaded - import them first (Settings).")
            return
        for slot, tex in mapping.items():
            merged = dict(self._texset(slot) or {})
            merged.update(tex)
            self.viewer.set_slot_textures(slot, merged)
        for combo, a, b in ((self.cmb_jersey, "Jersey_Long", "Jersey_Short"), (self.cmb_legs, "Pants", "Shorts")):
            if (a in mapping) != (b in mapping):                 # only one of the pair picked -> show that one
                combo.setCurrentText(a if a in mapping else b)
        if "Bike" in mapping:
            self.viewer.update()
        self.say("Showing your picked textures in 3D (not saved yet). Click any pack to go back.")
        self.raise_()
        self.activateWindow()

    def _pack_built(self, name: str, slots: list, equip: bool, loadout: bool):
        self.log(f"Built pack '{name}' in: {', '.join(slots)}")
        self.refresh()
        # Jersey Long/Short and Pants/Shorts can't be worn together: the one just built takes over
        rivals = [r for r in (core.rival_of(s) for s in slots) if r and r not in slots and r in self.slots]
        if equip:
            for slot in slots:
                self.equip(slot, name)
            for r in rivals:
                if self.active.get(r) not in (None, ORIGINAL):
                    self.equip(r, ORIGINAL)
                    self.log(f"{r} cleared - replaced by the new {core.rival_of(r)} pack.")
        if loadout:
            snap = self.lib.snapshot()
            for slot in slots:
                snap[slot] = name
            for r in rivals:
                snap[r] = ORIGINAL
            self.cfg["loadouts"][name] = snap
            self.cfg["active_loadout"] = name if equip else self.cfg["active_loadout"]
            self.cfg.save()
            self.populate()
            self.log(f"Saved loadout '{name}'")
        self.say(f"Pack '{name}' built" + (" and equipped" if equip else "") + ".")

    def _show_from_browser(self, slot, pack, index):
        self.focus_slot = slot
        self.preview[slot] = pack
        self.variant_pick[(slot, pack)] = index
        self.populate()
        self.update_preview()
        self.say(f"Previewing {slot}: {pack} (variant {index})")
        self.raise_()
        self.activateWindow()

    # ---- settings ---------------------------------------------------------------------
    def open_settings(self):
        d = SettingsDialog(self.cfg, self.models_dir, self.slots, self)
        d.models_changed.connect(self.load_models)
        if d.exec():
            self.root_path = Path(self.cfg["root_dir"]) if self.cfg["root_dir"] else core.APP_DIR
            self.log("Settings saved.")
            self.refresh()

    # ---- 3D preview -------------------------------------------------------------------
    def _texset(self, slot):
        pack = self.preview.get(slot, ORIGINAL)
        vs = self.lib.variants(slot, pack)
        if not vs:
            return None
        idx = self.variant_pick.get((slot, pack))
        v = next((x for x in vs if x.index == idx), vs[0])
        return v.textures

    def update_preview(self):
        slot = self.focus_slot
        pack = self.preview.get(slot, ORIGINAL)
        eq = "" if pack == self.active.get(slot) else "  - not equipped"
        warn = ""
        if viewer3d is not None and self.char is not None and slot in viewer3d.GEAR_SLOTS \
                and slot not in self.char.slots:
            others = [k for k, m in self.chars.items() if slot in m.slots]
            warn = (f"   ⚠ rider '{self.char.key}' has no {slot.replace('_', ' ')} mesh"
                    + (f" - switch Rider model to '{others[0]}'" if others else ""))
        self.prev_label.setText(f"{slot}: {pack}{eq}{warn}")
        self.prev_label.setStyleSheet("color:#dc2626" if warn else "")
        self.b_apply.setEnabled(pack != self.active.get(slot))

        self.var_list.clear()
        vs = self.lib.variants(slot, pack) if slot != "Custom" else []
        chosen = self.variant_pick.get((slot, pack), vs[0].index if vs else None)
        for v in vs:
            it = QListWidgetItem(QIcon(str(v.icon)) if v.icon else QIcon(), v.name)
            it.setData(Qt.UserRole, v.index)
            it.setSizeHint(QSize(110, 108))
            self.var_list.addItem(it)
            if v.index == chosen:
                self.var_list.setCurrentItem(it)

        if self.viewer is None or self.stack.currentIndex() != 1:
            return
        have = self.viewer.char_slots if self.char is not None else None
        if slot in ("Jersey_Long", "Jersey_Short", "Pants", "Shorts") and have is not None and slot not in have:
            self.say(f"This character model has no {slot.replace('_', ' ')} mesh, so that texture can't be "
                     f"shown on it (the textures themselves are fine).")
        elif slot in ("Jersey_Long", "Jersey_Short"):
            self.cmb_jersey.blockSignals(True)
            self.cmb_jersey.setCurrentText(slot)
            self.cmb_jersey.blockSignals(False)
        elif slot in ("Pants", "Shorts"):
            self.cmb_legs.blockSignals(True)
            self.cmb_legs.setCurrentText(slot)
            self.cmb_legs.blockSignals(False)
        bp = self.preview.get("Bike", ORIGINAL)
        keys = list(self.bikes)
        mapped = self.cfg["bike_models"].get(bp) or viewer3d.guess_bike_model(bp, keys)
        if mapped in self.bikes:
            self.cmb_bike.blockSignals(True)
            self.cmb_bike.setCurrentText(mapped)
            self.cmb_bike.blockSignals(False)
            self.viewer.set_bike(mapped)
            self._load_rider(mapped)
        for s in self.slots:
            if s != "Custom":
                self.viewer.set_slot_textures(s, self._texset(s))
        self._viewer_options()

    def _sync_combos(self):
        """Grey out jersey/legs options the character model has no mesh for."""
        have = self.viewer.char_slots if (self.viewer is not None and self.char is not None) else None
        for combo in (self.cmb_jersey, self.cmb_legs):
            model = combo.model()
            for i in range(combo.count()):
                model.item(i).setEnabled(have is None or not have or combo.itemText(i) in have)
            if have and combo.currentText() not in have:
                for i in range(combo.count()):
                    if combo.itemText(i) in have:
                        combo.setCurrentIndex(i)
                        break

    def _skin_changed(self, i):
        if self.viewer is None or i < 0:
            return
        self.cfg["skin_tone"] = i
        self.cfg.save()
        self.viewer.set_options(skin=viewer3d.SKIN_TONES[i][1])

    def _rider_model_changed(self, key):
        if not key or key not in self.chars or self.viewer is None:
            return
        self.char = self.chars[key]
        self.cfg["rider_model"] = key
        self.cfg.save()
        self.viewer.set_character(self.char)
        self._sync_combos()
        self.update_preview()

    def open_part_map(self):
        if self.viewer is None or self.char is None:
            self.say("No character model is loaded.")
            return
        d = PartMapDialog(self.char, self.cfg["part_map"].get(self.char.key, {}), self)
        if d.exec():
            m = d.result_map()
            self.cfg["part_map"][self.char.key] = m
            self.cfg.save()
            self.char.classify(m)
            self._sync_combos()
            self.update_preview()
            self.log(f"Part mapping saved for {self.char.key}.")

    def _variant_clicked(self, item):
        slot = self.focus_slot
        self.variant_pick[(slot, self.preview[slot])] = item.data(Qt.UserRole)
        if self.viewer:
            self.viewer.set_slot_textures(slot, self._texset(slot))

    def _viewer_options(self, *_):
        if self.viewer is None:
            return
        self.viewer.set_options(jersey=self.cmb_jersey.currentText(), legs=self.cmb_legs.currentText(),
                                show_rider=self.chk_rider.isChecked())

    def _bike_model_changed(self, key):
        if not key or self.viewer is None:
            return
        self.cfg["bike_models"][self.preview.get("Bike", ORIGINAL)] = key
        self.cfg.save()
        self.viewer.set_bike(key)
        self._load_rider(key)

    def _load_rider(self, key):
        vals = self.cfg["rider"].get(key, [0, 0, 0, 0])
        for s, v in zip(self.spin, vals):
            s.blockSignals(True)
            s.setValue(v)
            s.blockSignals(False)
        self.viewer.set_options(rider=vals)

    def _rider_changed(self, *_):
        if self.viewer is None or not self.viewer.bike_key:
            return
        vals = [s.value() for s in self.spin]
        self.cfg["rider"][self.viewer.bike_key] = vals
        self.cfg.save()
        self.viewer.set_options(rider=vals)
        self.setFocus()


def main():
    fmt = QSurfaceFormat()
    fmt.setDepthBufferSize(24)
    fmt.setSamples(4)
    QSurfaceFormat.setDefaultFormat(fmt)
    app = QApplication(sys.argv)
    root = core.APP_DIR
    if "--root" in sys.argv:
        root = Path(sys.argv[sys.argv.index("--root") + 1])
    cfg_root = Config(core.APP_DIR / "switcher_config.json")["root_dir"]
    if not cfg_root and not (root / "File Switcher Library").exists() and not (root / "CustomGear").exists():
        p = QFileDialog.getExistingDirectory(None, "Select your Descenders folder (contains CustomGear and "
                                                   "File Switcher Library)")
        if p:
            c = Config(core.APP_DIR / "switcher_config.json")
            c["root_dir"] = p
            c.save()
    w = MainWindow(root)
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
