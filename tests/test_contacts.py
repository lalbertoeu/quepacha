import base64
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
import contacts  # noqa: E402

JPEG = "data:image/jpeg;base64," + base64.b64encode(b"\xff\xd8photo").decode()


class ContactsTest(unittest.TestCase):
    def test_import_merges_and_keeps_photos(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            src = folder / "in.json"

            def load(contacts_, chats, photos):
                src.write_text(
                    json.dumps(
                        {"contacts": contacts_, "chats": chats, "photos": photos}
                    ),
                    "utf-8",
                )
                contacts.import_file(src, folder)
                return contacts.load(folder)

            load(
                [{"name": "Ana", "photo": "p0"}, {"name": "Luz", "photo": None}],
                [],
                {"p0": JPEG, "bad": "data:text/html,x"},
            )
            agenda = load(
                [{"name": "Ana", "photo": None}, {"name": "Eva", "photo": None}],
                [{"name": "Cole", "photo": None}],
                {},
            )
            self.assertEqual(
                [c["name"] for c in agenda["contacts"]], ["Ana", "Eva", "Luz"]
            )
            self.assertEqual(set(contacts.photo_index(agenda)), {"ana"})
            self.assertEqual(len(list((folder / "contacts" / "photos").iterdir())), 1)

    def test_vcards(self):
        photo = base64.b64encode(b"\xff\xd8card").decode()
        card = (
            "BEGIN:VCARD\r\nVERSION:3.0\r\nN:Ruiz;Ana;;;\r\nFN:Ana\\, Ruiz\r\nORG:ACME;\r\n"
            "item1.TEL;type=pref:612 34 56 78\r\nEMAIL;type=HOME:ana@example.com\r\nNOTE:pin 1234\r\n"
            f"PHOTO;ENCODING=b;TYPE=JPEG:{photo[:4]}\r\n {photo[4:]}\r\nEND:VCARD\r\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "c.vcf").write_text(card, "utf-8")
            self.assertEqual(
                contacts.import_vcards(folder / "c.vcf", folder), (1, 1, 1)
            )
            self.assertNotIn(
                "pin", (folder / "contacts" / "icloud.json").read_text("utf-8")
            )
            d = contacts.Directory(folder)
            number = "\u202a+34\xa0612\xa034\xa056\xa078\u202c"
            self.assertEqual((d.name(number), d.name("Luz")), ("Ana, Ruiz", "Luz"))
            self.assertIsNotNone(d.photo(number))
            self.assertEqual(d.details("Ana, Ruiz")["org"], ["ACME"])
            self.assertEqual(d.details(number)["phones"], ["612 34 56 78"])


if __name__ == "__main__":
    unittest.main()
