#!/usr/bin/env python3
"""Step 2: prepare YOUR copy of Hyper Light Drifter for the build and for the Vita.

Usage: python3 scripts/prepare_game.py [--qr] [/path/to/the/2016/game/folder]

Without a folder, it finds the August 2016 build in Steam's usual places, or downloads it from Steam with your account
(scripts/fetch_game.py: ownership is checked by Steam; your password goes only to Steam).

Everything made here comes from your own game files and stays in work/ (git-ignored, never commit it):
  work/game          -> a link to your game folder (nothing is copied)
  work/decompiled/   -> the game scripts the port translates to C, decompiled from your data.win
  work/vita/textures.bin, work/vita/pagez/  -> the texture pages repacked for the Vita
  work/vita/texturez.bin                  -> the same pages compressed, which the Vita loads several times faster
  work/vita/layers/                       -> the rooms' pictures in the same fast format
  work/vita/room-sounds.txt               -> which sound effects each room can play (loaded ahead of time)
  work/vita/video/*.mp4                   -> the game's cinematics, converted for the Vita's video decoder

Your game folder and data.win are only read. The decompiler needs one header field changed to open this 2016
data.win, so it works on a temporary copy that is deleted afterwards.
"""
import argparse
import hashlib
import os
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEPS = ROOT / "deps"
WORK = ROOT / "work"
sys.path.insert(0, str(Path(__file__).resolve().parent))
from bootstrap import exe, venv_python, WINDOWS  # noqa: E402
PYTHON = venv_python(DEPS / "venv")
# The August 2016 build (Steam depot 257851, manifest 2557763276340557312): the last one shipped with GameMaker
# bytecode. Later builds compile the game to native code and cannot be used.
EXPECTED_SHA256 = "8dcc8b53bd0da874410c919accf514221bf63055b95e3a3293f1e391c373af69"
EXPECTED_SIZE = 612_369_518


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def check_game(folder):
    data = folder / "data.win"
    if not data.is_file():
        raise SystemExit(f"No data.win in {folder}. Point this at the folder that holds the game's data.win.")
    if data.stat().st_size != EXPECTED_SIZE or sha256(data) != EXPECTED_SHA256:
        raise SystemExit("This data.win is not the supported 2016 build. See README.md, 'Getting the right game "
                         "files' (Steam console: download_depot 257850 257851 2557763276340557312).")
    return data


def link_game(folder):
    WORK.mkdir(exist_ok=True)
    link = WORK / "game"
    if link.is_symlink() or link.exists():
        if link.resolve() == folder.resolve():
            return
        link.unlink()
    if WINDOWS:
        # A directory junction needs no administrator rights, unlike a symbolic link.
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(folder.resolve())], check=True,
                       stdout=subprocess.DEVNULL)
    else:
        link.symlink_to(folder.resolve(), target_is_directory=True)


def decompile(data):
    """The scripts the port translates to C (port/hot-entries-v6.txt) -> work/decompiled/."""
    names = [n.strip() for n in (ROOT / "port" / "hot-entries-v6.txt").read_text().splitlines() if n.strip()]
    run_decompiler(data, names, ROOT / "port" / "hot-entries-v6.txt", WORK / "decompiled", "scripts decompiled")


def decompile_all(data):
    """Every code entry -> work/decompiled-all/, read by the room sound analysis (make_room_sounds.py)."""
    sys.path.insert(0, str(ROOT / "port" / "tools"))
    from make_room_sounds import code_names
    names = code_names(data)
    listing = WORK / "all-code.txt"
    listing.write_text("\n".join(names) + "\n")
    run_decompiler(data, names, listing, WORK / "decompiled-all", "scripts read for sounds", allow_failures=True)


def run_decompiler(data, names, listing, out, label, allow_failures=False):
    if out.is_dir() and all((out / f"{n}.gml").is_file() for n in names):
        print(f"Decompiled scripts already present ({len(names)}).")
        return
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="hld-decompile-") as scratch:
        copy = Path(scratch) / "data.win"
        shutil.copyfile(data, copy)
        # UndertaleModTool 0.9.2 reads the two EXTN product IDs only for GameMaker builds >= 1773; this file stores
        # them but reports build 1250 (GEN8 build field, file offset 72). Raise it in the temporary copy only.
        with copy.open("r+b") as stream:
            stream.seek(72)
            assert struct.unpack("<I", stream.read(4))[0] == 1250
            stream.seek(72)
            stream.write(struct.pack("<I", 1773))
        environment = dict(os.environ, HLD_DECOMPILE_LIST=str(listing),
                           HLD_DECOMPILE_OUT=str(out), DOTNET_CLI_TELEMETRY_OPTOUT="1")
        from progress import Bar
        bar = Bar(len(names), label)
        done = 0
        with (WORK / "decompile.log").open("a" if allow_failures else "w", encoding="utf-8", errors="replace") as log:
            process = subprocess.Popen([str(exe(DEPS / "utmt" / "UndertaleModCli")), "load", str(copy), "-s",
                                        str(ROOT / "port" / "tools" / "decompile_list.csx")], env=environment,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                       encoding="utf-8", errors="replace")
            for line in process.stdout:
                log.write(line)
                if line.startswith(("OK ", "FAILED ", "TIMEOUT ", "MISSING ")):
                    done += 1
                    bar.update(done)
            process.wait()
        bar.finish(False)
        result = process
    missing = [n for n in names if not (out / f"{n}.gml").is_file()]
    if result.returncode != 0 or (missing and not allow_failures):
        raise SystemExit(f"Decompiling failed ({len(missing)} scripts missing); see work/decompile.log.")
    print(f"Decompiled {len(names) - len(missing)} scripts into {out.relative_to(ROOT).as_posix()}/.")


# Bumped when build_texture_bundle.py packs pages differently, so an existing work/ folder repacks once.
# 2: the palette pages (capes, region colours) and the Drifter's sprites stay lossless.
TEXTURE_FORMAT = "2"


def textures(data):
    vita = WORK / "vita"
    vita.mkdir(parents=True, exist_ok=True)
    bundle = vita / "textures.bin"
    stamp = vita / "textures.format"
    current = stamp.read_text().strip() if stamp.is_file() else "1"
    if not bundle.is_file() or current != TEXTURE_FORMAT:
        print("Packing texture pages into textures.bin (10-20 minutes)...", flush=True)
        subprocess.run([str(PYTHON), str(ROOT / "port" / "tools" / "build_texture_bundle.py"), str(data), str(bundle)],
                       check=True)
        stamp.write_text(TEXTURE_FORMAT + "\n")
    pages = vita / "pagez"
    if not pages.is_dir() or len(list(pages.glob("*.hlz"))) < 150:
        print("Writing the multi-core page strips (pagez/)...", flush=True)
        subprocess.run([str(PYTHON), str(ROOT / "port" / "tools" / "make_page_strips.py"), str(data), str(pages)],
                       check=True)

    packed = vita / "texturez.bin"
    if not packed.is_file() or packed.stat().st_mtime < bundle.stat().st_mtime:
        print("Compressing the texture pages (texturez.bin)...", flush=True)
        subprocess.run([str(PYTHON), str(ROOT / "port" / "tools" / "make_packed_textures.py"), str(bundle), str(pages),
                        str(packed)], check=True)


def layers():
    """The rooms' pictures (<Region>/*.png) as strips the Vita decodes on several cores."""
    game, out = WORK / "game", WORK / "vita" / "layers"
    if out.is_dir() and len(list(out.glob("*/*.hlz"))) >= len(list(game.glob("*/*.png"))):
        return
    print("Writing the rooms' pictures in the fast format (layers/)...", flush=True)
    subprocess.run([str(PYTHON), str(ROOT / "port" / "tools" / "make_layer_strips.py"), str(game), str(out)], check=True)


def vita_icons(data):
    """The Vita button prompt icons (L/R badges, D-pad left/right), cut from your data.win's own prompt sprites."""
    icons = WORK / "vita-icons"
    if all((icons / f"{name}.png").is_file() for name in ("L", "R", "dleft", "dright")):
        return
    subprocess.run([str(PYTHON), str(ROOT / "port" / "tools" / "make_vita_icons.py"), str(data), str(icons)],
                   check=True)


def room_sounds(data):
    """Which sound effects each room can play (work/vita/room-sounds.txt), so the Vita loads them ahead of time."""
    table = WORK / "vita" / "room-sounds.txt"
    if table.is_file() and table.stat().st_mtime >= data.stat().st_mtime:
        return
    decompile_all(data)
    table.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([str(PYTHON), str(ROOT / "port" / "tools" / "make_room_sounds.py"), str(data),
                    str(WORK / "decompiled-all"), str(WORK / "game"), str(table)], check=True)


# The game's three cinematics (cttVideoPlayer/*.webm, VP8 + Vorbis) play on PC through a Windows-only plugin. The Vita
# decodes H.264 + AAC in hardware (SceAvPlayer), so they are converted once, at the screen's size: 960x540 padded to
# 960x544, BT.601 colours kept as they are, 30000/1001 fps as in the original. No B-frames: the decoder stalled on
# reordered frames two minutes into the intro.
VIDEO_ARGS = ["-vf", "scale=960:540,pad=960:544:0:2:black,format=yuv420p", "-c:v", "libx264", "-profile:v", "main",
              "-level", "3.1", "-preset", "medium", "-crf", "20", "-maxrate", "4M", "-bufsize", "8M", "-g", "60", "-bf", "0",
              "-colorspace", "smpte170m", "-color_primaries", "smpte170m", "-color_trc", "smpte170m",
              "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-ac", "2", "-movflags", "+faststart"]


def ffmpeg_works(tool):
    """True when this ffmpeg runs and has the H.264 encoder the conversion uses."""
    try:
        found = subprocess.run([str(tool), "-hide_banner", "-encoders"], capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return False
    return found.returncode == 0 and b"libx264" in found.stdout


def ffmpeg():
    """An ffmpeg that converts the cinematics: HLD_FFMPEG, else the kit's own pinned build (deps/dependencies.json,
    downloaded and checksummed into deps/ffmpeg/), else imageio-ffmpeg's, else one on the PATH. None if none runs."""
    tried = []
    if os.environ.get("HLD_FFMPEG"):
        tried.append(Path(os.environ["HLD_FFMPEG"]))
    try:
        import bootstrap
        name = bootstrap.host()
        records = [t for t in bootstrap.MANIFEST["tools"] if t["host"] == name and t["kind"] == "ffmpeg"]
        if records:
            record = records[0]
            target = DEPS / "ffmpeg" / record["file"]
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_file() and bootstrap.sha256(target) != record["sha256"]:
                target.unlink()  # damaged or partly removed: fetched again (Windows cannot rename over it)
            program = bootstrap.download(record["url"], target, record["sha256"])
            if not WINDOWS:
                program.chmod(0o755)
            tried.append(program)
    except (OSError, ValueError, SystemExit) as error:  # no network, or a download that failed its checksum
        print(f"Could not download ffmpeg: {error}", flush=True)
    try:
        import imageio_ffmpeg  # in deps/venv, which the builder runs in
        tried.append(Path(imageio_ffmpeg.get_ffmpeg_exe()))
    except Exception:  # not installed, or its program is missing (removed by antivirus software, unusual system)
        pass
    if shutil.which("ffmpeg"):
        tried.append(Path(shutil.which("ffmpeg")))
    for tool in tried:
        if ffmpeg_works(tool):
            return tool
    return None


def videos():
    """The intro, mid-game and ending cinematics as H.264 MP4 (work/vita/video/), for the Vita's video decoder.
    Stops the build when they cannot be made, unless HLD_NO_VIDEOS is set (the builder's --no-videos)."""
    skip = bool(os.environ.get("HLD_NO_VIDEOS"))
    sources = sorted((WORK / "game" / "cttVideoPlayer").glob("*.webm"))
    if len(sources) < 3:
        if skip:
            print("No cinematics in the game folder; building without them (--no-videos).", flush=True)
            return
        raise SystemExit("The game folder has no cttVideoPlayer/*.webm cinematics (the intro, mid-game and ending "
                         "videos). Let Steam verify or re-download the game, or build without them: --no-videos.")
    out = WORK / "vita" / "video"
    todo = [s for s in sources if not (out / f"{s.stem}.mp4").is_file()
            or (out / f"{s.stem}.mp4").stat().st_mtime < s.stat().st_mtime]
    if not todo:
        return
    tool = ffmpeg()
    if tool is None:
        if skip:
            print("No working ffmpeg; building without the cinematics (--no-videos).", flush=True)
            return
        raise SystemExit("Could not get a working ffmpeg to convert the cinematics for the Vita. The builder downloads "
                         "one into deps/ffmpeg; if that failed, check your internet connection, and allow the file in "
                         "your antivirus software if it removed or blocked it. Then run the builder again (it carries "
                         "on where it stopped). To build without the cinematics: --no-videos.")
    out.mkdir(parents=True, exist_ok=True)
    for source in todo:
        print(f"Converting the {source.stem} video for the Vita (a minute or two)...", flush=True)
        pending = out / f"{source.stem}.part.mp4"
        subprocess.run([str(tool), "-hide_banner", "-loglevel", "error", "-y", "-i", str(source), *VIDEO_ARGS,
                        str(pending)], check=True)
        os.replace(pending, out / f"{source.stem}.mp4")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("game", type=Path, nargs="?", help="the folder with the 2016 data.win (found or downloaded "
                        "automatically when left out)")
    parser.add_argument("--qr", action="store_true", help="when downloading, sign in to Steam with a QR code")
    options = parser.parse_args()
    if not exe(DEPS / "utmt" / "UndertaleModCli").is_file() or not PYTHON.is_file():
        raise SystemExit("Run python3 scripts/bootstrap.py first.")
    if options.game is None:
        sys.path.insert(0, str(ROOT / "scripts"))
        from fetch_game import locate
        folder = locate(options.qr)
    else:
        folder = options.game.expanduser()
    data = check_game(folder)
    link_game(folder)
    decompile(data)
    textures(data)
    layers()
    vita_icons(data)
    room_sounds(data)
    videos()
    print("Game files prepared. Next: python3 scripts/build.py")


if __name__ == "__main__":
    main()
