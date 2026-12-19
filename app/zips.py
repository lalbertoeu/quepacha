"""Open export zips, including the incomplete ones iOS writes above 4 GB.

For those, iOS stores every file but leaves the ones past the 4 GB mark (the chat itself
among them) out of the central directory, so they are found by walking the local headers.
"""

from __future__ import annotations

import mmap
import struct
import zipfile
import zlib
from pathlib import Path

LOCAL, CENTRAL, DESCRIPTOR = b"PK\x03\x04", b"PK\x01\x02", b"PK\x07\x08"
END, END64 = b"PK\x05\x06", b"PK\x06\x06"
_LOCAL = struct.Struct("<4s5H3L2H")
_cache: dict[tuple, tuple[int, list[tuple]]] = {}


def open_zip(path: Path) -> zipfile.ZipFile:
    z = zipfile.ZipFile(path)
    try:
        st = path.stat()
        key = (str(path), st.st_size, st.st_mtime_ns)
        if key not in _cache:
            try:
                _cache[key] = _unlisted(path, z)
            except struct.error as exc:
                raise zipfile.BadZipFile(str(exc)) from exc
        declared, found = _cache[key]
        for name, offset, method, flags, crc, csize, usize, date in found:
            if name in z.NameToInfo:
                continue
            info = zipfile.ZipInfo(name, date)
            info.header_offset, info.compress_type, info.flag_bits = (
                offset,
                method,
                flags,
            )
            info.CRC, info.compress_size, info.file_size = crc, csize, usize
            z.filelist.append(info)
            z.NameToInfo[name] = info
        z.missing = max(0, declared - len(z.filelist))
    except BaseException:
        z.close()
        raise
    return z


def _unlisted(path: Path, z: zipfile.ZipFile) -> tuple[int, list[tuple]]:
    """Number of entries the zip claims to have, and those its directory left out."""
    with path.open("rb") as f:
        size = path.stat().st_size
        f.seek(max(0, size - 70000))
        tail = f.read()
        end = tail.rfind(END)
        if end < 0 or len(tail) < end + 22:
            return 0, []
        declared = struct.unpack_from("<H", tail, end + 10)[0]
        end64 = tail.rfind(END64, 0, end)
        if end64 >= 0 and len(tail) >= end64 + 40:
            declared = struct.unpack_from("<Q", tail, end64 + 32)[0]
        if declared <= len(z.filelist):
            return declared, []
        with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
            return declared, _walk(m, z)


def _walk(m: mmap.mmap, z: zipfile.ZipFile) -> list[tuple]:
    pos = 0
    if z.filelist:
        last = max(z.filelist, key=lambda i: i.header_offset)
        nlen, xlen = struct.unpack_from("<2H", m, last.header_offset + 26)
        pos = m.find(
            LOCAL,
            last.header_offset + 30 + nlen + xlen + last.compress_size,
            z.start_dir,
        )
    out = []
    while 0 <= pos < z.start_dir and m[pos : pos + 4] == LOCAL:
        _, _, flags, method, time, date, crc, csize, usize, nlen, xlen = (
            _LOCAL.unpack_from(m, pos)
        )
        data = pos + 30 + nlen + xlen
        raw = m[pos + 30 : pos + 30 + nlen]
        name = raw.decode("utf-8" if flags & 0x800 else "cp437", "replace")
        after = data + csize
        if flags & 0x08:  # sizes come after the data
            found = _descriptor(m, data, method, z.start_dir)
            if not found:
                break
            crc, csize, usize, after = found
        when = (
            (date >> 9) + 1980,
            date >> 5 & 15,
            date & 31,
            time >> 11,
            time >> 5 & 63,
            (time & 31) * 2,
        )
        out.append((name, pos, method, flags, crc, csize, usize, when))
        pos = after
    return out


def _descriptor(m: mmap.mmap, data: int, method: int, limit: int):
    """(crc, compressed size, size, end) of the entry whose data starts at `data`."""
    if method == zipfile.ZIP_DEFLATED:
        inflate, pos = zlib.decompressobj(-15), data
        try:
            while not inflate.eof and pos < limit:
                inflate.decompress(m[pos : pos + (1 << 20)])
                pos += 1 << 20
        except zlib.error:
            return None
        pos = min(pos, len(m)) - len(inflate.unused_data)
        candidates = [pos] if inflate.eof and m[pos : pos + 4] == DESCRIPTOR else []
    else:
        candidates = _find_all(m, DESCRIPTOR, data, limit)
    for pos in candidates:
        crc, csize, usize = struct.unpack_from("<3L", m, pos + 4)
        # Those four bytes may occur inside a photo: the size and what follows must match too.
        if csize == pos - data and m[pos + 16 : pos + 20] in (LOCAL, CENTRAL):
            return crc, csize, usize, pos + 16
    return None


def _find_all(m: mmap.mmap, what: bytes, start: int, end: int):
    while (start := m.find(what, start, end)) >= 0:
        yield start
        start += 1
