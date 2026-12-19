import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
import parser as wa  # noqa: E402

L = "‎"
NOTICE = (
    f"[1/1/25, 10:00:00] Eva: {L}Los mensajes y las llamadas están cifrados de extremo a extremo. "
    "Solo las personas en este chat pueden leerlos, escucharlos o compartirlos."
)


def chat(*lines):
    return "\r\n".join((NOTICE, *lines))


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def zip(self, name, text, *files):
        with zipfile.ZipFile(self.dir / f"WhatsApp Chat - {name}.zip", "w") as z:
            z.writestr("_chat.txt", text)
            for f in files:  # "name" or ("name", content)
                z.writestr(*(f if isinstance(f, tuple) else (f, b"x")))

    def build(self, me=None):
        return wa.build_chats(
            [wa.read_export(p) for p in sorted(self.dir.glob("*.zip"))], me
        )


class MergeTest(Base):
    def test_overlap_renumbered_media_and_repeats(self):
        a = "[2/1/25, 10:00:00] Yo: ok"
        photo = f"{L}[3/1/25, 10:00:00] Eva: {L}<adjunto: %s>"
        n4, n9 = (f"0000000{i}-PHOTO-2025-01-03-10-00-00.jpg" for i in (4, 9))
        self.zip("Eva", chat(a, a, photo % n4), n4)
        self.zip("Eva1", chat(a, a, photo % n9, "[4/1/25, 10:00:00] Eva: nuevo"), n9)
        (c,), me = self.build()
        self.assertEqual(me, "Yo")
        self.assertFalse(c.group)
        self.assertEqual(
            [m.type for m in c.messages], ["system", "text", "text", "media", "text"]
        )
        self.assertEqual(len({m.id for m in c.messages}), 5)

    def test_partial_newer_export_keeps_old_history(self):
        self.zip("Eva", chat("[2/1/25, 10:00:00] Yo: a", "[3/1/25, 10:00:00] Eva: b"))
        self.zip("Eva 1", chat("[3/1/25, 10:00:00] Eva: b", "[4/1/25, 10:00:00] Yo: c"))
        (c,), _ = self.build()
        self.assertEqual([m.text for m in c.messages[1:]], ["a", "b", "c"])

    def test_edited_deleted_and_omitted(self):
        photo = "00000004-PHOTO-2025-01-03-10-00-00.jpg"
        self.zip(
            "Eva",
            chat(
                "[2/1/25, 10:00:00] Yo: hla",
                "[2/1/25, 10:01:00] Eva: secreto",
                f"{L}[3/1/25, 10:00:00] Eva: {L}imagen omitida",
            ),
        )
        self.zip(
            "Eva 1",
            chat(
                f"[2/1/25, 10:00:00] Yo: hola {L}<Se editó este mensaje.>",
                f"[2/1/25, 10:01:00] Eva: {L}Se eliminó este mensaje.",
                f"{L}[3/1/25, 10:00:00] Eva: {L}<adjunto: {photo}>",
            ),
            photo,
        )
        (c,), _ = self.build()
        _, edited, deleted, image = c.messages
        self.assertEqual((edited.text, edited.edited), ("hola", True))
        self.assertEqual((deleted.text, deleted.deleted), ("secreto", True))
        self.assertIsNotNone(image.member)

    def test_numeric_order_and_separators(self):
        for i, n in enumerate(["Eva", "Eva 2", "Eva10", "Eva (1)"]):
            self.zip(
                n,
                chat(f"[{i + 2}/1/25, 10:00:00] Eva: {n}", "[9/1/25, 10:00:00] Yo: x"),
            )
        (c,), _ = self.build()
        self.assertEqual(
            [s.removeprefix("WhatsApp Chat - ") for s in c.sources],
            ["Eva.zip", "Eva (1).zip", "Eva 2.zip", "Eva10.zip"],
        )

    def test_contact_whose_name_ends_in_number(self):
        self.zip("Eva", chat("[2/1/25, 10:00:00] Eva: a", "[2/1/25, 10:00:01] Yo: b"))
        self.zip(
            "Eva 2",
            NOTICE.replace("Eva", "Eva 2")
            + "\r\n[2/1/25, 10:00:00] Eva 2: c\r\n[2/1/25, 10:00:01] Yo: d",
        )
        chats, me = self.build()
        self.assertEqual({c.title for c in chats}, {"Eva", "Eva 2"})
        self.assertEqual(me, "Yo")

    def test_numbered_file_without_original(self):
        self.zip("Eva 3", chat("[2/1/25, 10:00:00] Eva: a", "[2/1/25, 10:00:01] Yo: b"))
        (c,), _ = self.build()
        self.assertEqual(c.title, "Eva")

    def media_of(self, c):
        out = []
        for m in c.messages:
            if m.type == "media":
                with zipfile.ZipFile(self.dir / m.zip) as z:
                    out.append(z.read(m.member))
        return out

    def test_burst_partly_cleared_either_way(self):
        line = f"{L}[3/1/25, 10:00:00] Eva: {L}"
        for first, second in (
            ("AB", "_B"),
            ("AB", "A_"),
            ("_B", "AB"),
            ("A_", "_B"),
            ("AB", "__"),
            ("AB", "AB"),
        ):
            for p in self.dir.glob("*.zip"):
                p.unlink()
            for name, shown, base in (("Eva", first, 2), ("Eva1", second, 7)):
                lines, files = [], []
                for i, c in enumerate(shown):
                    f = f"{base + i:08}-PHOTO-2025-01-03-10-00-00.jpg"
                    lines.append(
                        line + ("imagen omitida" if c == "_" else f"<adjunto: {f}>")
                    )
                    if c != "_":
                        files.append((f, c))
                self.zip(name, chat(*lines), *files)
            (c,), _ = self.build()
            self.assertEqual(sorted(self.media_of(c)), [b"A", b"B"], (first, second))

    def test_cleared_document_keeps_file(self):
        f = "00000002-Presupuesto.pdf"
        self.zip(
            "Eva",
            chat(
                f"{L}[3/1/25, 10:00:00] Eva: Presupuesto.pdf • {L}2 páginas {L}<adjunto: {f}>"
            ),
            f,
        )
        self.zip(
            "Eva1",
            chat(
                f"{L}[3/1/25, 10:00:00] Eva: Presupuesto.pdf • {L}2 páginas {L}documento omitido"
            ),
        )
        (c,), _ = self.build()
        self.assertEqual(len(self.media_of(c)), 1)

    def test_cleared_photo_with_caption_and_untitled_document(self):
        f, d = "00000002-PHOTO-2025-01-03-10-00-00.jpg", "00000003-Sin título.pdf"
        a, b = f"{L}[3/1/25, 10:00:00] Eva: ", f"{L}[3/1/25, 10:00:09] Eva: "
        self.zip(
            "Eva",
            chat(
                f"{a}Mira {L}<adjunto: {f}>",
                f"{b}Sin título • {L}2 páginas {L}<adjunto: {d}>",
            ),
            f,
            d,
        )
        self.zip(
            "Eva1",
            chat(
                f"{a}Mira {L}imagen omitida",
                f"{b}{L}Sin título • {L}2 páginas {L}documento omitido",
            ),
        )
        (c,), _ = self.build()
        self.assertEqual(len(self.media_of(c)), 2)
        self.assertEqual([m.text for m in c.messages[1:]], ["Mira", ""])

    def test_mangled_member_name(self):
        self.zip(
            "Eva",
            chat(f"{L}[3/1/25, 10:00:00] Eva: {L}<adjunto: 00000002-Canción.pdf>"),
            "00000002-Canci+?n.pdf",
        )
        (c,), _ = self.build()
        self.assertEqual(
            (len(self.media_of(c)), c.messages[-1].filename), (1, "Canción.pdf")
        )

    def test_copy_is_another_phone_with_its_own_updates(self):
        a = chat("[2/1/25, 10:00:00] Eva: a", "[2/1/25, 10:00:01] Yo: b")
        b = chat("[5/1/25, 10:00:00] Eva: c", "[5/1/25, 10:00:01] Yo: d")
        for name, text in (
            ("Eva", a),
            ("Eva1", a),
            ("Eva copia", b),
            ("Eva copia1", b),
        ):
            self.zip(name, text)
        chats, me = self.build()
        self.assertEqual(me, "Yo")
        self.assertEqual(
            {
                c.title: (len(c.messages), len(c.sources), c.contact, c.group)
                for c in chats
            },
            {"Eva": (3, 2, "Eva", False), "Eva copia": (3, 2, "Eva", False)},
        )

    def test_numbered_copy_without_its_original(self):
        self.zip(
            "Eva copia2", chat("[5/1/25, 10:00:00] Eva: c", "[5/1/25, 10:00:01] Yo: d")
        )
        (c,), me = self.build()
        self.assertEqual(
            (c.title, me, c.messages[-2].sender), ("Eva copia", "Yo", "Eva")
        )

    def test_group_member_renamed(self):
        head = (
            NOTICE.replace("Eva", "Cole")
            + "\r\n[2/1/25, 10:00:01] Yo: b\r\n[2/1/25, 10:00:02] Luz: c"
        )
        self.zip("Cole", head + "\r\n[2/1/25, 10:00:03] ~Ana: hola")
        self.zip(
            "Cole1",
            head
            + "\r\n[2/1/25, 10:00:03] Ana Trabajo: hola\r\n[2/1/25, 10:00:04] Ana Trabajo: x",
        )
        (c,), _ = self.build("Yo")
        self.assertEqual(
            [m.sender for m in c.messages[1:]],
            ["Yo", "Luz", "Ana Trabajo", "Ana Trabajo"],
        )

    def test_only_i_wrote(self):
        self.zip("Eva", chat("[2/1/25, 10:00:00] Yo: a"))
        (c,), me = self.build()
        self.assertEqual((me, c.messages[-1].sender, c.group), ("Yo", "Yo", False))

    def test_group(self):
        self.zip(
            "Cole",
            NOTICE.replace("Eva", "Cole") + "\r\n[2/1/25, 10:00:00] Ana: a"
            "\r\n[2/1/25, 10:00:01] Yo: b\r\n[2/1/25, 10:00:02] Eva: b",
        )
        self.zip("Eva", chat("[2/1/25, 10:00:00] Eva: a", "[2/1/25, 10:00:01] Yo: b"))
        chats, me = self.build()
        self.assertEqual(me, "Yo")
        self.assertEqual(
            {c.title: c.group for c in chats}, {"Cole": True, "Eva": False}
        )


class ParseTest(unittest.TestCase):
    def test_multiline_keeps_pasted_headers(self):
        (m,) = wa.parse_text(
            "[2/1/25, 10:00:00] Eva: mira\n[1/1/25, 9:00:00] Otro: hola\r\n"
        )
        self.assertIn("Otro: hola", m.text)

    def test_android_and_ampm(self):
        ms = wa.parse_text(
            "13/1/25, 9:05 p. m. - Eva: hola\n"
            "14/1/25, 12:01 a. m. - Eva: IMG-1.jpg (archivo adjunto)\npie\n"
            "14/1/25, 08:00 - Eva cambió el asunto",
            "z",
            {"IMG-1.jpg": wa.Member("IMG-1.jpg", (1, 1))},
        )
        self.assertEqual(
            [m.ts for m in ms],
            ["2025-01-13T21:05:00", "2025-01-14T00:01:00", "2025-01-14T08:00:00"],
        )
        self.assertEqual(
            (ms[1].kind, ms[1].text, ms[2].type), ("image", "pie", "system")
        )

    def test_us_dates(self):
        ms = wa.parse_text("[1/2/25, 10:00:00] A: x\r\n[1/22/25, 10:00:00] A: y")
        self.assertEqual(ms[0].ts, "2025-01-02T10:00:00")


if __name__ == "__main__":
    unittest.main()
