"""3D preview: loads the .npz meshes written by export_models.py and draws them textured."""
from __future__ import annotations

import json
import math
import re
from pathlib import Path

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage
from PySide6.QtOpenGLWidgets import QOpenGLWidget

BIKE_KEYS = ("frame", "gear", "handlebar", "wheels")
GEAR_SLOTS = ("Goggles", "Helmet", "Jersey_Long", "Jersey_Short", "Pants", "Shorts")

# flat colours for things that have no swappable texture
FIXED_COLORS = [("character_base", (0.80, 0.62, 0.50)), ("glove", (0.14, 0.14, 0.15)),
                ("shoe", (0.10, 0.10, 0.11)), ("sneaker", (0.10, 0.10, 0.11)),
                ("superstar", (0.92, 0.92, 0.92))]

# 10 natural skin tones (light -> deep) for the rider's body
SKIN_TONES = [("Porcelain", (0.96, 0.84, 0.76)), ("Fair", (0.93, 0.78, 0.67)), ("Light", (0.88, 0.70, 0.58)),
              ("Light Tan", (0.80, 0.62, 0.50)), ("Medium", (0.76, 0.55, 0.41)), ("Olive", (0.70, 0.52, 0.36)),
              ("Tan", (0.62, 0.43, 0.30)), ("Brown", (0.52, 0.35, 0.25)), ("Deep Brown", (0.38, 0.25, 0.18)),
              ("Espresso", (0.27, 0.17, 0.12))]
DEFAULT_SKIN = 3

UNKNOWN = object()          # "can't tell which slot this part belongs to"
# object-name words that mean "this is NOT a swappable item" (body, hands, shoes)
NEGATIVE_TOKENS = ("glove", "shoe", "sneaker", "superstar", "character_base", "body")
# object-name words -> slot (jersey/shorts are tested before 'pants' etc. so "jersey_short" never reads as "shorts")
GEAR_TOKENS = (("Jersey_Long", ("jersey_long", "jerseylong", "long_jersey")),
               ("Jersey_Short", ("jersey_short", "jerseyshort", "short_jersey")),
               ("Shorts", ("shorts",)), ("Pants", ("pants", "trouser")),
               ("Goggles", ("goggle",)), ("Helmet", ("helmet",)))
DEFAULT_COLOR = (0.45, 0.46, 0.50)
ORIGINAL_COLOR = (0.72, 0.72, 0.74)


def _slot_by_tokens(text: str, table=None):
    for slot, toks in (table or GEAR_TOKENS):
        if any(t in text for t in toks):
            return slot
    return None


def classify(material: str, obj: str = ""):
    """(material, object name) -> (slot, texture key), (None, None) for fixed parts, or UNKNOWN.

    Bike parts are recognised by material (frame_MAT ...). For the rider: body/gloves/shoes are excluded by
    OBJECT name first (they often reuse a garment's material), then the MATERIAL name decides, then the object
    name. Neither is always right in custom models, so Map parts... can override any part."""
    m = re.sub(r"\.\d+$", "", material.lower())
    if m.endswith("_mat"):
        m = m[:-4]
    if m in BIKE_KEYS:
        return "Bike", m
    if obj:
        low = obj.lower()
        if any(t in low for t in NEGATIVE_TOKENS):
            return None, None
        slot = _slot_by_tokens(m) or _slot_by_tokens(low)
        return (slot, "D") if slot else UNKNOWN
    for s in GEAR_SLOTS:                      # older exports without object names
        if m.startswith(s.lower()):
            return s, "D"
    return None, None


class Part:
    def __init__(self, material, pos, nrm, uv, idx, obj="", hidden=False):
        self.material, self.obj, self.hidden = material, obj, hidden
        self.pid = f"{obj}|{material}"
        self.pos, self.nrm, self.uv, self.idx = pos, nrm, uv, idx
        self.slot, self.key, self.auto = None, None, (None, None)
        low = (obj + " " + material).lower()
        self.color = next((c for k, c in FIXED_COLORS if k in low), DEFAULT_COLOR)
        self.is_skin = "character_base" in low           # the body: coloured by the skin-tone setting


class Model:
    def __init__(self, key: str, meta: dict, parts: list[Part]):
        self.key, self.meta, self.parts = key, meta, parts
        allp = np.concatenate([p.pos for p in parts])
        self.bmin, self.bmax = allp.min(axis=0), allp.max(axis=0)
        self.classify({})

    def classify(self, overrides: dict | None = None):
        """Decide which slot each part belongs to. overrides: {part id: slot name, or "" for fixed colour}."""
        overrides = overrides or {}
        res = {p.pid: classify(p.material, p.obj) for p in self.parts}
        is_bike = any(r is not UNKNOWN and r[0] == "Bike" for r in res.values())
        unknown = [p for p in self.parts if res[p.pid] is UNKNOWN and not p.hidden]
        taken = {r[0] for r in res.values() if r is not UNKNOWN and r[0]}
        # one unrecognised object and exactly one of goggles/helmet still unplaced: that object is it
        if not is_bike and not self.key.lower().startswith("bike") and len(unknown) == 1:
            free = [s for s in ("Goggles", "Helmet") if s not in taken]
            if len(free) == 1:
                res[unknown[0].pid] = (free[0], "D")
        for p in self.parts:
            r = res[p.pid]
            p.auto = (None, None) if r is UNKNOWN else r
            if p.pid in overrides:
                ov = overrides[p.pid]
                r = (ov, "D") if ov else (None, None)
            elif r is UNKNOWN:
                r = (None, None)
            p.slot, p.key = r

    @property
    def slots(self) -> set:
        return {p.slot for p in self.parts if p.slot}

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
                              np.ascontiguousarray(d[f"idx_{i}"], np.uint32), pm.get("object", ""), pm.get("hidden", False)))
    return Model(path.stem, meta, parts)


def load_models_dir(folder: Path, part_map: dict | None = None):
    """-> (bikes {key: Model}, riders {key: Model}, error messages)"""
    bikes, chars, errs = {}, {}, []
    if folder and Path(folder).is_dir():
        for f in sorted(Path(folder).glob("*.npz")):
            try:
                m = load_model(f)
            except Exception as e:
                errs.append(f"{f.name}: {e}")
                continue
            m.classify((part_map or {}).get(m.key, {}))
            # decide by content, not just by file name: anything with bike parts is a bike, the rest is the rider
            if any(p.slot == "Bike" for p in m.parts) or f.stem.lower().startswith("bike"):
                bikes[m.key] = m
            else:
                chars[m.key] = m
    return bikes, chars, errs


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
        self.skin = SKIN_TONES[DEFAULT_SKIN][1]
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

    def set_character(self, model):
        self.character = model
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

    def set_options(self, jersey=None, legs=None, show_rider=None, rider=None, dark=None, skin=None):
        if skin is not None:
            self.skin = tuple(skin)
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

    @property
    def char_slots(self) -> set:
        return self.character.slots if self.character is not None else set()

    def _effective(self, a, b, choice):
        """Which of a pair to show. If the model has no mesh for the chosen one, keep showing the other."""
        have = self.char_slots
        if choice in have:
            return choice
        other = b if choice == a else a
        return other if other in have else choice

    def _hidden(self, part: Part) -> bool:
        if part.hidden and part.slot in (None, "Bike"):      # hidden in Blender and not a clothing slot: skip
            return True
        if part.slot in ("Jersey_Long", "Jersey_Short"):
            return part.slot != self._effective("Jersey_Long", "Jersey_Short", self.jersey)
        if part.slot in ("Pants", "Shorts"):
            return part.slot != self._effective("Pants", "Shorts", self.legs)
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
                if part.is_skin and not part.slot:
                    col = self.skin
                else:
                    col = ORIGINAL_COLOR if part.slot else part.color
                gl.glColor3f(*col)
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
