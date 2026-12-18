#!/usr/bin/env python3
"""Launch floating.py with a Python interpreter that has tkinter."""

import os
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent


def candidates():
    yield sys.executable
    local = os.environ.get("LOCALAPPDATA", "")
    if local:
        base = Path(local) / "Programs" / "Python"
        for name in ("Python313", "Python312", "Python311", "Python310"):
            yield str(base / name / "python.exe")
    yield r"C:\Program Files\PyManager\python.exe"
    yield "python3"
    yield "python"


def has_tkinter(exe):
    try:
        result = subprocess.run(
            [exe, "-c", "import tkinter"],
            capture_output=True, timeout=4,
        )
        return result.returncode == 0
    except Exception:
        return False


def main():
    bundled = BASE / "floating.exe"
    if bundled.is_file():
        subprocess.Popen([str(bundled)], cwd=str(BASE))
        print("floating widget launched:", bundled)
        return
    exe = next((c for c in candidates() if has_tkinter(c)), None)
    if exe is None:
        print("ERROR: no Python interpreter with tkinter found", file=sys.stderr)
        sys.exit(1)
    subprocess.Popen([exe, str(BASE / "floating.py")], cwd=str(BASE))
    print("floating widget launched with:", exe)


if __name__ == "__main__":
    main()
