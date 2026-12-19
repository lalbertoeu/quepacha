"""Rewrite iOS exports whose index is incomplete (above 4 GB) as valid Zip64 files.

Usage: python3 app/repair_zips.py [folder]
Nothing is recompressed. The rewritten file is verified entry by entry before it takes the
original's name; the original is moved to originales/, never deleted.
"""

from __future__ import annotations

import os
import shutil
import sys
import time
import zipfile
from pathlib import Path

from zips import open_zip

ROOT = Path(__file__).resolve().parent.parent
CHUNK = 1 << 20
SETTLE = 60  # seconds without changes before a file is considered fully copied


def needs_repair(path: Path) -> bool:
    with zipfile.ZipFile(path) as plain, open_zip(path) as full:
        if full.missing:
            raise ValueError(
                f"faltan {full.missing} archivos que no se pueden recuperar; expórtalo de nuevo"
            )
        return len(full.filelist) > len(plain.filelist)


def rewrite(source: Path, target: Path) -> None:
    with open_zip(source) as src, zipfile.ZipFile(target, "w", allowZip64=True) as dst:
        for info in src.infolist():
            new = zipfile.ZipInfo(info.filename, info.date_time)
            new.compress_type, new.external_attr = (
                info.compress_type,
                info.external_attr,
            )
            new.file_size = info.file_size
            with (
                src.open(info) as r,
                dst.open(new, "w", force_zip64=info.file_size >= 1 << 31) as w,
            ):
                shutil.copyfileobj(r, w, CHUNK)  # reading also checks the source CRC


def verify(source: Path, target: Path) -> None:
    """Every entry must be there, in order, readable by a plain zip reader."""
    with open_zip(source) as src, zipfile.ZipFile(target) as dst:

        def summary(z):
            return [(i.filename, i.file_size, i.CRC) for i in z.infolist()]

        if summary(src) != summary(dst):
            raise ValueError("la copia no coincide con el original")
        if broken := dst.testzip():
            raise ValueError(f"la copia tiene dañado «{broken}»")


def repair(path: Path) -> bool:
    before = path.stat()
    if time.time() - max(before.st_mtime, before.st_ctime) < SETTLE:
        print(f"  {path.name}: se está copiando todavía; inténtalo en un minuto")
        return False
    if not needs_repair(path):
        return False
    if shutil.disk_usage(path.parent).free < before.st_size * 1.1:
        raise OSError("no hay espacio libre suficiente")
    backup = path.parent / "originales" / path.name
    if backup.exists():
        raise FileExistsError(f"ya existe «originales/{path.name}»")
    part = path.with_name(path.name + ".part")
    try:
        print(f"  {path.name}: convirtiendo…", flush=True)
        rewrite(path, part)
        print("    verificando…", flush=True)
        verify(path, part)
        after = path.stat()
        if (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
            raise OSError("el original ha cambiado mientras se convertía")
        os.utime(part, ns=(before.st_atime_ns, before.st_mtime_ns))
        backup.parent.mkdir(exist_ok=True)
        path.rename(backup)
        try:
            part.rename(path)
        except OSError:
            backup.rename(path)
            raise
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    print("    hecho; original en originales/", flush=True)
    return True


def main() -> int:
    folder = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT
    done = failed = 0
    for path in sorted(folder.glob("*.zip")):
        if path.is_symlink():
            continue
        try:
            done += repair(path)
        except (OSError, ValueError, zipfile.BadZipFile) as exc:
            failed += 1
            print(f"  {path.name}: NO convertido: {exc}", flush=True)
    print(f"Convertidos: {done}. Con problemas: {failed}.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
