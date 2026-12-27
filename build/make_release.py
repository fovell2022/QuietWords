"""Build helper: smoke-test the packed exe and assemble the release zip."""
from __future__ import annotations

import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXE = ROOT / "dist" / "QuietWords.exe"
REL = ROOT / "release" / "QuietWords-1.1.2"
ZIP = ROOT / "release" / "QuietWords-1.1.2-win64.zip"
PAYLOAD = {
    "QuietWords.exe": EXE,
    "README.md": ROOT / "README.md",
    "LICENSE": ROOT / "LICENSE",
    "SOURCES.txt": ROOT / "data" / "SOURCES.txt",
    "qwerty-learner-LICENSE.txt": ROOT / "data" / "qwerty-learner-LICENSE.txt",
    "docs/support/wechat.png": ROOT / "docs/support/wechat.png",
    "docs/support/alipay.png": ROOT / "docs/support/alipay.png",
}


def smoke() -> int:
    result = subprocess.run([str(EXE), "--smoke-test"], timeout=90)
    print("Offline self-test exit code:", result.returncode)
    return result.returncode


def assemble() -> None:
    REL.mkdir(parents=True, exist_ok=True)
    for name, source in PAYLOAD.items():
        (REL / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, REL / name)
    print("copied exe ->", REL)


def pack() -> None:
    if ZIP.exists():
        ZIP.unlink()
    with zipfile.ZipFile(ZIP, "w", zipfile.ZIP_DEFLATED) as zf:
        # A user may already have run this copy. Never ship their data/.
        for name in PAYLOAD:
            zf.write(REL / name, Path(REL.name) / name)
    with zipfile.ZipFile(ZIP) as zf:
        for info in zf.infolist():
            print(f"  {info.filename}  {info.file_size}")
    print("zip:", ZIP, ZIP.stat().st_size)


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "all"
    rc = 0
    if mode in ("smoke", "all"):
        rc = smoke()
    if not rc and mode in ("assemble", "all"):
        assemble()
    if not rc and mode in ("pack", "all"):
        pack()
    sys.exit(rc)
