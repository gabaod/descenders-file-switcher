"""Core (GUI-free) logic for the Descenders Simple File Switcher."""
from __future__ import annotations

import copy
import json
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

if getattr(sys, "frozen", False):
    APP_DIR = Path(sys.executable).resolve().parent
else:
    APP_DIR = Path(__file__).resolve().parent


def resource_path(name: str) -> Path:
    """Locate a bundled resource (works from source and from a PyInstaller exe)."""
    return Path(getattr(sys, "_MEIPASS", APP_DIR)) / name


BASE_SLOTS = ["Bike", "Goggles", "Helmet", "Jersey_Long", "Jersey_Short", "Pants", "Shorts", "Custom"]
SLOTS = BASE_SLOTS            # kept for compatibility; use Library.slots for the live list (it adds new folders)
IMG_EXT = {".png", ".jpg", ".jpeg", ".tga", ".bmp", ".webp"}
EXTRA_PALETTE = ["#0ea5e9", "#d946ef", "#84cc16", "#f43f5e", "#14b8a6", "#8b5cf6", "#f59e0b"]
LOADOUT_HOTKEY_KEY = "CustomGear"
ORIGINAL = "Original"

SLOT_COLORS = {
    "Bike": "#e11d48", "Goggles": "#3b82f6", "Helmet": "#a855f7", "Jersey_Long": "#f97316",
    "Jersey_Short": "#eab308", "Pants": "#22c55e", "Shorts": "#06b6d4", "Custom": "#64748b",
}

DEFAULT_CONFIG = {
    "enable_hotkeys": True,
    "hotkeys": {"Bike": "B", "Goggles": "G", "Helmet": "H", "Jersey_Long": "L", "Jersey_Short": "J",
                "Pants": "N", "Shorts": "S", "Custom": "C", "CustomGear": "X"},
    "custom_slot": {"folder_name": "custom", "target": ""},
    "saved_active": {},
    "active_loadout": "",
    "active_overrides": {},
    "dark_mode": False,
    # --- added by the Python version ---
    "loadouts": {},            # name -> {slot: pack}
    "root_dir": "",            # game folder containing CustomGear + File Switcher Library
    "blender_exe": "",
    "bike_models": {},         # bike pack name -> model key (e.g. "bike_downhill")
    "rider": {},               # bike model key -> [x, y, z, yaw_degrees]
    "skin_tone": 3,            # index into viewer3d.SKIN_TONES
    "rider_model": "",         # which rider model (npz key) to show when there are several
    "part_map": {},            # model key -> {"object|material": slot name, or "" = fixed colour}
    "custom_applied": [],      # files copied into the custom target (so they can be undone)
}


def slot_color(slot: str) -> str:
    if slot in SLOT_COLORS:
        return SLOT_COLORS[slot]
    return EXTRA_PALETTE[sum(map(ord, slot)) % len(EXTRA_PALETTE)]


def natural_key(s: str):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


class Config:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.data = copy.deepcopy(DEFAULT_CONFIG)
        self.load()

    def load(self):
        if not self.path.exists():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except Exception:
            shutil.copy2(self.path, self.path.with_suffix(".json.bad"))
            return
        for k, v in raw.items():
            if isinstance(v, dict) and isinstance(self.data.get(k), dict) and k in ("hotkeys", "custom_slot"):
                self.data[k].update(v)
            else:
                self.data[k] = v

    def save(self):
        self.path.write_text(json.dumps(self.data, indent=4), encoding="utf-8")

    def __getitem__(self, k):
        return self.data[k]

    def __setitem__(self, k, v):
        self.data[k] = v

    def get(self, k, d=None):
        return self.data.get(k, d)


@dataclass
class Variant:
    index: int
    name: str
    icon: Path | None = None
    textures: dict = field(default_factory=dict)   # key -> Path of the _D (diffuse) texture


BIKE_PARTS = ("frame", "gear", "handlebar", "wheels")
SUBCATS = {"Bike": list(BIKE_PARTS)}          # categories that are split into sub-categories
PICKABLE_KINDS = ("D", "MS", "N", "icon")
EXCLUSIVE_PAIRS = (("Jersey_Long", "Jersey_Short"), ("Pants", "Shorts"))   # only one of each pair at a time


def rival_of(slot: str) -> str | None:
    """The slot that cannot be worn together with `slot` (Jersey Long <-> Short, Pants <-> Shorts)."""
    for a, b in EXCLUSIVE_PAIRS:
        if slot == a:
            return b
        if slot == b:
            return a
    return None


def bike_part_of(filename: str) -> str:
    """Sort a bike texture into frame / gear / handlebar / wheels by what its file name contains."""
    low = filename.lower()
    for part, needles in (("handlebar", ("handlebar", "handle_bar")), ("frame", ("frame",)),
                          ("wheels", ("wheel",)), ("gear", ("gear",))):
        if any(n in low for n in needles):
            return part
    return "other"


@dataclass
class TexEntry:
    slot: str
    pack: str
    path: Path
    kind: str                 # "D", "MS", "N", "icon" or "other"
    index: int | None = None  # variant number when the filename has one
    part: str = ""            # Bike only: frame / gear / handlebar / wheels / other


@dataclass
class BuildSel:
    """One pick in the texture browser: a texture set (D + MS + N + icon of one variant) and the variant
    number it will be saved as."""
    slot: str
    part: str
    pack: str
    index: int
    files: list
    target: int


def is_pickable(e: "TexEntry") -> bool:
    if e.index is None or e.kind not in PICKABLE_KINDS:
        return False
    return e.slot != "Bike" or e.part in BIKE_PARTS


def texture_set(entries: list, e: "TexEntry") -> list:
    """All files that belong to the same variant of the same pack (and bike part) as `e`."""
    out, seen = [], set()
    for x in entries:
        if x.pack == e.pack and x.index == e.index and x.part == e.part and x.kind in PICKABLE_KINDS \
                and x.kind not in seen:
            out.append(x)
            seen.add(x.kind)
    return out


def target_filename(slot: str, part: str, e: "TexEntry", target: int) -> str:
    ext = e.path.suffix.lower()
    if e.kind == "icon":
        m = _ICON_RE.match(e.path.name)
        return f"{m.group(1) if m else 'icon'}_icon_{target}{ext}"
    if slot == "Bike":
        return f"{target}_{part}_{target}_{e.kind}{ext}"
    return f"{target}_{target}_{e.kind}{ext}"


_BIKE_RE = re.compile(r"^(\d+)_(frame|gear|handlebar|wheels)_(\d+)_(D|MS|N)\.png$", re.I)
_GEAR_RE = re.compile(r"^(\d+)_(\d+)_(D|MS|N)\.png$", re.I)
_ICON_RE = re.compile(r"^(.*)_icon_(\d+)\.png$", re.I)


def _child(parent: Path, name: str) -> Path | None:
    if not parent or not parent.is_dir():
        return None
    for c in parent.iterdir():
        if c.name.lower() == name.lower():
            return c
    return None


class Library:
    """Knows where the library, the live CustomGear folders and the packs are."""

    def __init__(self, root: Path, cfg: Config, models_dir: Path | None = None):
        self.root = Path(root)
        self.cfg = cfg
        self.models_dir = models_dir
        self._variant_cache: dict = {}
        self.slots: list[str] = self._discover_slots()

    def _discover_slots(self) -> list[str]:
        """The built-in slots plus any new folder dropped into the library root."""
        slots = list(BASE_SLOTS)
        d = self.lib_dir
        if d:
            known = {s.lower() for s in BASE_SLOTS} | {"customgear", self.cfg["custom_slot"]["folder_name"].lower()}
            for c in sorted(d.iterdir(), key=lambda x: natural_key(x.name)):
                if c.is_dir() and not c.name.startswith((".", "_")) and c.name.lower() not in known:
                    slots.append(c.name)
        return slots

    # ---- locations -------------------------------------------------------------------
    @property
    def lib_dir(self) -> Path | None:
        return _child(self.root, "File Switcher Library")

    @property
    def gear_dir(self) -> Path:
        return _child(self.root, "CustomGear") or (self.root / "CustomGear")

    def ok(self) -> bool:
        return self.lib_dir is not None

    def slot_lib_dir(self, slot: str) -> Path | None:
        name = self.cfg["custom_slot"]["folder_name"] if slot == "Custom" else slot
        return _child(self.lib_dir, name) if self.lib_dir else None

    def live_dir(self, slot: str) -> Path | None:
        if slot == "Custom":
            t = self.cfg["custom_slot"]["target"]
            return Path(t) if t else None
        return _child(self.gear_dir, slot) or (self.gear_dir / slot)

    # ---- packs -----------------------------------------------------------------------
    def _scan_packs(self, d: Path, prefix: str = "") -> list[str]:
        """A folder that holds files (or nothing) is a pack. A folder that only holds sub-folders is a
        group, and its sub-folders are scanned instead (shown as 'Group/Pack')."""
        out = []
        kids = sorted((x for x in d.iterdir() if x.is_dir() and not x.name.startswith(".")),
                      key=lambda x: natural_key(x.name))
        for c in kids:
            if not prefix and c.name.lower() == ORIGINAL.lower():
                continue
            name = prefix + c.name
            entries = list(c.iterdir())
            if any(x.is_dir() for x in entries) and not any(x.is_file() for x in entries):
                out += self._scan_packs(c, name + "/")
            else:
                out.append(name)
        return out

    def packs(self, slot: str) -> list[str]:
        d = self.slot_lib_dir(slot)
        return [ORIGINAL] + (self._scan_packs(d) if d else [])

    def pack_dir(self, slot: str, pack: str) -> Path | None:
        if pack == ORIGINAL:
            return None
        d = self.slot_lib_dir(slot)
        for part in pack.split("/"):
            d = _child(d, part)
            if d is None:
                return None
        return d

    @staticmethod
    def _signature(d: Path) -> dict:
        if not d or not d.is_dir():
            return {}
        return {f.relative_to(d).as_posix(): f.stat().st_size for f in d.rglob("*") if f.is_file()}

    def detect_active(self, slot: str) -> str | None:
        """Work out which pack is currently installed by comparing file names + sizes."""
        if slot == "Custom":
            saved = self.cfg["saved_active"].get(slot)
            return saved if saved in self.packs(slot) else (ORIGINAL if not self.cfg["custom_applied"] else None)
        live = self.live_dir(slot)
        sig = self._signature(live)
        if not sig:
            return ORIGINAL
        for pack in self.packs(slot)[1:]:
            if self._signature(self.pack_dir(slot, pack)) == sig:
                return pack
        saved = self.cfg["saved_active"].get(slot)
        return saved if saved in self.packs(slot) and saved != ORIGINAL else None

    # ---- switching -------------------------------------------------------------------
    def apply(self, slot: str, pack: str) -> str:
        if slot == "Custom":
            return self._apply_custom(pack)
        dest = self.live_dir(slot)
        gear = self.gear_dir.resolve()
        dest.mkdir(parents=True, exist_ok=True)
        if gear not in dest.resolve().parents:           # safety: never clear outside CustomGear
            raise RuntimeError(f"Refusing to modify {dest}")
        for child in dest.iterdir():
            shutil.rmtree(child) if child.is_dir() else child.unlink()
        n = 0
        if pack != ORIGINAL:
            src = self.pack_dir(slot, pack)
            if not src:
                raise FileNotFoundError(f"Pack '{pack}' not found for {slot}")
            shutil.copytree(src, dest, dirs_exist_ok=True)
            n = sum(1 for f in src.rglob("*") if f.is_file())
        self.cfg["saved_active"][slot] = pack
        self.cfg.save()
        return f"{slot}: {pack} ({n} files)" if pack != ORIGINAL else f"{slot}: restored Original"

    def _apply_custom(self, pack: str) -> str:
        target = self.cfg["custom_slot"]["target"]
        if not target:
            raise RuntimeError("No custom target set (Settings → Target).")
        t = Path(target)
        applied = self.cfg["custom_applied"]
        if t.is_dir():
            for name in applied:                          # undo whatever we put there before
                p = t / name
                if p.is_file():
                    p.unlink()
            applied.clear()
            n = 0
            if pack != ORIGINAL:
                src = self.pack_dir("Custom", pack)
                for f in sorted(src.rglob("*")):
                    if f.is_file():
                        rel = f.relative_to(src)
                        (t / rel).parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(f, t / rel)
                        applied.append(rel.as_posix())
                        n += 1
        else:                                             # single file target
            bak = t.with_name(t.name + ".switcher_bak")
            if pack == ORIGINAL:
                if bak.exists():
                    shutil.copy2(bak, t)
                n = 0
            else:
                if t.exists() and not bak.exists():
                    shutil.copy2(t, bak)
                src = self.pack_dir("Custom", pack)
                files = sorted(f for f in src.rglob("*") if f.is_file())
                pick = next((f for f in files if f.name.lower() == t.name.lower()), files[0] if files else None)
                if not pick:
                    raise FileNotFoundError("Pack is empty")
                shutil.copy2(pick, t)
                n = 1
        self.cfg["saved_active"]["Custom"] = pack
        self.cfg.save()
        return f"Custom: {pack}" if pack != ORIGINAL else "Custom: restored Original"

    # ---- loadouts --------------------------------------------------------------------
    def loadout_names(self) -> list[str]:
        return [ORIGINAL] + sorted(self.cfg["loadouts"], key=natural_key)

    def snapshot(self) -> dict:
        return {s: self.detect_active(s) or "Unknown" for s in self.slots}

    def apply_loadout(self, name: str) -> list[str]:
        if name == ORIGINAL:
            mapping = {s: ORIGINAL for s in self.slots if s != "Custom" or self.cfg["custom_slot"]["target"]}
        else:
            mapping = self.cfg["loadouts"][name]
        msgs = []
        for slot, pack in mapping.items():
            if pack == "Unknown" or slot not in self.slots:
                continue
            if pack != ORIGINAL and pack not in self.packs(slot):
                msgs.append(f"{slot}: pack '{pack}' missing, skipped")
                continue
            try:
                msgs.append(self.apply(slot, pack))
            except Exception as e:
                msgs.append(f"{slot}: {e}")
        self.cfg["active_loadout"] = name
        self.cfg.save()
        return msgs

    # ---- variants (for the 3D preview) -----------------------------------------------
    def variants(self, slot: str, pack: str) -> list[Variant]:
        key = (slot, pack)
        if key in self._variant_cache:
            return self._variant_cache[key]
        if pack == ORIGINAL:
            d = (self.models_dir / "originals" / slot) if self.models_dir else None
        else:
            d = self.pack_dir(slot, pack)
        out: list[Variant] = []
        if d and d.is_dir():
            tex: dict[int, dict] = {}
            icons: dict[int, tuple] = {}
            for f in d.rglob("*"):
                if not f.is_file():
                    continue
                if slot == "Bike":
                    m = _BIKE_RE.match(f.name)
                    if m and m.group(4).upper() == "D":
                        tex.setdefault(int(m.group(1)), {})[m.group(2).lower()] = f
                else:
                    m = _GEAR_RE.match(f.name)
                    if m and m.group(3).upper() == "D":
                        tex.setdefault(int(m.group(1)), {})["D"] = f
                m = _ICON_RE.match(f.name)
                if m:
                    icons[int(m.group(2))] = (m.group(1).strip(), f)
            for i in sorted(tex):
                name, icon = icons.get(i, (f"Variant {i}", None))
                out.append(Variant(i, f"{i}: {name}" if i in icons else name, icon, tex[i]))
        self._variant_cache[key] = out
        return out

    def all_textures(self, slot: str) -> list[TexEntry]:
        """Every image anywhere under the slot's library folder (any depth), tagged with pack/type/variant."""
        base = self.slot_lib_dir(slot)
        if not base:
            return []
        packs = self._scan_packs(base)
        out: list[TexEntry] = []
        files = [f for f in base.rglob("*") if f.is_file() and f.suffix.lower() in IMG_EXT]
        files.sort(key=lambda f: natural_key(f.relative_to(base).as_posix()))
        for f in files:
            rel = f.relative_to(base).parent.as_posix()
            if rel == ".":
                pack = "(loose files)"
            else:
                owners = [p for p in packs if rel == p or rel.startswith(p + "/")]
                pack = max(owners, key=len) if owners else rel
            kind, idx = "other", None
            part = bike_part_of(f.name) if slot == "Bike" else ""
            m = _ICON_RE.match(f.name)
            if m:
                kind, idx = "icon", int(m.group(2))
            else:
                m = _BIKE_RE.match(f.name)
                if m:
                    kind, idx = m.group(4).upper(), int(m.group(1))
                    part = m.group(2).lower()
                else:
                    m = _GEAR_RE.match(f.name)
                    if m:
                        kind, idx = m.group(3).upper(), int(m.group(1))
            out.append(TexEntry(slot, pack, f, kind, idx, part))
        return out

    def build_pack(self, name: str, sels: list) -> dict:
        """Copy the picked texture sets into a NEW pack called `name` inside each category's library folder,
        renaming them to the variant number chosen for each pick. Returns {slot: [written files]}."""
        written: dict[str, list] = {}
        for sel in sels:
            base = self.slot_lib_dir(sel.slot)
            if base is None:
                raise FileNotFoundError(f"There is no library folder for '{sel.slot}'.")
            dest = base / name
            dest.mkdir(parents=True, exist_ok=True)
            for e in sel.files:
                out = dest / target_filename(sel.slot, sel.part, e, sel.target)
                shutil.copy2(e.path, out)
                written.setdefault(sel.slot, []).append(out)
        return written

    def clear_cache(self):
        self._variant_cache.clear()


# ---- Blender import --------------------------------------------------------------------

def guess_blender_exe() -> str:
    candidates = []
    for base in (r"C:\Program Files\Blender Foundation", r"C:\Program Files (x86)\Blender Foundation"):
        b = Path(base)
        if b.is_dir():
            candidates += sorted(b.glob("Blender */blender.exe"), reverse=True)
    return str(candidates[0]) if candidates else (shutil.which("blender") or "")


def run_blender_export(blender_exe: str, blend: Path, out_dir: Path):
    """Run the export script on one .blend. Yields output lines; the last yielded item is the exit code."""
    script = resource_path("export_models.py")
    cmd = [blender_exe, "-b", str(blend), "--python", str(script), "--", str(out_dir)]
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="replace", creationflags=flags)
    for line in proc.stdout:
        line = line.rstrip()
        if line:
            yield line
    yield proc.wait()
