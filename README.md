# Immich Inbox

Sort a folder of new photos into [Immich](https://immich.app), in your browser.

Point it at a folder of photos you haven't imported yet: an old hard drive, a phone dump, a
relative's USB stick. It works out which of your Immich albums each photo belongs to, spots the
ones Immich already has, and opens a page where you go through them group by group: accept the
suggestion, pick another album, start a new one, or discard. Nothing changes until you press
**Import**, and every import can be undone.

![The inbox: groups of photos with album suggestions](docs/main.png)

## What it does

- **Suggests an album for every photo.** A photo fits an album when its capture date falls
  within the album's period (first to last photo, plus a few hours). The camera model and GPS
  position confirm the match or cast doubt on it: a photo from a camera nobody used in that
  album, taken 400 km away, is flagged rather than filed.
- **Groups photos into events**, so one click files a whole afternoon. Groups carry the date,
  camera, place name (from Immich's own geocoding) and the folder the files came from.
- **Finds duplicates** before you import them:
  - files Immich already has (by checksum, or by name, size and capture time for external
    libraries);
  - identical files inside the inbox;
  - smaller copies of a photo (same moment, same camera, fewer pixels);
  - other versions of a photo already in Immich, such as Lightroom exports;
  - files you deleted in Immich.

  When you file a group, redundant copies are discarded automatically. The photo viewer shows the
  copy Immich has next to yours.
- **Knows external libraries.** If an album's photos all live in one folder of an external
  library, new photos are moved into that folder (RAW files optionally into `RAW/<folder>`), Immich
  is asked to scan the library, and the photos are added to the album once they appear. Other
  albums get their photos uploaded. Photos Immich already has are just added to the album.
- **Creates new albums** either as new folders in your external library, named the way your
  library already names its folders (it detects patterns like `2005_Paris_trip` ↔ “Paris trip
  2005”), or as uploaded albums.
- **Keeps everything reversible.** Discarded files are moved to a work folder, not deleted.
  Decisions are saved as you go, so you can stop and continue later. Undo puts files back, sends
  uploads to Immich's trash and deletes the albums an import created.

| Album picker | Photo viewer | Import preview |
|---|---|---|
| ![](docs/picker.png) | ![](docs/viewer.png) | ![](docs/import.png) |

## Quick start with Docker

A ready-made image for amd64 and arm64, with exiftool, ffmpeg, Pillow and pillow-heif inside, is
published as `ghcr.io/senkin/immich-inbox`. On the Immich server you only need two files:

```bash
mkdir immich-inbox && cd immich-inbox
curl -fsSLO https://raw.githubusercontent.com/senkin/immich-inbox/main/docker-compose.yml
curl -fsSL -o .env https://raw.githubusercontent.com/senkin/immich-inbox/main/.env.example
nano .env                         # API key, folders, your user id
docker compose up -d
docker compose logs inbox         # shows the link to open
```

What goes in `.env`:

| | |
|---|---|
| `IMMICH_API_KEY` | An API key (see [permissions](#api-key-permissions)) |
| `PHOTOS_ROOT` | A folder holding both your external library and the new photos, e.g. `/mnt/photos`. It is mounted at the same path inside the container, so paths match the server's. |
| `INBOX_FOLDER` | The new photos, inside `PHOTOS_ROOT` |
| `PUID`, `PGID` | Owner of your photos (`stat -c '%u:%g' /path/to/library`): files are moved and written as this user |
| `INBOX_PUBLIC_URL` | The address you open, e.g. `http://nas:8770`, so the whole link is printed |
| `INBOX_RAW_DIR`, `INBOX_MAP`, … | The [options](#options) below, as environment variables |

The container joins Immich's Docker network (`immich_default`) and talks to it as
`http://immich_server:2283`, so this works even when Immich is published on `127.0.0.1` only.
If your Immich network has another name, set `IMMICH_NETWORK`; if Immich is not in Docker, see
the note at the end of `docker-compose.yml`.

To go through another folder, change `INBOX_FOLDER` and run `docker compose up -d` again. Stop it
with `docker compose down`; decisions, thumbnails and undo records stay in `FOLDER.inbox` next to
the folder.

To update: `docker compose pull && docker compose up -d`. The `latest` tag follows the main branch;
to stay on one version, replace `:latest` in `docker-compose.yml` with a version such as `:0.1.0`
(all versions are listed on the [package page](https://github.com/senkin/immich-inbox/pkgs/container/immich-inbox)).

To build the image yourself instead, for example to change the code: clone the repository,
uncomment `build: .` in `docker-compose.yml` and run `docker compose up -d --build`.

Without compose:

```bash
docker run --rm -p 8770:8770 --user 1000:1000 --network immich_default \
  -e IMMICH_URL=http://immich_server:2283 -e IMMICH_API_KEY=... -e INBOX_PUBLIC_URL=http://nas:8770 \
  -v /mnt/photos:/mnt/photos ghcr.io/senkin/immich-inbox /mnt/photos/new
```

## Quick start without Docker

You need Python 3.8 or newer and [exiftool](https://exiftool.org). Pillow is strongly recommended
for thumbnails, pillow-heif for HEIC files, and ffmpeg for video thumbnails.

```bash
# Debian/Ubuntu: sudo apt install libimage-exiftool-perl ffmpeg      macOS: brew install exiftool ffmpeg
python3 -m venv ~/.venvs/immich-inbox
~/.venvs/immich-inbox/bin/pip install pillow pillow-heif

export IMMICH_URL=http://127.0.0.1:2283
export IMMICH_API_KEY=...            # Immich: Account Settings → API Keys
~/.venvs/immich-inbox/bin/python immich_inbox.py /path/to/new-photos
```

It prints a link such as `http://nas:8770/?t=…`. Open it in a browser on any machine that can
reach this one. The first run reads every file once (EXIF and a checksum); later runs start in
seconds.

Run it on the machine that holds your external library (usually the Immich server), so it can
move files into the library's folders. Uploads work from anywhere.

## Using the page

Each group shows a suggestion. The fastest path through a big inbox:

1. **Accept confirmed suggestions** (top bar): every photo whose camera or place matches its
   suggested album is filed in one click.
2. **Skip duplicates** (top bar): everything Immich already has, or has a better copy of.
3. Go through what is left with the keyboard: `J`/`K` to move between groups, `A` to accept,
   `O` for another album, `N` for a new album, `X` to discard, `L` for later.
4. Press **Import**, check the preview, and confirm.

Click photos to select them (Shift-click for a range) and decide for just those. Double-click
opens the viewer, where a decision moves you on to the next photo. `Z` undoes the last decision,
`?` lists every shortcut. The **To do** view hides what you have decided; **Decided** shows it
again.

Photos you mark **Later** stay in the inbox. With the default **Move** import, the inbox
folder ends up holding only what you still have to sort. **Copy** leaves the folder untouched and
just hides imported files from the page.

## Options

Each option can also be set with an environment variable, which is how the Docker image is set up.

| Option | Variable | |
|---|---|---|
| `FOLDER` | `INBOX_FOLDER` | The folder with the new photos |
| `--url`, `--key` | `IMMICH_URL`, `IMMICH_API_KEY` | Immich address and API key |
| `--port 8770`, `--host 0.0.0.0` | `INBOX_PORT`, `INBOX_HOST` | Where the page is served. `--host 127.0.0.1` keeps it to this machine. |
| `--public-url URL` | `INBOX_PUBLIC_URL` | The address people open, for the printed link (useful behind Docker or a proxy) |
| `--library DIR` | `INBOX_LIBRARY` | External library folder for new album folders (default: detected from your folder albums) |
| `--raw-dir RAW` | `INBOX_RAW_DIR` | Put RAW files of folder albums in `<library>/RAW/<album folder>` |
| `--map IMMICH=HERE` | `INBOX_MAP` (several separated by `;`) | When Immich sees the library under another path, e.g. `--map /mnt/photos=/volume1/photos` |
| `--workdir DIR` | `INBOX_WORKDIR` | Where decisions, thumbnails, discards and undo records go (default: `FOLDER.inbox` next to the folder) |
| `--token KEY` | `INBOX_TOKEN` | A fixed access key for the page (default: random, kept between runs) |
| `--insecure` | `INBOX_INSECURE=1` | Accept a self-signed HTTPS certificate from Immich |

Matching settings (hours around an album, camera and place check, distances, which albums to
ignore, folder naming) are in **Settings** on the page.

### API key permissions

The simplest is a key with all permissions. A narrower key needs:

`asset.read`, `asset.upload`, `asset.view`, `asset.delete` (undo), `album.read`, `album.create`,
`album.delete` (undo), `albumAsset.create`, `albumAsset.delete` (undo), `user.read`, `map.search`
(place names), and, from an admin account, `library.read` and `library.update` so the tool can
start library scans. Without the admin permissions, files moved into folder albums wait until you
scan the library in Immich, and then **Finish** in the History panel adds them to their albums.

## Files it writes

Everything goes in the work folder (`FOLDER.inbox/` by default):

| | |
|---|---|
| `state.json` | your decisions, new albums, settings and the import history |
| `cache.json` | EXIF data and checksums, so later runs start fast |
| `thumbs/` | thumbnails, safe to delete |
| `discarded/` | discarded files (Move mode), in their original subfolders. Delete when you are happy. |
| `done/` | files that were uploaded or were already in Immich (Move mode). Delete when you are happy. |
| `imports/` | one journal per import, used by Undo |

## Good to know

- **Dates come first.** Suggestions rely on capture dates, the same ones Immich uses (an `.xmp`
  sidecar's date wins over the file's). Fix wrong camera clocks before sorting, for example with
  `exiftool "-AllDates+=0:0:1 0" folder`. Files without any date are grouped by folder and can
  still be filed by hand.
- **Videos** are matched like photos, but many cameras store video times in UTC, so they can sit a
  few hours off. Widen the hours around albums in Settings if videos miss their album.
- **Folder-album tools.** If you made your albums from folders with a tool such as
  `immich-folder-album-creator`, Immich Inbox creates the albums for new folders itself. Running
  that tool again is harmless as long as it derives the same album name from the folder name. The
  new-album dialog shows both names before anything is created.
- **Security.** The page is protected by the key in the link, and the server only ever serves files
  from the inbox and its work folder. Anyone who has the link and can reach the port can see your
  inbox, so keep it on your LAN or VPN.
- Albums shared with you as a viewer are not offered, since you can't add photos to them.

## Development

No dependencies beyond the standard library at run time. The page is plain HTML, CSS and JavaScript
with no build step.

```bash
python3 tests/test_inbox.py      # end-to-end test against a mock Immich (needs exiftool, ffmpeg, Pillow)
```

`tests/mock_immich.py` is a small stand-in for the Immich API that keeps real files and simulates
library scans. `tests/make_fixtures.py` builds a library and an inbox covering every case the tool
handles. Run both by hand to try the page without touching a real server:

```bash
python3 tests/make_fixtures.py /tmp/world
python3 tests/mock_immich.py /tmp/world &
IMMICH_URL=http://127.0.0.1:8767 IMMICH_API_KEY=k python3 immich_inbox.py /tmp/world/new --map /photos=/tmp/world/ext
```

### Docker image

`docker build -t immich-inbox .` builds it locally. The workflow in `.github/workflows/docker.yml`
runs the tests on every push and pull request, then publishes the image for amd64 and arm64:
`latest` from `main`, and `0.1.0` / `0.1` from tags like `v0.1.0`
(`git tag v0.1.0 && git push origin v0.1.0`). Changes to documentation alone don't rebuild it.
In a fork, the workflow publishes to `ghcr.io/<your name>/immich-inbox`.

## License

MIT
