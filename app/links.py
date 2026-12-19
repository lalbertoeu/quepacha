"""Links shared in the chats: grouping of repeated ones and on-demand previews."""

from __future__ import annotations

import base64
import http.client
import ipaddress
import json
import re
import socket
import ssl
import time
from html.parser import HTMLParser
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlsplit

# Same pattern as the chat view (app.js).
URL_RE = re.compile(
    r"""\b(?:https?://|www\.)[^\s<>"]+[^\s<>".,;:!?)\]}'»]""", re.IGNORECASE
)
TRACKING = {"fbclid", "gclid", "igshid", "igsh", "mibextid", "ref_src", "ref_url"}
YOUTUBE = {"youtube.com", "m.youtube.com"}
MAX_HTML, MAX_IMAGE = 1 << 20, 3 << 20
MAX_VIDEO_PAGE = 3 << 20  # YouTube puts the data far down the page
TIMEOUT = 8  # seconds per socket operation
DEADLINE = 15  # seconds for a whole fetch, redirects included
IMAGE_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp"}
ERRORS = (OSError, ValueError, http.client.HTTPException)


def find(text: str) -> list[str]:
    urls = (m[0] for m in URL_RE.finditer(text))
    return [u if u.lower().startswith("http") else "https://" + u for u in urls]


def key(url: str) -> str:
    """Identity of a link: the same page shared in slightly different ways."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").removeprefix("www.")
        port = parts.port
    except ValueError:
        return url
    path, query = parts.path.rstrip("/"), parse_qsl(parts.query, True)
    drop = set(TRACKING)
    if host == "youtu.be" and path:
        host, path, query = "youtube.com", "/watch", [("v", path[1:]), *query]
    if host in YOUTUBE:
        host, drop = "youtube.com", drop | {"si", "feature", "pp"}
        if path.startswith("/shorts/"):
            path, query = "/watch", [("v", path[8:]), *query]
    query = sorted(
        (k, v) for k, v in query if k not in drop and not k.startswith("utm_")
    )
    if port:
        host = f"{host}:{port}"
    # Fragments matter in single-page apps, so they stay.
    return (
        host
        + path
        + (f"?{urlencode(query)}" if query else "")
        + (f"#{parts.fragment}" if parts.fragment else "")
    )


def group(shares: list[dict], sort: str) -> list[dict]:
    """One entry per link, with who sent it. `shares` comes newest first."""
    found: dict[str, dict] = {}
    for s in shares:
        entry = found.get(s["key"])
        if not entry:
            entry = found[s["key"]] = {
                "key": s["key"],
                "url": s["url"],
                "ts": s["ts"],
                "shares": [],
            }
        entry["first"] = s["ts"]
        entry["shares"].append(
            {k: v for k, v in s.items() if k not in ("key", "url", "text")}
        )
    out = list(found.values())
    if sort == "old":
        out.sort(key=lambda e: e["first"])
    elif sort == "shared":
        out.sort(key=lambda e: len(e["shares"]), reverse=True)
    return out


# ---------- previews ----------
# The only code that talks to the outside world, and only when the user asks.


def _socket(host: str, port: int) -> socket.socket:
    """Connects to public addresses only: a link in a chat must not reach the LAN."""
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if not ip.is_global or ip.is_multicast:
            raise ValueError("address not allowed")
    # Connect to the checked address, so a second DNS answer cannot differ.
    error: OSError | None = None
    for info in infos:
        try:
            return socket.create_connection(info[4][:2], TIMEOUT)
        except OSError as exc:
            error = exc
    raise error or OSError("no address")


class _HTTP(http.client.HTTPConnection):
    def connect(self):
        self.sock = _socket(self.host, self.port)


class _HTTPS(http.client.HTTPSConnection):
    def connect(self):
        context = ssl.create_default_context()
        self.sock = context.wrap_socket(
            _socket(self.host, self.port), server_hostname=self.host
        )


def fetch(
    url: str, limit: int, extra: dict[str, str] | None = None
) -> tuple[str, str, bytes, str]:
    """(final url, content type, at most limit + 1 bytes, charset)."""
    deadline = time.monotonic() + DEADLINE
    for _ in range(6):
        if time.monotonic() > deadline:
            raise TimeoutError("too slow")
        parts = urlsplit(url)
        default = {"http": 80, "https": 443}.get(parts.scheme.lower())
        if not default or not parts.hostname or parts.port not in (None, default):
            raise ValueError("url not allowed")
        host = parts.hostname.encode("idna").decode()
        cls = _HTTPS if default == 443 else _HTTP
        conn = cls(host, default, timeout=TIMEOUT)
        try:
            target = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
            if parts.query:
                target += "?" + quote(parts.query, safe="/%:@!$&'()*+,;=-._~?")
            conn.request(
                "GET",
                target,
                headers={
                    "User-Agent": "Mozilla/5.0 (compatible; LinkPreview/1.0)",
                    "Accept": "text/html,image/*;q=0.8",
                    "Accept-Language": "es,en;q=0.7",
                    **(extra or {}),
                },
            )
            r = conn.getresponse()
            if r.status in (301, 302, 303, 307, 308):
                url = urljoin(url, r.getheader("Location") or "")
                continue
            if r.status != 200:
                raise ValueError(f"status {r.status}")
            body = b""
            while len(body) <= limit and time.monotonic() < deadline:
                chunk = r.read1(min(1 << 16, limit + 1 - len(body)))
                if not chunk:
                    break
                body += chunk
            return (
                url,
                r.headers.get_content_type(),
                body,
                r.headers.get_content_charset() or "utf-8",
            )
        finally:
            conn.close()
    raise ValueError("too many redirects")


class _Head(HTMLParser):
    def __init__(self):
        super().__init__()
        self.meta: dict[str, str] = {}
        self.title = ""
        self.paragraphs: list[str] = []
        self._in_title = False
        self._p: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "title":
            self._in_title = not self.title
        elif tag == "p":
            self._end_paragraph()
            self._p = []
        elif tag == "meta":
            name = (a.get("property") or a.get("name") or "").lower()
            if name and a.get("content"):
                self.meta.setdefault(name, a["content"])

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        elif tag == "p":
            self._end_paragraph()

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif self._p is not None:
            self._p.append(data)

    def _end_paragraph(self):
        text = " ".join("".join(self._p or []).split())
        self._p = None
        # Short ones are menus, captions and cookie buttons.
        if len(text) >= 80 and sum(map(len, self.paragraphs)) < 800:
            self.paragraphs.append(text)


def _data_uri(url: str) -> str:
    """The image inline, because the page's CSP forbids loading it from outside."""
    try:
        _, ctype, body, _ = fetch(url, MAX_IMAGE)
    except ERRORS:
        return ""
    if ctype not in IMAGE_TYPES or len(body) > MAX_IMAGE:
        return ""
    return f"data:{ctype};base64,{base64.b64encode(body).decode()}"


def _clip(text: str, limit: int) -> str:
    """Tidy spaces, keeping the line breaks."""
    text = "\n".join(" ".join(line.split()) for line in text.strip().splitlines())
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _date(iso: str) -> str:
    m = re.match(r"(\d{4})-(\d\d)-(\d\d)", iso)
    return f"{int(m[3])}/{int(m[2])}/{m[1]}" if m else ""


def _youtube(url: str) -> tuple[str, str, str, list[str]]:
    """(title, description, image, details) of a video."""
    # oEmbed is the reliable part; the page adds the rest when it lets us.
    _, _, body, _ = fetch(
        "https://www.youtube.com/oembed?format=json&url=" + quote(url, safe=""),
        MAX_HTML,
    )
    data = json.loads(body)
    if not isinstance(data, dict):
        raise ValueError("unexpected answer")
    title = str(data.get("title") or "")
    author = str(data.get("author_name") or "")
    image = str(data.get("thumbnail_url") or "")
    video = dict(parse_qsl(key(url).partition("?")[2])).get("v", "")
    try:
        _, _, body, _ = fetch(
            "https://www.youtube.com/watch?v=" + quote(video, safe=""),
            MAX_VIDEO_PAGE,
            {"Cookie": "SOCS=CAI"},  # "reject all", instead of the consent wall
        )
    except ERRORS:
        body = b""
    page = body.decode("utf-8", "replace")

    def field(name):
        m = re.search(f'"{name}":"((?:[^"\\\\]|\\\\.)*)"', page)
        try:
            return json.loads(f'"{m[1]}"') if m else ""
        except ValueError:
            return ""

    details = ["YouTube", author]
    if (seconds := field("lengthSeconds")).isdecimal():
        h, rest = divmod(int(seconds), 3600)
        m, sec = divmod(rest, 60)
        details.append(f"{h}:{m:02}:{sec:02}" if h else f"{m}:{sec:02}")
    details.append(_date(field("publishDate")))
    if (views := field("viewCount")).isdecimal():
        details.append(f"{int(views):,}".replace(",", ".") + " visualizaciones")
    return title, field("shortDescription"), image, details


def preview(url: str) -> dict:
    """What a page says about itself. Raises if there is nothing to show."""
    title = description = image = ""
    details: list[str] = []
    if key(url).startswith("youtube.com/watch"):
        title, description, image, details = _youtube(url)
    else:
        final, ctype, body, charset = fetch(url, MAX_HTML)
        if ctype in IMAGE_TYPES:
            image = final
        elif ctype in ("text/html", "application/xhtml+xml"):
            try:
                text = body.decode(charset, "replace")
            except LookupError:
                text = body.decode("utf-8", "replace")
            head = _Head()
            head.feed(text)
            meta = head.meta
            title = meta.get("og:title") or meta.get("twitter:title") or head.title
            description = meta.get("og:description") or meta.get("description", "")
            if len(description) < 200:  # the start of the text says more
                extract = "\n\n".join(head.paragraphs)
                if not extract.startswith(description[:60]) or not description:
                    extract = f"{description}\n\n{extract}"
                description = extract
            src = meta.get("og:image") or meta.get("twitter:image") or ""
            image = urljoin(final, src) if src else ""
            details = [
                meta.get("og:site_name", ""),
                meta.get("author", ""),
                _date(meta.get("article:published_time", "")),
            ]
    out = {
        "title": _clip(title, 200).replace("\n", " "),
        "description": _clip(description, 1500),
        "details": [d for d in (" ".join(x.split())[:80] for x in details) if d],
        "image": _data_uri(image) if image else "",
    }
    if not (out["title"] or out["description"] or out["image"]):
        raise ValueError("nothing to preview")
    return out
