"""Builds a test world for immich_inbox.py: an external library, some uploads, and an inbox of new photos.

    python3 tests/make_fixtures.py DIR

DIR/ext      external library (container path /photos), album folders named like "2005_Paris_trip"
DIR/new      the inbox: photos to sort, covering every case the tool handles
DIR/spec.json  what tests/mock_immich.py should load
"""
import json
import os
import random
import shutil
import subprocess
import sys

from PIL import Image, ImageDraw

R = os.path.abspath(sys.argv[1])
EXT, NEW, UP = f"{R}/ext", f"{R}/new", f"{R}/seed_uploads"
CANON, NIKON, SONY = ("Canon", "Canon PowerShot A80"), ("NIKON CORPORATION", "NIKON D70"), ("SONY", "DSC-W1")
PARIS, LYON, ALPS, VOLOSOVO = (48.853, 2.349), (45.764, 4.835), (45.92, 6.87), (59.57, 30.12)
rnd = random.Random(7)
TAGS = []                                           # (path, exiftool args) written in one exiftool run at the end


def picture(path, size=(800, 600), seed=None):
    r = random.Random(seed if seed is not None else rnd.random())
    w, h = size
    im = Image.new("RGB", size)
    d = ImageDraw.Draw(im)
    top, bottom = [r.randint(40, 200) for _ in range(3)], [r.randint(120, 255) for _ in range(3)]
    for y in range(h):
        k = y / h
        d.line([(0, y), (w, y)], fill=tuple(int(top[i] * (1 - k) + bottom[i] * k) for i in range(3)))
    d.ellipse([r.randint(0, w - 120), r.randint(20, h // 3), 0, 0] if False else
              (lambda x, y, s: [x, y, x + s, y + s])(r.randint(40, w - 160), r.randint(20, h // 3), r.randint(50, 110)),
              fill=(255, r.randint(200, 250), r.randint(120, 200)))
    for layer in range(3):
        base = int(h * (0.55 + 0.13 * layer))
        pts = [(0, h)] + [(x, base - r.randint(0, int(h * 0.18))) for x in range(0, w + 80, 80)] + [(w, h)]
        c = r.randint(30, 110)
        d.polygon(pts, fill=(c // 2, c + 20 * layer, c // 2 + 10))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    im.save(path, "JPEG", quality=85)


def jpg(path, t=None, cam=None, gps=None, size=(800, 600), seed=None):
    real = path[:-4] + ".tmp.jpg" if path.upper().endswith(".CR2") else path
    picture(real, size, seed)
    args = []
    if t:
        args.append(f"-DateTimeOriginal={t}")
    if cam:
        args += [f"-Make={cam[0]}", f"-Model={cam[1]}"]
    if gps:
        args += [f"-GPSLatitude={abs(gps[0])}", f"-GPSLatitudeRef={'N' if gps[0] >= 0 else 'S'}",
                 f"-GPSLongitude={abs(gps[1])}", f"-GPSLongitudeRef={'E' if gps[1] >= 0 else 'W'}"]
    if args:
        TAGS.append((real, args, path))
    elif real != path:
        os.replace(real, path)
    return path


def xmp(path, t):
    with open(path, "w") as fh:
        fh.write('<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
                 '<rdf:Description rdf:about="" xmlns:exif="http://ns.adobe.com/exif/1.0/">'
                 f'<exif:DateTimeOriginal>{t}</exif:DateTimeOriginal></rdf:Description></rdf:RDF></x:xmpmeta>')


def write_tags():
    for real, args, final in TAGS:
        subprocess.run(["exiftool", "-q", "-overwrite_original", *args, real], check=True)
        if real != final:
            os.replace(real, final)
    TAGS.clear()


spec = {"container_root": "/photos", "host_root": EXT,
        "albums": ["Paris trip 2005", "Sea holiday 2006", "Party 2005", "Best of 2005", "Hike 2006", "Rotate 90"],
        "external_albums": [], "uploads": []}
# folder albums named like the user's library: 2005_Paris_trip <-> "Paris trip 2005"
for i, t in enumerate(["2005:10:07 10:00:00", "2005:10:08 09:00:00", "2005:10:08 18:00:00", "2005:10:09 18:00:00"]):
    jpg(f"{EXT}/2005_Paris_trip/IMG_010{i}.JPG", t, CANON, PARIS)
    spec["external_albums"].append({"path": f"/photos/2005_Paris_trip/IMG_010{i}.JPG", "albums": ["Paris trip 2005"]})
spec["external_albums"][0]["albums"].append("Best of 2005")
for i, t in enumerate(["2006:07:01 12:00:00", "2006:07:02 09:00:00", "2006:07:03 18:00:00"]):
    jpg(f"{EXT}/2006_Sea_holiday/DSC_000{i}.JPG", t, NIKON)
    spec["external_albums"].append({"path": f"/photos/2006_Sea_holiday/DSC_000{i}.JPG", "albums": ["Sea holiday 2006"]})
jpg(f"{EXT}/misc/p1.jpg", "2005:10:08 20:00:00", NIKON, LYON)
spec["external_albums"].append({"path": "/photos/misc/p1.jpg", "albums": ["Party 2005"]})
jpg(f"{EXT}/misc/b2.jpg", "2005:12:25 10:00:00", CANON, PARIS)
spec["external_albums"].append({"path": "/photos/misc/b2.jpg", "albums": ["Best of 2005"]})
jpg(f"{EXT}/misc/IMG_0400.JPG", "2005:10:08 19:00:00", CANON, PARIS, size=(400, 300), seed=400)    # a Lightroom-ish export
spec["uploads"] += [
    {"file": jpg(f"{UP}/party1.jpg", "2005:10:08 22:00:00", NIKON, LYON, seed=11), "albums": ["Party 2005"]},
    {"file": jpg(f"{UP}/party2.jpg", "2005:10:08 23:30:00", NIKON, LYON), "albums": ["Party 2005"]},
    {"file": jpg(f"{UP}/loose.jpg", "2005:10:08 22:20:00", NIKON, LYON, seed=12), "albums": []},
    {"file": jpg(f"{UP}/gone.jpg", "2005:10:08 22:25:00", NIKON, LYON, seed=13), "albums": [], "trashed": True},
    {"file": jpg(f"{UP}/hike1.jpg", "2006:07:02 11:00:00", CANON, ALPS), "albums": ["Hike 2006"]},
    {"file": jpg(f"{UP}/hike2.jpg", "2006:07:02 16:00:00", CANON, ALPS), "albums": ["Hike 2006"]},
]
write_tags()
json.dump(spec, open(f"{R}/spec.json", "w"), indent=1)

# ── the inbox
P = f"{NEW}/Paris 2005"
for i, h in enumerate(["10:30", "11:15", "12:40", "15:05", "16:20", "17:45"]):
    jpg(f"{P}/IMG_02{i:02d}.JPG", f"2005:10:08 {h}:00", CANON, PARIS)                # -> Paris trip 2005, folder
jpg(f"{P}/IMG_0299.CR2", "2005:10:08 12:41:00", CANON, PARIS)                        # RAW -> RAW/2005_Paris_trip
jpg(f"{P}/IMG_0400.JPG", "2005:10:08 19:00:00", CANON, PARIS, seed=400)             # bigger version of an external photo
write_tags()
shutil.copy2(f"{P}/IMG_0201.JPG", f"{P}/IMG_0201 (1).JPG")                           # identical copy in the inbox
Q = f"{NEW}/party"
jpg(f"{Q}/DSC_1001.JPG", "2005:10:08 21:00:00", NIKON, LYON)                         # -> Party 2005, upload
jpg(f"{Q}/DSC_1002.JPG", "2005:10:08 21:40:00", NIKON, LYON)
jpg(f"{Q}/DSC_1003.JPG", "2005:10:08 22:50:00", NIKON)
jpg(f"{Q}/sony_01.JPG", "2005:10:08 22:10:00", SONY)                                 # other camera: a doubt
write_tags()
shutil.copy2(f"{UP}/party1.jpg", f"{Q}/DSC_1004.JPG")                                # already in the album
shutil.copy2(f"{UP}/loose.jpg", f"{Q}/DSC_1005.JPG")                                 # in Immich, not in the album
shutil.copy2(f"{UP}/gone.jpg", f"{Q}/DSC_1006.JPG")                                  # deleted in Immich
subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=duration=2:size=320x240:rate=10",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-metadata", "creation_time=2005-10-08T21:20:00Z", "-y",
                f"{Q}/MVI_1007.MOV"], check=True)
V = f"{NEW}/Прыжки Волосово 11.09.2005"
for i in range(5):
    jpg(f"{V}/100_{i + 1:04d}.JPG", f"2005:09:11 {11 + i}:{10 * i:02d}:00", SONY, VOLOSOVO)   # no album: a new one
write_tags()
im = Image.open(f"{V}/100_0002.JPG")
im.resize((400, 300)).save(f"{V}/100_0002_small.JPG", "JPEG", quality=80)            # smaller copy, same EXIF
subprocess.run(["exiftool", "-q", "-overwrite_original", "-tagsfromfile", f"{V}/100_0002.JPG", "-all:all",
                f"{V}/100_0002_small.JPG"], check=True)
S = f"{NEW}/2006/07"
jpg(f"{S}/DSCN2001.JPG", "2006:07:02 12:00:00", NIKON)                               # -> Sea holiday 2006
jpg(f"{S}/IMG_3001.JPG", "2006:07:02 13:00:00", CANON, ALPS)                         # -> Hike 2006 (upload)
jpg(f"{S}/IMG_3002.JPG", "2000:01:01 00:00:00", NIKON)                               # sidecar date -> Sea holiday
write_tags()
xmp(f"{S}/IMG_3002.JPG.xmp", "2006-07-03T09:00:00")
for i in range(3):
    jpg(f"{NEW}/scans/scan_{i + 1:03d}.jpg", size=(600, 800))                        # no date at all
write_tags()
print("fixtures in", R)
