"""SCREEN's Begin step skips its safe-container sweeps when there is nothing to sweep.

Each frame SCREEN_Step_1 walks global.allSafeLists, allSafeMaps, allSafeQueues and allSafeStacks (East Lab: about 45
entries each): an entry [container, owner, done] is deleted when done == 1, when its owner no longer exists, or when
its container no longer exists. Most frames none qualifies, and the walk then changes nothing (the loop's locals are
not read afterwards: every later loop starts with its own `var i = 0`). Translated, the walks cost about 0.4 ms.

hld_safe_quiet(entries, ds_type) is true only when every entry is an array of at least three values whose done flag
is exactly 0, whose owner exists (instance_exists's rules) and whose container exists (ds_exists's rules); then the
walk is skipped. Anything else (not arrays, other flag values, a missing owner or container) runs the original walk.

HLDC_SAFE_CHECK=1 builds a checking version: the walks always run, and hld_safe_verify logs a walk that found
something to delete although hld_safe_quiet said it would not.

HLDC_SAFE_SWEEPS=0 turns it off.
"""

import os
import re

from runtime_verification_source import replace_once

ENTRY = "gml_Object_SCREEN_Step_1"
KINDS = {"allSafeLists": "ds_type_list", "allSafeMaps": "ds_type_map", "allSafeQueues": "ds_type_queue",
         "allSafeStacks": "ds_type_stack"}

BUILTINS = r'''
// ===[ Safe-container sweep guard (safe_containers_source.py) ]===
static bool hldSafeExists(Runner* runner, int32_t id) {  // instance_exists
    if (id >= 0 && runner->dataWin->objt.count > (uint32_t) id) {
        Instance** source = runner->instancesByObject[id];
        for (int32_t i = 0; i < (int32_t) arrlen(source); i++) if (source[i]->active) return true;
        return false;
    }
    Instance* inst = hldLookupInstanceId(runner, id);
    return inst != nullptr && inst->active;
}

static bool hldSafeDsExists(Runner* runner, int32_t index, int32_t dsType) {  // ds_exists
    if (dsType == DS_TYPE_MAP) return arrlen(runner->dsMapPool) > index && index >= 0;
    if (dsType == DS_TYPE_LIST) return arrlen(runner->dsListPool) > index && index >= 0 && !runner->dsListPool[index].freed;
    if (dsType == DS_TYPE_STACK) return arrlen(runner->dsStackPool) > index && index >= 0 && !runner->dsStackPool[index].freed;
    if (dsType == DS_TYPE_QUEUE) return arrlen(runner->dsQueuePool) > index && index >= 0 && !runner->dsQueuePool[index].freed;
    return false;
}

static inline bool hldSafeNumber(const RValue* v) {
    return v != nullptr && (v->type == RVALUE_REAL || v->type == RVALUE_INT32 || v->type == RVALUE_BOOL);
}

static unsigned hldSafeQuiets, hldSafeSweeps;

static RValue builtin_hld_safe_quiet(VMContext* ctx, RValue* args, int32_t argCount) {
    if (argCount < 2 || args[0].type != RVALUE_ARRAY || args[0].array == nullptr) return RValue_makeBool(false);
    Runner* runner = ctx->runner;
    const int32_t dsType = RValue_toInt32(args[1]);
    GMLArray* entries = args[0].array;
    const int32_t count = GMLArray_length1D(entries);
    bool quiet = true;
    for (int32_t i = 0; quiet && i < count; ++i) {
        const RValue* entry = GMLArray_slot(entries, i);
        if (entry == nullptr || entry->type != RVALUE_ARRAY || entry->array == nullptr || GMLArray_length1D(entry->array) < 3) {
            quiet = false;
            break;
        }
        const RValue* container = GMLArray_slot(entry->array, 0);
        const RValue* owner = GMLArray_slot(entry->array, 1);
        const RValue* done = GMLArray_slot(entry->array, 2);
        if (!hldSafeNumber(container) || !hldSafeNumber(owner) || !hldSafeNumber(done) || RValue_toReal(*done) != 0) quiet = false;
        else if (!hldSafeExists(runner, RValue_toInt32(*owner))) quiet = false;
        else if (!hldSafeDsExists(runner, RValue_toInt32(*container), dsType)) quiet = false;
    }
    if (quiet) ++hldSafeQuiets; else ++hldSafeSweeps;
    if (runner->frameCount % 900 == 0 && dsType == DS_TYPE_STACK) {
        logInfo("Vita safe sweeps frame=%d skipped=%u run=%u\n", runner->frameCount, hldSafeQuiets, hldSafeSweeps);
        hldSafeQuiets = hldSafeSweeps = 0;
    }
    return RValue_makeBool(quiet);
}

static RValue builtin_hld_safe_verify(VMContext* ctx, RValue* args, int32_t argCount) {
    static unsigned checks, wrong;
    if (argCount < 2) return RValue_makeUndefined();
    ++checks;
    if (RValue_toBool(args[0]) && args[1].type == RVALUE_ARRAY) {
        if (++wrong <= 20) logError("HLD safe sweep check: quiet but the sweep deleted entries (frame %d)\n", ctx->runner->frameCount);
    }
    if (checks % 4000 == 0) logInfo("HLD safe sweep check: %u sweeps, %u wrong\n", checks, wrong);
    return RValue_makeUndefined();
}
'''


def enabled():
    return os.environ.get("HLDC_SAFE_SWEEPS", "1") == "1"


def checking():
    return os.environ.get("HLDC_SAFE_CHECK") == "1"


def with_safe_containers_builtins(code):
    anchor = "static RValue builtin_place_meeting(VMContext* ctx, RValue* args, int32_t argCount) {"
    code = replace_once(code, anchor, BUILTINS + "\n" + anchor)
    register = '    VM_registerBuiltin(ctx, "place_meeting", builtin_place_meeting);'
    return replace_once(code, register, register + '\n    VM_registerBuiltin(ctx, "hld_safe_quiet", builtin_hld_safe_quiet);'
                        '\n    VM_registerBuiltin(ctx, "hld_safe_verify", builtin_hld_safe_verify);')


def gml_source_rewrite(name, text):
    if name != ENTRY or not enabled():
        return text
    for array, ds_type in KINDS.items():
        pattern = re.compile(
            r"^(for \(var i = 0; i < _size; i\+\+\)\n\{\n    var _array = global\." + array + r"\[i\];\n.*?^\}\n"
            r"if \(is_array\(_indexesToDelete\)\)\n\{\n    global\." + array + r" = array_delete\(global\." + array +
            r", _indexesToDelete\);\n\}\n)", re.MULTILINE | re.DOTALL)
        matches = list(pattern.finditer(text))
        assert len(matches) == 1, f"SCREEN_Step_1: {array} sweep not found ({len(matches)})"
        sweep = matches[0].group(1)
        if checking():
            replacement = (f"var _hldQuiet = hld_safe_quiet(global.{array}, {ds_type});\n" + sweep.replace(
                "if (is_array(_indexesToDelete))", "hld_safe_verify(_hldQuiet, _indexesToDelete);\nif (is_array(_indexesToDelete))", 1))
        else:
            body = "".join("    " + line + "\n" if line else "\n" for line in sweep.rstrip("\n").split("\n"))
            replacement = f"if (!hld_safe_quiet(global.{array}, {ds_type}))\n{{\n{body}}}\n"
        text = text[:matches[0].start()] + replacement + text[matches[0].end():]
    return text
