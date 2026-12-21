"""A small stand-in for the Immich API, for testing immich_inbox.py without a real server.

It keeps real files: an external library folder (scanned on request, like Immich's
library scan) and a folder of "uploaded" files.  Metadata comes from exiftool.

    python3 tests/mock_immich.py STATE_DIR      (STATE_DIR/spec.json from make_fixtures.py)

Env: MOCK_PORT (default 8767), MOCK_HOST (default 127.0.0.1), MOCK_NOADMIN=1 (no library endpoints), MOCK_SCAN_DELAY (seconds, 1.5)
"""
import email
import email.policy
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import threading
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATE = sys.argv[1]
SPEC = json.load(open(os.path.join(STATE, "spec.json")))
PORT = int(os.environ.get("MOCK_PORT", "8767"))
NOADMIN = os.environ.get("MOCK_NOADMIN") == "1"
SCAN_DELAY = float(os.environ.get("MOCK_SCAN_DELAY", "1.5"))
C_ROOT, H_ROOT = SPEC["container_root"], SPEC["host_root"]
UPLOAD_DIR = os.path.join(STATE, "uploaded")
os.makedirs(UPLOAD_DIR, exist_ok=True)
lock = threading.RLock()
ASSETS, ALBUMS, CALLS = {}, {}, []
LIB_ID = "11111111-1111-4111-8111-111111111111"
ME = "22222222-2222-4222-8222-222222222222"
PLACES = [((48.853, 2.349), "Paris", "France"), ((45.764, 4.835), "Lyon", "France"), ((45.92, 6.87), "Chamonix", "France"),
          ((59.57, 30.12), "Volosovo", "Russia")]


def geo(lat, lon):
    if lat is None or lon is None:
        return None, None
    best = min(PLACES, key=lambda p: math.hypot(p[0][0] - lat, p[0][1] - lon))
    return (best[1], best[2]) if math.hypot(best[0][0] - lat, best[0][1] - lon) < 1 else (None, None)


def exif(path, sidecar=None):
    r = json.loads(subprocess.run(["exiftool", "-j", "-q", "-q", "-DateTimeOriginal", "-CreateDate", "-Make", "-Model",
                                   "-GPSLatitude#", "-GPSLongitude#", "-ImageSize#", path], capture_output=True).stdout or b"[{}]")[0]
    if sidecar:
        s = json.loads(subprocess.run(["exiftool", "-j", "-q", "-q", "-DateTimeOriginal", sidecar], capture_output=True).stdout or b"[{}]")[0]
        if s.get("DateTimeOriginal"):
            r["DateTimeOriginal"] = s["DateTimeOriginal"]
    d = r.get("DateTimeOriginal") or r.get("CreateDate")
    local = None
    if d and not str(d).startswith("0000"):
        local = re.sub(r"^(\d{4}):(\d\d):(\d\d) (\d\d:\d\d:\d\d).*", r"\1-\2-\3T\4.000Z", str(d))
    w = h = None
    m = re.match(r"^(\d+)[ x](\d+)$", str(r.get("ImageSize") or ""))
    if m:
        w, h = int(m.group(1)), int(m.group(2))
    city, country = geo(r.get("GPSLatitude"), r.get("GPSLongitude"))
    return local, {"make": r.get("Make"), "model": r.get("Model"), "latitude": r.get("GPSLatitude"),
                   "longitude": r.get("GPSLongitude"), "fileSizeInByte": os.path.getsize(path),
                   "exifImageWidth": w, "exifImageHeight": h, "city": city, "country": country}


def add_asset(original_path, host_file, library, sidecar=None):
    local, ex = exif(host_file, sidecar)
    a = {"id": str(uuid.uuid4()), "originalPath": original_path, "originalFileName": os.path.basename(original_path),
         "libraryId": LIB_ID if library else None,
         "type": "VIDEO" if host_file.lower().endswith((".mov", ".mp4")) else "IMAGE",
         "localDateTime": local or "2026-01-01T00:00:00.000Z", "isTrashed": False, "visibility": "timeline",
         "exifInfo": ex, "_host": host_file,
         "_sha1": hashlib.sha1(open(host_file, "rb").read()).hexdigest() if not library
         else hashlib.sha1(f"path:{original_path}".encode()).hexdigest()}      # Immich: path-based for external
    ASSETS[a["id"]] = a
    return a


def scan():
    with lock:
        known = {a["originalPath"] for a in ASSETS.values() if a["libraryId"]}
        n = 0
        for dp, dn, fn in os.walk(H_ROOT):
            for f in sorted(fn):
                if f.lower().endswith(".xmp"):
                    continue
                host = os.path.join(dp, f)
                cpath = C_ROOT + host[len(H_ROOT):]
                if cpath not in known:
                    add_asset(cpath, host, True, host + ".xmp" if os.path.exists(host + ".xmp") else None)
                    n += 1
        for a in ASSETS.values():                     # files gone from disk: offline, then trashed
            if a["libraryId"] and not os.path.exists(a["_host"]):
                a["isTrashed"] = True
        return n


scan()
for name in SPEC["albums"]:
    ALBUMS[name] = {"id": str(uuid.uuid5(uuid.NAMESPACE_DNS, name)), "albumName": name, "ids": []}
by_path = {a["originalPath"]: a for a in ASSETS.values()}
for e in SPEC["external_albums"]:
    for name in e["albums"]:
        ALBUMS[name]["ids"].append(by_path[e["path"]]["id"])
for u in SPEC["uploads"]:
    a = add_asset("/data/library/admin/" + os.path.basename(u["file"]), u["file"], False)
    a["isTrashed"] = u.get("trashed", False)
    for name in u.get("albums", []):
        ALBUMS[name]["ids"].append(a["id"])


def view(a, with_exif):
    out = {k: v for k, v in a.items() if not k.startswith("_")}
    if not with_exif:
        out.pop("exifInfo")
    return out


def album_view(al):
    return {"id": al["id"], "albumName": al["albumName"], "assetCount": len(al["ids"]),
            "albumUsers": [{"role": "owner", "user": {"id": ME, "name": "Me"}}]}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, obj=None, raw=None, ctype="application/json"):
        body = raw if raw is not None else (b"" if obj is None else json.dumps(obj).encode())
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def any(self, method):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        if self.path == "/mock/scan":
            return self.send(200, {"imported": scan()})
        if self.path == "/mock/state":
            with lock:
                return self.send(200, {
                    "albums": {al["albumName"]: sorted(os.path.basename(ASSETS[i]["originalPath"]) for i in al["ids"])
                               for al in ALBUMS.values()},
                    "uploads": sorted(a["originalFileName"] + (" (trashed)" if a["isTrashed"] else "")
                                      for a in ASSETS.values() if not a["libraryId"]),
                    "external": sorted(a["originalPath"] + (" (trashed)" if a["isTrashed"] else "")
                                       for a in ASSETS.values() if a["libraryId"]),
                    "calls": CALLS})
        if self.headers.get("x-api-key") != "k":
            return self.send(401, {"message": "Invalid API key"})
        with lock:
            CALLS.append(f"{method} {self.path.split('?')[0]}")
        return self.route(method, raw)

    def route(self, method, raw):
        url = urllib.parse.urlsplit(self.path)
        p, q = url.path, urllib.parse.parse_qs(url.query)
        if p == "/api/server/version":
            return self.send(200, {"major": 3, "minor": 4, "patch": 3})
        if p == "/api/users/me":
            return self.send(200, {"id": ME, "name": "Me"})
        if p == "/api/libraries" and method == "GET":
            return self.send(403, {"message": "Forbidden"}) if NOADMIN else \
                self.send(200, [{"id": LIB_ID, "name": "Photos", "importPaths": [C_ROOT]}])
        m = re.fullmatch(r"/api/libraries/([^/]+)/scan", p)
        if m and method == "POST":
            if NOADMIN:
                return self.send(403, {"message": "Forbidden"})
            threading.Timer(SCAN_DELAY, scan).start()
            return self.send(204)
        if p == "/api/map/reverse-geocode":
            city, country = geo(float(q["lat"][0]), float(q["lon"][0]))
            return self.send(200, [{"city": city, "state": None, "country": country}] if city else [])
        with lock:
            if p == "/api/albums" and method == "GET":
                return self.send(200, [album_view(al) for al in ALBUMS.values()])
            if p == "/api/albums" and method == "POST":
                b = json.loads(raw)
                if b["albumName"] in ALBUMS:
                    b["albumName"] += " (2)"
                al = {"id": str(uuid.uuid4()), "albumName": b["albumName"], "ids": [i for i in b.get("assetIds", []) if i in ASSETS]}
                ALBUMS[al["albumName"]] = al
                return self.send(201, album_view(al))
            m = re.fullmatch(r"/api/albums/([^/]+)", p)
            if m and method == "DELETE":
                name = next((k for k, al in ALBUMS.items() if al["id"] == m.group(1)), None)
                if not name:
                    return self.send(400, {"message": "Album not found"})
                del ALBUMS[name]
                return self.send(204)
            m = re.fullmatch(r"/api/albums/([^/]+)/assets", p)
            if m:
                al = next((a for a in ALBUMS.values() if a["id"] == m.group(1)), None)
                if not al:
                    return self.send(400, {"message": "Album not found"})
                res = []
                for i in json.loads(raw)["ids"]:
                    if method == "PUT":
                        ok = i not in al["ids"] and i in ASSETS
                        if ok:
                            al["ids"].append(i)
                        res.append({"id": i, "success": ok, **({} if ok else {"error": "duplicate" if i in al["ids"] else "not_found"})})
                    else:
                        ok = i in al["ids"]
                        if ok:
                            al["ids"].remove(i)
                        res.append({"id": i, "success": ok, **({} if ok else {"error": "not_found"})})
                return self.send(200, res)
            if p == "/api/search/metadata":
                b = json.loads(raw)
                items = [a for a in ASSETS.values() if not a["isTrashed"] and a["visibility"] == b.get("visibility", "timeline")]
                if b.get("albumIds"):
                    ids = set(next(al["ids"] for al in ALBUMS.values() if al["id"] == b["albumIds"][0]))
                    items = [a for a in items if a["id"] in ids]
                if b.get("originalFileName"):
                    items = [a for a in items if b["originalFileName"].lower() in a["originalFileName"].lower()]
                if b.get("originalPath"):
                    items = [a for a in items if b["originalPath"].lower() in a["originalPath"].lower()]
                if b.get("takenAfter"):
                    items = [a for a in items if a["localDateTime"] >= b["takenAfter"][:19]]
                if b.get("takenBefore"):
                    items = [a for a in items if a["localDateTime"] <= b["takenBefore"][:19]]
                size, page = min(b.get("size", 250), 3), b.get("page", 1)          # tiny pages: exercise paging
                chunk = items[(page - 1) * size: page * size]
                return self.send(200, {"assets": {"items": [view(a, b.get("withExif")) for a in chunk], "total": len(items),
                                                  "count": len(chunk), "nextPage": str(page + 1) if page * size < len(items) else None}})
            if p == "/api/assets/bulk-upload-check":
                res = []
                for it in json.loads(raw)["assets"]:
                    hit = next((a for a in ASSETS.values() if a["_sha1"] == it["checksum"]), None)
                    res.append({"id": it["id"], "action": "reject", "reason": "duplicate", "assetId": hit["id"],
                                "isTrashed": hit["isTrashed"]} if hit else {"id": it["id"], "action": "accept"})
                return self.send(200, {"results": res})
            m = re.fullmatch(r"/api/assets/([^/]+)/thumbnail", p)
            if m:
                a = ASSETS.get(m.group(1))
                if not a:
                    return self.send(404, {"message": "not found"})
                return self.send(200, raw=open(a["_host"], "rb").read(), ctype="image/jpeg")
            if p == "/api/assets" and method == "POST":
                msg = email.message_from_bytes(b"Content-Type: " + self.headers["Content-Type"].encode() + b"\r\n\r\n" + raw,
                                               policy=email.policy.default)
                fields, files = {}, {}
                for part in msg.iter_parts():
                    name = part.get_param("name", header="content-disposition")
                    if part.get_filename():
                        files[name] = (part.get_filename(), part.get_payload(decode=True))
                    else:
                        fields[name] = part.get_content().strip()
                for req in ("fileCreatedAt", "fileModifiedAt"):
                    if req not in fields:
                        return self.send(400, {"message": f"{req} missing"})
                fname, data = files["assetData"]
                h = hashlib.sha1(data).hexdigest()
                if self.headers.get("x-immich-checksum") and self.headers["x-immich-checksum"] != h:
                    return self.send(400, {"message": "checksum mismatch"})
                dup = next((a for a in ASSETS.values() if a["_sha1"] == h and not a["libraryId"]), None)
                if dup:
                    return self.send(200, {"id": dup["id"], "status": "duplicate"})
                d = os.path.join(UPLOAD_DIR, str(uuid.uuid4()))
                os.makedirs(d)
                host = os.path.join(d, fname)
                open(host, "wb").write(data)
                sc = None
                if "sidecarData" in files:
                    sc = host + ".xmp"
                    open(sc, "wb").write(files["sidecarData"][1])
                a = add_asset("/data/library/admin/" + fname, host, False, sc)
                return self.send(201, {"id": a["id"], "status": "created"})
            if p == "/api/assets" and method == "DELETE":
                for i in json.loads(raw)["ids"]:
                    ASSETS[i]["isTrashed"] = True
                return self.send(204)
        return self.send(404, {"message": f"Cannot {method} {p}"})

    def do_GET(self):
        self.any("GET")

    def do_POST(self):
        self.any("POST")

    def do_PUT(self):
        self.any("PUT")

    def do_DELETE(self):
        self.any("DELETE")


print(f"mock Immich on http://127.0.0.1:{PORT}", flush=True)
ThreadingHTTPServer((os.environ.get("MOCK_HOST", "127.0.0.1"), PORT), H).serve_forever()
