"""End-to-end test: fixtures -> mock Immich -> immich_inbox.py -> decisions -> import -> undo.

    python3 tests/test_inbox.py          (needs exiftool, ffmpeg and Pillow; no network)
"""
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TOKEN = "test-token"
procs = []


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def http(url, body=None, method=None):
    req = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(), method=method,
                                 headers={"Cookie": f"inbox={TOKEN}", "X-Inbox-Token": TOKEN, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read()
        return json.loads(data) if data else None


class World:
    def __init__(self, tmp, noadmin=False, extra=(), env_only=False):
        self.tmp = tmp
        subprocess.run([sys.executable, os.path.join(HERE, "make_fixtures.py"), tmp], check=True, capture_output=True)
        self.mport, self.iport = free_port(), free_port()
        env = dict(os.environ, MOCK_PORT=str(self.mport), MOCK_NOADMIN="1" if noadmin else "", MOCK_SCAN_DELAY="0.5")
        procs.append(subprocess.Popen([sys.executable, os.path.join(HERE, "mock_immich.py"), tmp], env=env,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        self.wait(f"http://127.0.0.1:{self.mport}/mock/state")
        self.env = dict(os.environ, IMMICH_URL=f"http://127.0.0.1:{self.mport}", IMMICH_API_KEY="k")
        if env_only:                                      # the way the Docker image is configured
            self.env.update(INBOX_FOLDER=os.path.join(tmp, "new"), INBOX_PORT=str(self.iport), INBOX_HOST="127.0.0.1",
                            INBOX_TOKEN=TOKEN, INBOX_MAP=f"/photos={tmp}/ext", INBOX_RAW_DIR="RAW",
                            INBOX_IN_CONTAINER="1", INBOX_PUBLIC_URL="http://nas:8770/")
            self.cmd = [sys.executable, os.path.join(ROOT, "immich_inbox.py"), *extra]
        else:
            self.cmd = [sys.executable, os.path.join(ROOT, "immich_inbox.py"), os.path.join(tmp, "new"),
                        "--port", str(self.iport), "--host", "127.0.0.1", "--token", TOKEN,
                        "--map", f"/photos={tmp}/ext", "--raw-dir", "RAW", *extra]
        self.start()

    def start(self):
        self.log = os.path.join(self.tmp, f"inbox-{len(procs)}.log")
        self.proc = subprocess.Popen(self.cmd, env=self.env, stdout=open(self.log, "w"), stderr=subprocess.STDOUT)
        procs.append(self.proc)
        self.wait_job()
        self.load()

    @staticmethod
    def wait(url):
        for _ in range(100):
            try:
                return urllib.request.urlopen(url, timeout=5).read()
            except OSError:
                time.sleep(0.2)
        raise RuntimeError(f"{url} never answered")

    def api(self, path, body=None):
        return http(f"http://127.0.0.1:{self.iport}{path}", body)

    def mock(self, path="/mock/state"):
        return json.loads(urllib.request.urlopen(f"http://127.0.0.1:{self.mport}{path}").read())

    def wait_job(self):
        for _ in range(600):
            try:
                st = self.api("/api/status")
                if not st["running"] and st["kind"]:
                    if st["error"]:
                        raise AssertionError("job failed: " + st["error"])
                    return st
            except OSError:
                pass
            time.sleep(0.2)
        raise RuntimeError("job never finished")

    def load(self):
        self.m = self.api("/api/model")
        self.by_name = {f["n"]: f for f in self.m["files"]}
        self.album = {a["n"]: a["id"] for a in self.m["albums"]}

    def ids(self, *names):
        return [self.by_name[n]["i"] for n in names]

    def files(self, sub):
        base = os.path.join(self.tmp, sub)
        return sorted(os.path.relpath(os.path.join(dp, f), base) for dp, dn, fn in os.walk(base) for f in fn)


def check(cond, what):
    print(("  ok   " if cond else "  FAIL ") + what)
    if not cond:
        raise SystemExit(1)


def scenario_full(tmp):
    print("scenario 1: suggestions, import (move), undo")
    w = World(tmp)
    f, a = w.by_name, w.album
    check(f["IMG_0203.JPG"]["sg"]["a"] == a["Paris trip 2005"] and f["IMG_0203.JPG"]["sg"]["ok"], "Paris photo -> Paris trip 2005, confirmed")
    check(f["DSC_1001.JPG"]["sg"]["a"] == a["Party 2005"], "party photo -> Party 2005")
    check(f["sony_01.JPG"]["sg"] is None or not f["sony_01.JPG"]["sg"].get("a"), "other camera -> no suggestion")
    check(f["IMG_3002.JPG"]["ts"] == "sidecar" and f["IMG_3002.JPG"]["sg"]["a"] == a["Sea holiday 2006"], "sidecar date used")
    check(f["100_0001.JPG"]["sg"] is None, "photos of a day without album -> none")
    dups = {n: x["dup"]["k"] for n, x in f.items() if x["dup"]}
    check(dups == {"IMG_0201 (1).JPG": "same", "IMG_0400.JPG": "version", "DSC_1004.JPG": "immich",
                   "DSC_1005.JPG": "immich", "DSC_1006.JPG": "trashed", "100_0002_small.JPG": "copy"}, f"duplicates found: {dups}")
    check(w.m["convention"]["template"] == "{year}_{name_}" and w.m["convention"]["album_year"], "folder naming detected")
    check(any(g["place"] == "Paris, France" for g in w.m["groups"]), "place names from Immich")

    before_new, before_ext, before_mock = w.files("new"), w.files("ext"), w.mock()
    d = lambda names, dec: w.api("/api/decide", {"ids": w.ids(*names), "d": dec})
    d(["IMG_0200.JPG", "IMG_0201.JPG", "IMG_0202.JPG", "IMG_0203.JPG", "IMG_0204.JPG", "IMG_0205.JPG", "IMG_0299.CR2",
       "IMG_0400.JPG"], {"a": "album", "id": a["Paris trip 2005"]})
    d(["DSC_1001.JPG", "DSC_1002.JPG", "DSC_1003.JPG", "DSC_1004.JPG", "DSC_1005.JPG", "MVI_1007.MOV"], {"a": "album", "id": a["Party 2005"]})
    d(["DSCN2001.JPG", "IMG_3002.JPG"], {"a": "album", "id": a["Sea holiday 2006"]})
    d(["IMG_3001.JPG"], {"a": "album", "id": a["Hike 2006"]})
    d(["IMG_0201 (1).JPG", "DSC_1006.JPG", "sony_01.JPG", "100_0002_small.JPG"], {"a": "discard"})
    d(["scan_001.jpg", "scan_002.jpg", "scan_003.jpg"], {"a": "later"})
    key = w.api("/api/new-album", {"name": "Прыжки Волосово 11.09.2005", "folder": "2005_Прыжки_Волосово_11.09.2005", "dest": "folder"})["key"]
    d(["100_0001.JPG", "100_0002.JPG", "100_0003.JPG", "100_0004.JPG", "100_0005.JPG"], {"a": "new", "id": key})
    plan = w.api("/api/plan")
    check(plan["summary"] == {"place": 15, "upload": 5, "existing": 2, "discard": 4} and plan["later"] == 3, f"plan {plan['summary']}")

    w.api("/api/import", {"mode": "move"})
    st = w.wait_job()
    check("15 put in album folders, 5 uploaded, 2 already in Immich, 4 discarded" in st["message"], st["message"])
    s = w.mock()
    check(w.files("new") == ["scans/scan_001.jpg", "scans/scan_002.jpg", "scans/scan_003.jpg"], "only 'later' files left in the inbox")
    check("2006_Sea_holiday/IMG_3002.JPG.xmp" in w.files("ext"), "sidecar moved with its photo")
    check("RAW/2005_Paris_trip/IMG_0299.CR2" in w.files("ext"), "RAW file in RAW/<album folder>")
    check(s["albums"]["Paris trip 2005"] == sorted(before_mock["albums"]["Paris trip 2005"] + [
        "IMG_0200.JPG", "IMG_0201.JPG", "IMG_0202.JPG", "IMG_0203.JPG", "IMG_0204.JPG", "IMG_0205.JPG", "IMG_0400.JPG"]),
        "folder album got its photos after the library scan (RAW kept out)")
    check(s["albums"]["Party 2005"] == sorted(before_mock["albums"]["Party 2005"] + [
        "DSC_1001.JPG", "DSC_1002.JPG", "DSC_1003.JPG", "MVI_1007.MOV", "loose.jpg"]), "uploads and an existing photo added to Party 2005")
    check(s["albums"].get("Прыжки Волосово 11.09.2005") == ["100_0001.JPG", "100_0002.JPG", "100_0003.JPG", "100_0004.JPG", "100_0005.JPG"],
          "new album created from its new folder")
    check(sorted(w.files("new.inbox/discarded")) == sorted(["Paris 2005/IMG_0201 (1).JPG", "party/DSC_1006.JPG", "party/sony_01.JPG",
                                                           "Прыжки Волосово 11.09.2005/100_0002_small.JPG"]), "discards kept in the work folder")
    w.load()
    check(len(w.m["files"]) == 3, "the page now shows the 3 files left")

    imp = w.m["imports"][-1]["id"]
    w.api("/api/undo", {"id": imp})
    st = w.wait_job()
    s = w.mock()
    check(w.files("new") == before_new, "undo: inbox exactly as before")
    check(w.files("ext") == before_ext, "undo: library folders exactly as before (new folders removed)")
    check({k: v for k, v in s["albums"].items()} == before_mock["albums"], "undo: every album as before (party1.jpg stays in Party 2005)")
    check(all(u.endswith("(trashed)") for u in s["uploads"] if u.split(" ")[0] in
              ("DSC_1001.JPG", "DSC_1002.JPG", "DSC_1003.JPG", "MVI_1007.MOV", "IMG_3001.JPG")), "undo: uploads in Immich's trash")
    w.load()
    check(len(w.m["files"]) == 29 and len(w.m["decisions"]) == 29, "undo: all files back, decisions kept")


def scenario_noadmin_copy(tmp):
    print("scenario 2: key without admin rights, copy mode, Finish after a manual scan")
    w = World(tmp, noadmin=True)
    a = w.album
    check(not w.m["caps"]["scan"], "no library access detected")
    check(w.m["albums"] and any(x["f"] == "2005_Paris_trip" for x in w.m["albums"]), "folder albums still recognised (single folder)")
    w.api("/api/decide", {"ids": w.ids("IMG_0203.JPG", "IMG_0204.JPG"), "d": {"a": "album", "id": a["Paris trip 2005"]}})
    w.api("/api/decide", {"ids": w.ids("IMG_3001.JPG"), "d": {"a": "album", "id": a["Hike 2006"]}})
    before_new = w.files("new")
    w.api("/api/import", {"mode": "copy"})
    st = w.wait_job()
    check("wait for Immich" in st["message"], "import waits for a scan: " + st["message"])
    check(w.files("new") == before_new, "copy mode: inbox untouched")
    check("Hike 2006" in w.mock()["albums"] and "IMG_3001.JPG" in w.mock()["albums"]["Hike 2006"], "upload added at once")
    w.mock("/mock/scan")
    w.api("/api/finish", {"id": w.api("/api/model")["imports"][-1]["id"]})
    st = w.wait_job()
    alb = w.mock()["albums"]["Paris trip 2005"]
    check("IMG_0203.JPG" in alb and "IMG_0204.JPG" in alb, "Finish added the scanned photos to the album")
    w.load()
    check("IMG_0203.JPG" not in w.by_name and len(w.m["files"]) == 26, "imported files hidden from the page in copy mode")


def scenario_container(tmp):
    print("scenario 3: settings from the environment, docker stop, an import cut short")
    w = World(tmp, noadmin=True, env_only=True)
    a = w.album
    check(open(w.log).read().count("Open  http://nas:8770/?t=" + TOKEN) == 1, "the whole link is printed from INBOX_PUBLIC_URL")
    check(urllib.request.urlopen(f"http://127.0.0.1:{w.iport}/healthz").read() == b"ok", "health check answers without the key")
    check(len(w.m["files"]) == 29 and w.m["settings"]["raw_dir"] == "RAW" and any(x["f"] == "2005_Paris_trip" for x in w.m["albums"]),
          "folder, map and raw dir taken from the environment")
    w.api("/api/decide", {"ids": w.ids("IMG_0203.JPG", "IMG_0204.JPG"), "d": {"a": "album", "id": a["Paris trip 2005"]}})
    w.api("/api/import", {"mode": "move"})
    for _ in range(100):                                  # until it waits for Immich to scan the library
        st = w.api("/api/status")
        if st.get("resumable"):
            break
        time.sleep(0.1)
    check(st.get("resumable"), "import is waiting for the library scan")
    t0 = time.time()
    w.proc.send_signal(signal.SIGTERM)                    # what docker stop does
    code = w.proc.wait(timeout=30)
    check(code == 0 and time.time() - t0 < 5 and "Stopped. Your decisions are saved." in open(w.log).read(),
          f"SIGTERM stops it at once while it only waits for Immich (exit {code}, {time.time() - t0:.1f}s)")
    w.start()
    imp = w.m["imports"][-1]
    check(imp["status"] == "waiting" and imp["waiting"] and imp["counts"].get("placed") == 2,
          f"after a restart the import still waits, with Finish: {imp['status']} {imp['counts']}")
    w.mock("/mock/scan")
    w.api("/api/finish", {"id": imp["id"]})
    w.wait_job()
    alb = w.mock()["albums"]["Paris trip 2005"]
    check("IMG_0203.JPG" in alb and "IMG_0204.JPG" in alb, "Finish after the restart added the photos")

    # an import killed in the middle: state says running, the journal ends with half a line
    w.proc.send_signal(signal.SIGTERM)
    w.proc.wait(timeout=30)
    state_path = os.path.join(tmp, "new.inbox", "state.json")
    state = json.load(open(state_path))
    rec = state["imports"][-1]
    jpath = os.path.join(tmp, "new.inbox", "imports", rec["id"] + ".jsonl")
    with open(jpath, "a") as fh:
        fh.write('{"k": "upload", "fid": "x", "ass')
    rec["status"], rec["counts"] = "running", {}
    rec.pop("pending", None)
    json.dump(state, open(state_path, "w"))
    w.start()
    imp = w.m["imports"][-1]
    check(imp["status"] == "stopped" and imp["counts"].get("placed") == 2 and "stopped before" in imp["errors"][0],
          f"an import cut short is marked stopped, counted from its journal: {imp['counts']}")
    w.api("/api/undo", {"id": imp["id"]})
    w.wait_job()
    w.load()
    alb = w.mock()["albums"]["Paris trip 2005"]
    check("IMG_0203.JPG" in w.by_name and "IMG_0203.JPG" not in alb and w.m["imports"][-1]["status"] == "undone",
          "and it can be undone (files back, out of the album)")


if __name__ == "__main__":
    try:
        with tempfile.TemporaryDirectory() as t1:
            scenario_full(t1)
        for p in procs:
            p.terminate()
        procs.clear()
        with tempfile.TemporaryDirectory() as t2:
            scenario_noadmin_copy(t2)
        for p in procs:
            p.terminate()
        procs.clear()
        with tempfile.TemporaryDirectory() as t3:
            scenario_container(t3)
        print("all good")
    finally:
        for p in procs:
            p.terminate()
