"""Work out which sound effects each room can play, so the Vita loads them before they are needed.

Reads every decompiled code entry (work/decompiled-all/, from prepare_game.decompile_all) and the game's rooms (the
.lvl files). A room's sounds are those reachable from the objects placed or spawned in it: their events (and their
parents' events), the scripts those call, and the objects they create, followed transitively. Sounds are found as
the first argument of the game's sound calls (S_, S2d_, audio_play_sound, AttachAmbience, ...), in choose(...) lists
there, and in assignments to sound variables (deathSound = 616, footstepSounds[0] = 412, _song = choose(155, 156)).
The player, the screen and the music system are reachable from every room; their sounds form one shared set.

Writes room-sounds.txt (sound indices of embedded effects only, the ones read from data.win):
    *<TAB>index index ...        the shared set, loaded at startup and kept in memory
    rm_Name<TAB>index ...        what that room adds, loaded when the room starts
The result is an over-approximation (code the player never reaches still counts); a sound it misses is loaded on
first play in the background.

Usage: python3 make_room_sounds.py <data.win> <decompiled-all folder> <game folder> <output file>
"""
import os
import re
import struct
import sys
from pathlib import Path

COMMON_OBJECTS = ("char", "SCREEN", "MUSIC", "DATA", "MasterClass")
SOUND_CALL = re.compile(r"\b(?:S_|S2d_|S3d_|audio_play_sound(?:_at|_on)?|AttachAmbience|MusicPlay\w*)\(\s*"
                        r"(choose\(([^)]*)\)|\d+|\w+)")
SOUND_VARIABLE = re.compile(r"\b(\w*(?:[Ss]ound|[Ss]ong|snd|Snd)\w*)\s*(?:\[[^\]]*\])?\s*=\s*(choose\(([^)]*)\)|\d+)")
CREATE = re.compile(r"instance_create\w*\([^;]*?,\s*(\w+)\s*\)")
CALL = re.compile(r"\b([A-Za-z_]\w*)\s*\(")
NAMED = re.compile(r"\b((?:snd|MUS|AMB)_\w+)\b")


def chunks(data):
    found, pos = {}, 8
    while pos < len(data):
        name, length = data[pos:pos + 4].decode("latin-1"), struct.unpack_from("<I", data, pos + 4)[0]
        found[name] = pos + 8
        pos += 8 + length
    return found


def string_at(data, pointer):
    return data[pointer:pointer + struct.unpack_from("<I", data, pointer - 4)[0]].decode("utf-8", "replace")


def pointer_list(data, base):
    count = struct.unpack_from("<I", data, base)[0]
    return struct.unpack_from(f"<{count}I", data, base + 4)


def code_names(data_path):
    """Names of every code entry in data.win (the CODE chunk)."""
    data = Path(data_path).read_bytes()
    return [string_at(data, struct.unpack_from("<I", data, p)[0]) for p in pointer_list(data, chunks(data)["CODE"])]


def main():
    data_path, decompiled, game, output = (Path(a) for a in sys.argv[1:5])
    data = data_path.read_bytes()
    found = chunks(data)
    audio = [struct.unpack_from("<I", data, p)[0] if p else 0 for p in pointer_list(data, found["AUDO"])]
    sounds = []  # (name, embedded size or 0)
    for p in pointer_list(data, found["SOND"]):
        name, flags = string_at(data, struct.unpack_from("<I", data, p)[0]), struct.unpack_from("<I", data, p + 4)[0]
        group, audio_file = struct.unpack_from("<ii", data, p + 28)
        embedded = flags & 1 and group == 0 and 0 <= audio_file < len(audio)
        sounds.append((name, audio[audio_file] if embedded else 0))
    by_name = {name: i for i, (name, _) in enumerate(sounds)}
    objects, parent = [], {}
    for p in pointer_list(data, found["OBJT"]):
        objects.append(string_at(data, struct.unpack_from("<I", data, p)[0]))
        parent[objects[-1]] = struct.unpack_from("<i", data, p + 24)[0]
    parent = {o: objects[i] if 0 <= i < len(objects) else None for o, i in parent.items()}
    object_set = set(objects)
    events, scripts = {}, set()
    for f in decompiled.glob("gml_*.gml"):
        stem = f.stem
        if stem.startswith("gml_Script_"):
            scripts.add(stem[len("gml_Script_"):])
        elif stem.startswith("gml_Object_"):
            owner = stem[len("gml_Object_"):].rsplit("_", 2)[0]
            events.setdefault(owner, []).append(f)
    texts = {}

    def references(path):
        if path not in texts:
            text = path.read_text(errors="replace") if path.is_file() else ""
            found_sounds = set()
            for m in SOUND_CALL.finditer(text):
                if m.group(2):
                    found_sounds |= {int(x) for x in re.findall(r"\d+", m.group(2))}
                elif m.group(1).isdigit():
                    found_sounds.add(int(m.group(1)))
            for m in SOUND_VARIABLE.finditer(text):
                found_sounds |= {int(x) for x in re.findall(r"\d+", m.group(3) or m.group(2))}
            found_sounds |= {by_name[n] for n in NAMED.findall(text) if n in by_name}
            texts[path] = ({s for s in found_sounds if 0 <= s < len(sounds)},
                           {m.group(1) for m in CREATE.finditer(text) if m.group(1) in object_set},
                           {m.group(1) for m in CALL.finditer(text) if m.group(1) in scripts})
        return texts[path]

    def reachable(start, skip=()):
        result, seen_objects, seen_scripts, stack = set(), set(), set(), [("o", o) for o in start]
        while stack:
            kind, name = stack.pop()
            if kind == "o":
                if name in seen_objects or name in skip:
                    continue
                seen_objects.add(name)
                files = events.get(name, [])
                if parent.get(name):
                    stack.append(("o", parent[name]))
            else:
                if name in seen_scripts:
                    continue
                seen_scripts.add(name)
                files = [decompiled / f"gml_Script_{name}.gml"]
            for path in files:
                found_sounds, created, called = references(path)
                result |= found_sounds
                stack += [("o", c) for c in created] + [("s", c) for c in called]
        return {s for s in result if sounds[s][1] > 0}

    common = reachable(COMMON_OBJECTS)
    lines = ["*\t" + " ".join(map(str, sorted(common)))]
    sizes = []
    for level in sorted(game.glob("*/*.lvl")):
        text = level.read_text(errors="replace")
        placed = set(re.findall(r"obj,(\w+),", text)) | set(re.findall(r"-1=(\w+)", text))
        extra = reachable({o for o in placed if o in object_set}, skip=COMMON_OBJECTS) - common
        if extra:
            lines.append(f"{level.stem}\t" + " ".join(map(str, sorted(extra))))
            sizes.append(sum(sounds[s][1] for s in extra))
    output.write_text("\n".join(lines) + "\n")
    shared = sum(sounds[s][1] for s in common)
    print(f"Room sounds: shared set {len(common)} effects ({shared / 1e6:.1f} MB), {len(sizes)} rooms add up to "
          f"{max(sizes, default=0) / 1e6:.1f} MB (median {sorted(sizes)[len(sizes) // 2] / 1e6 if sizes else 0:.1f} MB)")


if __name__ == "__main__":
    main()
