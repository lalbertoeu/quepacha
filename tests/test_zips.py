import contextlib
import io
import os
import struct
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
import repair_zips  # noqa: E402
from zips import open_zip  # noqa: E402


class Unseekable(io.BytesIO):
    """Forces data descriptors, as iOS writes them."""

    def seekable(self):
        return False

    def seek(self, *a):
        raise OSError

    def tell(self):
        raise OSError


def write(path, files, listed):
    """A zip whose central directory only has the first `listed` entries."""
    buf = Unseekable()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data, method in files:
            z.writestr(name, data, method)
    raw = buf.getvalue()
    end = raw.rfind(b"PK\x05\x06")
    size, start = struct.unpack_from("<2L", raw, end + 12)
    pos = start
    for _ in range(listed):
        pos += 46 + sum(struct.unpack_from("<3H", raw, pos + 28))
    cut = (
        raw[:pos]
        + raw[end : end + 12]
        + struct.pack("<2L", pos - start, start)
        + raw[end + 20 :]
    )
    path.write_bytes(cut)


class ZipsTest(unittest.TestCase):
    def test_recovers_entries_missing_from_the_directory(self):
        trap = b"x" + b"PK\x07\x08" + b"\0" * 12 + b"PK\x03\x04" + b"y" * 50
        files = [
            ("a.jpg", b"A" * 100, 0),
            ("ñ.jpg", trap, 0),
            ("c.mp4", b"", 0),
            ("_chat.txt", b"hola " * 5000, zipfile.ZIP_DEFLATED),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            for listed in range(4):
                path = Path(tmp) / f"{listed}.zip"
                write(path, files, listed)
                if listed == 0:
                    continue  # an empty directory is not what iOS does
                with open_zip(path) as z:
                    self.assertEqual(
                        {i.filename: z.read(i) for i in z.infolist()},
                        {n: d for n, d, _ in files},
                    )

    def test_reports_what_cannot_be_recovered(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.zip"
            write(path, [("a", b"1", 0), ("b", b"2", 0)], 1)
            raw = path.read_bytes()
            path.write_bytes(raw.replace(b"PK\x07\x08", b"PK\x07\x09"))
            with open_zip(path) as z:
                self.assertEqual((z.namelist(), z.missing), (["a"], 1))

    def test_repair_keeps_the_original_and_rewrites_everything(self):
        files = [
            ("a.jpg", b"A" * 100, 0),
            ("ñ.jpg", b"B", 0),
            ("_chat.txt", b"hola " * 500, zipfile.ZIP_DEFLATED),
        ]
        with (
            tempfile.TemporaryDirectory() as tmp,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            path = Path(tmp) / "x.zip"
            write(path, files, 1)
            raw = path.read_bytes()
            self.assertFalse(
                repair_zips.repair(path)
            )  # too recent: may still be copying
            self.addCleanup(setattr, repair_zips, "SETTLE", repair_zips.SETTLE)
            repair_zips.SETTLE = -1
            os.utime(path, (1e9, 1e9))
            self.assertTrue(repair_zips.repair(path))
            with zipfile.ZipFile(path) as z:
                self.assertEqual(
                    [(i.filename, z.read(i)) for i in z.infolist()],
                    [(n, d) for n, d, _ in files],
                )
            self.assertEqual((Path(tmp) / "originales" / "x.zip").read_bytes(), raw)
            self.assertEqual(path.stat().st_mtime, 1e9)
            self.assertFalse(repair_zips.repair(path))  # nothing left to do
            self.assertEqual(len(list(Path(tmp).iterdir())), 2)

    def test_repair_refuses_unrecoverable_zips(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            path = Path(tmp) / "x.zip"
            write(path, [("a", b"1", 0), ("b", b"2", 0)], 1)
            raw = path.read_bytes().replace(b"PK\x07\x08", b"PK\x07\x09")
            path.write_bytes(raw)
            self.addCleanup(setattr, repair_zips, "SETTLE", repair_zips.SETTLE)
            repair_zips.SETTLE = -1
            with self.assertRaises(ValueError):
                repair_zips.repair(path)
            self.assertEqual(
                (path.read_bytes(), len(list(Path(tmp).iterdir()))), (raw, 1)
            )

    def test_normal_zip_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "n.zip"
            with zipfile.ZipFile(path, "w") as z:
                z.writestr("a", b"1")
            with open_zip(path) as z:
                self.assertEqual(z.namelist(), ["a"])


if __name__ == "__main__":
    unittest.main()
