"""Parse WhatsApp export zips and merge several exports of one chat into a thread."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from zips import open_zip

MARKS = "﻿‎‏"
_DATE = r"(\d{1,4}[./-]\d{1,2}[./-]\d{2,4})"
_TIME = r"(\d{1,2}[:.]\d{2}(?:[:.]\d{2})?)\s*([apAP]\.?\s*[mM]\b\.?)?"
IOS_RE = re.compile(rf"^\[{_DATE},?\s+{_TIME}\]\s?(.*)$", re.S)
ANDROID_RE = re.compile(rf"^{_DATE},?\s+{_TIME}\s+-\s(.*)$", re.S)
SENDER_RE = re.compile(r"^([^\n]{1,120}?):(?:[ ]|$)(.*)$", re.S)
ATTACH_IOS_RE = re.compile(
    r"\u200e?<[^<>:\n]{2,25}:\s*(\d{8}-[^<>\n]+|[^<>\n]+\.\w{1,6})>"
)
ATTACH_ANDROID_RE = re.compile(
    r"^‎?([^\n]+?\.\w{1,6}) \((?:archivo adjunto|file attached)\)\n?"
)
EDITED_RE = re.compile(
    r"\s*‎?<(?:Se editó este mensaje|Este mensaje se editó|Este mensaje fue editado|This message was edited)\.?>\s*$"
)
DELETED_RE = re.compile(
    r"^(?:Se eliminó este mensaje|Este mensaje se eliminó|Este mensaje fue eliminado|Eliminaste este mensaje|"
    r"Has eliminado este mensaje|This message was deleted|You deleted this message)\b.{0,40}$",
    re.I,
)
OMITTED_RE = re.compile(
    r"(?:\b(?:omitid[oa]|omitted)\.?|<Multimedia omitido>|<Media omitted>)$", re.I
)
CALL_RE = re.compile(
    r"\b(?:llamada|videollamada|voice call|video call|missed call)\b", re.I
)
ENCRYPTION_RE = re.compile(
    r"cifrad[oa]s de extremo a extremo|end-to-end encrypted", re.I
)
USER_CONTENT_RE = re.compile(r"^(?:Ubicación|Location|ENCUESTA|POLL)\b", re.I)
TITLE_PREFIX_RE = re.compile(
    r"^(?:WhatsApp Chat|Chat de WhatsApp)(?:\s+-|\s+with|\s+con)\s+", re.I
)
INDEX_RE = re.compile(r"^\d{8}-")
# WhatsApp's own "imagen omitida" after an optional caption or document name.
OMITTED_TAIL_RE = re.compile(
    r"^(.*?)\s*\u200e([^\u200e\n]{3,40}\b(?:omitid[oa]|omitted)\.?)\s*$", re.S | re.I
)
PAGES_RE = re.compile(r"\s+•\s+\d+\s+\w+$")  # "Factura.pdf • 2 páginas"
KIND_BY_EXT = {
    "image": {"jpg", "jpeg", "png", "gif", "heic", "bmp", "avif"},
    "sticker": {"webp"},
    "video": {"mp4", "mov", "3gp", "m4v", "webm"},
    "audio": {"opus", "ogg", "m4a", "mp3", "aac", "wav", "amr"},
}
OMITTED_KINDS = [
    ("file", r"document"),
    ("sticker", r"sticker"),
    ("gif", r"\bgif\b"),
    ("image", r"imagen|foto|image|photo"),
    ("video", r"v[ií]deo"),
    ("audio", r"audio"),
    ("contact", r"contact"),
]


def fold(s: str) -> str:
    """Loose name comparison: file names lose characters such as '/' or ':'."""
    s = unicodedata.normalize("NFKC", s).casefold()
    return "".join(c for c in s if c.isalnum()) or s.strip()


@dataclass
class Message:
    ts: str  # naive local ISO time; sorts lexicographically
    sender: str | None
    text: str
    type: str = "text"  # text | media | system | call | deleted
    kind: str | None = None
    filename: str | None = None
    zip: str | None = None
    member: str | None = None
    digest: tuple[int, int] | None = None  # CRC and size of the attached file
    edited: bool = False
    deleted: bool = False
    id: str = ""

    @property
    def omitted(self) -> bool:
        return self.type == "media" and self.member is None


@dataclass
class Member:
    path: str
    digest: tuple[int, int]


@dataclass
class Export:
    path: Path
    title: str  # title as written in the file name, number included
    messages: list[Message]
    senders: set[str]  # people who wrote something
    names: set[str]  # senders, including those of system notices
    missing: int = 0  # files the zip declares but does not hold


@dataclass
class Chat:
    id: str
    title: str
    group: bool
    messages: list[Message]
    sources: list[str] = field(default_factory=list)
    contact: str = ""  # name in the address book; the title may add "copia"


def clean_title(stem: str) -> str:
    return TITLE_PREFIX_RE.sub("", unicodedata.normalize("NFC", stem)).strip()


def kind_of(filename: str) -> str:
    m = re.search(r"-(PHOTO|VIDEO|AUDIO|GIF|STICKER)-", filename)
    if m:
        return {"PHOTO": "image"}.get(m[1], m[1].lower())
    ext = filename.rsplit(".", 1)[-1].lower()
    if ext == "vcf":
        return "contact"
    return next((k for k, exts in KIND_BY_EXT.items() if ext in exts), "file")


def _records(raw: str):
    """Yield (date, time, ampm, rest). iOS ends messages with CRLF and uses a bare
    LF inside them, so a chat pasted in a message does not split it."""
    sep = "\r\n" if "\r\n" in raw else "\n"
    current = None
    for line in raw.split(sep):
        m = IOS_RE.match(line.lstrip(MARKS)) or ANDROID_RE.match(line.lstrip(MARKS))
        if m:
            if current:
                yield current
            current = [m[1], m[2], m[3], m[4]]
        elif current:
            current[3] += "\n" + line
    if current:
        yield current


def _date_order(dates) -> str:
    for d in dates:
        a, b, _ = map(int, re.split(r"[./-]", d))
        if a > 31:
            return "ymd"
        if a > 12:
            return "dmy"
        if b > 12:
            return "mdy"
    return "dmy"


def _timestamp(date: str, time: str, ampm: str | None, order: str) -> str:
    parts = dict(zip(order, map(int, re.split(r"[./-]", date))))
    year = parts["y"] + (2000 if parts["y"] < 100 else 0)
    h, mi, *s = map(int, re.split(r"[:.]", time))
    if ampm:
        h = h % 12 + (12 if ampm[0] in "pP" else 0)
    return datetime(year, parts["m"], parts["d"], h, mi, s[0] if s else 0).isoformat()


def _message(ts: str, rest: str, zip_name: str, members: dict[str, Member]) -> Message:
    m = SENDER_RE.match(rest)
    if not m:
        return Message(ts, None, rest.strip(MARKS + "\r\n "), "system")
    sender, body = m[1].strip(MARKS + " "), m[2].strip("\r\n")
    generated = body.startswith("‎")  # WhatsApp marks its own text with LRM
    msg = Message(ts, sender, "")
    for rx in (ATTACH_IOS_RE, ATTACH_ANDROID_RE):
        a = rx.search(body)
        if not a:
            continue
        name = unicodedata.normalize("NFC", a[1].strip(MARKS + " "))
        index = INDEX_RE.match(name)
        # iOS zips may carry mangled non-ASCII names; the index is unique in the export.
        found = members.get(name) or (members.get(index[0]) if index else None)
        if not found and not index and rx is ATTACH_IOS_RE:
            continue  # looks like user text
        msg.type, msg.filename, msg.kind = (
            "media",
            INDEX_RE.sub("", name).lstrip(MARKS),
            kind_of(name),
        )
        if found:
            msg.zip, msg.member, msg.digest = zip_name, found.path, found.digest
        body = body[: a.start()] + body[a.end() :]
        break
    if EDITED_RE.search(body):
        msg.edited, body = True, EDITED_RE.sub("", body)
    text = re.sub(r"[‎‏﻿]", "", body).strip()
    msg.text = text
    if msg.type == "media":
        title = unicodedata.normalize("NFC", PAGES_RE.sub("", text))
        if fold(title) in (fold(msg.filename), fold(msg.filename.rsplit(".", 1)[0])):
            msg.text = ""  # not a caption: documents repeat their name
        return msg
    if DELETED_RE.match(text):
        msg.type, msg.deleted = "deleted", True
    elif tail := OMITTED_TAIL_RE.match(body):
        msg.type, msg.kind = "media", _omitted_kind(tail[2])
        head = re.sub(r"[\u200e\u200f\ufeff]", "", tail[1]).strip()
        name = unicodedata.normalize("NFC", PAGES_RE.sub("", head))
        if msg.kind != "file":
            msg.text = head
        elif re.search(r"\.\w{1,6}$", name):
            msg.filename, msg.text = name, ""
        else:
            msg.text = ""
    elif OMITTED_RE.search(text) and (generated or text.startswith("<")):  # Android
        msg.type, msg.kind, msg.text = "media", _omitted_kind(text), ""
    elif generated and CALL_RE.search(text) and not ENCRYPTION_RE.search(text):
        msg.type = "call"
    elif generated and not USER_CONTENT_RE.match(text):
        msg.type = "system"
    elif ENCRYPTION_RE.search(text) and len(text) > 80:
        msg.type = "system"
    return msg


def _omitted_kind(text: str) -> str:
    return next((k for k, rx in OMITTED_KINDS if re.search(rx, text, re.I)), "file")


def parse_text(
    raw: str, zip_name: str = "", members: dict[str, Member] | None = None
) -> list[Message]:
    recs = list(_records(raw))
    order = _date_order(r[0] for r in recs)
    out = []
    for date, time, ampm, rest in recs:
        try:
            ts = _timestamp(date, time, ampm, order)
        except ValueError:  # not a real date: it was message text
            if out:
                out[-1].text += "\n" + rest
            continue
        out.append(_message(ts, rest, zip_name, members or {}))
    return out


def read_export(path: Path) -> Export:
    with open_zip(path) as z:
        missing = z.missing
        infos = [
            i
            for i in z.infolist()
            if not i.is_dir() and not i.filename.startswith("__MACOSX/")
        ]
        txts = [i for i in infos if i.filename.lower().endswith(".txt")]
        chat = next(
            (i for i in txts if i.filename.rsplit("/", 1)[-1] == "_chat.txt"), None
        )
        stem = fold(clean_title(path.stem))
        # Android names the transcript after the chat; a sent .txt may sit next to it.
        chat = chat or next(
            (i for i in txts if fold(clean_title(i.filename[:-4])) == stem), None
        )
        chat = chat or next(
            (i for i in txts if TITLE_PREFIX_RE.match(i.filename)), None
        )
        if chat is None and len(txts) == 1:
            chat = txts[0]
        if chat is None:
            raise ValueError("no contiene una conversación de WhatsApp")
        members: dict[str, Member] = {}
        for i in infos:
            if i is not chat:
                name = unicodedata.normalize("NFC", i.filename.rsplit("/", 1)[-1])
                members[name] = Member(i.filename, (i.CRC, i.file_size))
                if index := INDEX_RE.match(name):
                    members.setdefault(index[0], members[name])
        raw = z.read(chat).decode("utf-8", "replace")
    messages = parse_text(raw, path.name, members)
    if not messages:
        raise ValueError("no se ha reconocido ningún mensaje")
    senders = {
        m.sender for m in messages if m.sender and m.type not in ("system", "call")
    }
    return Export(
        path,
        clean_title(path.stem),
        messages,
        senders,
        {m.sender for m in messages if m.sender},
        missing,
    )


def contact_name(title: str) -> str:
    """'Eva copia' is a separate chat with the same person (another phone number)."""
    return re.sub(r"(?<=\S)\s+(?:copia|copy)$", "", title, flags=re.I)


def split_candidates(title: str):
    """('Eva 12') -> ('Eva 1', 2), ('Eva', 12): possible base names and numbers."""
    m = re.match(r"^(.*?)\s*\((\d+)\)$", title)
    if m:
        yield m[1], int(m[2])
        return
    digits = re.search(r"\d+$", title)
    if not digits:
        return
    for i in range(digits.end() - 1, digits.start() - 1, -1):
        base = title[:i].rstrip(" _-")
        if base:
            yield base, int(title[i:])


def group_exports(exports: list[Export]) -> dict[str, list[tuple[int, Export]]]:
    """Group by chat title; a trailing number marks a later export of the same chat."""
    titles = {fold(e.title): e.title for e in exports}
    groups: dict[str, list[tuple[int, Export]]] = defaultdict(list)
    for e in exports:
        names = {fold(n) for n in e.names}
        base, number = e.title, 0
        # If a participant is literally called "Eva 2", the number is part of the name.
        if fold(e.title) not in names:
            options = [(b, n) for b, n in split_candidates(e.title)]
            pick = next((o for o in options if fold(contact_name(o[0])) in names), None)
            # Otherwise trust the file name if the unnumbered original exists.
            pick = pick or next((o for o in options if fold(o[0]) in titles), None)
            if pick:
                base, number = titles.get(fold(pick[0]), pick[0]), pick[1]
        groups[base].append((number, e))
    for g in groups.values():
        g.sort(key=lambda x: (x[0], x[1].messages[-1].ts, x[1].path.name))
    return groups


def detect_me(groups) -> str | None:
    """The sender that appears in most chats and is not itself a chat title."""
    titles = {fold(t) for t in groups} | {fold(contact_name(t)) for t in groups}
    count: Counter[str] = Counter()
    for title, exports in groups.items():
        rest = {s for _, e in exports for s in e.senders if fold(s) not in titles}
        named = any(
            fold(n) in (fold(title), fold(contact_name(title)))
            for _, e in exports
            for n in e.names
        )
        for s in rest:
            # In a one-to-one chat whoever is not the title is me; a group only hints.
            count[s] += (
                1000 if named and len(rest) == 1 else 1 if len(groups) > 1 else 0
            )
    count = +count
    return max(sorted(count), key=lambda s: count[s]) if count else None


def merge(exports: list[list[Message]]) -> list[Message]:
    """Union of exports, oldest first. Each message pairs with at most one message of
    every other export, so repeats inside a single export are kept."""
    merged: list[Message] = []
    for messages in exports:
        olds: dict[tuple, list[Message]] = defaultdict(list)
        news: dict[tuple, list[Message]] = defaultdict(list)
        for m in merged:
            olds[(m.ts, m.sender)].append(m)
        for m in messages:
            news[(m.ts, m.sender)].append(m)
        for key, bucket in news.items():
            merged.extend(_pair(olds.get(key, []), bucket))
    merged.sort(key=lambda m: (not _is_notice(m), m.ts))
    used: Counter = Counter()
    for m in merged:
        base = hashlib.sha1(
            repr((m.ts, m.sender, m.filename, m.text)).encode()
        ).hexdigest()[:12]
        m.id = f"{base}-{used[base]}"
        used[base] += 1
    return merged


def _pair(olds: list[Message], news: list[Message]) -> list[Message]:
    """Absorb `news` into `olds` (same second, same sender); return the really new ones."""

    def count(ms, kind):
        return sum(m.type == kind for m in ms)

    same_media = count(olds, "media") == count(news, "media")
    same_system = count(olds, "system") == count(news, "system")

    def media(o, n):
        return o.type == n.type == "media" and (
            o.text == n.text or not o.text or not n.text or o.edited or n.edited
        )

    def kinds(o, n):
        if o.filename and n.filename:
            return fold(o.filename) == fold(n.filename)
        return o.kind == n.kind or "file" in (o.kind, n.kind)

    # From certain to lenient; a later rule only sees what earlier ones left unpaired.
    rules = [
        lambda o, n: media(o, n) and o.digest is not None and o.digest == n.digest,
        lambda o, n: (
            o.type == n.type != "media" and (o.text == n.text or o.type == "deleted")
        ),
        # Media cleared from the phone in one export and present in the other.
        lambda o, n: (
            media(o, n) and o.omitted != n.omitted and o.filename == n.filename
        ),
        lambda o, n: media(o, n) and o.omitted != n.omitted and kinds(o, n),
        lambda o, n: media(o, n) and o.omitted and n.omitted and kinds(o, n),
        lambda o, n: (
            same_media and media(o, n) and o.omitted != n.omitted and o.kind == n.kind
        ),
        # Same file re-encoded by WhatsApp.
        lambda o, n: same_media and media(o, n) and o.filename == n.filename,
        lambda o, n: (
            "system" not in (o.type, n.type)
            and (o.type == "deleted") != (n.type == "deleted")
        ),
        lambda o, n: o.type == n.type == "text" and (o.edited or n.edited),
        # Notices mention contact names, which may change.
        lambda o, n: same_system and o.type == n.type == "system",
    ]
    olds, news = list(olds), list(news)
    for rule in rules:
        rest = []
        for n in news:
            o = next((o for o in olds if rule(o, n)), None)
            if o is None:
                rest.append(n)
            else:
                olds.remove(o)
                _absorb(o, n)
        news = rest
    return news


def _absorb(old: Message, new: Message) -> None:
    if new.type == "deleted":
        old.deleted = True  # keep the content we already had
        return
    content = ("type", "kind", "filename", "zip", "member", "digest")
    if old.type == "deleted":
        for f in (*content, "text", "edited"):
            setattr(old, f, getattr(new, f))
        return
    if old.type == "media":
        if old.omitted and not new.omitted:
            for f in content:
                setattr(old, f, getattr(new, f))
        old.filename = old.filename or new.filename
        old.text = old.text or new.text
    if new.edited:
        old.text, old.edited = new.text or old.text, True


def unify_names(exports: list[Export], me: str | None) -> None:
    """Contacts get renamed between exports ('~Ana' -> 'Ana Trabajo'). A name that
    vanished and one that appeared are the same person if they wrote the same things."""
    for i, new in enumerate(exports):
        for old in exports[:i]:
            gone, came = old.senders - new.senders, new.senders - old.senders
            if not gone or not came:
                continue
            said: dict[tuple, set[str]] = defaultdict(set)
            for m in old.messages:
                if m.sender in gone and m.type == "text":
                    said[(m.ts, m.text)].add(m.sender)
            votes: Counter = Counter()
            for m in new.messages:
                if m.sender in came and m.type == "text":
                    for s in said.get((m.ts, m.text), ()):
                        votes[(s, m.sender)] += 1
            renames: dict[str, str] = {}
            for (a, b), _ in votes.most_common():
                if a not in renames and b not in renames.values():
                    renames[a] = b
            for a, b in renames.items():
                target = a if a == me else b  # my own name stays the detected one
                for e in exports:
                    _rename(e, a if target == b else b, target)


def _rename(e: Export, a: str, b: str) -> None:
    for m in e.messages:
        if m.sender == a:
            m.sender = b
    for names in (e.senders, e.names):
        if a in names:
            names.remove(a)
            names.add(b)


def _is_notice(m: Message) -> bool:
    return m.type == "system" and bool(ENCRYPTION_RE.search(m.text))


def build_chats(
    exports: list[Export], me: str | None = None
) -> tuple[list[Chat], str | None]:
    groups = group_exports(exports)
    me = me or detect_me(groups)
    chats = []
    for title, numbered in groups.items():
        unify_names([e for _, e in numbered], me)
        others = set().union(*(e.senders for _, e in numbered)) - {me}
        per_export = [e.senders - {me} for _, e in numbered]
        names = {fold(n) for _, e in numbered for n in e.names}
        contact = title if fold(title) in names else contact_name(title)
        named = any(fold(s) == fold(contact) for s in others)
        direct = all(len(p) <= 1 for p in per_export) and (
            named or not others or fold(contact) not in names
        )
        if direct:
            # A renamed contact is still the same person in a one-to-one chat.
            title_name = (
                next((s for s in sorted(others) if fold(s) == fold(contact)), None)
                or contact
            )
            for _, e in numbered:
                for m in e.messages:
                    if m.sender and m.sender != me:
                        m.sender = title_name
        # One encryption notice per thread, whatever its date in each export.
        lists, notice = [], False
        for _, e in numbered:
            keep = []
            for m in e.messages:
                if _is_notice(m):
                    if notice:
                        continue
                    notice = True
                keep.append(m)
            lists.append(keep)
        chats.append(
            Chat(
                hashlib.sha1(fold(title).encode()).hexdigest()[:12],
                title,
                not direct,
                merge(lists),
                [e.path.name for _, e in numbered],
                contact,
            )
        )
    chats.sort(
        key=lambda c: max((m.ts for m in c.messages if m.type != "system"), default=""),
        reverse=True,
    )
    return chats, me
