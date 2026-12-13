# Panopto Lecture Downloader 🎓

A tool that downloads Panopto lectures in the highest available quality for offline viewing. Paste up to 20 lecture links, and it downloads them one after another.

You can use it in two ways:

- **Download the ready-made app** (no Python needed), or
- **Run the Python script yourself** (if you prefer, or if you're on Linux / an Intel Mac).

**Disclaimer:** This tool does NOT bypass DRM or any access controls. It simply automates the process of fetching the exact same authenticated stream URLs your browser requests when you watch a lecture, and reassembles them into regular video files. You must already have authorized access to the lecture via your university account.

---

## ✨ Features

- Always downloads the **highest available quality** (e.g. 1080p), automatically.
- **Batch mode:** paste up to **20 lecture links** and walk away. They are downloaded one by one, and a summary at the end lists any lecture that failed so you can paste it again.
- Detects **all video streams** of a lecture (for example camera + screen share) and saves each one as its own file.
- Saves everything into a **folder named after the lecture**.
- **Remembers your save location** between runs.
- **Stays logged in:** you log in once, and the session is remembered for the next runs. Optionally, the tool can even press the login button for you (see [Login](#-login)).
- **Disk-space protection:** checks there is enough room *before* downloading, and lets you free up space and continue instead of failing half way (see [Disk space](#-disk-space-protection)).
- **ffmpeg is bundled** in the app, so there is nothing extra to install.

---

## 📥 Option 1: Download the app (easiest)

1. Go to the [**Releases page**](https://github.com/shlomi0807/panopto-download/releases) and download the latest file for your system:
   - **Windows:** `panopto_download.exe`
   - **macOS (Apple Silicon, M1 and newer):** `panopto_download`
2. Make sure **Google Chrome** (or Microsoft Edge on Windows) is installed.
3. Run the file and follow the steps in [How to use](#-how-to-use).

### "Windows protected your PC" (SmartScreen)

The app is not digitally signed yet, so Windows may show a blue warning on the first run. This is expected for new open-source tools. To continue:

1. Click **More info**.
2. Click **Run anyway**.

If you'd rather not run an unsigned file, use [Option 2](#-option-2-run-the-python-script) and run the script directly, or build the app yourself from the source code.

### macOS notes

- Chrome must be installed.
- The first time, macOS may block the file. Right-click it and choose **Open**, or run in Terminal:
  ```bash
  xattr -d com.apple.quarantine ./panopto_download
  chmod +x ./panopto_download
  ```
- Intel Macs: please use Option 2.

---

## 🐍 Option 2: Run the Python script

**Requirements:** Python 3.9+ and Google Chrome (or Microsoft Edge). ffmpeg is optional: if it's installed it will be used, otherwise a bundled copy is used.

```bash
git clone https://github.com/shlomi0807/panopto-download.git
cd panopto-download
pip install -r requirements.txt
python panopto_download.py
```

**Notes:**
- On Linux, or if you have neither Chrome nor Edge, also run once: `python -m playwright install chromium`
- On newer Linux / macOS (Homebrew Python) `pip install` may fail with `externally-managed-environment`. Use a virtual environment:
  ```bash
  python3 -m venv venv
  source venv/bin/activate
  pip install -r requirements.txt
  ```
- If you run it from PyCharm / VS Code and it reports that ffmpeg is missing, close and reopen the IDE, or set `FFMPEG_PATH` at the top of `panopto_download.py` to the full path of your ffmpeg.

---

## 🚀 How to use

1. **Run the app / script.**
2. **Choose the save location:** paste a folder path, or press `ENTER` to use the remembered location (Desktop on the first run). The tool shows how much free space that drive has.
3. **Paste your lecture URLs** (the `Viewer.aspx?id=...` pages), up to 20. Put one per line, or several on the same line, then press `ENTER` on an empty line to start.
4. A browser window opens. **Log in** to your university account if asked (for example through Moodle). If you're already logged in from a previous run, you won't be asked.
5. If a lecture doesn't start playing by itself, **press Play**.
6. Wait. Each lecture's streams are detected and downloaded automatically, one lecture after another, in the same browser window. Progress is shown in the console.
7. When the batch ends you get a summary. Any lecture that was **not** downloaded is listed with its link, so you can paste it again.
8. The program asks **"Download more lectures?"**. Press `ENTER` to paste another batch, or `n` to exit.

Your files end up like this:

```
<save location>/
└── <Lecture name>/
    ├── Video 1.mp4      (e.g. camera)
    └── Video 2.mp4      (e.g. screen share)
```
A lecture with a single stream is saved as `<Lecture name>.mp4`.

> **Tip:** don't close the browser window while a batch is running. If you do, the batch stops and the remaining lectures are listed as not downloaded.

---

## 🔐 Login

- **Remembered login.** After you log in once, the session is saved on your computer, so the next lectures (and the next runs) usually open without asking you to log in again. It lasts until your university's own session expires.
- **Optional automatic login click.** If your login page is a standard Moodle login form and Chrome has your saved password for it, the tool detects the filled form and **presses the "Login" button for you**. To enable it, accept Chrome's *"Save password?"* offer the first time you log in (or add it in `chrome://settings/passwords` inside the tool's browser window).
  - The tool **never types, reads or stores your username or password.** Only Chrome's own password manager fills them in.
  - As a safety measure, it presses the login button **at most twice per batch**, so a wrong saved password can't lock your account.
  - If nothing was filled in, it simply waits for you to log in manually.
- **Log out / reset.** Delete `session_cookies.json` (see [Where settings are stored](#-where-settings-are-stored)).

---

## 💾 Disk space protection

A video is first downloaded to a temporary file and then converted into the final MP4, so about **twice its size** is needed at the peak, plus a small safety margin.

- **Before each download** the tool checks the free space on the drive you chose. If there isn't enough, it tells you how much is needed and how much is free, and you can:
  - free up some space and press `ENTER` to check again,
  - type `S` to skip that video, or
  - type `Q` to quit the batch.
- **If the disk fills up mid-download** (for example another program used the space), the download stops and the partial file is removed, instead of leaving a broken file.
- Temporary files are kept in a `_panopto_temp` folder **inside your chosen folder**, so your system drive (C:) is not filled when you save to another drive. The folder is removed automatically when empty.

---

## 🧰 Troubleshooting

| Problem | What to do |
|---|---|
| `No video stream was detected` | Make sure the lecture actually started playing in the browser window, then try again. |
| `ffmpeg was not found` | Run `pip install imageio-ffmpeg`, or install ffmpeg (`winget install Gyan.FFmpeg` / `brew install ffmpeg`), then reopen your terminal. |
| `No supported browser could be launched` | Install Google Chrome (or Microsoft Edge on Windows). |
| `NOT ENOUGH DISK SPACE` | Free up space and press `ENTER`, skip with `S`, or quit with `Q`. See [Disk space protection](#-disk-space-protection). |
| Asked to log in every time | Your university session may have expired, or `session_cookies.json` was deleted. Log in once and it will be remembered again. |
| Automatic login doesn't click | Chrome needs a saved password for your login page. See [Login](#-login). Only the standard Moodle login form is supported. |
| A lecture was listed as not downloaded | Paste its link again in the next batch. |
| Windows SmartScreen warning | See [above](#windows-protected-your-pc-smartscreen). |

---

## 🔧 Build the app yourself

PyInstaller can't build for other systems, so build on the system you need:

```bash
pip install pyinstaller imageio-ffmpeg playwright requests
pyinstaller --onefile --collect-all playwright --collect-all imageio_ffmpeg panopto_download.py
```

The result is in `dist/`.

This repository also includes a GitHub Actions workflow (`.github/workflows/build.yml`) that builds the Windows and macOS versions automatically. To publish a new release, push a version tag:

```bash
git tag v1.1
git push --tags
```

---

## 📁 Where settings are stored

These live outside the project folder, in `%LOCALAPPDATA%\PanoptoDownloader` on Windows, or `~/.panopto_downloader` on macOS / Linux. They are never uploaded to GitHub.

- `config.json`: your save location.
- `session_cookies.json`: your remembered login session. **Treat it like a password and never share it.** Delete it to log out.
- The browser profile used by this tool (a separate profile, not your normal Chrome).