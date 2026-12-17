"""Live Music Archive source for Ametone (source plugin API 1; interface in Ametone's backend/ametone/sources.py).

Search finds concerts in archive.org's Live Music Archive (the etree collection): live recordings by bands that allow
taping and non-commercial trading. Each matching show lists its songs; a link to a show's page or to one of its files
imports that song. Shows archive.org keeps stream-only cannot be downloaded and are left out. There is no licence
filter: these recordings are shared by the bands' permission, for personal listening.
"""
import hashlib
import json
import os
import re
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Optional

UA = "Ametone-livemusic/1.2.0 (+https://github.com/sadigaxund/Ametone)"
HOSTS = ("archive.org", "www.archive.org")
AUDIO = {"VBR MP3", "MP3", "Flac", "FLAC", "24bit Flac", "Ogg Vorbis", "Apple Lossless Audio", "WAVE", "AIFF"}
LOSSLESS = {"Flac", "FLAC", "24bit Flac", "Apple Lossless Audio", "WAVE", "AIFF"}
FILTER = "collection:etree AND mediatype:etree"


def _get(url: str, timeout: float = 20) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def _seconds(v) -> Optional[float]:
    if v is None:
        return None
    s = str(v).strip()
    try:
        if ":" in s:
            n = 0.0
            for part in s.split(":"):
                n = n * 60 + float(part)
            return n
        return float(s)
    except ValueError:
        return None


def _meta(identifier: str) -> dict:
    d = _get(f"https://archive.org/metadata/{urllib.parse.quote(identifier)}")
    if not d.get("metadata"):
        raise ValueError("archive.org has no such item.")
    return d


def _first(v):
    return v[0] if isinstance(v, list) and v else v


def _all(v) -> list:
    """Every creator archive.org names (one text, or a list of them)."""
    return [str(x).strip() for x in (v if isinstance(v, list) else [v]) if x and str(x).strip()]


def _tracks(d: dict) -> list:
    """The item's tracks: one public file per song (an open lossless original wins, else archive.org's MP3 copy).
    Files archive.org keeps private (stream-only shows) cannot be downloaded and are left out."""
    out = {}
    for f in d.get("files", []):
        if f.get("format") not in AUDIO or str(f.get("private", "")).lower() == "true":
            continue
        stem = os.path.splitext(f.get("original") if f.get("source") == "derivative" and f.get("original") else f["name"])[0]
        have = out.get(stem)
        if have and (have.get("format") in LOSSLESS or f.get("format") not in LOSSLESS and have.get("format") == "VBR MP3"):
            continue
        out[stem] = f
    files = list(out.values())
    files.sort(key=lambda f: (int(re.sub(r"\D.*", "", str(f.get("track") or "")) or 9999), f["name"]))
    return files


def _item_id(identifier: str, name: str) -> str:
    return "ia-" + hashlib.sha1(f"{identifier}/{name}".encode()).hexdigest()[:20]


def _track_url(identifier: str, name: str) -> str:
    return f"https://archive.org/details/{urllib.parse.quote(identifier)}/{urllib.parse.quote(name)}"


def _parse(url: str) -> Optional[tuple]:
    """(identifier, file name or None) for an archive.org details or download link, else None."""
    try:
        p = urllib.parse.urlparse(url.strip() if "://" in url else "https://" + url.strip())
    except Exception:
        return None
    if (p.hostname or "").lower() not in HOSTS:
        return None
    parts = [urllib.parse.unquote(x) for x in p.path.split("/") if x]
    if len(parts) < 2 or parts[0] not in ("details", "download"):
        raise ValueError("Use the link of an archive.org item or one of its tracks.")
    return parts[1], ("/".join(parts[2:]) or None)


def _pick(identifier: str, name: Optional[str]) -> tuple:
    d = _meta(identifier)
    m = d["metadata"]
    tracks = _tracks(d)
    if name:
        # A track, or another audio file of the item (a derived copy); never a file of another kind.
        hit = next((f for f in tracks if f["name"] == name), None) or \
            next((f for f in d.get("files", []) if f["name"] == name and f.get("format") in AUDIO), None)
        if not hit:
            raise ValueError("That file is not in this archive.org item.")
    elif len(tracks) == 1:
        hit = tracks[0]
    elif not tracks:
        raise ValueError("This archive.org item has no audio.")
    else:
        raise ValueError(f"This archive.org item has {len(tracks)} tracks: search for the one you want, or open its own link.")
    return m, hit


def _describe(identifier: str, m: dict, f: dict) -> dict:
    date = str(_first(m.get("date")) or "")
    year = re.match(r"(\d{4})", date)
    return {
        "id": _item_id(identifier, f["name"]),
        "url": _track_url(identifier, f["name"]),
        "title": f.get("title") or os.path.splitext(f["name"])[0],
        "author": f.get("creator") or f.get("artist") or _first(m.get("creator")) or "",
        "artists": _all(f.get("creator") or f.get("artist") or m.get("creator")),
        "track": int(re.sub(r"\D.*", "", str(f.get("track") or "")) or 0) or None,
        "duration": _seconds(f.get("length")),
        "thumbnail": f"https://archive.org/services/img/{urllib.parse.quote(identifier)}",
        "album": f.get("album") or _first(m.get("title")) or "",
        "year": year.group(1) if year else "",
    }


def _words(s: str) -> set:
    return set(re.findall(r"\w+", s.lower()))


EXTS = {".mp3", ".flac", ".ogg", ".opus", ".m4a", ".wav", ".aif", ".aiff"}
MAX_BYTES = 4 << 30


class Source:
    api = 1
    id = "livemusic"
    name = "Live Music Archive"
    hint = "archive.org concert link, or a band, venue, date or song"

    def item_id(self, url: str) -> Optional[str]:
        got = _parse(url)
        if not got:
            return None
        identifier, name = got
        if name:
            return _item_id(identifier, name)
        _, f = _pick(identifier, None)
        return _item_id(identifier, f["name"])

    def info(self, url: str) -> dict:
        identifier, name = _parse(url)
        m, f = _pick(identifier, name)
        d = _describe(identifier, m, f)
        return {"title": d["title"], "author": d["author"], "duration": d["duration"], "thumbnail": d["thumbnail"],
                "upload_date": f"{d['year']}0101" if d["year"] else None, "view_count": None,
                "artist_ref": None, "artist": d["author"], "album": d["album"], "artists": d["artists"],
                "track": d["track"]}

    def fetch(self, url: str, dest_dir: str, item_id: str, progress: Callable[[float], None]) -> str:
        identifier, name = _parse(url)
        _, f = _pick(identifier, name)
        ext = os.path.splitext(f["name"])[1].lower()
        if ext not in EXTS:  # the name comes from the item's uploader: only a known audio extension is used
            ext = ".mp3"
        path = os.path.join(dest_dir, item_id + ext)
        src = f"https://archive.org/download/{urllib.parse.quote(identifier)}/{urllib.parse.quote(f['name'])}"
        req = urllib.request.Request(src, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=60) as r, open(path + ".part", "wb") as out:
            total = int(r.headers.get("Content-Length") or f.get("size") or 0)
            got = 0
            while chunk := r.read(256 * 1024):
                out.write(chunk)
                got += len(chunk)
                if got > MAX_BYTES:
                    out.close()
                    os.remove(path + ".part")
                    raise ValueError("This archive.org file is larger than 4 GB.")
                if total:
                    progress(min(99.0, got * 100 / total))
        os.replace(path + ".part", path)
        progress(100)
        return path

    def items(self, url: str) -> Optional[list]:
        """The tracks of a show's link, as search results to pick from (Ametone's optional `items`); None for a link
        that is not archive.org's, or that names one track or an item with only one."""
        got = _parse(url)
        if not got or got[1]:
            return None
        identifier = got[0]
        d = _meta(identifier)
        m = d["metadata"]
        coll = m.get("collection")
        if "etree" not in (coll if isinstance(coll, list) else [coll]):
            return None  # not a Live Music Archive show: another plugin's to list
        tracks = _tracks(d)
        if len(tracks) < 2:
            return None
        return [_describe(identifier, m, f) for f in tracks]

    def cover(self, url: str) -> Optional[bytes]:
        """The item's picture (archive.org's own image service; any image format)."""
        identifier, _ = _parse(url)
        req = urllib.request.Request(f"https://archive.org/services/img/{urllib.parse.quote(identifier)}", headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=15) as r:
            data = r.read(20 * 1024 * 1024 + 1)
        return data if 0 < len(data) <= 20 * 1024 * 1024 else None

    def search(self, query: str, limit: int = 30) -> list:
        # The words in the name or the title (anywhere, a famous show that mentions a band once in a review outranks it).
        # The words as words: the search's own syntax characters are escaped, so a query cannot reach past its
        # brackets into the filter.
        words = re.sub(r'([+\-&|!(){}\[\]^"~*?:\\/])', r"\\\1", query).strip() or "*"
        q = f'(creator:({words}) OR title:({words})) AND {FILTER}'
        params = urllib.parse.urlencode({"q": q, "fl[]": "identifier", "rows": 8, "output": "json", "sort[]": "downloads desc"})
        docs = _get(f"https://archive.org/advancedsearch.php?{params}")["response"]["docs"]
        want = _words(query)

        def tracks_of(doc):
            try:
                d = _meta(doc["identifier"])
            except Exception:
                return []
            return [_describe(doc["identifier"], d["metadata"], f) for f in _tracks(d)]

        with ThreadPoolExecutor(max_workers=6) as pool:
            items = list(pool.map(tracks_of, docs))
        # Tracks whose own title matches the words first, then the rest of each matching item, in search order.
        ranked = []
        for rank, tracks in enumerate(items):
            for i, t in enumerate(tracks):
                score = len(want & _words(t["title"]))
                ranked.append((-score, rank, i, t))
        ranked.sort(key=lambda x: x[:3])
        return [t for *_, t in ranked[:limit]]

    def friendly_error(self, exc: Exception) -> Optional[str]:
        if isinstance(exc, ValueError) and str(exc).startswith(("This archive.org", "That file", "archive.org has", "Use the link")):
            return str(exc)
        msg = str(exc).lower()
        if "timed out" in msg or "urlopen" in msg or "name or service" in msg:
            return "Couldn't reach archive.org. Check the server's internet connection."
        return None
