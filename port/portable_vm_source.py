"""The interpreter source as the port builds it: native serialization / native-only / translated GML / native
scripts / compiled entries applied to the transformed vm.c, in the same order as the feedback build. Shared by
build-hldc-vita.py and the player kit (scripts/kit_build.py), so both compile the identical vm-portable.c."""
import json
import os
from pathlib import Path

HLDC_ENTRIES = json.loads(os.environ.get("HLDC_ENTRIES", "[]"))
HLDC_NATIVE_SERIALIZE = os.environ.get("HLDC_NATIVE_SERIALIZE") == "1"
HLDC_NATIVE_SCRIPTS = os.environ.get("HLDC_NATIVE_SCRIPTS") == "1"
HLDC_NATIVE_ONLY = os.environ.get("HLDC_NATIVE_ONLY") == "1"
HLDC_TRANSLATE = os.environ.get("HLDC_TRANSLATE")
PART_SOURCES = []


def portable_vm_source(generated):
    """vm.c as the port builds it: native serialization / native-only / translated GML / native scripts / compiled
    entries applied in the same order as the feedback build."""
    if HLDC_NATIVE_SERIALIZE:
        from native_serialize_source import with_native_serialize
        generated = with_native_serialize(generated)
    if HLDC_NATIVE_ONLY:
        from native_only_source import with_native_only_vm
        generated = with_native_only_vm(generated)
    if HLDC_TRANSLATE:
        from translated_gml_source import all_entries, with_translated_gml
        names = all_entries() if HLDC_TRANSLATE == "all" else \
            [line.strip() for line in Path(HLDC_TRANSLATE).read_text().splitlines() if line.strip()]
        generated, parts = with_translated_gml(generated, names, stats=os.environ.get("HLDC_STATS") == "1")
        PART_SOURCES[:] = parts
    if HLDC_NATIVE_SCRIPTS:
        from native_scripts_source import with_native_scripts
        generated = with_native_scripts(generated)
        from native_scenery_loop_source import enabled as scenery_loop_enabled, with_scenery_loop_vm
        if scenery_loop_enabled():
            generated = with_scenery_loop_vm(generated)
        if os.environ.get("HLDC_IDLE_STEPS", "0") == "1":
            from idle_steps_source import with_idle_steps
            generated = with_idle_steps(generated, checked=os.environ.get("HLDC_IDLE_CHECK") == "1")
    if HLDC_ENTRIES:
        from gml_compiler_source import with_compiled_gml
        generated = with_compiled_gml(generated, HLDC_ENTRIES)
    if HLDC_TRANSLATE:
        from level_load_source import with_level_load
        generated = with_level_load(generated)
    # Last, so its code is appended after everything the steps above add: no profiled line moves.
    from music_sync_group_source import with_music_sync_groups
    return with_music_sync_groups(generated)  # the game's music needs audio sync groups (engine has none)
