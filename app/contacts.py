"""Address book kept locally: WhatsApp Web (names, photos) and iCloud vCards (details).

Usage: python3 app/contacts.py whatsapp-contacts.json | contacts.vcf
WhatsApp imports merge into contacts/agenda.json; a vCard file replaces contacts/icloud.json.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import sys
import unicodedata
from pathlib import Path

from parser import fold

ROOT = Path(__file__).resolve().parent.parent


def agenda_path(folder: Path) -> Path:
    return folder / "contacts" / "agenda.json"


def load(folder: Path) -> dict:
    try:
        data = json.loads(agenda_path(folder).read_text("utf-8"))
        return {"contacts": list(data["contacts"]), "chats": list(data["chats"])}
    except (OSError, ValueError, KeyError, TypeError):
        return {"contacts": [], "chats": []}


def phone_key(number: str) -> str | None:
    """Comparable form: Spanish numbers without prefix, foreign ones in full."""
    digits = re.sub(r"\D", "", number)
    digits = digits[2:] if digits.startswith("00") else digits
    if digits.startswith("34") and len(digits) == 11:
        digits = digits[2:]
    return digits if len(digits) >= 7 else None


def is_phone(name: str) -> bool:
    return bool(re.fullmatch(r"[\W_]*\+[\d\s().\-\u2011\u202c\u2069]+", name))


class Directory:
    """Everything known about people, looked up by name or phone number."""

    def __init__(self, folder: Path):
        self.photos = photo_index(load(folder))
        self.people: dict[str, list[dict]] = {}
        self.by_phone: dict[str, dict] = {}
        try:
            cards = list(
                json.loads((folder / "contacts" / "icloud.json").read_text("utf-8"))
            )
        except (OSError, ValueError, TypeError):
            cards = []
        for card in cards:
            self.people.setdefault(fold(card["name"]), []).append(card)
            for number in card["phones"]:
                if key := phone_key(number):
                    self.by_phone.setdefault(key, card)

    def name(self, sender: str | None) -> str | None:
        """Unsaved numbers get the name they have in the address book."""
        if (
            sender
            and is_phone(sender)
            and (card := self.by_phone.get(phone_key(sender) or ""))
        ):
            return card["name"]
        return sender

    def photo(self, sender: str | None) -> str | None:
        if not sender:
            return None
        key = fold(self.name(sender))
        cards = self.people.get(key, [])
        return self.photos.get(key) or next(
            (c["photo"] for c in cards if c.get("photo")), None
        )

    def details(self, sender: str) -> dict:
        out: dict[str, list[str]] = {}
        for card in self.people.get(fold(self.name(sender)), []):
            for f in ("phones", "emails", "org", "address", "birthday"):
                for value in card.get(f, []):
                    if value not in out.setdefault(f, []):
                        out[f].append(value)
        if is_phone(sender):
            number = sender.strip("\u202a\u202c\u2068\u2069 ")
            if phone_key(number) not in {phone_key(n) for n in out.get("phones", [])}:
                out.setdefault("phones", []).insert(0, number)
        return out


def photo_index(agenda: dict) -> dict[str, str]:
    """Folded name -> photo file. A chat's own photo beats a homonym in the address book."""
    index: dict[str, str] = {}
    for entry in [*agenda["chats"], *agenda["contacts"]]:
        if entry.get("photo"):
            index.setdefault(fold(entry["name"]), entry["photo"])
    return index


def _merge(old: list[dict], new: list[dict]) -> list[dict]:
    known: dict[str, list[dict]] = {}
    for e in old:
        known.setdefault(fold(e["name"]), []).append(e)
    fresh: dict[str, list[dict]] = {}
    for e in new:
        fresh.setdefault(fold(e["name"]), []).append(e)
    for name, entries in fresh.items():
        previous = [e["photo"] for e in known.get(name, []) if e.get("photo")]
        # People hide or remove photos: keep the last one seen.
        if previous and not any(e.get("photo") for e in entries):
            entries[0]["photo"] = previous[0]
    return sorted(
        (e for es in {**known, **fresh}.values() for e in es),
        key=lambda e: e["name"].casefold(),
    )


def import_file(source: Path, folder: Path) -> tuple[int, int, int]:
    data = json.loads(source.read_text("utf-8"))
    photos = folder / "contacts" / "photos"
    photos.mkdir(parents=True, exist_ok=True)
    files: dict[str, str] = {}
    for key, uri in data["photos"].items():
        head, _, body = uri.partition(",")
        try:
            raw = base64.b64decode(body, validate=True)
        except binascii.Error:
            continue
        if not head.startswith("data:image/jpeg") or not raw.startswith(b"\xff\xd8"):
            continue
        name = hashlib.sha1(raw).hexdigest()[:16] + ".jpg"
        (photos / name).write_bytes(raw)
        files[key] = name

    def clean(entries, *fields):
        return [
            {
                **{f: e[f] for f in fields if f in e},
                "photo": files.get(e.get("photo") or ""),
            }
            for e in entries
        ]

    old = load(folder)
    agenda = {
        "updated": data.get("date"),
        "contacts": _merge(
            old["contacts"], clean(data["contacts"], "name", "sub", "whatsapp")
        ),
        "chats": _merge(old["chats"], clean(data["chats"], "name")),
    }
    path = agenda_path(folder)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(agenda, ensure_ascii=False, indent=1), "utf-8")
    tmp.replace(path)
    return len(agenda["contacts"]), len(agenda["chats"]), len(files)


def parse_vcards(text: str):
    """Yield (card, photo bytes). Notes are skipped on purpose: people keep secrets there."""
    card: dict | None = None
    photo = b""
    for line in re.sub(r"\r?\n[ \t]", "", text).splitlines():
        head, sep, value = line.partition(":")
        prop = re.sub(r"^item\d+\.", "", head.split(";")[0], flags=re.I).upper()
        if prop == "BEGIN":
            card, photo = (
                {
                    "name": "",
                    "phones": [],
                    "emails": [],
                    "org": [],
                    "address": [],
                    "birthday": [],
                },
                b"",
            )
        elif card is None or not sep:
            continue
        elif prop == "END":
            # Cards saved from an e-mail have no name at all.
            card["name"] = card["name"] or next(
                (v for f in ("org", "emails", "phones") for v in card[f]), ""
            )
            if card["name"]:
                yield card, photo
            card = None
        elif prop == "PHOTO":
            try:
                photo = base64.b64decode(re.sub(r"\s", "", value), validate=True)
            except binascii.Error:
                pass
        else:
            parts = [
                re.sub(r"\\(.)", lambda m: "\n" if m[1] in "nN" else m[1], v).strip()
                for v in re.split(r"(?<!\\);", value)
            ]
            joined = ", ".join(v.replace("\n", " ") for v in parts if v)
            if not joined:
                continue
            if prop == "FN":
                card["name"] = unicodedata.normalize("NFC", joined)
            elif prop == "BDAY":
                # Year 1604 is how Apple says "no year".
                card["birthday"].append(re.sub(r"^1604-", "--", joined[:10]))
            elif key := {
                "TEL": "phones",
                "EMAIL": "emails",
                "ORG": "org",
                "ADR": "address",
            }.get(prop):
                card[key].append(joined)


def import_vcards(source: Path, folder: Path) -> tuple[int, int, int]:
    photos = folder / "contacts" / "photos"
    photos.mkdir(parents=True, exist_ok=True)
    cards, saved = [], 0
    for card, raw in parse_vcards(source.read_text("utf-8", "replace")):
        ext = (
            "jpg"
            if raw.startswith(b"\xff\xd8")
            else "png"
            if raw.startswith(b"\x89PNG")
            else None
        )
        card["photo"] = None
        if ext:
            card["photo"] = f"{hashlib.sha1(raw).hexdigest()[:16]}.{ext}"
            (photos / card["photo"]).write_bytes(raw)
            saved += 1
        cards.append(card)
    path = folder / "contacts" / "icloud.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(cards, ensure_ascii=False, indent=1), "utf-8")
    tmp.replace(path)
    return len(cards), sum(bool(c["phones"]) for c in cards), saved


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    if sys.argv[1].lower().endswith(".vcf"):
        print(
            "contactos: %d, con teléfono: %d, fotos: %d"
            % import_vcards(Path(sys.argv[1]), ROOT)
        )
        sys.exit()
    print("contactos: %d, chats: %d, fotos: %d" % import_file(Path(sys.argv[1]), ROOT))
