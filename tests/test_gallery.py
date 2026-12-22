import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))

import gallery
import server


def item(chat, ts, crc=1, size=10, section="image"):
    return {
        "chat": chat,
        "title": chat,
        "group": False,
        "sender": "Ana",
        "me": False,
        "ts": ts,
        "id": f"{chat}{ts}",
        "zip": f"{chat}.zip",
        "section": section,
        "crc": crc,
        "size": size,
        "url": f"/media/{chat}{ts}",
    }


class Grouping(unittest.TestCase):
    def test_same_content_is_listed_once_with_every_chat(self):
        items = [item("b", "3"), item("c", "2", crc=9), item("a", "1")]
        groups = gallery.group_files(items)
        self.assertEqual(len(groups), 2)
        first = groups[0]
        self.assertEqual([s["chat"] for s in first["shares"]], ["b", "a"])
        self.assertEqual(first["chat"], "b")  # the newest one represents it
        self.assertEqual(first["first"], "1")

    def test_same_checksum_of_another_kind_is_not_the_same_file(self):
        items = [item("a", "2", section="sticker"), item("a", "1")]
        self.assertEqual(len(gallery.group_files(items)), 2)

    def test_sorting(self):
        groups = gallery.group_files(
            [
                item("a", "3", crc=1),
                item("b", "2", crc=2, size=50),
                item("c", "1", crc=1),
            ]
        )

        def order(sort):
            return [g["crc"] for g in gallery.sort_groups(groups, sort)]

        self.assertEqual(order("new"), [1, 2])
        self.assertEqual(order("old"), [1, 2])  # crc 1 was first seen at "1"
        self.assertEqual(order("shared"), [1, 2])
        self.assertEqual(order("big"), [2, 1])


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class Thumbnails(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        src = self.dir / "src.png"
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "testsrc=size=1200x800",
                "-frames:v",
                "1",
                str(src),
            ],
            check=True,
        )
        with zipfile.ZipFile(self.dir / "WhatsApp Chat - Ana.zip", "w") as z:
            z.writestr(
                "_chat.txt",
                "[01/03/24, 10:00:00] Ana: ‎<adjunto: 00000001-PHOTO-a.png>\n",
            )
            z.write(src, "00000001-PHOTO-a.png")
        self.store = server.Store(self.dir)
        self.token = next(iter(self.store.current().media))

    def test_makes_a_small_picture_once_and_keeps_it(self):
        made = self.store.thumb(self.token)
        self.assertIn(made.suffix, (".webp", ".png"))  # PNG may be transparent
        self.assertLess(made.stat().st_size, 200_000)
        with mock.patch("subprocess.run") as run:
            self.assertEqual(self.store.thumb(self.token), made)
            run.assert_not_called()
        # A new run (e.g. after a restart) keeps the thumbnail, but empties the media cache.
        self.assertEqual(server.Store(self.dir).thumb(self.token), made)

    def test_jpeg_photos_get_a_jpeg(self):
        photo = self.dir / "photo.jpg"
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "mandelbrot=size=1600x1200",
                "-frames:v",
                "1",
                "-q:v",
                "2",
                str(photo),
            ],
            check=True,
        )
        with zipfile.ZipFile(self.dir / "WhatsApp Chat - Eva.zip", "w") as z:
            z.writestr(
                "_chat.txt",
                "[01/03/24, 10:00:00] Eva: \u200e<adjunto: 00000001-PHOTO-c.jpg>\n",
            )
            z.write(photo, "00000001-PHOTO-c.jpg")
        store = server.Store(self.dir)
        token = next(
            t for t, (p, *_) in store.current().media.items() if "Eva" in p.name
        )
        made = store.thumb(token)
        self.assertEqual(made.suffix, ".jpg")
        self.assertLess(made.stat().st_size, photo.stat().st_size)

    def test_a_file_ffmpeg_cannot_read_is_not_retried(self):
        with zipfile.ZipFile(self.dir / "WhatsApp Chat - Eva.zip", "w") as z:
            z.writestr(
                "_chat.txt",
                "[01/03/24, 10:00:00] Eva: ‎<adjunto: 00000001-PHOTO-b.jpg>\n",
            )
            z.writestr("00000001-PHOTO-b.jpg", b"not a picture")
        store = server.Store(self.dir)
        token = next(
            t for t, (p, *_) in store.current().media.items() if "Eva" in p.name
        )
        self.assertIsNone(store.thumb(token))
        with mock.patch("subprocess.run") as run:
            self.assertIsNone(store.thumb(token))
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
