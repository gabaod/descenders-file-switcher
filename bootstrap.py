"""Checks requirements.txt and pip-installs anything that is missing or too old, before the app starts.

Uses only the standard library so it can run before PySide6 / numpy exist.
"""
from __future__ import annotations

import importlib
import re
import subprocess
import sys
from importlib import metadata
from pathlib import Path

_LINE = re.compile(r"^\s*([A-Za-z0-9_.\-]+)\s*(?:\[[^\]]*\])?\s*(?:(>=|==|>|<=|<|~=)\s*([A-Za-z0-9_.]+))?")


def _vt(v: str):
    return tuple(int(x) for x in re.findall(r"\d+", v)[:4])


def _satisfied(installed: str, op: str | None, ver: str | None) -> bool:
    if not op or not ver:
        return True
    a, b = _vt(installed), _vt(ver)
    return {">=": a >= b, "==": a == b, ">": a > b, "<=": a <= b, "<": a < b, "~=": a >= b}.get(op, True)


def _popup(title: str, text: str):
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, text, title, 0x10)
    except Exception:
        pass


def find_missing(req_file: Path) -> list[str]:
    missing = []
    for raw in req_file.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        m = _LINE.match(line)
        if not m:
            continue
        name, op, ver = m.groups()
        try:
            installed = metadata.version(name)
        except metadata.PackageNotFoundError:
            missing.append(line)
            continue
        if not _satisfied(installed, op, ver):
            missing.append(line)
    return missing


def ensure_requirements(req_file: Path | None = None) -> None:
    if getattr(sys, "frozen", False):          # a packaged exe already contains everything
        return
    req = Path(req_file) if req_file else Path(__file__).with_name("requirements.txt")
    if not req.exists():
        return
    missing = find_missing(req)
    if not missing:
        return
    print("Missing Python packages: " + ", ".join(missing))
    print("Installing them now (one-time, needs internet)...")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.stdout is None else 0
    base = [sys.executable, "-m", "pip"]
    if subprocess.run(base + ["--version"], capture_output=True, creationflags=flags).returncode != 0:
        subprocess.run([sys.executable, "-m", "ensurepip", "--upgrade"], creationflags=flags)
    code = subprocess.run(base + ["install", "--disable-pip-version-check", *missing], creationflags=flags).returncode
    if code != 0:                              # retry as a per-user install (no admin rights needed)
        code = subprocess.run(base + ["install", "--user", "--disable-pip-version-check", *missing],
                              creationflags=flags).returncode
    importlib.invalidate_caches()
    still = find_missing(req)
    if code != 0 or still:
        msg = ("Could not install: " + ", ".join(still or missing) +
               "\n\nTry running this in a terminal:\n    pip install -r requirements.txt")
        print(msg)
        _popup("Descenders File Switcher", msg)
        sys.exit(1)
    print("All requirements installed.\n")


if __name__ == "__main__":
    ensure_requirements()
