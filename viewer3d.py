"""3D preview: loads the .npz meshes written by export_models.py and draws them textured."""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtOpenGLWidgets import QOpenGLWidget

BIKE_KEYS = ("frame", "gear", "handlebar", "wheels")
GEAR_SLOTS = ("Goggles", "Helmet", "Jersey_Long", "Jersey_Short", "Pants", "Shorts")

# flat colours for things that have no swappable texture
FIXED_COLORS = [("character_base", (0.80, 0.62, 0.50)), ("glove", (0.14, 0.14, 0.15)),
                ("shoe", (0.10, 0.10, 0.11))]
DEFAULT_COLOR = (0.45, 0.46, 0.50)
ORIGINAL_COLOR = (0.72, 0.72, 0.74)


def classify(material: str):
    """material name -> (slot, texture key) or (None, None)."""
    m = material.lower()
    if m.endswith("_mat"):
        m = m[:-4]
    if m in BIKE_KEYS:
        return "Bike", m
    for s in GEAR_SLOTS:
        if m.startswith(s.lower()):
            return s, "D"
    return None, None


class Part:
    def __init__(self, material, pos, nrm, uv, idx):
        self.material = material
        self.pos, self.nrm, self.uv, self.idx = pos, nrm, uv, idx
        self.slot, self.key = classify(material)
        low = material.lower()
        self.color = next((c for k, c in FIXED_COLORS if k in low), DEFAULT_COLOR)


class Model:
    def __init__(self, key: str, meta: dict, parts: list[Part]):
        self.key, self.meta, self.parts = key, meta, parts
        allp = np.concatenate([p.pos for p in parts])
        self.bmin, self.bmax = allp.min(axis=0), allp.max(axis=0)

    @property
    def triangles(self):
        return sum(len(p.idx) // 3 for p in self.parts)


def load_model(path: Path) -> Model:
    with np.load(path, allow_pickle=False) as d:
        meta = json.loads(str(d["meta"]))
        parts = []
        for i, pm in enumerate(meta["parts"]):
            parts.append(Part(pm["material"],
                              np.ascontiguousarray(d[f"pos_{i}"], np.float32),
                              np.ascontiguousarray(d[f"nrm_{i}"], np.float32),
                              np.ascontiguousarray(d[f"uv_{i}"], np.float32),
                              np.ascontiguousarray(d[f"idx_{i}"], np.uint32)))
    return Model(path.stem, meta, parts)


def load_models_dir(folder: Path):
    """-> (bikes {key: Model}, character Model | None, error messages)"""
    bikes, char, errs = {}, None, []
    if folder and Path(folder).is_dir():
        for f in sorted(Path(folder).glob("*.npz")):
            try:
                m = load_model(f)
            except Exception as e:
                errs.append(f"{f.name}: {e}")
                continue
            if f.stem.lower().startswith("char"):
                char = m
            elif any(p.slot == "Bike" for p in m.parts) or f.stem.lower().startswith("bike"):
                bikes[m.key] = m
    return bikes, char, errs


def guess_bike_model(pack: str, keys: list[str]) -> str | None:
    """DJ -> hardtail, SD -> enduro, DH -> downhill (editable in the UI)."""
    p = pack.lower()
    want = "hardtail" if "dj" in p else "enduro" if "sd" in p else "downhill" if "dh" in p else None
    if want:
        for k in keys:
            if want in k.lower():
                return k
    return keys[0] if keys else None


# ---- matrices -----------------------------------------------------------------------------

def _perspective(fovy, aspect, near, far):
    f = 1.0 / math.tan(math.radians(fovy) / 2)
    m = np.zeros((4, 4), np.float32)
    m[0, 0], m[1, 1] = f / aspect, f
    m[2, 2], m[2, 3] = (far + near) / (near - far), 2 * far * near / (near - far)
    m[3, 2] = -1
    return m


def _look_at(eye, target, up):
    f = target - eye
    f /= np.linalg.norm(f)
    s = np.cross(f, up)
    s /= np.linalg.norm(s)
    u = np.cross(s, f)
    m = np.eye(4, dtype=np.float32)
    m[0, :3], m[1, :3], m[2, :3] = s, u, -f
    m[:3, 3] = -m[:3, :3] @ eye
    return m


def _rider_matrix(x, y, z, yaw_deg):
    a = math.radians(yaw_deg)
    c, s = math.cos(a), math.sin(a)
    m = np.eye(4, dtype=np.float32)
    m[:3, :3] = [[c, -s, 0], [s, c, 0], [0, 0, 1]]
    m[:3, 3] = [x, y, z]
    return m


class PreviewGL(QOpenGLWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.bikes: dict[str, Model] = {}
        self.character: Model | None = None
        self.bike_key: str | None = None
        self.slot_tex: dict[str, dict | None] = {}
        self.jersey = "Jersey_Long"
        self.legs = "Pants"
        self.show_rider = True
        self.rider = (0.0, 0.0, 0.0, 0.0)
        self.dark = False
        self.az, self.el, self.dist = -55.0, 18.0, 4.0
        self.target = np.array([0.0, 0.0, 0.5], np.float32)
        self._tex_cache: dict = {}
        self._last = None
        self.setMinimumSize(420, 360)
        self.setCursor(Qt.OpenHandCursor)

    # ---- public API ------------------------------------------------------------------
    def set_models(self, bikes, character):
        self.bikes, self.character = bikes, character
        if self.bike_key not in bikes:
            self.bike_key = next(iter(bikes), None)
        self.frame()

    def set_bike(self, key, reframe=True):
        if key != self.bike_key:
            self.bike_key = key
            if reframe:
                self.frame()
        self.update()

    def set_slot_textures(self, slot, texset):
        self.slot_tex[slot] = texset
        self.update()

    def set_options(self, jersey=None, legs=None, show_rider=None, rider=None, dark=None):
        if jersey:
            self.jersey = jersey
        if legs:
            self.legs = legs
        if show_rider is not None:
            self.show_rider = show_rider
        if rider is not None:
            self.rider = tuple(rider)
        if dark is not None:
            self.dark = dark
        self.update()

    def frame(self):
        bike = self.bikes.get(self.bike_key)
        mins, maxs = [], []
        if bike is not None:
            mins.append(bike.bmin)
            maxs.append(bike.bmax)
        if self.character is not None and self.show_rider:
            M = _rider_matrix(*self.rider)
            c = self.character
            corners = np.array([[x, y, z, 1] for x in (c.bmin[0], c.bmax[0]) for y in (c.bmin[1], c.bmax[1])
                                for z in (c.bmin[2], c.bmax[2])], np.float32) @ M.T
            mins.append(corners[:, :3].min(axis=0))
            maxs.append(corners[:, :3].max(axis=0))
        if mins:
            lo, hi = np.min(mins, axis=0), np.max(maxs, axis=0)
            self.target = (lo + hi) / 2
            self.dist = float(np.linalg.norm(hi - lo)) * 1.15 + 1e-3
        self.update()

    # ---- GL -----------------------------------------------------------------------------
    def initializeGL(self):
        from OpenGL import GL as gl
        gl.glEnable(gl.GL_DEPTH_TEST)
        gl.glEnable(gl.GL_NORMALIZE)
        gl.glEnable(gl.GL_LIGHTING)
        gl.glEnable(gl.GL_LIGHT0)
        gl.glEnable(gl.GL_LIGHT1)
        gl.glEnable(gl.GL_COLOR_MATERIAL)
        gl.glColorMaterial(gl.GL_FRONT_AND_BACK, gl.GL_AMBIENT_AND_DIFFUSE)
        gl.glLightModeli(gl.GL_LIGHT_MODEL_TWO_SIDE, 1)
        gl.glLightModelfv(gl.GL_LIGHT_MODEL_AMBIENT, (0.38, 0.38, 0.40, 1.0))
        gl.glLightfv(gl.GL_LIGHT0, gl.GL_DIFFUSE, (0.85, 0.84, 0.80, 1.0))
        gl.glLightfv(gl.GL_LIGHT1, gl.GL_DIFFUSE, (0.30, 0.32, 0.38, 1.0))
        gl.glTexEnvi(gl.GL_TEXTURE_ENV, gl.GL_TEXTURE_ENV_MODE, gl.GL_MODULATE)

    def _texture(self, path: Path):
        from OpenGL import GL as gl
        try:
            stamp = path.stat().st_mtime
        except OSError:
            return None
        hit = self._tex_cache.get(path)
        if hit and hit[0] == stamp:
            return hit[1]
        img = QImage(str(path))
        if img.isNull():
            return None
        img = img.convertToFormat(QImage.Format_RGB32).convertToFormat(QImage.Format_RGBA8888)
        img = img.flipped(Qt.Vertical) if hasattr(img, "flipped") else img.mirrored(False, True)
        w, h = img.width(), img.height()
        data = np.frombuffer(img.constBits(), np.uint8, count=w * h * 4).copy()
        tid = hit[1] if hit else gl.glGenTextures(1)
        gl.glBindTexture(gl.GL_TEXTURE_2D, tid)
        gl.glTexParameteri(gl.GL_TEXTURE_2D, gl.GL_GENERATE_MIPMAP, gl.GL_TRUE)
        gl.glTexParameteri(gl.GL_TEXTURE_2D, gl.GL_TEXTURE_MIN_FILTER, gl.GL_LINEAR_MIPMAP_LINEAR)
        gl.glTexParameteri(gl.GL_TEXTURE_2D, gl.GL_TEXTURE_MAG_FILTER, gl.GL_LINEAR)
        gl.glTexParameteri(gl.GL_TEXTURE_2D, gl.GL_TEXTURE_WRAP_S, gl.GL_REPEAT)
        gl.glTexParameteri(gl.GL_TEXTURE_2D, gl.GL_TEXTURE_WRAP_T, gl.GL_REPEAT)
        gl.glPixelStorei(gl.GL_UNPACK_ALIGNMENT, 1)
        gl.glTexImage2D(gl.GL_TEXTURE_2D, 0, gl.GL_RGBA, w, h, 0, gl.GL_RGBA, gl.GL_UNSIGNED_BYTE, data)
        self._tex_cache[path] = (stamp, tid)
        return tid

    def _hidden(self, part: Part) -> bool:
        if part.slot in ("Jersey_Long", "Jersey_Short"):
            return part.slot != self.jersey
        if part.slot in ("Pants", "Shorts"):
            return part.slot != self.legs
        return False

    def _draw_model(self, model: Model, gl):
        gl.glEnableClientState(gl.GL_VERTEX_ARRAY)
        gl.glEnableClientState(gl.GL_NORMAL_ARRAY)
        gl.glEnableClientState(gl.GL_TEXTURE_COORD_ARRAY)
        for part in model.parts:
            if self._hidden(part):
                continue
            tid = None
            if part.slot:
                ts = self.slot_tex.get(part.slot)
                path = ts.get(part.key) if ts else None
                tid = self._texture(path) if path else None
            if tid:
                gl.glEnable(gl.GL_TEXTURE_2D)
                gl.glBindTexture(gl.GL_TEXTURE_2D, tid)
                gl.glColor3f(1, 1, 1)
            else:
                gl.glDisable(gl.GL_TEXTURE_2D)
                gl.glColor3f(*(ORIGINAL_COLOR if part.slot else part.color))
            gl.glVertexPointer(3, gl.GL_FLOAT, 0, part.pos)
            gl.glNormalPointer(gl.GL_FLOAT, 0, part.nrm)
            gl.glTexCoordPointer(2, gl.GL_FLOAT, 0, part.uv)
            gl.glDrawElements(gl.GL_TRIANGLES, len(part.idx), gl.GL_UNSIGNED_INT, part.idx)
        gl.glDisableClientState(gl.GL_VERTEX_ARRAY)
        gl.glDisableClientState(gl.GL_NORMAL_ARRAY)
        gl.glDisableClientState(gl.GL_TEXTURE_COORD_ARRAY)
        gl.glDisable(gl.GL_TEXTURE_2D)

    def paintGL(self):
        from OpenGL import GL as gl
        dpr = self.devicePixelRatioF()
        w, h = max(1, int(self.width() * dpr)), max(1, int(self.height() * dpr))
        gl.glViewport(0, 0, w, h)
        bg = (0.11, 0.12, 0.15) if self.dark else (0.90, 0.92, 0.95)
        gl.glClearColor(*bg, 1.0)
        gl.glClear(gl.GL_COLOR_BUFFER_BIT | gl.GL_DEPTH_BUFFER_BIT)
        bike = self.bikes.get(self.bike_key)
        if bike is None and self.character is None:
            return

        near, far = self.dist * 0.01, self.dist * 40
        P = _perspective(40, w / h, near, far)
        az, el = math.radians(self.az), math.radians(self.el)
        eye = self.target + self.dist * np.array([math.cos(el) * math.cos(az), math.cos(el) * math.sin(az),
                                                  math.sin(el)], np.float32)
        V = _look_at(eye, self.target, np.array([0, 0, 1], np.float32))

        gl.glMatrixMode(gl.GL_PROJECTION)
        gl.glLoadMatrixf(np.ascontiguousarray(P.T))
        gl.glMatrixMode(gl.GL_MODELVIEW)
        gl.glLoadIdentity()
        gl.glLightfv(gl.GL_LIGHT0, gl.GL_POSITION, (0.4, 0.7, 1.0, 0.0))       # eye-space "headlight"
        gl.glLightfv(gl.GL_LIGHT1, gl.GL_POSITION, (-0.6, -0.2, 0.5, 0.0))
        gl.glLoadMatrixf(np.ascontiguousarray(V.T))

        # ground grid
        floor = float(bike.bmin[2]) if bike is not None else float(self.character.bmin[2])
        ext = self.dist * 0.9
        step = max(ext / 10, 1e-3)
        gl.glDisable(gl.GL_LIGHTING)
        gl.glColor3f(*((0.25, 0.27, 0.32) if self.dark else (0.74, 0.77, 0.82)))
        gl.glBegin(gl.GL_LINES)
        cx, cy = float(self.target[0]), float(self.target[1])
        for i in range(-10, 11):
            gl.glVertex3f(cx - ext, cy + i * step, floor)
            gl.glVertex3f(cx + ext, cy + i * step, floor)
            gl.glVertex3f(cx + i * step, cy - ext, floor)
            gl.glVertex3f(cx + i * step, cy + ext, floor)
        gl.glEnd()
        gl.glEnable(gl.GL_LIGHTING)

        if bike is not None:
            self._draw_model(bike, gl)
        if self.character is not None and self.show_rider:
            gl.glPushMatrix()
            gl.glMultMatrixf(np.ascontiguousarray(_rider_matrix(*self.rider).T))
            self._draw_model(self.character, gl)
            gl.glPopMatrix()

    # ---- mouse ------------------------------------------------------------------------
    def mousePressEvent(self, e):
        self._last = e.position()
        self.setCursor(Qt.ClosedHandCursor)

    def mouseReleaseEvent(self, e):
        self._last = None
        self.setCursor(Qt.OpenHandCursor)

    def mouseMoveEvent(self, e):
        if self._last is None:
            return
        p = e.position()
        dx, dy = p.x() - self._last.x(), p.y() - self._last.y()
        self._last = p
        if e.buttons() & Qt.LeftButton:
            self.az -= dx * 0.4
            self.el = max(-89.0, min(89.0, self.el + dy * 0.4))
        elif e.buttons() & (Qt.RightButton | Qt.MiddleButton):
            az, el = math.radians(self.az), math.radians(self.el)
            right = np.array([-math.sin(az), math.cos(az), 0], np.float32)
            up = np.array([-math.sin(el) * math.cos(az), -math.sin(el) * math.sin(az), math.cos(el)], np.float32)
            k = self.dist * 0.0016
            self.target = self.target - right * dx * k + up * dy * k
        self.update()

    def wheelEvent(self, e):
        self.dist = max(1e-3, self.dist * (0.9 ** (e.angleDelta().y() / 120)))
        self.update()

    def mouseDoubleClickEvent(self, e):
        self.az, self.el = -55.0, 18.0
        self.frame()
