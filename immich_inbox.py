#!/usr/bin/env python3
"""
Immich Inbox - sort a folder of new photos into Immich, in your browser.

    python3 immich_inbox.py /path/to/new-photos

It reads the new photos, works out which of your Immich albums each one
belongs to (by date, camera and place), spots the ones Immich already has, and
opens a page where you go through them: accept a suggestion, pick another
album, start a new album, or discard.  Nothing changes until you press Import.

Albums whose photos live in one folder of an external library get the files
moved (or copied) into that folder; new albums can become new folders there.
Everything else is uploaded.  Every import can be undone from the page.

Needs Python 3.8+ and exiftool.  Recommended: Pillow (thumbnails),
pillow-heif (HEIC), ffmpeg (video thumbnails).
Environment: IMMICH_URL and IMMICH_API_KEY (or --url / --key); every other option has a
variable too (see --help).  Docker: see docker-compose.yml and the README.
"""

import argparse
import bisect
import datetime as dt
import fnmatch
import gzip
import hashlib
import hmac
import io
import json
import math
import mimetypes
import os
import re
import secrets
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import Counter, defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

try:
    from PIL import Image, ImageOps
    HAVE_PIL = True
except ImportError:                                   # thumbnails fall back to exiftool / originals
    HAVE_PIL = False
try:
    import pillow_heif
    pillow_heif.register_heif_opener()
    HAVE_HEIF = True
except Exception:
    HAVE_HEIF = False

VERSION = "0.1.0"
HERE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(HERE, "web")

PHOTO_EXT = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".tif", ".tiff", ".gif", ".bmp", ".webp", ".jxl", ".avif"}
RAW_EXT = {".cr2", ".cr3", ".crw", ".nef", ".nrw", ".arw", ".srf", ".sr2", ".dng", ".orf", ".rw2", ".pef",
           ".raf", ".srw", ".x3f", ".3fr", ".iiq", ".rwl", ".mrw", ".erf", ".kdc", ".dcr"}
VIDEO_EXT = {".mov", ".mp4", ".m4v", ".3gp", ".3g2", ".avi", ".mts", ".m2ts", ".mpg", ".mpeg", ".wmv",
             ".mkv", ".webm", ".flv", ".vob"}
MEDIA_EXT = PHOTO_EXT | RAW_EXT | VIDEO_EXT
BROWSER_IMG = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".avif"}
DATE_TAGS = ("DateTimeOriginal", "CreationDate", "CreateDate", "MediaCreateDate", "DateTimeCreated")  # Immich's order
SKIP_DIRS = [".*", "@eaDir", "#recycle", "#snapshot", "$RECYCLE.BIN", "*.immich-prep", "*.inbox", "lost+found"]
EDIT_SUFFIX = re.compile(r"([ _-](lzn|edit|edited|copy|bearbeitet)|\s*\(\d+\)|~\d+)$", re.I)
ACTIONS = ("album", "new", "discard", "later", "timeline")
DEFAULT_SETTINGS = {
    "margin_h": 3,          # hours an album's period is widened by
    "check": "normal",      # camera/GPS check: normal | strict | off
    "max_km": 50,           # "same place"
    "max_span_d": 45,       # albums longer than this are not suggested
    "gap_h": 4,             # a pause this long starts a new group (photos without a suggestion)
    "raw_dir": "",          # RAW files of folder albums go to <library>/<raw_dir>/<folder>
    "new_dest": "",         # "folder" or "upload"; "" = folder when a library folder is known
    "dest_root": "",        # library folder for new album folders ("" = detected)
    "folder_template": "",  # "" = detected from the library
    "mode": "move",         # move | copy
}
FOLDER_TEMPLATES = ["{name}", "{name_}", "{year}_{name_}", "{year} {name}", "{year} - {name}",
                    "{date} {name}", "{date}_{name_}", "{month} {name}", "{month}_{name_}"]


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, file=sys.stderr, flush=True)


def parse_ts(v):
    try:
        t = dt.datetime.strptime(str(v)[:19], "%Y:%m:%d %H:%M:%S")
        return t if t.year >= 1900 else None
    except (ValueError, TypeError):
        return None


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%S") if t else None


def from_iso(s):
    return dt.datetime.strptime(s[:19], "%Y-%m-%dT%H:%M:%S") if s else None


def km(a, b):
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 12742 * math.asin(min(1.0, math.sqrt(h)))


def norm_model(s):
    return re.sub(r"\s+", " ", (s or "").strip().lower())


def camera_label(make, model):
    make, model = (make or "").strip(), (model or "").strip()
    if not model:
        return make
    return model if not make or model.lower().startswith(make.split()[0].lower()) else f"{make.split()[0]} {model}"


def sha1_file(path):
    h = hashlib.sha1()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def write_json(path, obj):
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    with open(tmp, "w", encoding="utf-8", errors="surrogateescape") as fh:
        json.dump(obj, fh, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


def read_json(path, default):
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def excluded(name, patterns):
    return any(fnmatch.fnmatch(name, p) or fnmatch.fnmatch(name.lower(), p.lower()) for p in patterns)


def sidecars_of(path):
    out = []
    for sc in (path + ".xmp", os.path.splitext(path)[0] + ".xmp"):
        for cand in (sc, sc[:-4] + ".XMP"):
            if os.path.isfile(cand) and cand not in out:
                out.append(cand)
                break
    return out


def free_name(name, names, stem_xmp):
    """name or name_2, name_3 ... clashing with nothing in `names` (lower-case), sidecars included"""
    stem, ext = os.path.splitext(name)
    k = 1
    while True:
        cand = name if k == 1 else f"{stem}_{k}{ext}"
        cs = os.path.splitext(cand)[0].lower()
        if not (cand.lower() in names or cand.lower() + ".xmp" in names or cs + ".xmp" in names
                or (stem_xmp and any(os.path.splitext(n)[0].lower() == cs for n in names))):
            return cand
        k += 1


def safe_folder_name(name):
    name = re.sub(r'[/\\:*?"<>|\x00-\x1f]', "_", name).strip().strip(".")
    return name or "New album"


def apply_template(template, album_name, first):
    """the folder name a template gives for an album named album_name whose first photo is at `first`"""
    m = re.match(r"^(.*\S)\s+((?:19|20)\d\d)$", album_name)
    name, year = (m.group(1), m.group(2)) if m and "{year}" in template else (album_name, None)
    year = year or (str(first.year) if first else "")
    out = template
    for k, v in (("{name_}", name.replace(" ", "_")), ("{name}", name), ("{year}", year),
                 ("{date}", first.strftime("%Y-%m-%d") if first else ""),
                 ("{month}", first.strftime("%Y-%m") if first else "")):
        out = out.replace(k, v)
    return safe_folder_name(out)


# ───────────────────────────────────────────────────────────────── Immich API
class ApiError(Exception):
    def __init__(self, code, msg):
        super().__init__(f"{code}: {msg}")
        self.code, self.msg = code, msg


class Immich:
    def __init__(self, url, key, insecure=False):
        url = url.rstrip("/")
        self.base = url[:-4] if url.endswith("/api") else url
        self.key = key
        self.ctx = ssl._create_unverified_context() if insecure else None

    def _open(self, req, raw=False):
        retry = isinstance(req.data, (bytes, type(None)))
        for attempt in range(4):
            try:
                with urllib.request.urlopen(req, timeout=600, context=self.ctx) as r:
                    data = r.read()
                    if raw:
                        return data, r.headers.get("Content-Type", "application/octet-stream")
                    text = data.decode()
                    return json.loads(text) if text.strip() else None
            except urllib.error.HTTPError as e:
                msg = e.read().decode(errors="replace")[:300]
                try:
                    m = json.loads(msg).get("message", msg)
                    msg = "; ".join(m) if isinstance(m, list) else str(m)
                except (ValueError, AttributeError):
                    pass
                if e.code >= 500 and attempt < 3 and retry:
                    time.sleep(2 * (attempt + 1))
                    continue
                raise ApiError(e.code, msg)
            except (urllib.error.URLError, OSError) as e:
                if attempt < 2 and retry:
                    time.sleep(2 * (attempt + 1))
                    continue
                raise ApiError(0, f"cannot reach Immich at {self.base}: {getattr(e, 'reason', e)}")

    def call(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + "/api" + path, data=data, method=method,
                                     headers={"x-api-key": self.key, "Accept": "application/json",
                                              "Content-Type": "application/json"})
        return self._open(req)

    def raw(self, path):
        req = urllib.request.Request(self.base + "/api" + path, headers={"x-api-key": self.key})
        return self._open(req, raw=True)

    def search(self, body):
        out, page = [], 1
        while page:
            res = self.call("POST", "/search/metadata", dict(body, page=page, size=1000)) or {}
            block = res.get("assets") or {}
            out += block.get("items", [])
            page = int(block["nextPage"]) if block.get("nextPage") else 0
        return out

    def search_all(self, body):
        """timeline and archived assets"""
        seen = {}
        for vis in ("timeline", "archive"):
            for a in self.search(dict(body, visibility=vis)):
                seen[a["id"]] = a
        return [a for a in seen.values() if not a.get("isTrashed")]

    def album_change(self, method, album_id, ids):
        """-> the ids actually added (PUT) or removed (DELETE); ones already there are not listed"""
        done = []
        for i in range(0, len(ids), 500):
            for r in self.call(method, f"/albums/{album_id}/assets", {"ids": ids[i:i + 500]}) or []:
                if r.get("success"):
                    done.append(r["id"])
        return done

    def upload(self, path, sidecar, checksum):
        """-> (asset id, created?)"""
        st = os.stat(path)
        mtime = dt.datetime.fromtimestamp(st.st_mtime, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        boundary = uuid.uuid4().hex
        # deviceAssetId/deviceId were required before Immich 3.x and are ignored after
        fields = {"deviceAssetId": f"immich-inbox-{checksum}", "deviceId": "immich-inbox",
                  "fileCreatedAt": mtime, "fileModifiedAt": mtime, "filename": os.path.basename(path)}
        parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
                 for k, v in fields.items()]
        for field, fpath in [("assetData", path)] + ([("sidecarData", sidecar)] if sidecar else []):
            name = os.path.basename(fpath).replace('"', "_").replace("\r", "_").replace("\n", "_")
            parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"; '
                          f'filename="{name}"\r\nContent-Type: application/octet-stream\r\n\r\n').encode())
            parts.append(fpath)
            parts.append(b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode())
        length = sum(os.path.getsize(p) if isinstance(p, str) else len(p) for p in parts)

        def body():
            for p in parts:
                if isinstance(p, str):
                    with open(p, "rb") as fh:
                        for block in iter(lambda: fh.read(1 << 20), b""):
                            yield block
                else:
                    yield p
        req = urllib.request.Request(self.base + "/api/assets", data=body(), method="POST",
                                     headers={"x-api-key": self.key, "Accept": "application/json",
                                              "x-immich-checksum": checksum, "Content-Length": str(length),
                                              "Content-Type": f"multipart/form-data; boundary={boundary}"})
        res = self._open(req) or {}
        if not res.get("id"):
            raise ApiError(0, "Immich gave no asset id for the upload")
        return res["id"], res.get("status", "created") != "duplicate"


class Paths:
    """container paths (Immich's) <-> paths on this machine"""

    def __init__(self, maps):
        self.maps = []
        for m in maps:
            c, sep, h = m.partition("=")
            if not sep:
                sys.exit(f"--map {m}: write it as CONTAINER_PATH=HOST_PATH")
            self.maps.append((c.rstrip("/") or "/", h.rstrip("/") or "/"))

    def host(self, p):
        for c, h in sorted(self.maps, key=lambda x: -len(x[0])):
            if p == c or p.startswith(c + "/"):
                return h + p[len(c):]
        return p

    def container(self, p):
        for c, h in sorted(self.maps, key=lambda x: -len(x[1])):
            if p == h or p.startswith(h + "/"):
                return c + p[len(h):]
        return p


# ───────────────────────────────────────────────────────────────── metadata
def read_meta(paths, progress=None):
    """{path: {'t', 'make', 'model', 'gps', 'w', 'h', 'orient', 'dur'}} via exiftool"""
    exe = shutil.which("exiftool")
    if not exe:
        raise RuntimeError("exiftool is needed: install it (apt install libimage-exiftool-perl, brew install exiftool)")
    out = {}
    step = 250
    for i in range(0, len(paths), step):
        batch = paths[i:i + step]
        res = subprocess.run([exe, "-j", "-fast", "-q", "-q", "-api", "LargeFileSupport=1", "-charset", "filename=utf8",
                              *[f"-{t}" for t in DATE_TAGS], "-Make", "-Model", "-GPSLatitude#", "-GPSLongitude#",
                              "-ImageSize#", "-Orientation#", "-Duration#", "-@", "-"],
                             input=b"\n".join(os.fsencode(p) for p in batch) + b"\n", capture_output=True)
        try:
            rows = json.loads(res.stdout.decode("utf-8", "surrogateescape") or "[]")
        except json.JSONDecodeError:
            rows = []
        for r in rows:
            lat, lon = r.get("GPSLatitude"), r.get("GPSLongitude")
            gps = [round(float(lat), 6), round(float(lon), 6)] if isinstance(lat, (int, float)) and \
                isinstance(lon, (int, float)) and (lat or lon) else None
            w = h = None
            m = re.match(r"^(\d+)[ x](\d+)$", str(r.get("ImageSize") or ""))
            if m:
                w, h = int(m.group(1)), int(m.group(2))
            t = next((x for x in (parse_ts(r.get(k)) for k in DATE_TAGS) if x), None)
            dur = r.get("Duration")
            out[r["SourceFile"]] = {"t": iso(t), "make": str(r.get("Make") or "").strip(),
                                    "model": str(r.get("Model") or "").strip(), "gps": gps, "w": w, "h": h,
                                    "orient": r.get("Orientation") if isinstance(r.get("Orientation"), int) else None,
                                    "dur": round(float(dur), 1) if isinstance(dur, (int, float)) else None}
        if progress:
            progress(min(i + step, len(paths)))
    return out


# ───────────────────────────────────────────────────────────────── thumbnails
class Thumbs:
    SIZES = {"s": 360, "l": 1920}

    def __init__(self, folder):
        self.dir = folder
        for s in self.SIZES:
            os.makedirs(os.path.join(folder, s), exist_ok=True)
        self.sem = threading.Semaphore(max(1, min(4, (os.cpu_count() or 2))))
        self.ffmpeg = shutil.which("ffmpeg")
        self.exiftool = shutil.which("exiftool")
        self.failed = set()

    def path(self, f, size):
        return os.path.join(self.dir, size, f"{f['id']}-{int(f['mtime'])}.jpg")

    def get(self, f, size):
        p = self.path(f, size)
        if os.path.exists(p):
            return p
        if (f["id"], size) in self.failed:
            return None
        with self.sem:
            if os.path.exists(p):
                return p
            try:
                data = self.make(f, self.SIZES[size])
            except Exception:
                data = None
            if not data:
                self.failed.add((f["id"], size))
                return None
            tmp = f"{p}.{threading.get_ident()}.tmp"
            with open(tmp, "wb") as fh:
                fh.write(data)
            os.replace(tmp, p)
            return p

    def embedded(self, src, tags):
        if not self.exiftool:
            return None
        for tag in tags:
            r = subprocess.run([self.exiftool, "-b", f"-{tag}", src], capture_output=True)
            if r.returncode == 0 and len(r.stdout) > 1000:
                return r.stdout
        return None

    def make(self, f, px):
        src, kind = f["path"], f["kind"]
        if kind == "video":
            if not self.ffmpeg:
                return None
            for ss in ("1", "0"):
                r = subprocess.run([self.ffmpeg, "-v", "error", "-ss", ss, "-i", src, "-frames:v", "1",
                                    "-vf", f"scale='min({px},iw)':-2", "-f", "image2pipe", "-vcodec", "mjpeg",
                                    "-q:v", "4", "-"], capture_output=True, timeout=60)
                if r.returncode == 0 and r.stdout:
                    return r.stdout
            return None
        if kind == "raw":
            data = self.embedded(src, ["JpgFromRaw", "PreviewImage", "ThumbnailImage"])
            if not data:
                if HAVE_PIL:                               # some "RAW" files are plain TIFF or JPEG inside
                    try:
                        return self.encode(ImageOps.exif_transpose(Image.open(src)), px)
                    except Exception:
                        pass
                return None
            if not HAVE_PIL:
                return data
            im = Image.open(io.BytesIO(data))
            o = im.getexif().get(0x0112) or 1
            im = ImageOps.exif_transpose(im) if o != 1 else self.rotate(im, f.get("orient"))
            return self.encode(im, px)
        if HAVE_PIL:
            try:
                im = Image.open(src)
                if im.format == "JPEG":
                    im.draft("RGB", (px, px))
                im = ImageOps.exif_transpose(im)
                return self.encode(im, px)
            except Exception:
                pass
        if px <= 400:
            return self.embedded(src, ["ThumbnailImage", "PreviewImage"])
        return None

    @staticmethod
    def rotate(im, orient):
        return {3: lambda: im.rotate(180, expand=True), 6: lambda: im.rotate(270, expand=True),
                8: lambda: im.rotate(90, expand=True)}.get(orient, lambda: im)()

    @staticmethod
    def encode(im, px):
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        im.thumbnail((px, px), Image.BILINEAR, reducing_gap=2.0)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=82)
        return buf.getvalue()


# ───────────────────────────────────────────────────────────────── background jobs
class Job:
    def __init__(self):
        self.lock = threading.Lock()
        self.st = {"kind": None, "running": False, "phase": "", "done": 0, "total": 0, "error": None,
                   "message": "", "seq": 0}

    def start(self, kind, fn):
        with self.lock:
            if self.st["running"]:
                return False
            self.st = {"kind": kind, "running": True, "phase": "Starting", "done": 0, "total": 0,
                       "error": None, "message": "", "seq": self.st["seq"] + 1}

        def run():
            try:
                fn()
            except Exception as e:                       # shown in the page
                traceback.print_exc()
                self.update(error=str(e) or e.__class__.__name__)
            finally:
                self.update(running=False)
        threading.Thread(target=run, daemon=True).start()
        return True

    def update(self, **kw):
        with self.lock:
            self.st.update(kw)

    def snapshot(self):
        with self.lock:
            return dict(self.st)


# ───────────────────────────────────────────────────────────────── the app
class App:
    def __init__(self, args):
        self.args = args
        self.root = os.path.abspath(args.folder)
        if not os.path.isdir(self.root):
            sys.exit(f"No folder {self.root}")
        self.work = os.path.abspath(args.workdir or self.root.rstrip("/") + ".inbox")
        os.makedirs(os.path.join(self.work, "imports"), exist_ok=True)
        self.state_path = os.path.join(self.work, "state.json")
        self.cache_path = os.path.join(self.work, "cache.json")
        self.state = read_json(self.state_path, {})
        for k, v in {"token": secrets.token_urlsafe(18), "decisions": {}, "new_albums": {}, "settings": {},
                     "imports": [], "done": {}}.items():
            self.state.setdefault(k, v)
        if args.token:
            self.state["token"] = args.token
        for rec in self.state["imports"]:                 # cut short last time (stopped or crashed)
            if rec.get("status") == "running":
                self.recover_import(rec)
        self.cache = read_json(self.cache_path, {})
        self.cache.setdefault("files", {})
        self.cache.setdefault("geo", {})
        self.lock = threading.RLock()
        self.job = Job()
        self.thumbs = Thumbs(os.path.join(self.work, "thumbs"))
        self.paths = Paths(args.map)
        url, key = args.url or os.environ.get("IMMICH_URL"), args.key or os.environ.get("IMMICH_API_KEY")
        self.api = Immich(url, key, args.insecure) if url and key else None
        self.immich = {"url": url, "ok": False, "error": None if self.api else
                       "IMMICH_URL and IMMICH_API_KEY are not set", "version": None, "admin": False}
        self.files, self.by_id, self.groups = [], {}, []
        self.albums, self.album_by_id = [], {}
        self.libraries = None                # [{'id', 'paths': [container], 'hosts': [host]}] when the key is admin
        self.convention = {"template": "{name}", "album_year": False, "examples": []}
        self.dest_roots = []
        self.model_json = None
        self.prefetch_state = {"done": 0, "total": 0}
        self.prefetch_gen = 0
        self.ready = False
        self.save_state()

    def recover_import(self, rec):
        """An import that never finished: count what its journal says it did, so it can be undone."""
        counts = Counter()
        try:
            with open(os.path.join(self.work, "imports", rec["id"] + ".jsonl"), encoding="utf-8",
                      errors="surrogateescape") as fh:
                for line in fh:
                    try:
                        e = json.loads(line)
                    except ValueError:                    # half-written last line
                        continue
                    counts[{"place": "placed", "upload": "uploaded"}.get(e.get("k"), "")] += 1
        except OSError:
            pass
        counts.pop("", None)
        rec["counts"] = dict(counts)
        rec["status"] = "stopped"
        rec.pop("pending", None)
        rec.setdefault("errors", []).insert(0, "Immich Inbox was stopped before this import finished: "
                                               "undo it and import again.")

    # ── persistence
    def save_state(self):
        with self.lock:
            write_json(self.state_path, self.state)

    def settings(self):
        s = dict(DEFAULT_SETTINGS)
        s.update({k: v for k, v in self.state["settings"].items() if k in DEFAULT_SETTINGS})
        if self.args.raw_dir is not None and "raw_dir" not in self.state["settings"]:
            s["raw_dir"] = self.args.raw_dir
        if self.args.library and not self.state["settings"].get("dest_root"):
            s["dest_root"] = os.path.abspath(self.args.library)
        return s

    # ── scanning
    def scan(self):
        J = self.job
        J.update(phase="Looking for photos")
        media, xmp = [], []
        work_real = os.path.realpath(self.work)
        for dp, dn, fn in os.walk(self.root):
            dn[:] = sorted(d for d in dn if not excluded(d, SKIP_DIRS)
                           and os.path.realpath(os.path.join(dp, d)) != work_real)
            for n in sorted(fn):
                if n.startswith("."):
                    continue
                ext = os.path.splitext(n)[1].lower()
                if ext in MEDIA_EXT:
                    media.append(os.path.join(dp, n))
                elif ext == ".xmp":
                    xmp.append(os.path.join(dp, n))
        cache = self.cache["files"]
        stats = {}
        for p in media + xmp:
            try:
                st = os.stat(p)
                stats[p] = (st.st_size, int(st.st_mtime))
            except OSError:
                pass
        rel = {p: os.path.relpath(p, self.root) for p in stats}
        stale = [p for p in stats if (cache.get(rel[p]) or {}).get("sig") != list(stats[p])]
        if stale:
            J.update(phase="Reading photo details", done=0, total=len(stale))
            meta = read_meta(stale, lambda n: J.update(done=n))
            for p in stale:
                cache[rel[p]] = {"sig": list(stats[p]), "meta": meta.get(p)}
        need = [p for p in media if p in stats and not cache[rel[p]].get("sha1")]
        if need:
            total = sum(stats[p][0] for p in need)
            J.update(phase="Fingerprinting files", done=0, total=len(need))
            for k, p in enumerate(need, 1):
                try:
                    cache[rel[p]]["sha1"] = sha1_file(p)
                except OSError:
                    pass
                if k % 20 == 0 or k == len(need):
                    J.update(done=k, message=f"{total / 1e9:.1f} GB to read" if total > 1e9 else "")
                if k % 500 == 0:
                    write_json(self.cache_path, self.cache)
        present = set(rel.values())
        for r in list(cache):
            if r not in present:
                del cache[r]
        write_json(self.cache_path, self.cache)

        files = []
        done = self.state["done"]
        for p in media:
            if p not in stats:
                continue
            r = rel[p]
            c = cache[r]
            m = dict(c.get("meta") or {})
            tsrc = "exif" if m.get("t") else ""
            for sc in sidecars_of(p):
                sm = (cache.get(os.path.relpath(sc, self.root)) or {}).get("meta") or {}
                if sm.get("t"):
                    m["t"], tsrc = sm["t"], "sidecar"
                for k in ("make", "model", "gps"):
                    if sm.get(k):
                        m[k] = sm[k]
            ext = os.path.splitext(p)[1].lower()
            fid = hashlib.sha1(r.encode("utf-8", "surrogateescape")).hexdigest()[:12]
            if fid in done:
                continue                                  # imported in copy mode
            files.append({"id": fid, "rel": r, "path": p, "size": stats[p][0], "mtime": stats[p][1], "ext": ext,
                          "kind": "video" if ext in VIDEO_EXT else "raw" if ext in RAW_EXT else "photo",
                          "t": from_iso(m.get("t")), "tsrc": tsrc, "make": m.get("make") or "",
                          "model": m.get("model") or "", "gps": m.get("gps"), "w": m.get("w"), "h": m.get("h"),
                          "orient": m.get("orient"), "dur": m.get("dur"), "sha1": c.get("sha1"),
                          "dup": None, "sug": None})
        with self.lock:
            self.files = files
            self.by_id = {f["id"]: f for f in files}
        if self.api:
            try:
                self.read_immich(files)
                self.immich.update(ok=True, error=None)
            except ApiError as e:
                self.immich.update(ok=False, error=e.msg if e.code in (0,) else f"{e.msg} ({e.code})")
                log(f"Immich: {self.immich['error']}")
        J.update(phase="Matching", done=0, total=0)
        self.find_duplicates()
        self.analyze()
        write_json(self.cache_path, self.cache)
        J.update(phase="Ready", message=f"{len(files)} photos and videos")
        self.prefetch_gen += 1
        threading.Thread(target=self.prefetch, args=(self.prefetch_gen,), daemon=True).start()

    def read_immich(self, files):
        J, api = self.job, self.api
        J.update(phase="Connecting to Immich", done=0, total=0)
        try:
            v = api.call("GET", "/server/version") or {}
            self.immich["version"] = f"{v.get('major')}.{v.get('minor')}.{v.get('patch')}"
        except ApiError as e:
            if e.code == 0:
                raise
        me = None
        try:
            me = (api.call("GET", "/users/me") or {}).get("id")
        except ApiError as e:
            if e.code == 401:
                raise ApiError(401, "Immich rejected the API key")
        try:
            libs = api.call("GET", "/libraries") or []
            self.libraries = [{"id": lib["id"], "name": lib.get("name", ""),
                               "paths": [p.rstrip("/") for p in lib.get("importPaths", [])],
                               "hosts": [self.paths.host(p.rstrip("/")) for p in lib.get("importPaths", [])]}
                              for lib in libs]
            self.immich["admin"] = True
        except ApiError:
            self.libraries = None
        roots = [p for lib in self.libraries for p in lib["paths"]] if self.libraries is not None else None
        inside = next((h for lib in self.libraries or [] for h in lib["hosts"]
                       if self.root == h or self.root.startswith(h.rstrip("/") + "/")), None)
        self.immich["warning"] = (f"The inbox folder is inside the external library {inside}: Immich imports these "
                                  "files as they are. Move the inbox outside the library.") if inside else None

        all_albums = api.call("GET", "/albums") or []
        albums = []
        J.update(phase="Reading your Immich albums", done=0, total=len(all_albums))
        for n, al in enumerate(sorted(all_albums, key=lambda a: a.get("albumName", "")), 1):
            J.update(done=n)
            role = next((u.get("role") for u in al.get("albumUsers", []) if (u.get("user") or {}).get("id") == me),
                        None)
            editable = me is None or role in ("owner", "editor") or al.get("ownerId") == me
            assets = [a for a in api.search_all({"albumIds": [al["id"]], "withExif": True}) if a.get("localDateTime")]
            if len(assets) < int(al.get("assetCount") or 0):
                for a in (api.call("GET", f"/albums/{al['id']}") or {}).get("assets") or []:
                    if a.get("localDateTime") and a["id"] not in {x["id"] for x in assets}:
                        assets.append(a)
            albums.append(self.make_album(al, assets, editable, roots))
        self.detect_convention(albums)

        J.update(phase="Checking what Immich already has", done=0, total=0)
        near = defaultdict(list)
        days = sorted({f["t"].date() for f in files if f["t"]})
        ranges = []
        for d in days:
            if ranges and (d - ranges[-1][1]).days <= 3:
                ranges[-1][1] = d
            else:
                ranges.append([d, d])
        J.update(total=len(ranges))
        for k, (a, b) in enumerate(ranges, 1):
            J.update(done=k)
            after = dt.datetime.combine(a - dt.timedelta(days=1), dt.time()).strftime("%Y-%m-%dT%H:%M:%S.000Z")
            before = dt.datetime.combine(b + dt.timedelta(days=2), dt.time()).strftime("%Y-%m-%dT%H:%M:%S.000Z")
            for x in api.search_all({"takenAfter": after, "takenBefore": before, "withExif": True}):
                near[(x.get("localDateTime") or "")[:19]].append(self.compact_asset(x))
        undated = [f for f in files if not f["t"]][:3000]
        by_name = defaultdict(list)
        for f in undated:
            name = os.path.basename(f["rel"])
            if name.lower() in by_name:
                continue
            for x in api.search_all({"originalFileName": name, "withExif": True}):
                if (x.get("originalFileName") or "").lower() == name.lower():
                    by_name[name.lower()].append(self.compact_asset(x))
            by_name.setdefault(name.lower(), [])
        known = {}
        items = [{"id": f["id"], "checksum": f["sha1"]} for f in files if f["sha1"]]
        for i in range(0, len(items), 1000):
            res = api.call("POST", "/assets/bulk-upload-check", {"assets": items[i:i + 1000]}) or {}
            for r in res.get("results", []):
                if r.get("action") == "reject" and r.get("assetId"):
                    known[r["id"]] = (r["assetId"], bool(r.get("isTrashed")))
        with self.lock:
            self.albums = albums
            self.album_by_id = {a["id"]: a for a in albums}
            self.near, self.by_name, self.known = near, by_name, known

    def compact_asset(self, x):
        ex = x.get("exifInfo") or {}
        w = ex.get("exifImageWidth") or x.get("width")
        h = ex.get("exifImageHeight") or x.get("height")
        return {"id": x["id"], "name": x.get("originalFileName") or "", "path": x.get("originalPath") or "",
                "size": int(ex.get("fileSizeInByte") or 0), "px": int(w or 0) * int(h or 0),
                "model": norm_model(ex.get("model")), "t": (x.get("localDateTime") or "")[:19]}

    def make_album(self, al, assets, editable, roots):
        times = sorted(from_iso(a["localDateTime"]) for a in assets)
        cams, labels, gps, places = Counter(), {}, set(), Counter()
        for a in assets:
            ex = a.get("exifInfo") or {}
            if ex.get("model"):
                k = norm_model(ex["model"])
                cams[k] += 1
                labels[k] = camera_label(ex.get("make"), ex["model"])
            if ex.get("latitude") is not None and ex.get("longitude") is not None and (ex["latitude"] or ex["longitude"]):
                gps.add((round(float(ex["latitude"]), 3), round(float(ex["longitude"]), 3)))
            place = ", ".join(x for x in (ex.get("city"), ex.get("country")) if x)
            if place:
                places[place] += 1
        folder = host = lib = None
        if assets and all(a.get("libraryId") and a.get("originalPath") for a in assets):
            dirs = sorted({os.path.dirname(a["originalPath"]) for a in assets})
            common = dirs[0] if len(dirs) == 1 else os.path.commonpath(dirs)
            if roots is None:
                folder = common if len(dirs) == 1 else None
            elif any(common.startswith(r + "/") for r in roots):
                folder = common
            if folder:
                host = self.paths.host(folder)
                lib = next((x["id"] for x in (self.libraries or []) if any(folder.startswith(p + "/")
                                                                           for p in x["paths"])), None)
        return {"id": al["id"], "name": al.get("albumName", ""), "times": times,
                "start": times[0] if times else None, "end": times[-1] if times else None, "count": len(assets),
                "cams": cams, "labels": labels, "gps": sorted(gps), "place": places.most_common(1)[0][0] if places else "",
                "ids": {a["id"] for a in assets}, "folder": folder, "host": host, "lib": lib, "editable": editable,
                "host_ok": bool(host and os.path.isdir(host))}

    def detect_convention(self, albums):
        pairs = [(a["name"], os.path.basename(a["folder"]), a["start"]) for a in albums if a["folder"] and a["start"]]
        best, score = "{name}", 0
        for t in FOLDER_TEMPLATES:
            n = sum(1 for name, base, first in pairs if apply_template(t, name, first) == base)
            if n > score:
                best, score = t, n
        with_year = sum(1 for name, _, first in pairs if re.search(r"(?<!\d)(19|20)\d\d$", name))
        examples = [[name, base] for name, base, first in pairs if apply_template(best, name, first) == base][:2]
        parents = Counter(os.path.dirname(a["host"]) for a in albums if a.get("host_ok"))
        self.dest_roots = [p for p, _ in parents.most_common()]
        for lib in self.libraries or []:
            for h in lib["hosts"]:
                if os.path.isdir(h) and h not in self.dest_roots:
                    self.dest_roots.append(h)
        self.convention = {"template": best, "matches": score, "pairs": len(pairs), "examples": examples,
                           "album_year": bool(pairs) and with_year * 2 > len(pairs)}

    # ── duplicates
    def find_duplicates(self):
        def order(f):                                     # the original wins over "IMG_1 (1).jpg" and "copy of"
            stem = os.path.splitext(os.path.basename(f["rel"]))[0]
            return (f["t"] or dt.datetime.max, bool(EDIT_SUFFIX.search(stem)), len(stem), f["rel"])
        files = sorted(self.files, key=order)
        known = getattr(self, "known", {})
        near = getattr(self, "near", {})
        by_name = getattr(self, "by_name", {})
        first = {}
        for f in files:
            f["dup"] = None
            if f["sha1"] and f["sha1"] in first:
                f["dup"] = {"k": "same", "of": first[f["sha1"]], "why": "identical to another new file"}
                continue
            if f["sha1"]:
                first[f["sha1"]] = f["id"]
            if f["id"] in known:
                aid, trashed = known[f["id"]]
                f["dup"] = {"k": "trashed" if trashed else "immich", "a": aid,
                            "why": "you deleted this in Immich (it is in the trash)" if trashed
                            else "already in Immich"}
                continue
            name = os.path.basename(f["rel"]).lower()
            cands = near.get(iso(f["t"]), []) if f["t"] else by_name.get(name, [])
            same = next((x for x in cands if x["name"].lower() == name and x["size"] == f["size"]), None)
            if same:
                f["dup"] = {"k": "immich", "a": same["id"], "why": "already in Immich: " + same["path"]}
                continue
            if f["t"] and f["kind"] != "video":
                px = (f["w"] or 0) * (f["h"] or 0)
                stem = EDIT_SUFFIX.sub("", os.path.splitext(name)[0])
                model = norm_model(f["model"])
                for x in cands:
                    if model and x["model"] and x["model"] != model:
                        continue
                    xstem = EDIT_SUFFIX.sub("", os.path.splitext(x["name"].lower())[0])
                    if (px and x["px"] and abs(px - x["px"]) > 0.02 * max(px, x["px"])) or xstem == stem:
                        bigger = px > x["px"] * 1.02 if px and x["px"] else f["size"] > x["size"]
                        f["dup"] = {"k": "version", "a": x["id"], "bigger": bigger,
                                    "why": ("a smaller" if bigger else "a bigger" if px != x["px"] else "another")
                                    + " version is in Immich: " + x["path"]}
                        break
        # resized copies within the new set: same second, same camera, fewer pixels
        groups = defaultdict(list)
        for f in files:
            if f["t"] and f["kind"] == "photo" and not f["dup"] and f["w"] and f["h"]:
                groups[(iso(f["t"]), norm_model(f["model"]))].append(f)
        for g in groups.values():
            if len(g) < 2:
                continue
            big = max(g, key=lambda f: (f["w"] * f["h"], f["size"]))
            for f in g:
                if f is not big and f["w"] * f["h"] < big["w"] * big["h"] * 0.98:
                    f["dup"] = {"k": "copy", "of": big["id"], "why": "smaller copy of " + os.path.basename(big["rel"])}

    # ── suggestions and groups
    def judge(self, al, f, s):
        model = norm_model(f["model"])
        cam = ("same" if model in al["cams"] else "different") if model and al["cams"] else "unknown"
        far = min(km(f["gps"], p) for p in al["gps"]) if f["gps"] and al["gps"] else None
        place = "unknown" if far is None else ("near" if far <= s["max_km"] else "far")
        words = []
        if cam == "same":
            words.append("same camera")
        elif cam == "different":
            words.append(f"{camera_label(f['make'], f['model'])} not used in this album")
        if place == "near":
            words.append("same place" if far < 1 else f"{far:.0f} km from its photos")
        elif place == "far":
            words.append(f"{far:.0f} km away from its photos")
        confirmed = cam == "same" or place == "near"
        if s["check"] == "off":
            return True, confirmed, words
        if s["check"] == "strict":
            return confirmed, confirmed, words
        return (True if confirmed else not (cam == "different" or place == "far")), confirmed, words

    def analyze(self):
        s = self.settings()
        margin = dt.timedelta(hours=float(s["margin_h"]))
        index = defaultdict(list)
        for al in self.albums:
            if not al["editable"] or not al["start"]:
                continue
            if (al["end"] - al["start"]).total_seconds() / 86400 > float(s["max_span_d"]):
                continue
            d, last = (al["start"] - margin).date(), (al["end"] + margin).date()
            while d <= last:
                index[d].append(al)
                d += dt.timedelta(days=1)
        for f in self.files:
            f["sug"] = self.suggest(f, index, margin, s) if f["t"] else None
        self.make_groups(s)
        with self.lock:
            self.model_json = None
            self.ready = True

    def suggest(self, f, index, margin, s):
        fits, refused = [], []
        for al in index.get(f["t"].date(), ()):
            if not al["start"] - margin <= f["t"] <= al["end"] + margin:
                continue
            i = bisect.bisect_left(al["times"], f["t"])
            near = min(abs((al["times"][j] - f["t"]).total_seconds()) for j in (i - 1, i) if 0 <= j < len(al["times"]))
            ok, confirmed, words = self.judge(al, f, s)
            (fits if ok else refused).append((not confirmed, near, -al["count"], al["name"], al["id"], words, confirmed))
        fits.sort()
        refused.sort()
        if not fits:
            return {"a": None, "ref": [[r[4], ", ".join(r[5])] for r in refused[:3]]} if refused else None
        best = fits[0]
        return {"a": best[4], "ok": best[6], "why": ", ".join(best[5]) or "date only, nothing to compare",
                "near": best[1], "alts": [x[4] for x in fits[1:4]], "ref": [[r[4], ", ".join(r[5])] for r in refused[:2]]}

    def make_groups(self, s):
        gap = dt.timedelta(hours=float(s["gap_h"]))
        dated = sorted((f for f in self.files if f["t"]), key=lambda f: (f["t"], f["rel"]))
        groups, cur = [], None
        for f in dated:
            key = (f["sug"] or {}).get("a")
            limit = dt.timedelta(hours=48) if key else gap
            if cur is None or key != cur["key"] or f["t"] - cur["last"] > limit:
                cur = {"key": key, "files": [], "last": f["t"]}
                groups.append(cur)
            cur["files"].append(f)
            cur["last"] = f["t"]
        undated = defaultdict(list)
        for f in self.files:
            if not f["t"]:
                undated[os.path.dirname(f["rel"])].append(f)
        for d in sorted(undated):
            groups.append({"key": None, "files": sorted(undated[d], key=lambda f: f["rel"]), "last": None})
        out = []
        for g in groups:
            fs = g["files"]
            dirs = Counter(os.path.dirname(f["rel"]) for f in fs)
            cams = Counter(camera_label(f["make"], f["model"]) for f in fs if f["model"])
            pts = [f["gps"] for f in fs if f["gps"]]
            gps = None
            if pts:
                lat = sorted(p[0] for p in pts)[len(pts) // 2]
                lon = sorted(p[1] for p in pts)[len(pts) // 2]
                gps = [lat, lon]
            ref = Counter(r[0] for f in fs for r in ((f["sug"] or {}).get("ref") or [])[:1])
            out.append({"id": "g" + fs[0]["id"], "key": g["key"], "files": [f["id"] for f in fs],
                        "t0": iso(fs[0]["t"]), "t1": iso(fs[-1]["t"]), "dirs": [d for d, _ in dirs.most_common(3)],
                        "cams": [c for c, _ in cams.most_common(3)], "gps": gps, "place": self.place_name(gps),
                        "ok": sum(1 for f in fs if (f["sug"] or {}).get("ok")),
                        "why": Counter((f["sug"] or {}).get("why") for f in fs if f["sug"] and f["sug"].get("a"))
                        .most_common(1)[0][0] if g["key"] else "",
                        "alts": [a for a, n in Counter(a for f in fs for a in (f["sug"] or {}).get("alts", []))
                                 .most_common(3) if n * 3 >= len(fs)],
                        "ref": [[a, next(r[1] for f in fs for r in ((f["sug"] or {}).get("ref") or []) if r[0] == a)]
                                for a, _ in ref.most_common(2)]})
        with self.lock:
            self.groups = out

    def place_name(self, gps):
        if not gps or not self.api or not self.immich.get("ok"):
            return ""
        key = f"{gps[0]:.2f},{gps[1]:.2f}"
        geo = self.cache["geo"]
        if key not in geo:
            try:
                res = self.api.call("GET", f"/map/reverse-geocode?lat={gps[0]}&lon={gps[1]}") or []
                r = res[0] if res else {}
                geo[key] = ", ".join(x for x in (r.get("city"), r.get("country")) if x)
            except ApiError:
                geo[key] = ""
        return geo[key]

    def prefetch(self, gen):
        order = [fid for g in self.groups for fid in g["files"]]
        self.prefetch_state = {"done": 0, "total": len(order)}
        for k, fid in enumerate(order, 1):
            if gen != self.prefetch_gen:
                return
            f = self.by_id.get(fid)
            if f:
                self.thumbs.get(f, "s")
            self.prefetch_state["done"] = k

    # ── what the page gets
    def model(self):
        with self.lock:
            if self.model_json is not None:
                return self.model_json
            s = self.settings()
            dest_root = s["dest_root"] or (self.dest_roots[0] if self.dest_roots else "")
            files = []
            for f in self.files:
                files.append({"i": f["id"], "n": os.path.basename(f["rel"]), "d": os.path.dirname(f["rel"]),
                              "k": f["kind"], "x": f["ext"][1:], "t": iso(f["t"]), "ts": f["tsrc"],
                              "c": camera_label(f["make"], f["model"]), "g": f["gps"], "w": f["w"], "h": f["h"],
                              "s": f["size"], "du": f["dur"], "v": f["mtime"], "dup": f["dup"],
                              "sg": f["sug"] and {k: f["sug"].get(k) for k in ("a", "ok", "why")}})
            albums = [{"id": a["id"], "n": a["name"], "s": iso(a["start"]), "e": iso(a["end"]), "c": a["count"],
                       "cam": [a["labels"][k] for k, _ in a["cams"].most_common(2)], "pl": a["place"],
                       "f": os.path.basename(a["folder"]) if a["folder"] else None, "fok": a["host_ok"],
                       "ed": a["editable"]} for a in self.albums]
            present = {f["id"] for f in self.files}
            m = {"version": VERSION, "root": self.root, "work": self.work, "immich": self.immich,
                 "files": files, "groups": self.groups, "albums": albums,
                 "new_albums": self.state["new_albums"],
                 "decisions": {k: v for k, v in self.state["decisions"].items() if k in present},
                 "settings": s, "convention": self.convention, "dest_root": dest_root, "dest_roots": self.dest_roots,
                 "imports": [dict({k: v for k, v in imp.items() if k != "pending"}, waiting=bool(imp.get("pending")))
                             for imp in self.state["imports"][-20:]],
                 "caps": {"pil": HAVE_PIL, "heif": HAVE_HEIF, "ffmpeg": bool(self.thumbs.ffmpeg),
                          "scan": self.immich.get("admin", False)}}
            self.model_json = json.dumps(m, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "surrogateescape")
            return self.model_json

    def decide(self, ids, d):
        if d is not None:
            a = d.get("a")
            if a not in ACTIONS:
                raise ValueError("unknown action")
            if a == "album" and d.get("id") not in self.album_by_id:
                raise ValueError("unknown album")
            if a == "new" and d.get("id") not in self.state["new_albums"]:
                raise ValueError("unknown new album")
            d = {"a": a, **({"id": d["id"]} if a in ("album", "new") else {})}
        with self.lock:
            for fid in ids:
                if fid not in self.by_id:
                    continue
                if d is None:
                    self.state["decisions"].pop(fid, None)
                else:
                    self.state["decisions"][fid] = d
            self.model_json = None
            self.save_state()

    def new_album(self, body):
        name = (body.get("name") or "").strip()
        if not name:
            raise ValueError("the album needs a name")
        dest = body.get("dest") if body.get("dest") in ("folder", "upload") else "upload"
        folder = safe_folder_name(body.get("folder") or name)
        with self.lock:
            key = body.get("key") or "n" + uuid.uuid4().hex[:8]
            self.state["new_albums"][key] = {"name": name, "folder": folder, "dest": dest}
            self.model_json = None
            self.save_state()
        return key

    def delete_new_album(self, key):
        with self.lock:
            used = sum(1 for d in self.state["decisions"].values() if d.get("a") == "new" and d.get("id") == key)
            if used:
                raise ValueError(f"{used} photos still go to this album")
            self.state["new_albums"].pop(key, None)
            self.model_json = None
            self.save_state()

    def set_settings(self, body):
        with self.lock:
            for k, v in body.items():
                if k not in DEFAULT_SETTINGS:
                    continue
                if isinstance(DEFAULT_SETTINGS[k], (int, float)) and not isinstance(DEFAULT_SETTINGS[k], bool):
                    v = float(v)
                    if v < 0:
                        raise ValueError(f"{k} can't be negative")
                elif k == "check" and v not in ("normal", "strict", "off"):
                    raise ValueError("check: normal, strict or off")
                elif k == "mode" and v not in ("move", "copy"):
                    raise ValueError("mode: move or copy")
                elif k == "new_dest" and v not in ("", "folder", "upload"):
                    raise ValueError("new_dest: folder or upload")
                self.state["settings"][k] = v
            self.save_state()
        self.analyze()

    # ── import
    def plan(self):
        s = self.settings()
        dest_root = s["dest_root"] or (self.dest_roots[0] if self.dest_roots else "")
        new_dest_default = s["new_dest"] or ("folder" if dest_root else "upload")
        ops, warnings = [], []
        missing_folder, gone = set(), 0
        for fid, d in sorted(self.state["decisions"].items()):
            f = self.by_id.get(fid)
            if not f:
                continue
            a = d["a"]
            dup = f["dup"] or {}
            existing = dup.get("a") if dup.get("k") == "immich" else None
            if a == "later":
                continue
            if a == "discard":
                ops.append({"op": "discard", "fid": fid})
                continue
            if a == "timeline":
                ops.append({"op": "keep", "fid": fid} if existing else {"op": "upload", "fid": fid, "target": None})
                continue
            if a == "album":
                al = self.album_by_id.get(d["id"])
                if not al:
                    gone += 1
                    continue
                target = "a:" + al["id"]
                if existing:
                    ops.append({"op": "existing", "fid": fid, "asset": existing, "target": target})
                elif al["folder"] and al["host_ok"]:
                    folder = al["host"]
                    raw = f["kind"] == "raw" and s["raw_dir"]
                    if raw:
                        folder = os.path.join(os.path.dirname(al["host"]), s["raw_dir"], os.path.basename(al["host"]))
                    ops.append({"op": "place", "fid": fid, "dir": folder, "target": None if raw else target,
                                "lib": al["lib"]})
                else:
                    if al["folder"] and not al["host_ok"] and al["id"] not in missing_folder:
                        missing_folder.add(al["id"])
                        warnings.append(f"Album “{al['name']}”: its folder {al['host']} is not reachable from here "
                                        "(check --map), so its photos will be uploaded instead")
                    ops.append({"op": "upload", "fid": fid, "target": target})
                continue
            if a == "new":
                na = self.state["new_albums"].get(d["id"])
                if not na:
                    continue
                target = "n:" + d["id"]
                dest = na.get("dest") or new_dest_default
                if existing:
                    ops.append({"op": "existing", "fid": fid, "asset": existing, "target": target})
                elif dest == "folder" and dest_root:
                    folder = os.path.join(dest_root, na["folder"])
                    raw = f["kind"] == "raw" and s["raw_dir"]
                    if raw:
                        folder = os.path.join(dest_root, s["raw_dir"], na["folder"])
                    lib = next((x["id"] for x in (self.libraries or []) if any(
                        dest_root == h or dest_root.startswith(h + "/") for h in x["hosts"])), None)
                    ops.append({"op": "place", "fid": fid, "dir": folder, "target": None if raw else target,
                                "lib": lib})
                else:
                    ops.append({"op": "upload", "fid": fid, "target": target})
        if gone:
            warnings.append(f"{gone} photos go to albums Immich does not list right now: they stay in the inbox"
                            if self.immich.get("ok") else
                            f"{gone} photos go to Immich albums, which can't be reached now: they stay in the inbox")
        summary = Counter(o["op"] for o in ops)
        per_target = defaultdict(Counter)
        for o in ops:
            if o.get("target"):
                per_target[o["target"]][o["op"]] += 1
        targets = []
        for t, c in per_target.items():
            if t.startswith("a:"):
                al = self.album_by_id[t[2:]]
                targets.append({"t": t, "name": al["name"], "new": False, "ops": c,
                                "where": al["folder"] and al["host_ok"] and al["host"] or "upload"})
            else:
                na = self.state["new_albums"][t[2:]]
                dest = na.get("dest") or new_dest_default
                targets.append({"t": t, "name": na["name"], "new": True, "ops": c,
                                "where": os.path.join(dest_root, na["folder"]) if dest == "folder" and dest_root
                                else "upload"})
        targets.sort(key=lambda x: (not x["new"], x["name"].lower()))
        later = sum(1 for f in self.files if self.state["decisions"].get(f["id"], {}).get("a", "later") == "later")
        if any(o["op"] == "place" for o in ops) and not self.immich.get("admin"):
            warnings.append("The API key is not an admin key, so the tool cannot start a library scan: after the "
                            "import, scan the external library in Immich and press Finish.")
        if (summary["upload"] or summary["existing"] or summary["place"]) and not self.immich.get("ok"):
            warnings.append("Immich is not reachable: " + (self.immich.get("error") or ""))
        return {"ops": ops, "summary": dict(summary), "targets": targets, "later": later, "warnings": warnings,
                "mode": s["mode"]}

    def run_import(self, mode):
        J = self.job
        plan = self.plan()
        ops = plan["ops"]
        if not ops:
            raise RuntimeError("Nothing to import")
        if any(o["op"] in ("upload", "existing", "place") for o in ops) and not self.immich.get("ok"):
            raise RuntimeError("Immich is not reachable: " + (self.immich.get("error") or ""))
        stamp = time.strftime("%Y%m%d-%H%M%S")
        imp_id = stamp + "-" + uuid.uuid4().hex[:4]
        jpath = os.path.join(self.work, "imports", imp_id + ".jsonl")
        record = {"id": imp_id, "when": time.strftime("%Y-%m-%d %H:%M"), "mode": mode, "status": "running",
                  "counts": {}, "albums": [], "errors": []}
        with self.lock:
            self.state["imports"].append(record)
            self.save_state()
        jf = open(jpath, "x", encoding="utf-8", errors="surrogateescape")
        jlock = threading.Lock()

        def log_entry(e):
            with jlock:
                jf.write(json.dumps(e, ensure_ascii=False) + "\n")
                jf.flush()
        counts, errors = Counter(), []
        ids_for = defaultdict(list)                       # target -> asset ids to add
        placed = defaultdict(dict)                        # container dir -> {basename: target}
        libs_to_scan = set()
        move_after = []                                   # (fid, reason folder)
        try:
            places = [o for o in ops if o["op"] == "place"]
            J.update(phase="Placing files in album folders", done=0, total=len(places))
            for k, o in enumerate(places, 1):
                f = self.by_id[o["fid"]]
                try:
                    res = self.place(f["path"], o["dir"], mode == "move")
                    if isinstance(res, str):
                        errors.append(f"{f['rel']}: {res}")
                    else:
                        log_entry(dict(res, k="place", fid=f["id"], target=o["target"]))
                        counts["placed"] += 1
                        if o["target"]:
                            cdir = self.paths.container(os.path.dirname(res["dst"]))
                            placed[cdir][os.path.basename(res["dst"])] = o["target"]
                        if o.get("lib"):
                            libs_to_scan.add(o["lib"])
                        if mode == "copy":
                            self.state["done"][f["id"]] = imp_id
                except OSError as e:
                    errors.append(f"{f['rel']}: {e}")
                J.update(done=k)
            ups = [o for o in ops if o["op"] == "upload"]
            J.update(phase="Uploading to Immich", done=0, total=len(ups))
            for k, o in enumerate(ups, 1):
                f = self.by_id[o["fid"]]
                try:
                    scs = sidecars_of(f["path"])
                    aid, created = self.api.upload(f["path"], scs[0] if scs else None, f["sha1"] or sha1_file(f["path"]))
                    log_entry({"k": "upload", "fid": f["id"], "asset": aid, "created": created, "target": o["target"]})
                    counts["uploaded"] += 1
                    if o["target"]:
                        ids_for[o["target"]].append(aid)
                    move_after.append((f, "done"))
                except (ApiError, OSError) as e:
                    errors.append(f"{f['rel']}: upload failed: {getattr(e, 'msg', e)}")
                J.update(done=k)
            for o in ops:
                if o["op"] == "existing":
                    ids_for[o["target"]].append(o["asset"])
                    move_after.append((self.by_id[o["fid"]], "done"))
                    counts["existing"] += 1
                elif o["op"] == "keep":
                    move_after.append((self.by_id[o["fid"]], "done"))
                    counts["existing"] += 1
                elif o["op"] == "discard":
                    move_after.append((self.by_id[o["fid"]], "discarded"))
                    counts["discarded"] += 1
            J.update(phase="Adding to albums", done=0, total=0)
            album_ids = {}
            waiting_new = {t for d in placed.values() for t in d.values() if t.startswith("n:")}
            for target, ids in ids_for.items():
                if target.startswith("n:") and target in waiting_new:
                    continue                              # created once its folder photos are scanned
                self.add_to_album(target, ids, album_ids, log_entry, record)
            J.update(phase="Tidying the inbox", done=0, total=len(move_after))
            for k, (f, sub) in enumerate(move_after, 1):
                if mode == "move":
                    dst_dir = os.path.join(self.work, sub, os.path.dirname(f["rel"]))
                    try:
                        res = self.place(f["path"], dst_dir, True, dedupe=False)
                        if isinstance(res, dict):
                            log_entry(dict(res, k="move", fid=f["id"]))
                    except OSError as e:
                        errors.append(f"{f['rel']}: {e}")
                else:
                    self.state["done"][f["id"]] = imp_id
                J.update(done=k)
            pending = {cdir: d for cdir, d in placed.items()}
            if pending:
                record["pending"] = {"dirs": pending, "ids": {t: ids for t, ids in ids_for.items()
                                                              if t in waiting_new}, "libs": sorted(libs_to_scan)}
                record.update(counts=dict(counts), errors=errors[:200], status="waiting")
                with self.lock:                           # if stopped while waiting, Finish still works
                    self.save_state()
                self.finish_import(record, log_entry, first=True)
        finally:
            jf.close()
            record["counts"] = dict(counts)
            record["errors"] = errors[:200]
            record["status"] = "waiting" if record.get("pending") else "done"
            with self.lock:
                self.save_state()
        self.rescan_quietly()
        J.update(phase="Done", message=self.import_message(record))

    def import_message(self, rec):
        c = rec.get("counts", {})
        bits = [f"{c[k]} {w}" for k, w in (("placed", "put in album folders"), ("uploaded", "uploaded"),
                                           ("existing", "already in Immich"), ("discarded", "discarded")) if c.get(k)]
        msg = ", ".join(bits) or "nothing changed"
        if rec.get("pending"):
            n = sum(len(d) for d in rec["pending"]["dirs"].values())
            msg += f". {n} photos in album folders wait for Immich to scan them: press Finish once it has."
        if rec.get("errors"):
            msg += f". {len(rec['errors'])} problems (see the import history)."
        return msg

    def add_to_album(self, target, ids, album_ids, log_entry, record):
        ids = list(dict.fromkeys(ids))
        if not ids:
            return
        if target.startswith("a:"):
            ok = self.api.album_change("PUT", target[2:], ids)
            log_entry({"k": "album-add", "album": target[2:], "ids": ok})
            name = self.album_by_id.get(target[2:], {}).get("name", "")
        else:
            key = target[2:]
            na = self.state["new_albums"].get(key, {})
            aid = album_ids.get(target) or next((a["id"] for a in record.get("created", []) if a["key"] == key), None)
            if aid:
                ok = self.api.album_change("PUT", aid, ids)
                log_entry({"k": "album-add", "album": aid, "ids": ok})
            else:
                res = self.api.call("POST", "/albums", {"albumName": na.get("name") or "New album", "assetIds": ids})
                aid = res["id"]
                log_entry({"k": "album-create", "album": aid, "name": na.get("name"), "ids": ids})
                record.setdefault("created", []).append({"key": key, "id": aid, "name": na.get("name")})
            album_ids[target] = aid
            name = na.get("name", "")
        if name and name not in record["albums"]:
            record["albums"].append(name)

    def finish_import(self, record, log_entry, first=False):
        J = self.job
        pend = record["pending"]
        if first and pend["libs"]:
            J.update(phase="Asking Immich to scan the library", done=0, total=0)
            for lib in pend["libs"]:
                try:
                    self.api.call("POST", f"/libraries/{lib}/scan")
                except ApiError as e:
                    record["errors"].append(f"library scan: {e.msg}")
        total = sum(len(d) for d in pend["dirs"].values())
        wait = (900 if pend["libs"] else 60) if first else 120
        deadline = time.time() + wait
        found_ids = defaultdict(list)
        J.update(phase="Waiting for Immich to see the new files", done=0, total=total, resumable=True)
        while True:
            for cdir in list(pend["dirs"]):
                want = pend["dirs"][cdir]
                for x in self.api.search_all({"originalPath": cdir + "/"}):
                    if os.path.dirname(x.get("originalPath") or "") == cdir:
                        target = want.pop(os.path.basename(x["originalPath"]), None)
                        if target:
                            found_ids[target].append(x["id"])
                if not want:
                    del pend["dirs"][cdir]
            left = sum(len(d) for d in pend["dirs"].values())
            J.update(done=total - left)
            if not left or time.time() > deadline:
                break
            time.sleep(4)
        J.update(phase="Adding to albums", resumable=False)
        album_ids = {}
        for target in set(found_ids) | set(pend["ids"]):
            ids = pend["ids"].pop(target, []) + found_ids.get(target, [])
            waiting = any(t == target for d in pend["dirs"].values() for t in d.values())
            if target.startswith("n:") and waiting:
                pend["ids"][target] = ids                 # wait until all of a new album's photos are found
                continue
            self.add_to_album(target, ids, album_ids, log_entry, record)
        if not pend["dirs"]:
            record.pop("pending", None)
        with self.lock:
            self.save_state()

    def run_finish(self, imp_id):
        rec = next((r for r in self.state["imports"] if r["id"] == imp_id), None)
        if not rec or not rec.get("pending"):
            raise RuntimeError("Nothing is waiting in that import")
        jpath = os.path.join(self.work, "imports", imp_id + ".jsonl")
        with open(jpath, "a", encoding="utf-8", errors="surrogateescape") as jf:
            def log_entry(e):
                jf.write(json.dumps(e, ensure_ascii=False) + "\n")
                jf.flush()
            self.finish_import(rec, log_entry)
        rec["status"] = "waiting" if rec.get("pending") else "done"
        self.save_state()
        self.job.update(phase="Done", message=self.import_message(rec))

    def run_undo(self, imp_id):
        J = self.job
        rec = next((r for r in self.state["imports"] if r["id"] == imp_id), None)
        if not rec:
            raise RuntimeError("No such import")
        jpath = os.path.join(self.work, "imports", imp_id + ".jsonl")
        entries = []
        with open(jpath, encoding="utf-8", errors="surrogateescape") as fh:
            for x in fh:
                try:
                    entries.append(json.loads(x))
                except ValueError:                        # half-written line of a stopped import
                    pass
        J.update(phase="Undoing the import", done=0, total=len(entries))
        trash, kept, n = [], [], Counter()
        for k, e in enumerate(reversed(entries), 1):
            J.update(done=k)
            try:
                if e["k"] == "album-add" and e["ids"]:
                    self.api.album_change("DELETE", e["album"], e["ids"])
                    n["album"] += 1
                elif e["k"] == "album-create":
                    self.api.call("DELETE", f"/albums/{e['album']}")
                    n["created"] += 1
                elif e["k"] == "upload" and e.get("created"):
                    trash.append(e["asset"])
                elif e["k"] in ("place", "move"):
                    if self.unplace(e):
                        n["files"] += 1
                    else:
                        kept.append(e["dst"])
            except ApiError as err:
                rec.setdefault("errors", []).append(f"undo: {err.msg}")
        if trash:
            self.api.call("DELETE", "/assets", {"ids": trash, "force": False})
        for fid, i in list(self.state["done"].items()):
            if i == imp_id:
                del self.state["done"][fid]
        rec["status"] = "undone"
        rec.pop("pending", None)
        self.save_state()
        msg = f"Undone: {n['files']} files back in the inbox, {len(trash)} uploads moved to Immich's trash"
        if n["created"]:
            msg += f", {n['created']} new albums deleted"
        if kept:
            msg += f". {len(kept)} files were changed since and left where they are"
        self.rescan_quietly()
        J.update(phase="Done", message=msg + ".")

    def rescan_quietly(self):
        try:
            self.scan()
        except Exception as e:
            log(f"rescan: {e}")

    # ── file moves
    def place(self, src, folder, move, dedupe=True):
        made = None
        if not os.path.isdir(folder):
            made = folder
            while not os.path.exists(os.path.dirname(made)):
                made = os.path.dirname(made)
            os.makedirs(folder)
        size = os.path.getsize(src)
        if dedupe:
            for q in os.listdir(folder):
                p = os.path.join(folder, q)
                if os.path.isfile(p) and os.path.getsize(p) == size and sha1_file(p) == sha1_file(src):
                    return f"an identical file is already there: {p}"
        scs = sidecars_of(src)
        stem_xmp = any(os.path.basename(x).lower() == os.path.splitext(os.path.basename(src))[0].lower() + ".xmp"
                       for x in scs)
        names = {n.lower() for n in os.listdir(folder)}
        dst = os.path.join(folder, free_name(os.path.basename(src), names, stem_xmp))
        how = "move" if move else "copy"
        pairs = [(src, dst, how)]
        for sc in scs:
            if os.path.basename(sc).lower() == os.path.basename(src).lower() + ".xmp":
                pairs.append((sc, dst + ".xmp", how))
            else:                                         # IMG.xmp may belong to IMG.CR2 too: copy it
                pairs.append((sc, os.path.splitext(dst)[0] + ".xmp", "copy"))
        for a, b, h in pairs:
            (shutil.move if h == "move" else shutil.copy2)(a, b)
        return {"files": pairs, "size": size, "dst": dst, "made": made}

    def unplace(self, e):
        src, dst, _ = e["files"][0]
        if not os.path.isfile(dst) or os.path.getsize(dst) != e["size"]:
            return False
        for a, b, how in e["files"]:
            if not os.path.exists(b):
                continue
            if how == "move" and not os.path.exists(a):
                os.makedirs(os.path.dirname(a), exist_ok=True)
                shutil.move(b, a)
            else:
                os.remove(b)
        d = os.path.dirname(dst)
        while e.get("made"):
            try:
                os.rmdir(d)
            except OSError:
                break
            if d == e["made"]:
                break
            d = os.path.dirname(d)
        return True


# ───────────────────────────────────────────────────────────────── web server
class Handler(BaseHTTPRequestHandler):
    server_version = f"ImmichInbox/{VERSION}"
    protocol_version = "HTTP/1.1"
    app = None

    def log_message(self, fmt, *args):
        if self.app.args.verbose:
            log(fmt % args)

    # ── helpers
    def token_ok(self, header=False):
        tok = self.app.state["token"]
        if header:
            return hmac.compare_digest(self.headers.get("X-Inbox-Token", ""), tok)
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == "inbox" and hmac.compare_digest(v, tok):
                return True
        return False

    def send(self, code, body=b"", ctype="text/plain; charset=utf-8", headers=None):
        if isinstance(body, str):
            body = body.encode()
        gz = len(body) > 2048 and "gzip" in (self.headers.get("Accept-Encoding") or "") and \
            (ctype.startswith("application/json") or ctype.startswith("text/"))
        if gz:
            body = gzip.compress(body, 5)
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if gz:
            self.send_header("Content-Encoding", "gzip")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_json(self, obj, code=200):
        body = obj if isinstance(obj, bytes) else json.dumps(obj, ensure_ascii=False).encode("utf-8", "surrogateescape")
        self.send(code, body, "application/json; charset=utf-8", {"Cache-Control": "no-store"})

    def send_file(self, path, ctype, cache=True):
        size = os.path.getsize(path)
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        if rng:
            m = re.match(r"bytes=(\d*)-(\d*)$", rng.strip())
            if m:
                if m.group(1):
                    start = int(m.group(1))
                    end = int(m.group(2)) if m.group(2) else size - 1
                elif m.group(2):
                    start = max(0, size - int(m.group(2)))
                end = min(end, size - 1)
            if start > end:
                self.send(416, headers={"Content-Range": f"bytes */{size}"})
                return
        self.send_response(206 if rng else 200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        if rng:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Cache-Control", "private, max-age=604800" if cache else "no-store")
        self.end_headers()
        if self.command == "HEAD":
            return
        with open(path, "rb") as fh:
            fh.seek(start)
            left = end - start + 1
            while left > 0:
                block = fh.read(min(1 << 20, left))
                if not block:
                    break
                self.wfile.write(block)
                left -= len(block)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    # ── routes
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        try:
            self.route_get()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_POST(self):
        try:
            self.route_post()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def route_get(self):
        app = self.app
        url = urllib.parse.urlsplit(self.path)
        q = urllib.parse.parse_qs(url.query)
        path = url.path
        if path == "/healthz":                            # for Docker's health check: no key, no details
            self.send(200, "ok", "text/plain; charset=utf-8")
            return
        if path == "/" and q.get("t"):
            if hmac.compare_digest(q["t"][0], app.state["token"]):
                self.send(302, headers={"Location": "/", "Set-Cookie": f"inbox={app.state['token']}; Path=/; "
                                        "HttpOnly; SameSite=Strict; Max-Age=2592000"})
            else:
                self.send(403, "This link is not valid any more: use the one Immich Inbox printed when it started.")
            return
        if not self.token_ok():
            self.send(403, "Open the link Immich Inbox printed when it started (it contains a key).")
            return
        if path in ("/", "/index.html"):
            with open(os.path.join(WEB, "index.html"), encoding="utf-8") as fh:
                page = fh.read().replace("__TOKEN__", app.state["token"]).replace("__VERSION__", VERSION)
            self.send(200, page, "text/html; charset=utf-8", {"Cache-Control": "no-store"})
            return
        if path in ("/app.js", "/app.css", "/favicon.svg"):
            ctype = {"js": "text/javascript", "css": "text/css", "svg": "image/svg+xml"}[path.rsplit(".", 1)[1]]
            self.send_file(os.path.join(WEB, path[1:]), ctype + "; charset=utf-8", cache=False)
            return
        if path == "/api/model":
            if not app.ready:
                self.send_json({"loading": True})
            else:
                self.send_json(app.model())
            return
        if path == "/api/status":
            st = app.job.snapshot()
            st["prefetch"] = app.prefetch_state
            self.send_json(st)
            return
        if path == "/api/plan":
            p = app.plan()
            p.pop("ops")
            self.send_json(p)
            return
        if path == "/api/import-log":
            imp = (q.get("id") or [""])[0]
            rec = next((r for r in app.state["imports"] if r["id"] == imp), None)
            self.send_json(rec or {})
            return
        m = re.match(r"^/(t|p|f)/([0-9a-f]{12})$", path)
        if m:
            f = app.by_id.get(m.group(2))
            if not f:
                self.send(404, "gone")
                return
            kind = m.group(1)
            if kind == "f":
                ctype = mimetypes.guess_type(f["path"])[0] or "application/octet-stream"
                if f["ext"] == ".mov":
                    ctype = "video/mp4"                   # lets Chrome/Firefox play H.264 .mov files
                self.send_file(f["path"], ctype)
                return
            p = app.thumbs.get(f, "s" if kind == "t" else "l")
            if p:
                self.send_file(p, "image/jpeg")
            elif f["ext"] in BROWSER_IMG:
                self.send_file(f["path"], mimetypes.guess_type(f["path"])[0] or "image/jpeg")
            else:
                self.send(404, "no preview")
            return
        m = re.match(r"^/i/([0-9a-f-]{36})$", path)
        if m and app.api:
            try:
                data, ctype = app.api.raw(f"/assets/{m.group(1)}/thumbnail?size=preview")
                self.send(200, data, ctype, {"Cache-Control": "private, max-age=3600"})
            except ApiError as e:
                self.send(502, e.msg)
            return
        self.send(404, "not found")

    def route_post(self):
        app = self.app
        if not (self.token_ok() and self.token_ok(header=True)):
            self.send_json({"error": "not allowed"}, 403)
            return
        path = urllib.parse.urlsplit(self.path).path
        try:
            b = self.body()
            if path == "/api/decide":
                app.decide([str(x) for x in b.get("ids", [])], b.get("d"))
                self.send_json({"ok": True})
            elif path == "/api/new-album":
                self.send_json({"ok": True, "key": app.new_album(b)})
            elif path == "/api/delete-new-album":
                app.delete_new_album(b.get("key"))
                self.send_json({"ok": True})
            elif path == "/api/settings":
                app.set_settings(b)
                self.send_json({"ok": True})
            elif path in ("/api/import", "/api/finish", "/api/undo", "/api/rescan"):
                if path == "/api/import":
                    mode = b.get("mode") if b.get("mode") in ("move", "copy") else app.settings()["mode"]
                    started = app.job.start("import", lambda: app.run_import(mode))
                elif path == "/api/finish":
                    started = app.job.start("finish", lambda: app.run_finish(b.get("id")))
                elif path == "/api/undo":
                    started = app.job.start("undo", lambda: app.run_undo(b.get("id")))
                else:
                    started = app.job.start("scan", app.scan)
                self.send_json({"ok": started} if started else {"error": "Something else is still running"},
                               200 if started else 409)
            else:
                self.send_json({"error": "not found"}, 404)
        except ValueError as e:
            self.send_json({"error": str(e)}, 400)


def env(name, default=None):
    v = os.environ.get(name, "").strip()
    return v if v else default


def env_flag(name):
    return env(name, "").lower() in ("1", "true", "yes", "on")


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Every option can also be set with the environment variable in brackets (handy in Docker).")
    ap.add_argument("folder", nargs="?", default=env("INBOX_FOLDER"), help="folder with the new photos [INBOX_FOLDER]")
    ap.add_argument("--url", default=env("IMMICH_URL"), help="Immich address [IMMICH_URL]")
    ap.add_argument("--key", default=env("IMMICH_API_KEY"), help="Immich API key [IMMICH_API_KEY]")
    ap.add_argument("--port", type=int, default=int(env("INBOX_PORT", "8770")), help="[INBOX_PORT] default 8770")
    ap.add_argument("--host", default=env("INBOX_HOST", "0.0.0.0"),
                    help="address to listen on: default all, 127.0.0.1 = this machine only [INBOX_HOST]")
    ap.add_argument("--library", default=env("INBOX_LIBRARY"),
                    help="external library folder where new album folders are made, default detected [INBOX_LIBRARY]")
    ap.add_argument("--raw-dir", default=env("INBOX_RAW_DIR"),
                    help="put RAW files of folder albums in <library>/<RAW_DIR>/<album folder> [INBOX_RAW_DIR]")
    ap.add_argument("--map", action="append", default=[m for m in env("INBOX_MAP", "").split(";") if m.strip()],
                    metavar="CONTAINER=HOST",
                    help="where Immich's paths are on this machine, if different; repeatable [INBOX_MAP, separated by ;]")
    ap.add_argument("--workdir", default=env("INBOX_WORKDIR"),
                    help="where decisions, thumbnails and undo records go, default FOLDER.inbox [INBOX_WORKDIR]")
    ap.add_argument("--token", default=env("INBOX_TOKEN"),
                    help="fixed access key for the page, default random and kept between runs [INBOX_TOKEN]")
    ap.add_argument("--public-url", default=env("INBOX_PUBLIC_URL"),
                    help="address people open, used for the printed link, e.g. http://nas:8770 [INBOX_PUBLIC_URL]")
    ap.add_argument("--insecure", action="store_true", default=env_flag("INBOX_INSECURE"),
                    help="accept a self-signed HTTPS certificate from Immich [INBOX_INSECURE=1]")
    ap.add_argument("--verbose", action="store_true", default=env_flag("INBOX_VERBOSE"), help="[INBOX_VERBOSE=1]")
    args = ap.parse_args()
    in_container = env_flag("INBOX_IN_CONTAINER")
    if not args.folder:
        ap.error("say which folder holds the new photos" +
                 (" (set INBOX_FOLDER)" if in_container else ": python3 immich_inbox.py /path/to/new-photos"))
    if not shutil.which("exiftool"):
        sys.exit("exiftool is needed: apt install libimage-exiftool-perl  (macOS: brew install exiftool)")
    if not os.path.exists(os.path.join(WEB, "index.html")):
        sys.exit(f"The web folder is missing next to the script ({WEB}).")
    app = App(args)
    Handler.app = app
    try:
        server = ThreadingHTTPServer((args.host, args.port), Handler)
    except OSError as e:
        sys.exit(f"Cannot listen on port {args.port}: {e.strerror}. Try --port {args.port + 1}.")
    server.daemon_threads = True
    tok = app.state["token"]
    print(f"\nImmich Inbox {VERSION}: {app.root}")
    if not HAVE_PIL:
        print("  (Pillow is not installed: thumbnails will be slow or missing. pip install pillow)")
    if args.public_url:
        print(f"\n  Open  {args.public_url.rstrip('/')}/?t={tok}")
    elif in_container:
        print(f"\n  Open  http://<this server>:<published port>/?t={tok}")
        print("        (set INBOX_PUBLIC_URL, e.g. http://nas:8770, to have the whole link printed here)")
    else:
        host = socket.gethostname() if args.host in ("0.0.0.0", "::") else args.host
        print(f"\n  Open  http://{host}:{args.port}/?t={tok}")
        if args.host in ("0.0.0.0", "::"):
            print(f"   or   http://127.0.0.1:{args.port}/?t={tok}  (on this machine)")
    print("\n  Decisions are saved as you go: stop " + ("the container" if in_container else "with Ctrl-C") +
          " and start again to carry on.\n", flush=True)

    def stop(signum, frame):                              # docker stop sends SIGTERM
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, stop)
    app.job.start("scan", app.scan)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        st = app.job.snapshot()
        if st["running"] and st["kind"] in ("import", "undo", "finish") and not st.get("resumable"):
            print(f"\nWaiting up to a minute for the {st['kind']} to finish ({st['phase']})…", flush=True)
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            for _ in range(120):
                if not app.job.snapshot()["running"]:
                    break
                time.sleep(0.5)
        print("\nStopped. Your decisions are saved.", flush=True)


if __name__ == "__main__":
    main()
