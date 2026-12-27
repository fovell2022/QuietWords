"""Zip the onedir build into a portable package (no %TEMP% extraction at run time)."""
from __future__ import annotations

import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist" / "QuietWords"
ZIP = ROOT / "release" / "QuietWords-1.1.2-portable.zip"


def main() -> int:
    if not (DIST / "QuietWords.exe").exists():
        print("missing onedir build:", DIST)
        return 1
    ZIP.parent.mkdir(parents=True, exist_ok=True)
    if ZIP.exists():
        ZIP.unlink()
    count = 0
    with zipfile.ZipFile(ZIP, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(DIST.rglob("*")):
            if (not path.is_file() or path.suffix.lower() in (".log", ".pdb")
                    or path.relative_to(DIST).parts[0] not in ("_internal", "QuietWords.exe")):
                continue
            zf.write(path, Path("QuietWords-1.1.2") / path.relative_to(DIST))
            count += 1
    print("files:", count, "size:", ZIP.stat().st_size)
    # The payload must be plaintext inside the archive, or it is useless elsewhere.
    with zipfile.ZipFile(ZIP) as zf:
        for name in ("QuietWords-1.1.2/_internal/data/starter.tsv",
                     "QuietWords-1.1.2/QuietWords.exe"):
            try:
                head = zf.read(name)[:16]
            except KeyError:
                print("missing entry:", name)
                continue
            print(f"  {name}: {head[:12]!r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
