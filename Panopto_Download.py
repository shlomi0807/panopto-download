#!/usr/bin/env python3
"""
Panopto Lecture Downloader (highest available quality, all streams)
=====================================================================

What this does
---------------
You paste the URL of a Panopto "Viewer.aspx" lecture page that YOU are
already authorized to view with your own university account. The script:

  1. Opens your installed Chrome / Edge (via Playwright) with a persistent
     profile, so you only have to log in once.
  2. Takes up to 20 lecture URLs and handles them one after another in
     that same browser window. Waits for you to log in (if needed - only
     the first lecture usually needs it) and press Play.
  3. Watches network traffic for every HLS master playlist (master.m3u8)
     and/or direct CloudFront MP4 URL. Panopto sessions often contain
     MORE THAN ONE video stream (e.g. a primary camera feed and a
     separate screen-share feed) - this script detects and downloads
     ALL of them, not just the first one it sees.
  4. For each stream, automatically picks the highest-resolution HLS
     variant (e.g. 1080p).
  5. Downloads every byte-range segment of the underlying fragmented.mp4
     for each stream (Panopto serves one big MP4 file sliced via HTTP
     Range requests, not separate .ts segment files).
  6. Remuxes each stream into a clean, seekable MP4 with ffmpeg.
  7. Saves everything into a folder named after the lecture, with one
     file per stream, in the folder you choose.
  8. Checks free disk space before each download (a video needs about
     twice its own size while it is being converted) and lets you free
     up space and retry, instead of failing half way.

This does NOT bypass DRM or any access control. It simply automates
grabbing the exact same authenticated stream URLs your browser already
requests when you watch the lecture, and reassembles them into files
for offline viewing.

Requirements
------------
    pip install playwright requests

Google Chrome (or Microsoft Edge) must be installed - no separate browser
download is needed. ffmpeg is optional: an installed one is used if found,
otherwise the copy bundled with `pip install imageio-ffmpeg`.

Build a standalone app (keep the console window - the script is interactive):
    pip install pyinstaller imageio-ffmpeg
    pyinstaller --onefile --collect-all playwright --collect-all imageio_ffmpeg panopto_download.py
(See .github/workflows/build.yml to build Windows + macOS automatically.)

Usage
-----
    python panopto_download.py

Then paste up to 20 Panopto lecture URLs (one per line) when prompted.
"""

import errno
import json
import re
import sys
import time
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    print("Playwright is not installed.")
    print("Run:  pip install playwright requests imageio-ffmpeg")
    print("(Linux, or no Chrome/Edge installed: also run  python -m playwright install chromium)")
    sys.exit(1)


# ----------------------------------------------------------------------
# Configuration
# ----------------------------------------------------------------------

NETWORK_WAIT_SECONDS = 300   # max total time to wait for any stream to appear
QUIET_PERIOD_SECONDS = 4     # stop collecting once no new stream URL for this long
MAX_COLLECT_SECONDS = 40     # but never collect for longer than this after first hit
MAX_BATCH_URLS = 20          # most lecture URLs accepted in one batch
SAFETY_MARGIN_BYTES = 500 * 1024 ** 2   # always keep at least this much free on top
LOW_SPACE_WARNING_BYTES = 5 * 1024 ** 3  # warn at startup below this much free space

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
)

# If ffmpeg is not found automatically (common in PyCharm, whose
# terminal/run-configuration PATH can be stale), set the full path to
# ffmpeg.exe here manually, e.g.:
#   FFMPEG_PATH = r"C:\ffmpeg\bin\ffmpeg.exe"
# Leave as None to auto-detect via PATH.
FFMPEG_PATH = None


# ----------------------------------------------------------------------
# Small utilities
# ----------------------------------------------------------------------

def get_desktop_dir() -> Path:
    return Path.home() / "Desktop"


def get_profile_dir() -> Path:
    if sys.platform == "win32":
        import os
        base = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
        d = base / "PanoptoDownloader" / "ChromeProfile"
    else:
        d = Path.home() / ".panopto_downloader_profile"
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_config_path() -> Path:
    if sys.platform == "win32":
        import os
        base = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
        d = base / "PanoptoDownloader"
    else:
        d = Path.home() / ".panopto_downloader"
    d.mkdir(parents=True, exist_ok=True)
    return d / "config.json"


def load_config() -> dict:
    cfg_path = get_config_path()
    if cfg_path.exists():
        try:
            return json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_config(cfg: dict):
    try:
        get_config_path().write_text(json.dumps(cfg), encoding="utf-8")
    except Exception:
        pass  # not critical if this fails


def get_cookie_file() -> Path:
    return get_config_path().parent / "session_cookies.json"


def load_saved_cookies(context):
    """Restore the login session saved by a previous run. Browsers drop
    'session' cookies when they close, so we keep our own copy - this is
    what lets you skip the login next time (until the site's own session
    expires). Delete session_cookies.json to log out."""
    cookie_file = get_cookie_file()
    if not cookie_file.exists():
        return
    try:
        cookies = json.loads(cookie_file.read_text(encoding="utf-8"))
        now = time.time()
        valid = [c for c in cookies if c.get("expires", -1) in (-1, 0) or c["expires"] > now]
        if valid:
            context.add_cookies(valid)
    except Exception:
        pass  # a stale or corrupt file just means you log in again


def save_cookies(context):
    try:
        cookie_file = get_cookie_file()
        cookie_file.write_text(json.dumps(context.cookies()), encoding="utf-8")
        if sys.platform != "win32":
            cookie_file.chmod(0o600)  # only the current user can read it
    except Exception:
        pass


def find_ffmpeg() -> str:
    if FFMPEG_PATH:
        if Path(FFMPEG_PATH).exists():
            return FFMPEG_PATH
        print(f"FFMPEG_PATH is set to '{FFMPEG_PATH}' but that file does not exist.")
        sys.exit(1)

    # 1) An ffmpeg the user already has installed
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        return ffmpeg

    # 2) The ffmpeg binary bundled with the imageio-ffmpeg package
    #    (this is what makes the packaged .exe / app self-contained)
    try:
        import imageio_ffmpeg
        bundled = imageio_ffmpeg.get_ffmpeg_exe()
        if bundled and Path(bundled).exists():
            return bundled
    except Exception:
        pass

    print("ffmpeg was not found.")
    print()
    print("Install it (e.g. `winget install ffmpeg` on Windows, or")
    print("`brew install ffmpeg` on macOS), open a fresh terminal, and try")
    print("again. Or `pip install imageio-ffmpeg`, or set FFMPEG_PATH near")
    print("the top of this script to the full path of ffmpeg.")
    sys.exit(1)


def sanitize_filename(name: str) -> str:
    name = re.sub(r'[\\/:*?"<>|]+', "_", name).strip()
    name = re.sub(r"\s+", " ", name)
    return name[:150] if name else "lecture"


def unique_path(path: Path) -> Path:
    """Return `path`, or `path (1)`, `path (2)`, ... if it already exists."""
    if not path.exists():
        return path
    stem, suffix, parent = path.stem, path.suffix, path.parent
    counter = 1
    while True:
        candidate = parent / f"{stem} ({counter}){suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


# ----------------------------------------------------------------------
# Disk-space protection
# ----------------------------------------------------------------------

class StopBatch(Exception):
    """Raised when the user chooses to quit the whole batch."""


def format_size(n: float) -> str:
    if n >= 1024 ** 3:
        return f"{n / 1024 ** 3:.2f} GB"
    return f"{n / 1024 ** 2:.0f} MB"


def is_disk_full(e: BaseException) -> bool:
    return isinstance(e, OSError) and (
        e.errno == errno.ENOSPC or getattr(e, "winerror", None) in (39, 112)
    )


def remove_quietly(path: Path):
    try:
        if path.exists():
            path.unlink()
    except OSError:
        pass


def report_free_space(path: Path):
    try:
        free = shutil.disk_usage(path).free
    except OSError:
        return
    print(f"Free space on that drive: {format_size(free)}")
    if free < LOW_SPACE_WARNING_BYTES:
        print("  WARNING: very little free space - long lectures may not fit.")


def ensure_free_space(needed, out_dir: Path, name: str) -> bool:
    """Check the destination drive can hold this video BEFORE downloading.

    The video is first downloaded to a temporary file and then converted
    into the final MP4 on the same drive, so about twice its size is
    needed at the peak (plus a safety margin). If there isn't enough room
    the user can free up space and re-check, skip this video, or quit.

    Returns True to go ahead, False to skip this video.
    Raises StopBatch if the user quits. If the size is unknown (needed is
    None) the check is skipped - the disk-full handler still protects us."""
    if not needed:
        return True

    required = 2 * needed + SAFETY_MARGIN_BYTES
    while True:
        try:
            free = shutil.disk_usage(out_dir).free
        except OSError:
            return True  # can't measure - don't block the download
        if free >= required:
            return True

        print(f"\n    NOT ENOUGH DISK SPACE for {name}")
        print(f"      needed : about {format_size(required)} "
              f"(download + converted copy + safety margin)")
        print(f"      free   : {format_size(free)}  on  {out_dir}")
        answer = input(
            "    Free up some space, then press ENTER to check again,\n"
            "    or type S to skip this video, or Q to quit the batch: "
        ).strip().lower()
        if answer.startswith("s"):
            return False
        if answer.startswith("q"):
            raise StopBatch()


def get_remote_size(session, url: str):
    """Best-effort size of a file on the server (None if unknown)."""
    try:
        r = session.head(url, allow_redirects=True, timeout=20)
        n = r.headers.get("Content-Length", "")
        if r.ok and n.isdigit() and int(n) > 0:
            return int(n)
    except Exception:
        pass
    try:
        with session.get(url, headers={"Range": "bytes=0-0"}, stream=True, timeout=20) as r:
            total = r.headers.get("Content-Range", "").rsplit("/", 1)[-1]  # "bytes 0-0/12345"
            if total.isdigit():
                return int(total)
    except Exception:
        pass
    return None


# ----------------------------------------------------------------------
# Step 1: Open the browser, capture ALL stream URLs
# ----------------------------------------------------------------------

def launch_browser(p, profile_dir: Path):
    """Launch a persistent browser context. Prefers the user's installed
    Google Chrome, then Microsoft Edge (always present on Windows 10/11),
    and finally Playwright's bundled Chromium if it happens to be installed.
    This way no separate browser download is needed."""
    options = dict(
        user_data_dir=str(profile_dir),
        headless=False,
        viewport={"width": 1400, "height": 900},
        user_agent=USER_AGENT,
        args=["--autoplay-policy=no-user-gesture-required", "--mute-audio"],
    )

    attempts = [("chrome", "Google Chrome"), ("msedge", "Microsoft Edge"), (None, "Chromium")]
    last_error = None
    for channel, label in attempts:
        try:
            print(f"\nOpening {label}...")
            if channel:
                return p.chromium.launch_persistent_context(channel=channel, **options)
            return p.chromium.launch_persistent_context(**options)
        except Exception as e:
            last_error = e
            print(f"  {label} could not be launched, trying next option...")

    print("\nNo supported browser could be launched.")
    print("Please install Google Chrome and try again.")
    print(f"(Last error: {last_error})")
    sys.exit(1)


# Safety limit: how many times the script may press the login button per
# batch. A wrong saved password would otherwise be retried again and again,
# which could lock your university account.
MAX_AUTO_LOGIN_CLICKS = 2
_auto_login = {"clicks": 0}


def try_auto_login(page, state: dict) -> bool:
    """If the Moodle login form (button id="loginbtn") is on screen AND the
    browser has already auto-filled your saved username + password, press
    the login button for you. The script never types, reads or stores your
    credentials - Chrome's own password manager does the filling.

    Returns True when no further checks are needed for this lecture, and
    False when the login form simply hasn't appeared yet."""
    try:
        button = page.locator("#loginbtn").first
        if page.locator("#loginbtn").count() == 0 or not button.is_visible():
            return False
    except Exception:
        return False

    if _auto_login["clicks"] >= MAX_AUTO_LOGIN_CLICKS:
        print("Login form detected again - please log in manually in the browser window.")
        return True

    filled = False
    try:
        filled = page.locator("#password:-webkit-autofill").count() > 0
    except Exception:
        pass

    if filled:
        _auto_login["clicks"] += 1
        print("Login form detected with saved credentials - logging in automatically...")
        try:
            button.click(timeout=5000)
        except Exception as e:
            print(f"  (could not press the login button: {e})")
        return True

    state["checks"] = state.get("checks", 0) + 1
    if state["checks"] >= 3:
        print("Login form detected, no saved credentials - please log in manually in the browser window.")
        return True
    return False


def capture_streams(page, context, page_url: str):
    """Navigate the already-open browser tab to a Panopto lecture and
    capture every HLS master playlist / variant playlist and direct
    CloudFront MP4 request seen, until things go quiet for a while.

    The browser stays open between lectures, so you only have to log in
    once per batch."""

    captured = {"m3u8": [], "mp4": []}

    def on_request(request):
        url = request.url
        if ".m3u8" in url:
            if url not in captured["m3u8"]:
                captured["m3u8"].append(url)
        elif ".mp4" in url and "cloudfront" in url.lower():
            if url not in captured["mp4"]:
                captured["mp4"].append(url)

    page.on("request", on_request)

    try:
        print("Navigating to the Panopto page...")
        try:
            page.goto(page_url, wait_until="domcontentloaded", timeout=60000)
        except Exception as e:
            print(f"Warning: page.goto reported: {e}")

        print()
        print("If you are asked to log in, do it in the browser window now")
        print("(your login is remembered, so this is usually needed only once).")
        print("If the lecture doesn't start by itself, press PLAY.")
        print(f"Waiting up to {NETWORK_WAIT_SECONDS} seconds for stream(s)...")
        print()

        deadline = time.time() + NETWORK_WAIT_SECONDS
        first_seen_at = None
        quiet_since = None
        last_total = 0
        login_done = False
        login_state = {}
        next_login_check = time.time() + 2

        while time.time() < deadline:
            total = len(captured["m3u8"]) + len(captured["mp4"])

            if total > 0:
                if first_seen_at is None:
                    first_seen_at = time.time()
                    quiet_since = time.time()
                    last_total = total
                    print(f"  detected stream #{total}...")
                elif total != last_total:
                    print(f"  detected stream #{total}...")
                    last_total = total
                    quiet_since = time.time()

                now = time.time()
                if now - quiet_since >= QUIET_PERIOD_SECONDS:
                    break
                if now - first_seen_at >= MAX_COLLECT_SECONDS:
                    break

            # Until streams show up, watch for the login form (checked
            # every ~2 seconds) and press its button if Chrome pre-filled it.
            if not login_done and first_seen_at is None and time.time() >= next_login_check:
                login_done = try_auto_login(page, login_state)
                next_login_check = time.time() + 2

            page.wait_for_timeout(500)

        try:
            title = page.title()
        except Exception:
            title = None

        cookies = context.cookies()

    finally:
        page.remove_listener("request", on_request)
        # Leave the lecture page so the video stops playing/buffering
        # while we download, and the tab is clean for the next lecture.
        try:
            page.goto("about:blank")
        except Exception:
            pass

    return captured, cookies, title


def make_session(cookies, referer: str) -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT, "Referer": referer})
    for c in cookies:
        try:
            session.cookies.set(
                c["name"], c["value"], domain=c.get("domain"), path=c.get("path", "/")
            )
        except Exception:
            pass
    return session


# ----------------------------------------------------------------------
# Grouping: multiple streams -> one group per underlying video
# ----------------------------------------------------------------------

def stream_group_key(url: str) -> str:
    """URLs belonging to the same underlying video (different quality
    variants of the same stream, or the raw fragmented.mp4 requests made
    by the HLS player itself) share the same folder - Panopto/CloudFront
    names it '<id>.hls' or '<id>.screen.hls' (note: a DOT before "hls",
    not a slash). URLs from a different video stream (e.g. screen-share
    vs camera) live under a different such folder."""
    parts = urlparse(url).path.split("/")
    for i, part in enumerate(parts):
        if part == "hls" or part.endswith(".hls"):
            return "/".join(parts[: i + 1])
    # Fallback: no recognizable "*.hls" folder - group by parent-of-parent
    # (drops the quality-id and filename segments) so at least same-folder
    # variants collapse together.
    if len(parts) > 2:
        return "/".join(parts[:-2])
    return urlparse(url).path


def group_urls(urls):
    groups = {}
    for url in urls:
        key = stream_group_key(url)
        groups.setdefault(key, []).append(url)
    return groups


def resolve_master_url(urls, session: requests.Session) -> str:
    """Given all captured m3u8 urls for one stream, return a master
    playlist URL to work with - either one that was actually captured,
    or a best-effort derived one, or as a last resort just a captured
    variant playlist (still works, just skips auto quality selection)."""

    masters = [u for u in urls if "master.m3u8" in u.lower()]
    if masters:
        return masters[0]

    sample = urls[0]
    parsed = urlparse(sample)
    parts = parsed.path.split("/")
    hls_idx = None
    for i, part in enumerate(parts):
        if part == "hls" or part.endswith(".hls"):
            hls_idx = i
            break

    if hls_idx is not None:
        candidate_path = "/".join(parts[: hls_idx + 1]) + "/master.m3u8"
        candidate_url = parsed._replace(path=candidate_path).geturl()
        try:
            r = session.get(candidate_url, timeout=15)
            if r.status_code < 400 and "#EXTM3U" in r.text:
                return candidate_url
        except Exception:
            pass

    return sample


# ----------------------------------------------------------------------
# Step 2: Pick the best HLS variant from the master playlist
# ----------------------------------------------------------------------

def pick_best_variant(master_url: str, session: requests.Session):
    resp = session.get(master_url, timeout=30)
    resp.raise_for_status()
    text = resp.text

    if "#EXT-X-STREAM-INF" not in text:
        # Already a media (variant) playlist, not a master.
        return master_url, text

    lines = text.splitlines()
    best_uri = None
    best_height = -1
    best_bandwidth = -1

    for i, raw_line in enumerate(lines):
        line = raw_line.strip()
        if not line.startswith("#EXT-X-STREAM-INF"):
            continue

        height = 0
        m = re.search(r"RESOLUTION=\d+x(\d+)", line)
        if m:
            height = int(m.group(1))

        bandwidth = 0
        m = re.search(r"BANDWIDTH=(\d+)", line)
        if m:
            bandwidth = int(m.group(1))

        if i + 1 >= len(lines):
            continue
        uri_line = lines[i + 1].strip()
        if not uri_line or uri_line.startswith("#"):
            continue

        if (height, bandwidth) > (best_height, best_bandwidth):
            best_height, best_bandwidth, best_uri = height, bandwidth, uri_line

    if not best_uri:
        raise RuntimeError("No variant streams found inside the master playlist.")

    variant_url = urljoin(master_url, best_uri)

    master_parts = urlparse(master_url)
    variant_parts = urlparse(variant_url)
    if master_parts.query and not variant_parts.query:
        variant_url = variant_url + "?" + master_parts.query

    if best_height:
        print(f"    selected variant: {best_height}p")

    resp2 = session.get(variant_url, timeout=30)
    resp2.raise_for_status()
    return variant_url, resp2.text


# ----------------------------------------------------------------------
# Step 3: Parse the media playlist (init segment + byte-range segments)
# ----------------------------------------------------------------------

def parse_media_playlist(variant_url: str, text: str):
    init_uri = None
    init_offset = 0
    init_length = 0
    segments = []  # (uri, offset_or_None, length_or_None)
    pending_range = None

    for raw_line in text.splitlines():
        line = raw_line.strip()

        if line.startswith("#EXT-X-MAP:"):
            m = re.search(r'URI="([^"]+)"', line)
            if m:
                init_uri = urljoin(variant_url, m.group(1))
            m = re.search(r'BYTERANGE="(\d+)@(\d+)"', line)
            if m:
                init_length = int(m.group(1))
                init_offset = int(m.group(2))
            continue

        if line.startswith("#EXT-X-BYTERANGE:"):
            m = re.search(r"(\d+)@(\d+)", line)
            if m:
                pending_range = (int(m.group(2)), int(m.group(1)))  # (offset, length)
            continue

        if line and not line.startswith("#"):
            seg_uri = urljoin(variant_url, line)
            if pending_range:
                offset, length = pending_range
            else:
                offset, length = None, None
            segments.append((seg_uri, offset, length))
            pending_range = None

    if not segments:
        raise RuntimeError("No media segments found in the playlist.")

    return init_uri, init_offset, init_length, segments


# ----------------------------------------------------------------------
# Step 4: Download helpers
# ----------------------------------------------------------------------

def download_piece(session, url, offset, length, out_fh, retries=4):
    headers = {}
    if offset is not None and length is not None:
        headers["Range"] = f"bytes={offset}-{offset + length - 1}"

    start_pos = out_fh.tell()
    last_error = None
    for attempt in range(1, retries + 1):
        try:
            with session.get(url, headers=headers, stream=True, timeout=60) as r:
                if headers and r.status_code not in (200, 206):
                    raise RuntimeError(f"Unexpected HTTP status {r.status_code}")
                for chunk in r.iter_content(chunk_size=1024 * 1024):
                    if chunk:
                        out_fh.write(chunk)
            return
        except Exception as e:
            if is_disk_full(e):
                raise  # retrying can't help - let the caller clean up
            last_error = e
            # Throw away any half-written data from the failed attempt, so
            # the retry doesn't leave duplicated bytes in the file.
            out_fh.seek(start_pos)
            out_fh.truncate()
            time.sleep(1.5 * attempt)
    raise RuntimeError(f"Failed to download {url}: {last_error}")


def print_progress(done, total, prefix="    downloading"):
    pct = int((done / total) * 100) if total else 0
    bar_len = 30
    filled = int(bar_len * done / total) if total else 0
    bar = "#" * filled + "-" * (bar_len - filled)
    print(f"\r{prefix} [{bar}] {pct}%  ({done}/{total})", end="", flush=True)
    if done == total:
        print()


def remux_to_final(ffmpeg: str, temp_file: Path, final_file: Path):
    result = subprocess.run(
        [
            ffmpeg, "-y",
            "-i", str(temp_file),
            "-map", "0:v:0",
            "-map", "0:a:0?",
            "-c", "copy",
            "-movflags", "+faststart",
            str(final_file),
        ],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        print("\nffmpeg failed:")
        print(result.stderr[-3000:])
        remove_quietly(final_file)  # don't leave a broken partial file behind
        try:
            if shutil.disk_usage(final_file.parent).free < SAFETY_MARGIN_BYTES:
                print("This is probably caused by a full disk - free up some space.")
        except OSError:
            pass
        print(f"Raw downloaded file is still available at:\n  {temp_file}")
        return False
    return True


# ----------------------------------------------------------------------
# Per-stream download routines
# ----------------------------------------------------------------------

def download_hls_stream(urls, session, ffmpeg, temp_dir, final_file: Path) -> bool:
    master_url = resolve_master_url(urls, session)
    print(f"    playlist: {master_url.split('?')[0]}")

    variant_url, variant_text = pick_best_variant(master_url, session)
    init_uri, init_offset, init_length, segments = parse_media_playlist(variant_url, variant_text)

    total_pieces = (1 if init_uri else 0) + len(segments)
    done_pieces = 0
    temp_file = temp_dir / (final_file.stem + "_raw.mp4")
    if temp_file.exists():
        temp_file.unlink()

    # Exact download size, taken from the byte ranges listed in the playlist
    total_bytes = None
    if all(length is not None for _u, _o, length in segments):
        total_bytes = (init_length or 0) + sum(length for _u, _o, length in segments)

    print(f"    segments: {len(segments)}")
    if total_bytes:
        print(f"    size: {format_size(total_bytes)}")
    if not ensure_free_space(total_bytes, final_file.parent, final_file.name):
        print("    skipped (not enough disk space)")
        return False

    try:
        with open(temp_file, "wb") as out_fh:
            if init_uri:
                download_piece(session, init_uri, init_offset, init_length, out_fh)
                done_pieces += 1
                print_progress(done_pieces, total_pieces)

            for seg_uri, offset, length in segments:
                download_piece(session, seg_uri, offset, length, out_fh)
                done_pieces += 1
                print_progress(done_pieces, total_pieces)
    except Exception as e:
        if is_disk_full(e):
            print("\n    The disk ran out of space - download stopped and the partial file removed.")
            remove_quietly(temp_file)
            return False
        raise

    ok = remux_to_final(ffmpeg, temp_file, final_file)
    if ok and temp_file.exists():
        temp_file.unlink()
    return ok


def download_direct_mp4_stream(urls, session, ffmpeg, temp_dir, final_file: Path) -> bool:
    mp4_url = urls[0]
    print(f"    direct MP4: {mp4_url.split('?')[0]}")

    temp_file = temp_dir / (final_file.stem + "_raw.mp4")
    if temp_file.exists():
        temp_file.unlink()

    size = get_remote_size(session, mp4_url)
    if size:
        print(f"    size: {format_size(size)}")
    if not ensure_free_space(size, final_file.parent, final_file.name):
        print("    skipped (not enough disk space)")
        return False

    try:
        with open(temp_file, "wb") as out_fh:
            download_piece(session, mp4_url, None, None, out_fh)
    except Exception as e:
        if is_disk_full(e):
            print("\n    The disk ran out of space - download stopped and the partial file removed.")
            remove_quietly(temp_file)
            return False
        raise

    ok = remux_to_final(ffmpeg, temp_file, final_file)
    if ok and temp_file.exists():
        temp_file.unlink()
    return ok


# ----------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------

def process_lecture(page, context, page_url: str, ffmpeg: str,
                    output_dir: Path, temp_dir: Path) -> bool:
    """Download every video stream found on one Panopto lecture page.
    Returns True if at least one stream was saved successfully."""

    captured, cookies, page_title = capture_streams(page, context, page_url)

    if not captured["m3u8"] and not captured["mp4"]:
        print("\nNo video stream was detected.")
        print("Make sure the lecture actually started playing, then try again.")
        return False

    session = make_session(cookies, referer=page_url)

    m3u8_groups = group_urls(captured["m3u8"])
    mp4_groups_all = group_urls(captured["mp4"])
    # Drop mp4 "streams" that are actually just the HLS player's own
    # byte-range requests against fragmented.mp4 for a stream we're
    # already downloading via its m3u8 - those are the exact same file,
    # not a separate video.
    mp4_groups = {k: v for k, v in mp4_groups_all.items() if k not in m3u8_groups}
    total_streams = len(m3u8_groups) + len(mp4_groups)

    print(f"\nFound {total_streams} video stream(s) for this lecture.")

    base_name = sanitize_filename(page_title) if page_title else "lecture"
    folder = unique_path(output_dir / base_name)
    folder.mkdir(parents=True, exist_ok=True)

    results = []
    stream_index = 0
    failures = 0

    for _key, urls in m3u8_groups.items():
        stream_index += 1
        label = f"Video {stream_index}" if total_streams > 1 else base_name
        final_file = unique_path(folder / f"{sanitize_filename(label)}.mp4")

        print(f"\n=== Stream {stream_index}/{total_streams} (HLS) -> {final_file.name} ===")
        try:
            ok = download_hls_stream(urls, session, ffmpeg, temp_dir, final_file)
        except StopBatch:
            raise
        except Exception as e:
            print(f"    FAILED: {e}")
            ok = False

        if ok:
            results.append(final_file)
        else:
            failures += 1

    for _key, urls in mp4_groups.items():
        stream_index += 1
        label = f"Video {stream_index}" if total_streams > 1 else base_name
        final_file = unique_path(folder / f"{sanitize_filename(label)}.mp4")

        print(f"\n=== Stream {stream_index}/{total_streams} (direct MP4) -> {final_file.name} ===")
        try:
            ok = download_direct_mp4_stream(urls, session, ffmpeg, temp_dir, final_file)
        except StopBatch:
            raise
        except Exception as e:
            print(f"    FAILED: {e}")
            ok = False

        if ok:
            results.append(final_file)
        else:
            failures += 1

    print("\n" + "=" * 50)
    if results:
        print("            LECTURE DOWNLOADED")
        print("=" * 50)
        print(f"\nSaved {len(results)} file(s) to: {folder}")
        for f in results:
            size_mb = f.stat().st_size / (1024 * 1024)
            print(f"  - {f.name}  ({size_mb:.2f} MB)")
    if failures:
        print(f"\n{failures} stream(s) failed - see messages above.")

    return bool(results)


def ask_yes_no(prompt: str, default_yes: bool = True) -> bool:
    suffix = " (Y/n): " if default_yes else " (y/N): "
    answer = input(prompt + suffix).strip().lower()
    if not answer:
        return default_yes
    return answer in ("y", "yes", "כן")


URL_PATTERN = re.compile(r"https?://[^\s\"'<>]+")


def read_url_batch() -> list:
    """Let the user paste up to MAX_BATCH_URLS lecture links - one per
    line, or several in the same line. An empty line finishes the list."""
    print(f"\nPaste the Panopto lecture URLs (up to {MAX_BATCH_URLS}).")
    print("One per line, or several on the same line.")
    print("Press ENTER on an empty line when you're done.")

    urls = []
    limit_warned = False

    while True:
        line = input("> ").strip()
        if not line:
            break

        found = URL_PATTERN.findall(line)
        if not found:
            print("  (no URL found in that line - ignored)")
            continue

        for url in found:
            if url in urls:
                continue  # silently skip duplicates
            if len(urls) >= MAX_BATCH_URLS:
                if not limit_warned:
                    print(f"  Limit of {MAX_BATCH_URLS} links reached - extra links are ignored.")
                    limit_warned = True
                continue
            urls.append(url)

    if urls:
        print(f"\n{len(urls)} lecture(s) queued.")
    return urls


def process_batch(urls: list, ffmpeg: str, output_dir: Path, temp_dir: Path):
    """Download the given lectures one after another, in ONE browser
    window. Each lecture is captured and downloaded right away (stream
    links can expire, so we don't collect them all first)."""
    total = len(urls)
    succeeded = []
    failed = []

    with sync_playwright() as p:
        context = launch_browser(p, get_profile_dir())
        load_saved_cookies(context)
        _auto_login["clicks"] = 0
        page = context.pages[0] if context.pages else context.new_page()

        try:
            for idx, url in enumerate(urls, start=1):
                print("\n" + "#" * 50)
                print(f"  LECTURE {idx} of {total}")
                print("#" * 50)
                print(url)

                browser_closed = False
                stop_requested = False
                try:
                    ok = process_lecture(page, context, url, ffmpeg, output_dir, temp_dir)
                except StopBatch:
                    ok = False
                    stop_requested = True
                except Exception as e:
                    print(f"\nSomething went wrong with this lecture: {e}")
                    ok = False
                    browser_closed = "closed" in str(e).lower()

                (succeeded if ok else failed).append(url)
                save_cookies(context)  # remember the login for next time

                if stop_requested:
                    print("\nStopping the batch as requested.")
                    failed.extend(urls[idx:])
                    break

                if browser_closed:
                    print("\nThe browser window was closed - stopping the batch.")
                    failed.extend(urls[idx:])
                    break
        finally:
            try:
                context.close()
            except Exception:
                pass

    try:
        temp_dir.rmdir()  # only succeeds when empty, i.e. nothing left over
    except OSError:
        pass

    print("\n" + "=" * 50)
    print(f"  BATCH FINISHED: {len(succeeded)} of {total} lecture(s) downloaded")
    print("=" * 50)
    if failed:
        print("\nThese lecture(s) were NOT downloaded - you can paste them again:")
        for u in failed:
            print(f"  {u}")


def main():
    print("=" * 50)
    print("        PANOPTO LECTURE DOWNLOADER")
    print("=" * 50)

    ffmpeg = find_ffmpeg()

    config = load_config()
    default_dir = Path(config.get("output_dir", str(get_desktop_dir())))

    dest_input = input(
        f"\nWhere should the recordings be saved? (Enter = {default_dir}): "
    ).strip().strip('"')

    if dest_input:
        output_dir = Path(dest_input).expanduser()
    else:
        output_dir = default_dir

    try:
        output_dir.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        print(f"Could not use that folder ({e}). Falling back to Desktop.")
        output_dir = get_desktop_dir()
        output_dir.mkdir(parents=True, exist_ok=True)

    config["output_dir"] = str(output_dir)
    save_config(config)
    print(f"(This location will be remembered for next time: {output_dir})")

    # Temporary files live next to the final videos, so a nearly full system
    # drive (C:) is never used when saving to another drive.
    temp_dir = output_dir / "_panopto_temp"
    temp_dir.mkdir(parents=True, exist_ok=True)
    report_free_space(output_dir)

    while True:
        urls = read_url_batch()
        if urls:
            process_batch(urls, ffmpeg, output_dir, temp_dir)
        else:
            print("\nNo URLs entered.")

        if not ask_yes_no("\nDownload more lectures?"):
            break

    print("\nDone. Goodbye!")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nCancelled.")
        sys.exit(1)