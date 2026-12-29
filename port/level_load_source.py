"""Native shortcuts for the two scripts that dominate a room's start (LevelLoad).

A .lvl line gives each object its saved properties as text. gml_Script_SerializeVar takes one property out of that
text a character at a time, eleven times per piece of scenery: ~0.8 s of the ~2 s that town's start takes.
gml_Script_FindObjFromCid turns a saved link into an instance by calling a script on every instance: ~0.24 s.

native_serialize_source already had SerializeVar's load path in C, hooked where the interpreter starts a script.
Translated code calls translated scripts directly, so that hook was never reached. Here both shortcuts sit in the
translated-code table instead, in front of the translated script, which still runs for anything they do not handle.

HLDC_CHECK_LEVEL_LOAD=1 builds a checking version: it computes the native answer, runs the script, and compares the
result and the remaining text, logging any difference."""

import os
import re

from native_serialize_source import NATIVE as SERIALIZE
from runtime_verification_source import replace_once

SHORTCUTS = r"""
// ===[ Room start shortcuts (level_load_source.py) ]===
static struct { const VMContext* context; int32_t editorType, cid; } hldFind;

static bool hldFindBind(VMContext* ctx) {
    if (hldFind.context != ctx) {
        hldFind.context = ctx;
        hldFind.editorType = hldFind.cid = -1;
        if (ctx->dataWin->gen8.gameID == 742741103 && ctx->dataWin->gen8.wadVersion == 15)
            forEach(Variable, variable, ctx->dataWin->vari.variables, ctx->dataWin->vari.variableCount) {
                if (variable->instanceType != INSTANCE_SELF) continue;
                if (strcmp(variable->name, "editorType") == 0) hldFind.editorType = variable->varID;
                if (strcmp(variable->name, "cid") == 0) hldFind.cid = variable->varID;
            }
    }
    return hldFind.editorType >= 0 && hldFind.cid >= 0;
}

static inline bool hldFindNumber(RValue value) { return value.type == RVALUE_REAL || value.type == RVALUE_INT32 || value.type == RVALUE_BOOL; }

// with (all) { if (IsEditorType(id)) { if (cid == _cid) return id; } } return -4; nothing in it changes any state.
static bool hldFindCompute(VMContext* ctx, const RValue* args, int32_t argc, RValue* result) {
    if (argc != 1 || args == nullptr || !hldFindNumber(args[0]) || !hldFindBind(ctx)) return false;
    const GMLReal wanted = RValue_toReal(args[0]);
    Instance** all = ctx->runner->instances;
    const int32_t count = (int32_t) arrlen(all);
    for (int32_t i = 0; i < count; ++i) {
        if (!all[i]->active) continue;
        const RValue cid = Instance_getSelfVar(all[i], hldFind.cid);
        if (hldFindNumber(cid)) {
            const GMLReal apart = RValue_toReal(cid) - wanted;
            if (apart >= 1.0 || apart <= -1.0) continue;  // cannot compare equal, whatever its editorType
        }
        const RValue editor = Instance_getSelfVar(all[i], hldFind.editorType);
        if (!hldFindNumber(editor)) return false;
        if (!RValue_toBool(editor)) continue;
        if (!hldFindNumber(cid)) return false;
        if (RValue_toReal(cid) != wanted) return false;  // nearly equal: the script's own comparison decides
        *result = RValue_makeReal((GMLReal) all[i]->instanceId);
        result->gmlStackType = GML_TYPE_VARIABLE;
        return true;
    }
    *result = RValue_makeInt32(-4);
    result->gmlStackType = GML_TYPE_VARIABLE;
    return true;
}

#ifdef HLD_CHECK_LEVEL_LOAD
static bool hldSameValue(RValue a, RValue b) {
    if (a.type != b.type || a.gmlStackType != b.gmlStackType) return false;
    if (a.type == RVALUE_STRING) return strcmp(a.string, b.string) == 0;
    if (a.type == RVALUE_REAL) return memcmp(&a.real, &b.real, sizeof(GMLReal)) == 0;
    return a.int32 == b.int32;
}
static void hldLevelChecked(const char* name, unsigned* counts, bool native, bool same, RValue got, RValue expected) {
    ++counts[0]; counts[1] += !native; counts[2] += !same;
    if (!same && counts[2] <= 20) logWarn("HLD level load: %s differs type %d/%d stack %d/%d value %g/%g\n", name, got.type, expected.type,
        got.gmlStackType, expected.gmlStackType, got.type == RVALUE_STRING ? 0.0 : (double) RValue_toReal(got),
        expected.type == RVALUE_STRING ? 0.0 : (double) RValue_toReal(expected));
    if (counts[0] % (name[0] == 'F' ? 20 : 1000) == 0) logInfo("HLD level load: %s checked=%u to_script=%u different=%u\n", name, counts[0], counts[1], counts[2]);
}
#endif

RValue SERIALIZE_FN(VMContext*, Instance*, Instance*, RValue*, int32_t, int32_t, int32_t, int32_t);
static RValue hldLevelSerializeVar(VMContext* ctx, Instance* self, Instance* other, RValue* args, int32_t argc,
                                   int32_t eventObject, int32_t eventType, int32_t eventSubtype) {
    RValue native;
    char* updated = nullptr;
    const bool handled = hldSerializeBind(ctx) && hldSerializeCompute(ctx, args, argc, &native, &updated);
#ifdef HLD_CHECK_LEVEL_LOAD
    static unsigned counts[3];
    if (handled && updated == nullptr) updated = safeStrdup(Instance_getSelfVar(ctx->globalScopeInstance, hldSerialize.serializedId).string);
    RValue result = SERIALIZE_FN(ctx, self, other, args, argc, eventObject, eventType, eventSubtype);
    bool same = true;
    if (handled) {
        const RValue text = Instance_getSelfVar(ctx->globalScopeInstance, hldSerialize.serializedId);
        same = hldSameValue(native, result) && text.type == RVALUE_STRING && strcmp(text.string, updated) == 0;
    }
    hldLevelChecked("SerializeVar", counts, handled, same, handled ? native : result, result);
    if (handled) { RValue_free(&native); free(updated); }
    return result;
#else
    if (handled) {
        hldSerializeApply(ctx, updated);
        ctx->savearefBalance = 0;
        return native;
    }
    return SERIALIZE_FN(ctx, self, other, args, argc, eventObject, eventType, eventSubtype);
#endif
}

RValue FIND_FN(VMContext*, Instance*, Instance*, RValue*, int32_t, int32_t, int32_t, int32_t);
static RValue hldLevelFindObjFromCid(VMContext* ctx, Instance* self, Instance* other, RValue* args, int32_t argc,
                                     int32_t eventObject, int32_t eventType, int32_t eventSubtype) {
    RValue native;
    const bool handled = hldFindCompute(ctx, args, argc, &native);
#ifdef HLD_CHECK_LEVEL_LOAD
    static unsigned counts[3];
    RValue result = FIND_FN(ctx, self, other, args, argc, eventObject, eventType, eventSubtype);
    hldLevelChecked("FindObjFromCid", counts, handled, !handled || hldSameValue(native, result), handled ? native : result, result);
    return result;
#else
    if (handled) { ctx->savearefBalance = 0; return native; }
    return FIND_FN(ctx, self, other, args, argc, eventObject, eventType, eventSubtype);
#endif
}
"""

DECLARE = ("static RValue {0}(VMContext*, Instance*, Instance*, RValue*, int32_t, int32_t, int32_t, int32_t); ")
TABLE = "static const struct { const char* name; HldcFunction function; } hldcTable[] = {"


def with_level_load(code):
    functions = {}
    for script, shortcut in (("SerializeVar", "hldLevelSerializeVar"), ("FindObjFromCid", "hldLevelFindObjFromCid")):
        entry = re.search(r'\{"gml_Script_' + script + r'", (hldc_\d+)\}', code)
        if entry is None:  # not translated in this build: nothing calls past the interpreter's hook
            return code
        functions[script] = entry.group(1)
        code = replace_once(code, entry.group(0), f'{{"gml_Script_{script}", {shortcut}}}')
    code = replace_once(code, TABLE, DECLARE.format("hldLevelSerializeVar") + DECLARE.format("hldLevelFindObjFromCid") + TABLE)
    serialize = "" if "static bool hldSerializeBind(VMContext* ctx) {" in code else \
        SERIALIZE[:SERIALIZE.index("#ifdef HLD_CHECK_NATIVE_SERIALIZE")]
    check = "#define HLD_CHECK_LEVEL_LOAD\n" if os.environ.get("HLDC_CHECK_LEVEL_LOAD") == "1" else ""
    return code + "\n" + check + serialize + SHORTCUTS.replace("SERIALIZE_FN", functions["SerializeVar"]) \
        .replace("FIND_FN", functions["FindObjFromCid"])
