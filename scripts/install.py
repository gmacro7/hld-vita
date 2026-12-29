#!/usr/bin/env python3
"""Step 4: copy your game files and the app to your Vita, over Wi-Fi (FTP) or a USB cable.

Usage: python3 scripts/install.py <vita-ip> [--port 1337]     Wi-Fi: start FTP on the Vita first (VitaShell: SELECT)
       python3 scripts/install.py --usb [card folder]          USB: VitaShell > START > USB device: Memory Card, then
                                                               SELECT; plug the Vita in (the card is found by itself)

This copies, to ux0:data/hld-vm/:
  - your game's files (data.win, music and sounds, level files, text files) from work/game
  - textures.bin, texturez.bin and the rooms' pictures (layers/) from work/vita
  - the empty marker files that switch on the port's speedups
and puts the VPK at ux0:data/HyperLightDrifter.vpk. Install it with VitaShell (open ux0:data, press X on the VPK).

Files already on the Vita with the same contents are skipped, so re-running after a rebuild only sends what changed
(a checksum list, hld-install-manifest.json, is kept next to them; a rebuilt file of the same size is still sent).
Your saves (*.sav, HLD_BACKUPS) are never touched.
"""
import argparse
import hashlib
import io
import json
import os
import shutil
import string
import sys
from ftplib import FTP, error_perm
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DESTINATION = "/ux0:/data/hld-vm"
# The cinematics go as converted MP4s (work/vita/video/), so the original .webm files stay on the computer.
GAME_FILES = {".win", ".ogg", ".txt", ".lvl", ".png", ".ini", ".dat"}
# The port's speedups, each switched on by an empty file of this name in ux0:data/hld-vm (the configuration tested
# on hardware). Delete one on the Vita to fall back to the game's own code for that part.
FEATURES = ("archive-audio-reads", "builtin-mask-overlap", "collision-target-views", "display-clear", "mine-entry",
            "dormant-mine", "eventless-case", "floor-pattern", "idle-scenery", "instance-slot-reads", "line-chunks",
            "mask-tiles", "mantle-sweep", "native-scenery-body", "ordered-line-candidates", "palette-tail",
            "persistent-terrain-bounds", "phase-mine-trigger", "quiet-shadow-log", "reduced-vm-work", "scene-queries",
            "native-movement-helpers", "scenery-cursor", "scenery-guard", "scenery-skip", "terrain-sweep",
            "prefetch-ambience", "native-consolidated-runtime", "native-scenery-draw-lists",
            "native-direct-instance-ids", "defer-loop-length", "native-enemy-shadow", "native-trails")


MANIFEST = "hld-install-manifest.json"
HASH_CACHE = ROOT / "work" / "install-hashes.json"


class Checksums:
    """SHA-256 of each game file, cached by size and modification time so unchanged files are not hashed again.
    The installed copy's checksums live in MANIFEST on the Vita; a file is skipped only when the manifest says the
    Vita already has these contents. With no manifest yet (an install by an older version), a file of the same size
    is taken as current once, as before, and recorded."""

    def __init__(self, installed_text):
        try:
            self.cache = json.loads(HASH_CACHE.read_text())
        except (OSError, ValueError):
            self.cache = {}
        try:
            self.installed = json.loads(installed_text) if installed_text else None
        except ValueError:
            self.installed = None
        self.recorded = dict(self.installed or {})

    def of(self, source):
        stat = source.stat()
        key = str(source.resolve())
        entry = self.cache.get(key)
        if entry and entry[0] == stat.st_size and entry[1] == stat.st_mtime_ns:
            return entry[2]
        digest = hashlib.sha256()
        with source.open("rb") as stream:
            for block in iter(lambda: stream.read(1 << 20), b""):
                digest.update(block)
        self.cache[key] = [stat.st_size, stat.st_mtime_ns, digest.hexdigest()]
        return digest.hexdigest()

    def current(self, relative, source, installed_size):
        """True when the Vita's copy (of installed_size bytes, None if missing) already matches source."""
        if installed_size != source.stat().st_size:
            return False
        if self.installed is None:
            self.recorded[relative] = self.of(source)
            return True
        return self.installed.get(relative) == self.of(source)

    def sent(self, relative, source):
        self.recorded[relative] = self.of(source)

    def text(self):
        try:
            HASH_CACHE.parent.mkdir(parents=True, exist_ok=True)
            HASH_CACHE.write_text(json.dumps(self.cache))
        except OSError:
            pass
        return json.dumps(self.recorded, indent=0, sort_keys=True)


def mkdirs(ftp, made, path):
    parts = path.strip("/").split("/")
    for i in range(1, len(parts) + 1):
        directory = "/" + "/".join(parts[:i])
        if directory in made:
            continue
        try:
            ftp.mkd(directory)
        except error_perm:
            pass
        made.add(directory)


def upload(ftp, source, destination, checksums=None, relative=None):
    size = source.stat().st_size
    try:
        installed = ftp.size(destination)
    except error_perm:
        installed = None
    if checksums is not None:
        if checksums.current(relative, source, installed):
            return False
    elif installed == size:
        return False
    if size > 64_000_000:
        # Large files (data.win, textures.bin) are written in place: a memory card often lacks room for a second copy.
        # An interrupted transfer leaves a file of the wrong size, which the next run sends again.
        with source.open("rb") as stream:
            ftp.storbinary("STOR " + destination, stream, blocksize=1 << 18)
        if ftp.size(destination) != size:
            raise SystemExit(f"Transfer size mismatch for {destination}; run the install again")
    else:
        partial = destination + ".part"
        with source.open("rb") as stream:
            ftp.storbinary("STOR " + partial, stream, blocksize=1 << 18)
        if ftp.size(partial) != size:
            raise SystemExit(f"Transfer size mismatch for {destination}")
        try:
            ftp.delete(destination)
        except error_perm:
            pass
        ftp.rename(partial, destination)
    if checksums is not None:
        checksums.sent(relative, source)
    return True


def game_files():
    """(source, path under ux0:data/hld-vm) for everything the game needs, plus the empty speedup markers."""
    game = ROOT / "work" / "game"
    vita = ROOT / "work" / "vita"
    if not (game / "data.win").is_file() or not (vita / "textures.bin").is_file():
        raise SystemExit("Run scripts/prepare_game.py first.")
    files = [(p, p.relative_to(game).as_posix()) for p in sorted(game.rglob("*"))
             if p.is_file() and p.suffix.lower() in GAME_FILES]
    files += [(vita / "textures.bin", "textures.bin")]
    if (vita / "room-sounds.txt").is_file():
        files += [(vita / "room-sounds.txt", "room-sounds.txt")]
    if (vita / "texturez.bin").is_file():  # holds everything in pagez/, which is then not needed on the Vita
        files += [(vita / "texturez.bin", "texturez.bin")]
    else:
        files += [(p, f"pagez/{p.name}") for p in sorted((vita / "pagez").glob("*.hlz"))]
    # Each room picture's fast version sits next to its PNG.
    files += [(p, f"{p.parent.name}/{p.name}") for p in sorted((vita / "layers").glob("*/*.hlz"))]
    videos = sorted((vita / "video").glob("*.mp4"))
    if len(videos) < 3:
        print("WARNING: the cinematics (work/vita/video/*.mp4) were not made, so the intro, mid-game and ending videos "
              "will be skipped on the Vita. Run the builder again to convert them.", flush=True)
    files += [(p, f"video/{p.name}") for p in videos]
    empty = ROOT / "build" / ".empty"
    empty.parent.mkdir(exist_ok=True)
    empty.write_bytes(b"")
    files += [(empty, name) for name in FEATURES]
    return files


def newest_package():
    packages = sorted((ROOT / "build").glob("HyperLightDrifter-*.vpk"), key=lambda p: p.stat().st_mtime)
    if not packages:
        raise SystemExit("Build the app first.")
    return packages[-1]


def find_memory_card():
    """The Vita's memory card mounted over USB (VitaShell USB mode): a drive or volume with app/ and data/ folders."""
    if sys.platform == "win32":
        roots = [Path(f"{letter}:\\") for letter in string.ascii_uppercase[3:]]
    elif sys.platform == "darwin":
        roots = list(Path("/Volumes").iterdir()) if Path("/Volumes").is_dir() else []
    else:
        roots = [p for base in ("/media", "/run/media", "/mnt") if Path(base).is_dir()
                 for p in Path(base).glob("*/*")] + [p for base in ("/media", "/mnt") if Path(base).is_dir()
                                                     for p in Path(base).glob("*")]
    found = []
    for root in roots:
        try:
            if (root / "app").is_dir() and (root / "data").is_dir():
                found.append(root)
        except OSError:
            continue
    return found


def install_usb(card):
    if card is None:
        cards = find_memory_card()
        if not cards:
            raise SystemExit("No Vita memory card found. On the Vita: VitaShell > START > USB device: Memory Card, "
                             "then press SELECT and connect the cable. Or give the card's folder: --usb E:\\")
        if len(cards) > 1:
            raise SystemExit("More than one possible card: " + ", ".join(map(str, cards)) + ". Pick one: --usb <folder>")
        card = cards[0]
    card = Path(card)
    if not (card / "data").is_dir():
        raise SystemExit(f"{card} does not look like the Vita's memory card (no data folder).")
    print(f"Copying to the Vita's memory card at {card}", flush=True)
    files = game_files()
    package = newest_package()
    target = card / "data" / "hld-vm"
    manifest = target / MANIFEST
    checksums = Checksums(manifest.read_text() if manifest.is_file() else None)
    copied = 0
    for index, (source, relative) in enumerate(files, 1):
        destination = target / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        if checksums.current(relative, source, destination.stat().st_size if destination.is_file() else None):
            continue
        if source.stat().st_size > 16_000_000:
            print(f"Copying {relative} ({source.stat().st_size / 1e6:.0f} MB)...", flush=True)
        partial = destination.with_name(destination.name + ".part")
        shutil.copyfile(source, partial)
        os.replace(partial, destination)
        checksums.sent(relative, source)
        copied += 1
        if index % 250 == 0 or index == len(files):
            print(f"{index}/{len(files)} game files checked, {copied} copied", flush=True)
    manifest.write_text(checksums.text())
    print(f"Copying {package.name}...", flush=True)
    shutil.copyfile(package, card / "data" / "HyperLightDrifter.vpk")
    print("Done. Eject the card on your computer first (Windows: Safely Remove; Mac: Eject), press O on the Vita to "
          "leave USB mode, then VitaShell > ux0:data > HyperLightDrifter.vpk > X to install, and launch it.")


def install_ftp(host, port):
    files = game_files()
    package = newest_package()
    made = set()
    with FTP() as ftp:
        ftp.connect(host, port, timeout=30)
        ftp.login()
        ftp.voidcmd("TYPE I")
        mkdirs(ftp, made, DESTINATION)
        installed_manifest = io.BytesIO()
        try:
            ftp.retrbinary(f"RETR {DESTINATION}/{MANIFEST}", installed_manifest.write)
        except error_perm:
            installed_manifest = None
        checksums = Checksums(installed_manifest.getvalue().decode() if installed_manifest else None)
        sent = 0
        for index, (source, relative) in enumerate(files, 1):
            destination = f"{DESTINATION}/{relative}"
            mkdirs(ftp, made, destination.rsplit("/", 1)[0])
            if source.stat().st_size > 16_000_000:
                print(f"Uploading {relative} ({source.stat().st_size / 1e6:.0f} MB)...", flush=True)
            sent += upload(ftp, source, destination, checksums, relative)
            if index % 250 == 0 or index == len(files):
                print(f"{index}/{len(files)} game files checked, {sent} sent", flush=True)
        print(f"Uploading {package.name}...", flush=True)
        upload(ftp, package, "/ux0:/data/HyperLightDrifter.vpk", checksums, "../HyperLightDrifter.vpk")
        ftp.storbinary(f"STOR {DESTINATION}/{MANIFEST}", io.BytesIO(checksums.text().encode()))
    print("Done. On the Vita: VitaShell > ux0:data > HyperLightDrifter.vpk > X to install, then launch it.")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("host", nargs="?", help="your Vita's IP address (shown by its FTP server)")
    parser.add_argument("--port", type=int, default=1337)
    parser.add_argument("--usb", nargs="?", const="", metavar="CARD",
                        help="copy onto the memory card over USB instead (found by itself, or give its folder)")
    options = parser.parse_args()
    if options.usb is not None:
        install_usb(options.usb or None)
    elif options.host:
        install_ftp(options.host, options.port)
    else:
        parser.error("give your Vita's IP address (Wi-Fi) or --usb (cable)")


if __name__ == "__main__":
    main()
