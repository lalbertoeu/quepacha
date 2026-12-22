"""Local read-only viewer for WhatsApp exports. Standard library only."""

from __future__ import annotations

import argparse
import functools
import hashlib
import json
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import webbrowser
import zipfile
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

import contacts
import gallery
import links
import parser as wa
from zips import open_zip

ROOT = Path(__file__).resolve().parent.parent
WEB = Path(__file__).resolve().parent / "web"
TYPES = {
    "opus": "audio/ogg",
    "ogg": "audio/ogg",
    "m4a": "audio/mp4",
    "mp4": "video/mp4",
    "mov": "video/quicktime",
    "webp": "image/webp",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "gif": "image/gif",
    "pdf": "application/pdf",
    "mp3": "audio/mpeg",
    "webm": "video/webm",
    "3gp": "video/3gpp",
    "aac": "audio/aac",
    "wav": "audio/wav",
}
CACHE_LIMIT = 2 << 30  # bytes of extracted media kept on disk
THUMBS = threading.BoundedSemaphore(3)  # simultaneous ffmpeg runs
PREVIEWS = threading.BoundedSemaphore(3)  # simultaneous link previews
THUMB_PX = 420  # longest side: sharp on a 2x screen, still tiny on disk
THUMB_LIMIT = 3 << 30  # bytes of thumbnails kept; they live in .cache/thumbs
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "media-src 'self' blob:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)


@dataclass
class Snapshot:
    version: str = ""
    chats: dict[str, wa.Chat] = field(default_factory=dict)
    me: str | None = None
    errors: list[dict] = field(default_factory=list)
    media: dict[str, tuple[Path, str, str]] = field(
        default_factory=dict
    )  # token -> zip, member, name
    tokens: dict[tuple[str, str], str] = field(default_factory=dict)
    people: contacts.Directory | None = None
    gallery: list[dict] = field(
        default_factory=list
    )  # every attached file, newest first
    links: list[dict] = field(
        default_factory=list
    )  # every time a link was sent, newest first


class Store:
    def __init__(self, folder: Path):
        self.folder = folder
        self.cache = folder / ".cache" / "media"
        self.thumbs = folder / ".cache" / "thumbs"  # unlike media, kept across runs
        self.made = 0
        self.config = folder / "config.json"
        self.lock = threading.Lock()
        self.snap = Snapshot()
        shutil.rmtree(
            self.cache, ignore_errors=True
        )  # only holds files extracted from the zips
        for f in self.thumbs.glob("tmp*"):  # left by an interrupted run
            f.unlink(missing_ok=True)

    def _stat(self):
        files = []
        for p in sorted(self.folder.glob("*.zip")):
            try:
                st = p.stat()
            except OSError:
                continue
            files.append((p, st.st_size, st.st_mtime_ns))
        return files

    def read_config(self) -> dict:
        try:
            data = json.loads(self.config.read_text("utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def current(self) -> Snapshot:
        with self.lock:
            files, me = self._stat(), self.read_config().get("me")
            agenda = []
            for f in sorted((self.folder / "contacts").glob("*.json")):
                try:
                    agenda.append(f.stat().st_mtime_ns)
                except OSError:
                    pass
            sig = repr(([(p.name, s, t) for p, s, t in files], me, agenda))
            version = hashlib.sha1(sig.encode()).hexdigest()[:12]
            if version != self.snap.version:
                self.snap = self._load(files, me, version)
            return self.snap

    def _load(self, files, me, version) -> Snapshot:
        snap, exports = Snapshot(version), []
        snap.people = contacts.Directory(self.folder)
        for path, size, mtime in files:
            try:
                export = wa.read_export(path)
            except (
                zipfile.BadZipFile,
                ValueError,
                OSError,
                RuntimeError,
                NotImplementedError,
            ) as exc:
                # Typically a zip still being copied; its stat changes when it is complete.
                snap.errors.append({"file": path.name, "error": str(exc)})
                continue
            exports.append(export)
            if export.missing:
                snap.errors.append(
                    {
                        "file": path.name,
                        "error": f"faltan {export.missing} archivos; expórtalo de nuevo",
                    }
                )
            for m in export.messages:
                if m.member:
                    token = hashlib.sha1(
                        f"{path.name}\0{size}\0{mtime}\0{m.member}".encode()
                    ).hexdigest()[:20]
                    snap.media[token] = (path, m.member, m.filename)
                    snap.tokens[(path.name, m.member)] = token
        chats, snap.me = wa.build_chats(exports, me)
        snap.chats = {c.id: c for c in chats}
        snap.gallery = [
            {
                "chat": c.id,
                "title": snap.people.name(c.title),
                "group": c.group,
                "zip": m.zip,
                "section": section(m),
                "crc": m.digest[0] if m.digest else 0,
                **message_json(m, snap),
            }
            for c in chats
            for m in c.messages
            if m.member
        ]
        snap.gallery.sort(key=lambda g: g["ts"], reverse=True)
        snap.links = [
            {
                "key": key,
                "url": url,
                "chat": c.id,
                "title": snap.people.name(c.title),
                "group": c.group,
                **message_json(m, snap),
            }
            for c in chats
            for m in c.messages
            if m.type in ("text", "media")
            # Once per message, even if the text repeats it.
            for key, url in {links.key(u): u for u in links.find(m.text)}.items()
        ]
        snap.links.sort(key=lambda s: s["ts"], reverse=True)
        return snap

    def extract(self, token: str, transcode: bool) -> tuple[Path, str] | None:
        entry = self.current().media.get(token)
        if not entry:
            return None
        path, member, name = entry
        ext = re.sub(r"[^a-z0-9]", "", name.rsplit(".", 1)[-1].lower())
        target = self.cache / f"{token}.{ext}"
        if target.exists():
            target.touch()
        else:
            self.cache.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.cache)
            try:
                with (
                    os.fdopen(fd, "wb") as out,
                    open_zip(path) as z,
                    z.open(member) as src,
                ):
                    shutil.copyfileobj(src, out)
                os.replace(tmp, target)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
            self._trim(target)
        if transcode and ext in ("opus", "ogg", "amr"):
            return self._m4a(target), name.rsplit(".", 1)[0] + ".m4a"
        return target, name

    def _trim(self, keep: Path, folder: Path | None = None, limit: int = CACHE_LIMIT):
        """Drop the least recently used files; the zips still have them."""
        files = []
        for f in (folder or self.cache).iterdir():
            try:
                st = f.stat()
            except FileNotFoundError:
                continue
            files.append((st.st_mtime, st.st_size, f))
        total = sum(size for _, size, _ in files)
        for _, size, f in sorted(files):
            if total <= limit:
                break
            if f != keep:
                f.unlink(missing_ok=True)
                total -= size

    def thumb(self, token: str) -> Path | None:
        """A small picture of an image, sticker, GIF or video, kept on disk for good.

        Tokens only change when their zip does, so the pictures survive restarts and the
        big originals are read from the zip once, not every time the grid is shown.
        """
        entry, ffmpeg = self.current().media.get(token), shutil.which("ffmpeg")
        if not entry or not ffmpeg:
            return None
        name = entry[2]
        ext = re.sub(r"[^a-z0-9]", "", name.rsplit(".", 1)[-1].lower())
        kind = wa.kind_of(name)
        if kind not in ("image", "sticker", "gif", "video"):
            return None
        alpha = ext in ("png", "webp", "gif")  # may be transparent: keep it
        ending = ("webp" if webp(ffmpeg) else "png") if alpha else "jpg"
        target = self.thumbs / f"{token}.{ending}"
        failed = self.thumbs / f"{token}.none"  # do not try a HEIC again and again
        for f in (target, failed):
            if f.exists():
                f.touch()
                return target if f is target else None
        with THUMBS:
            if target.exists():
                return target
            self.thumbs.mkdir(parents=True, exist_ok=True)
            extracted = self.cache / f"{token}.{ext}"
            fd, scratch = tempfile.mkstemp(
                dir=self.thumbs, prefix="tmp", suffix=f".{ext}"
            )
            fd2, out = tempfile.mkstemp(
                dir=self.thumbs, prefix="tmp", suffix=target.suffix
            )
            os.close(fd2)
            try:
                path, member, _ = entry
                with os.fdopen(fd, "wb") as tmp:
                    if extracted.exists():
                        with extracted.open("rb") as done:
                            shutil.copyfileobj(done, tmp)
                    else:
                        with open_zip(path) as z, z.open(member) as src:
                            shutil.copyfileobj(src, tmp)
                if not self._scale(
                    ffmpeg,
                    scratch,
                    out,
                    video=not alpha and kind in ("video", "gif"),
                ):
                    Path(out).unlink(missing_ok=True)
                    failed.touch()
                    return None
                os.replace(out, target)
            except (OSError, KeyError, zipfile.BadZipFile):
                Path(out).unlink(missing_ok=True)
                raise
            finally:
                Path(scratch).unlink(missing_ok=True)
            self.made += 1
            if self.made % 100 == 1:
                self._trim(target, self.thumbs, THUMB_LIMIT)
        return target

    @staticmethod
    def _scale(ffmpeg: str, source: str, out: str, video: bool) -> bool:
        """Fit the picture in THUMB_PX; never enlarge. Best quality that stays small."""
        fit = f"scale='min({THUMB_PX},iw)':'min({THUMB_PX},ih)':force_original_aspect_ratio=decrease:force_divisible_by=2"
        codec = ["-q:v", "3"]
        if out.endswith(".webp"):
            codec = ["-c:v", "libwebp", "-quality", "82"]
        # First frames of a clip are often black; short clips have no second 1.
        # (A still picture must not be given -ss: JPEGs then produce nothing.)
        for seek in (["-ss", "1"], ["-ss", "0"]) if video else ([],):
            try:
                subprocess.run(
                    [
                        ffmpeg,
                        "-v",
                        "error",
                        "-y",
                        "-protocol_whitelist",
                        "file",  # a crafted "photo" must not make ffmpeg open URLs
                        *seek,
                        "-i",
                        source,
                        "-frames:v",
                        "1",
                        "-vf",
                        fit,
                        *codec,
                        out,
                    ],
                    stdin=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                    timeout=90,
                )
            except subprocess.TimeoutExpired:
                return False
            if os.path.getsize(out):
                return True
        return False

    def _m4a(self, source: Path) -> Path:
        target, ffmpeg = source.with_suffix(".m4a"), shutil.which("ffmpeg")
        if target.exists() or not ffmpeg:
            return target if target.exists() else source
        fd, tmp = tempfile.mkstemp(dir=self.cache, suffix=".m4a")
        os.close(fd)
        done = subprocess.run(
            [
                ffmpeg,
                "-v",
                "error",
                "-y",
                "-protocol_whitelist",
                "file",
                "-i",
                str(source),
                "-c:a",
                "aac",
                tmp,
            ],
            stdin=subprocess.DEVNULL,
            check=False,
        )
        if done.returncode:
            Path(tmp).unlink(missing_ok=True)
            return source
        os.replace(tmp, target)
        return target


@functools.lru_cache(maxsize=None)
def webp(ffmpeg: str) -> bool:
    """Some builds of ffmpeg (Homebrew's) cannot write WebP; transparent pictures then go as PNG."""
    done = subprocess.run(
        [ffmpeg, "-hide_banner", "-encoders"],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        check=False,
    )
    return "libwebp" in done.stdout


def photo_url(name: str | None, snap: Snapshot) -> str | None:
    file = snap.people.photo(name)
    return f"/avatar/{file}" if file else None


def section(m: wa.Message) -> str:
    return "pdf" if m.filename.lower().endswith(".pdf") else m.kind


def message_json(m: wa.Message, snap: Snapshot) -> dict:
    d = {
        "id": m.id,
        "ts": m.ts,
        "sender": snap.people.name(m.sender),
        "me": bool(snap.me) and m.sender == snap.me,
        "type": m.type,
        "text": m.text,
    }
    for k in ("kind", "filename"):
        if getattr(m, k):
            d[k] = getattr(m, k)
    if m.digest:
        d["size"] = m.digest[1]
    if m.member:
        d["url"] = "/media/" + snap.tokens[(m.zip, m.member)]
    if m.edited:
        d["edited"] = True
    if m.deleted:
        d["deleted"] = True
    return d


class Handler(BaseHTTPRequestHandler):
    store: Store
    hosts: frozenset[str] = frozenset({"127.0.0.1", "localhost"})
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _allowed(self) -> bool:
        # Rejects DNS rebinding: other sites must not read the chats through this port.
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].lower()
        return host in self.hosts

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
        self.send_response(code)
        headers = {
            "Content-Type": ctype,
            "Content-Length": str(len(body)),
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": CSP,
            **(extra or {}),
        }
        for k, v in headers.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, data, code=200):
        self._send(
            code,
            json.dumps(data, ensure_ascii=False).encode(),
            "application/json; charset=utf-8",
        )

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        if not self._allowed():
            return self._send(403, b"forbidden", "text/plain")
        url = urlsplit(self.path)
        path, query = unquote(url.path), parse_qs(url.query)
        try:
            if path == "/api/version":
                return self._json({"version": self.store.current().version})
            if path == "/api/chats":
                return self._chats(query)
            if path == "/api/search":
                return self._search(query.get("q", [""])[0])
            if path.startswith("/api/chat/"):
                return self._chat(path[len("/api/chat/") :])
            if path == "/api/gallery":
                return self._gallery(query)
            if path.startswith("/avatar/"):
                return self._avatar(path[len("/avatar/") :])
            if path.startswith("/media/"):
                return self._media(path[len("/media/") :], query)
            name = "index.html" if path == "/" else path[1:]
            if name in ("index.html", "app.js", "style.css"):
                ctype = mimetypes.guess_type(name)[0] or "text/plain"
                return self._send(
                    200, (WEB / name).read_bytes(), f"{ctype}; charset=utf-8"
                )
            self._send(404, b"not found", "text/plain")
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def do_POST(self):
        origin = urlsplit(self.headers.get("Origin") or "").netloc
        if not self._allowed() or origin != self.headers.get("Host"):
            return self._send(403, b"forbidden", "text/plain")
        if self.path == "/api/preview":
            return self._preview()
        if self.path != "/api/me":
            return self._send(404, b"not found", "text/plain")
        try:
            size = min(int(self.headers.get("Content-Length") or 0), 4096)
            me = json.loads(self.rfile.read(size))["me"]
            assert isinstance(me, str) and me
        except (ValueError, KeyError, TypeError, AssertionError):
            return self._json({"error": "bad request"}, 400)
        config = self.store.read_config() | {"me": me}
        self.store.config.write_text(
            json.dumps(config, ensure_ascii=False, indent=2), "utf-8"
        )
        self._json({"ok": True})

    def _preview(self):
        """Fetches a page from the internet: only on request and only links in the chats."""
        try:
            size = min(int(self.headers.get("Content-Length") or 0), 1 << 16)
            key = json.loads(self.rfile.read(size))["key"]
            assert isinstance(key, str)
        except (ValueError, KeyError, TypeError, AssertionError):
            return self._json({"error": "bad request"}, 400)
        url = next(
            (s["url"] for s in self.store.current().links if s["key"] == key), None
        )
        if not url:
            return self._json({"error": "not found"}, 404)
        folder = self.store.cache.parent / "previews"
        cached = folder / f"{hashlib.sha1(key.encode()).hexdigest()}.json"
        try:
            return self._json(json.loads(cached.read_text("utf-8")))
        except (OSError, ValueError):
            pass
        try:
            with PREVIEWS:
                data = links.preview(url)
        except links.ERRORS:
            return self._json({"error": "no preview"}, 502)
        try:
            folder.mkdir(parents=True, exist_ok=True)
            cached.write_text(json.dumps(data), "utf-8")
        except OSError:
            pass  # it is only a cache
        self._json(data)

    def _chats(self, query):
        snap = self.store.current()
        try:
            seen = json.loads(query.get("seen", ["{}"])[0])
        except ValueError:
            seen = {}
        out, people = [], set()
        for c in snap.chats.values():
            since = seen.get(c.id) if isinstance(seen, dict) else None
            visible = [m for m in c.messages if m.type != "system"] or c.messages
            unread = (
                sum(m.sender != snap.me and m.ts > since for m in visible)
                if isinstance(since, str)
                else 0
            )
            people |= {m.sender for m in c.messages if m.sender and m.type != "system"}
            out.append(
                {
                    "id": c.id,
                    "title": snap.people.name(c.title),
                    "group": c.group,
                    "sources": c.sources,
                    "photo": photo_url(c.contact, snap),
                    "count": len(visible),
                    "unread": unread,
                    "last": message_json(visible[-1], snap),
                }
            )
        self._json(
            {
                "version": snap.version,
                "me": snap.me,
                "people": sorted(people),
                "chats": out,
                "errors": snap.errors,
            }
        )

    def _chat(self, chat_id):
        snap = self.store.current()
        chat = snap.chats.get(chat_id)
        if not chat:
            return self._json({"error": "not found"}, 404)
        people = {m.sender for m in chat.messages if m.sender}
        self._json(
            {
                "id": chat.id,
                "title": snap.people.name(chat.title),
                "group": chat.group,
                "sources": chat.sources,
                "photo": photo_url(chat.contact, snap),
                "details": {} if chat.group else snap.people.details(chat.contact),
                "photos": {
                    snap.people.name(s): u
                    for s in people
                    if chat.group and (u := photo_url(s, snap))
                },
                "version": snap.version,
                "messages": [message_json(m, snap) for m in chat.messages],
            }
        )

    def _search(self, q):
        snap, hits, q = self.store.current(), [], q.strip().casefold()
        if len(q) >= 2:
            for c in snap.chats.values():
                for m in reversed(c.messages):
                    if (
                        m.type != "system"
                        and q in f"{m.text}\n{m.filename or ''}".casefold()
                    ):
                        hits.append(
                            {
                                "chat": c.id,
                                "title": snap.people.name(c.title),
                                "group": c.group,
                                "photo": photo_url(c.contact, snap),
                                **message_json(m, snap),
                            }
                        )
        hits.sort(key=lambda h: h["ts"], reverse=True)
        self._json({"hits": hits[:100]})

    def _avatar(self, name):
        try:
            if not re.fullmatch(r"[0-9a-f]{16}\.(?:jpg|png)", name):
                raise FileNotFoundError
            body = (self.store.folder / "contacts" / "photos" / name).read_bytes()
        except OSError:
            return self._send(404, b"not found", "text/plain")
        self._send(
            200, body, TYPES[name[-3:]], {"Cache-Control": "private, max-age=86400"}
        )

    def _gallery(self, query):
        def arg(name, default=""):
            return query.get(name, [default])[0]

        def number(name, default):
            return max(0, int(arg(name))) if arg(name).isdecimal() else default

        chat, who = arg("chat"), arg("from")
        q = arg("q").strip().casefold()

        def wanted(g):
            if (chat and g["chat"] != chat) or (who and g["me"] != (who == "me")):
                return False
            name = g.get("filename") if "section" in g else g["url"]
            return (
                not q
                or q in f"{name}\n{g['text']}\n{g['title']}\n{g['sender']}".casefold()
            )

        snap = self.store.current()
        items = [g for g in snap.gallery if wanted(g)]
        shares = [s for s in snap.links if wanted(s)]
        counts: dict[str, int] = {}
        for g in items:
            counts[g["section"]] = counts.get(g["section"], 0) + 1
        counts["link"] = len({s["key"] for s in shares})
        sec, sort = arg("section"), arg("sort")
        merged = arg("group") == "1" and sec != "link"
        if merged:  # the same file sent in several chats, once
            items = gallery.group_files(items)
            counts = {}
            for g in items:
                counts[g["section"]] = counts.get(g["section"], 0) + 1
            counts["link"] = len({s["key"] for s in shares})
        if sec == "link":  # its own view: one entry per link, not per file
            items = links.group(shares, sort)
        elif sec:
            items = [g for g in items if g["section"] == sec]
        if sec == "link":
            pass
        elif merged:
            items = gallery.sort_groups(items, sort)
        elif sort == "old":
            items = items[::-1]
        elif sort in ("big", "small"):
            items = sorted(items, key=lambda g: g["size"], reverse=sort == "big")
        offset, limit = number("offset", 0), min(number("limit", 120), 5000)
        self._json(
            {
                "total": len(items),
                "bytes": sum(g.get("size", 0) for g in items),
                "counts": counts,
                "items": items[offset : offset + limit],
            }
        )

    def _media(self, token, query):
        if "thumb" in query:
            try:
                file = self.store.thumb(token)
                body = file.read_bytes() if file else None
            except (OSError, KeyError, zipfile.BadZipFile):
                body = None
            if not body:
                return self._send(404, b"not found", "text/plain")
            return self._send(
                200,
                body,
                TYPES[file.suffix[1:]],
                {"Cache-Control": "private, max-age=2592000, immutable"},
            )
        try:
            found = self.store.extract(token, query.get("fmt") == ["m4a"])
        except (OSError, KeyError, zipfile.BadZipFile):
            found = None
        if not found:
            return self._send(404, b"not found", "text/plain")
        file, name = found
        ctype = TYPES.get(file.suffix[1:], "application/octet-stream")
        inline = ctype != "application/octet-stream" and "dl" not in query
        size, start, code = file.stat().st_size, 0, 200
        end = size - 1
        m = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers.get("Range") or "")
        if m and (m[1] or m[2]):
            start = int(m[1]) if m[1] else max(0, size - int(m[2]))
            end = min(int(m[2]), size - 1) if m[1] and m[2] else size - 1
            if start > end:
                return self._send(
                    416, b"", "text/plain", {"Content-Range": f"bytes */{size}"}
                )
            code = 206
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "private, max-age=86400")
        disposition = "inline" if inline else "attachment"
        self.send_header(
            "Content-Disposition",
            f"{disposition}; filename*=UTF-8''{quote(name, safe='')}",
        )
        if code == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        if self.command == "HEAD":
            return
        with file.open("rb") as f:
            f.seek(start)
            left = end - start + 1
            while left > 0 and (chunk := f.read(min(left, 1 << 18))):
                self.wfile.write(chunk)
                left -= len(chunk)


class Server(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        # Browsers drop connections all the time while seeking media.
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)


def main():
    ap = argparse.ArgumentParser(
        description="Visor offline de exportaciones de WhatsApp"
    )
    ap.add_argument("folder", nargs="?", type=Path, default=ROOT)
    ap.add_argument("--port", type=int, default=8377)
    ap.add_argument("--no-browser", action="store_true")
    ap.add_argument(
        "--bind",
        default="127.0.0.1",
        help="address to listen on (0.0.0.0 inside Docker)",
    )
    ap.add_argument(
        "--allow-host",
        action="append",
        default=[],
        help="extra Host header accepted, e.g. the server's LAN IP or name (repeatable)",
    )
    args = ap.parse_args()
    Handler.hosts = Handler.hosts | {
        h.strip().lower() for h in args.allow_host if h.strip()
    }
    url = f"http://127.0.0.1:{args.port}/"
    try:
        server = Server((args.bind, args.port), Handler)
    except OSError:
        print(f"El puerto {args.port} ya está en uso; abro {url}")
        if not args.no_browser:
            webbrowser.open(url)
        return
    Handler.store = Store(args.folder.resolve())
    print(f"Quepacha en {url}  (Ctrl+C para salir)", flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
