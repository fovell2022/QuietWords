"""Zip the clean source tree (code + build scripts + data seeds, no user data)."""
from __future__ import annotations

import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ZIP = ROOT / "release" / "QuietWords-1.1.2-source.zip"
sys.path.insert(0, str(ROOT))
from qw.books import BOOKS

INCLUDE = [
    "app.py",
    ".gitignore",
    ".gitattributes",
    "LICENSE",
    "README.md",
    "docs/support/wechat.png",
    "docs/support/alipay.png",
    "build_exe.cmd",
    "qw",
    "tests",
    "build/QuietWords.spec",
    "build/version.txt",
    "build/make_source_zip.py",
    "build/make_release.py",
    "build/make_portable.py",
    "data/starter.tsv",
    "data/ielts_previous.tsv",
    "data/SOURCES.txt",
    "data/qwerty-learner-LICENSE.txt",
    *(f"data/{book}.tsv" for book in BOOKS),
]
SKIP_SUFFIX = (".pyc", ".log", ".db", ".db-wal", ".db-shm")
SKIP_DIRS = {"__pycache__", "work"}


def main() -> int:
    files: list[Path] = []
    for name in INCLUDE:
        path = ROOT / name
        if path.is_file():
            files.append(path)
        elif path.is_dir():
            for item in sorted(path.rglob("*.py")):
                if not item.is_file():
                    continue
                rel = item.relative_to(ROOT)
                if any(part in SKIP_DIRS for part in rel.parts):
                    continue
                if item.suffix.lower() in SKIP_SUFFIX:
                    continue
                files.append(item)
    ZIP.parent.mkdir(parents=True, exist_ok=True)
    if ZIP.exists():
        ZIP.unlink()
    with zipfile.ZipFile(ZIP, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in files:
            zf.write(path, Path("QuietWords-1.1.2-src") / path.relative_to(ROOT))
    print("files:", len(files), "zip:", ZIP, ZIP.stat().st_size)
    with zipfile.ZipFile(ZIP) as zf:
        for name in ("QuietWords-1.1.2-src/app.py",
                     "QuietWords-1.1.2-src/data/starter.tsv"):
            print(f"  {name}: {zf.read(name)[:12]!r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
