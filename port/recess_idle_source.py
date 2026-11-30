"""A recessing block at rest skips its update: the native check answers what the script would conclude.

SCREEN's End step runs RecessingScenery_Step for every recessing block every frame (East Lab: about 0.9 ms). A block
at rest (sunk and switched off, or raised and switched on) only runs CaseCheck(), stores its result in
caseCheckStore, and exits. The bytecode interpreter had a shortcut for this (vm "resting scenery"), but the script is
translated now and the shortcut never runs.

hld_recess_idle(), placed first in the script (`if (hld_recess_idle()) exit;`), is true only when the script would
change nothing and return nothing:
  - the room has run more than five frames (before that it sets height and hideT);
  - CaseCheck() would only rewrite usesCaseChecking (already the integer 1) with the editor off, and return a value
    caseCheckStore already holds with the same type: no case script (-1), a finished case (state 3: 0), or a waiting
    case (state 0) that does not fire: a linked-case reaction whose links have not fired, or a no-objects case;
  - paused (the script exits after CaseCheck), or at rest: sunk (height 0, result 0, no mask, hideT > 50) or raised
    (height == maxHeight, result true, mask == sprite).
Anything else, or a value that is not a number, runs the script.

HLDC_RECESS_CHECK=1 builds a checking version: the script always runs; each block the check called idle is
snapshotted and compared after its update (all variables and the built-ins). HLDC_RECESS_IDLE=0 turns it off.
"""

import os

from runtime_verification_source import replace_once

ENTRY = "gml_Script_RecessingScenery_Step"

BUILTINS = r'''
// ===[ Resting recessing blocks (recess_idle_source.py) ]===
static struct {
    bool ready;
    int32_t uses, script, state, check, arg, links, caseLinkReact, caseNoObjects, canEdit, roomT, gamePause, allPause,
            roomSelect, store, height, maxHeight, hideT, sprNone, screen, linkArg;
} hldRi;
bool hldLinkedCaseQuery(VMContext* ctx, Instance* self, int32_t* returnedOut, RValue* linkArgOut, bool* writeArgOut);  // native_scripts_source
bool hldStableCaseQuery(VMContext* ctx, Instance* inst, int32_t* returned);  // stable-case.inc
static unsigned hldRiIdle, hldRiRun, hldRiWhy[16];
static int hldRiLastWhy;

static int32_t hldRiVar(Runner* runner, const char* name, bool global) {
    int32_t fallback = -1;
    for (uint32_t i = 0; i < runner->dataWin->vari.variableCount; ++i) {
        const Variable* v = &runner->dataWin->vari.variables[i];
        if (strcmp(v->name, name) != 0 || v->instanceType == INSTANCE_LOCAL || v->varID < 0) continue;
        if ((v->instanceType == INSTANCE_GLOBAL) == global) return v->varID;
        if (fallback < 0) fallback = v->varID;
    }
    return fallback;
}

static bool hldRiNum(Instance* inst, int32_t var, GMLReal* out) {
    if (inst == nullptr || var < 0) return false;
    const RValue v = Instance_getSelfVar(inst, var);
    if (v.type != RVALUE_REAL && v.type != RVALUE_INT32 && v.type != RVALUE_BOOL) return false;
    *out = RValue_toReal(v);
    return isfinite(*out);
}

static void hldRiBind(VMContext* ctx) {
    Runner* runner = ctx->runner;
    hldRi.uses = hldRiVar(runner, "usesCaseChecking", false);
    hldRi.script = hldRiVar(runner, "caseScript", false);
    hldRi.state = hldRiVar(runner, "caseState", false);
    hldRi.check = hldRiVar(runner, "caseCheck", false);
    hldRi.arg = hldRiVar(runner, "caseArg", false);
    hldRi.links = hldRiVar(runner, "linkID", false);
    hldRi.caseLinkReact = hldRiVar(runner, "CASE_LINKCASEREACT", true);
    hldRi.caseNoObjects = hldRiVar(runner, "CASE_NOOBJECTS", true);
    hldRi.canEdit = hldRiVar(runner, "canEdit", true);
    hldRi.roomT = hldRiVar(runner, "roomT", true);
    hldRi.gamePause = hldRiVar(runner, "gamePause", true);
    hldRi.allPause = hldRiVar(runner, "allPause", true);
    hldRi.roomSelect = hldRiVar(runner, "roomSelect", false);
    hldRi.store = hldRiVar(runner, "caseCheckStore", false);
    hldRi.height = hldRiVar(runner, "height", false);
    hldRi.maxHeight = hldRiVar(runner, "maxHeight", false);
    hldRi.hideT = hldRiVar(runner, "hideT", false);
    hldRi.linkArg = hldRiVar(runner, "linkArg", false);
    hldRi.sprNone = -1;
    for (uint32_t i = 0; i < runner->dataWin->sprt.count; ++i)
        if (runner->dataWin->sprt.sprites[i].name != nullptr && strcmp(runner->dataWin->sprt.sprites[i].name, "spr_none") == 0) {
            hldRi.sprNone = (int32_t) i;
            break;
        }
    hldRi.screen = -1;
    for (uint32_t i = 0; i < runner->dataWin->objt.count; ++i)
        if (strcmp(runner->dataWin->objt.objects[i].name, "SCREEN") == 0) { hldRi.screen = (int32_t) i; break; }
    hldRi.ready = true;
}

// CaseCheck()'s linked-case reaction in state 0 that does not fire (_ret stays 0: no writes, returns 0).
static bool hldRiLinksQuiet(VMContext* ctx, Instance* inst, GMLReal arg) {
    const RValue links = Instance_getSelfVar(inst, hldRi.links);
    if (links.type != RVALUE_ARRAY) return links.type == RVALUE_REAL || links.type == RVALUE_INT32;  // not an array
    if (links.array == nullptr) return false;
    const int32_t count = GMLArray_length1D(links.array);
    bool ret = false;
    for (int32_t i = 0; i < count; ++i) {
        const RValue* entry = GMLArray_slot(links.array, i);
        if (entry == nullptr || !(entry->type == RVALUE_REAL || entry->type == RVALUE_INT32)) return false;
        const GMLReal idNumber = RValue_toReal(*entry);
        const int32_t id = (int32_t) idNumber;
        if ((GMLReal) id != idNumber) return false;
        if (id >= 0 && id < INSTANCE_ID_BASE) return false;  // an object index
        Instance* link = id >= INSTANCE_ID_BASE ? hldLookupInstanceId(ctx->runner, id) : nullptr;
        if (link == nullptr || !link->active) continue;       // instance_exists is false
        GMLReal linkState;
        if (!hldRiNum(link, hldRi.state, &linkState)) return false;
        const bool fired = linkState == 2;
        if (arg >= 0) { if ((GMLReal) i == arg && fired) { ret = true; break; } }
        else if (arg == -1) { if (fired) { ret = true; break; } }
        else if (fired) ret = true;
        else { ret = false; break; }
    }
    return !ret;
}

static bool hldRiSame(RValue a, RValue b) {
    if (a.type != b.type) return false;
    if (a.type == RVALUE_REAL) return memcmp(&a.real, &b.real, sizeof(a.real)) == 0;
    if (a.type == RVALUE_INT32 || a.type == RVALUE_BOOL) return a.int32 == b.int32;
    if (a.type == RVALUE_UNDEFINED) return true;
    return false;
}

// The value CaseCheck() would return without writing anything (other than usesCaseChecking = 1, already so), or false.
static bool hldRiCaseQuiet(VMContext* ctx, Instance* inst, int32_t* value) {
    Instance* global = ctx->globalScopeInstance;
    const RValue uses = Instance_getSelfVar(inst, hldRi.uses);
    // The native shortcut (linked cases in states 0 and 2) writes usesCaseChecking = 1.0 and maybe linkArg.
    int32_t returned;
    RValue linkArgument;
    bool writeArgument;
    if (hldRi.linkArg >= 0 && hldLinkedCaseQuery(ctx, inst, &returned, &linkArgument, &writeArgument)) {
        hldRiLastWhy = 12;
        if (!(uses.type == RVALUE_REAL && uses.real == 1.0)) return false;
        hldRiLastWhy = 14;
        if (writeArgument && !hldRiSame(Instance_getSelfVar(inst, hldRi.linkArg), linkArgument)) return false;
        *value = returned;
        return true;
    }
    // Next the stable-case shortcut (no case, a finished case, an unmet waiting case): usesCaseChecking = 1.0.
    if (hldStableCaseQuery(ctx, inst, &returned)) {
        hldRiLastWhy = 3;
        if (!(uses.type == RVALUE_REAL && uses.real == 1.0)) return false;
        *value = returned;
        return true;
    }
    // Otherwise the translated script runs: usesCaseChecking = 1 (an integer).
    hldRiLastWhy = 1 + (uses.type == RVALUE_REAL ? 10 : 0);
    if (!(uses.type == RVALUE_INT32 && uses.int32 == 1)) return false;
    hldRiLastWhy = 2;
    const RValue canEdit = Instance_getSelfVar(global, hldRi.canEdit);
    if (!(canEdit.type == RVALUE_REAL || canEdit.type == RVALUE_INT32 || canEdit.type == RVALUE_BOOL) || RValue_toBool(canEdit)) return false;
    GMLReal script, state;
    if (!hldRiNum(inst, hldRi.script, &script)) return false;
    if (script == 0) { *value = -1; return true; }
    hldRiLastWhy = 3;
    if (!hldRiNum(inst, hldRi.state, &state)) return false;
    if (state == 3) { *value = 0; return true; }
    hldRiLastWhy = 4;
    if (state != 0) return false;
    hldRiLastWhy = 5;
    GMLReal check, arg, react, noObjects;
    if (!hldRiNum(inst, hldRi.check, &check) || !hldRiNum(inst, hldRi.arg, &arg)) return false;
    bool ret;
    if (hldRiNum(global, hldRi.caseLinkReact, &react) && script == react) {
        if (!hldRiLinksQuiet(ctx, inst, arg)) return false;
        ret = false;
    } else if (hldRiNum(global, hldRi.caseNoObjects, &noObjects) && script == noObjects) {
        GMLReal roomT;
        if (!hldRiNum(global, hldRi.roomT, &roomT)) return false;
        ret = false;
        if (roomT > 2 && arg >= 0) {
            const int32_t target = (int32_t) arg;
            if ((GMLReal) target != arg) return false;
            bool exists = false;
            Runner* runner = ctx->runner;
            if ((uint32_t) target < runner->dataWin->objt.count) {
                Instance** list = runner->instancesByObject[target];
                for (int32_t i = 0; i < (int32_t) arrlen(list); ++i) if (list[i]->active) { exists = true; break; }
            } else {
                Instance* found = hldLookupInstanceId(runner, target);
                exists = found != nullptr && found->active;
            }
            ret = !exists;
        }
    } else {
        hldRiLastWhy = 6;
        return false;
    }
    hldRiLastWhy = 7;
    if ((ret ? 1.0 : 0.0) == check) return false;  // it fires: caseState changes
    *value = 0;
    return true;
}

static bool hldRiPredict(VMContext* ctx, Instance* inst) {
    if (!hldRi.ready) hldRiBind(ctx);
    if (inst == nullptr || hldRi.store < 0 || hldRi.height < 0 || hldRi.maxHeight < 0 || hldRi.hideT < 0 || hldRi.sprNone < 0 ||
        hldRi.uses < 0 || hldRi.script < 0 || hldRi.state < 0 || hldRi.canEdit < 0 || hldRi.roomT < 0) return false;
    Instance* global = ctx->globalScopeInstance;
    GMLReal roomT;
    if (!hldRiNum(global, hldRi.roomT, &roomT) || !(roomT > 5)) return false;
    int32_t value;
    hldRiLastWhy = 0;
    if (!hldRiCaseQuiet(ctx, inst, &value)) return false;
    const RValue stored = Instance_getSelfVar(inst, hldRi.store);
    hldRiLastWhy = 8 + (stored.type == RVALUE_REAL ? 4 : 0);
    if (!(stored.type == RVALUE_INT32 && stored.int32 == value)) return false;  // caseCheckStore = CaseCheck() (an integer)
    hldRiLastWhy = 9;
    // ActionIsPaused(): the script exits right after CaseCheck.
    GMLReal gamePause, allPause, roomSelect;
    Instance* screen = nullptr;
    if (hldRi.screen >= 0 && (uint32_t) hldRi.screen < ctx->dataWin->objt.count) {
        Instance** list = ctx->runner->instancesByObject[hldRi.screen];
        if (arrlen(list) > 0) screen = list[0];
    }
    if (!hldRiNum(global, hldRi.gamePause, &gamePause) || !hldRiNum(global, hldRi.allPause, &allPause) ||
        !hldRiNum(screen, hldRi.roomSelect, &roomSelect)) return false;
    const GMLReal epsilon = ctx->runner->mathEpsilon;
    if (GMLReal_fabs(gamePause - 1) <= epsilon || allPause > 0 || GMLReal_fabs(roomSelect - 1) <= epsilon) return true;
    GMLReal height, maxHeight, hideT;
    hldRiLastWhy = 10;
    if (!hldRiNum(inst, hldRi.height, &height) || !hldRiNum(inst, hldRi.maxHeight, &maxHeight)) return false;
    hldRiLastWhy = 13;
    if (height == 0 && value == 0 && inst->maskIndex == hldRi.sprNone) {  // sunk
        return hldRiNum(inst, hldRi.hideT, &hideT) && hideT > 50.5;
    }
    return height == maxHeight && value > 0 && inst->maskIndex == inst->spriteIndex;  // raised (-1 is not true)
}

#ifdef HLD_RECESS_CHECK
static struct { bool used; Instance* inst; int count; int32_t keys[512]; RValue values[512]; float x, y, image; GMLReal depth;
                int32_t sprite, mask; bool visible; } hldRiSnap;
static unsigned hldRiChecks, hldRiDiffs;

static void hldRiCompare(void) {
    if (!hldRiSnap.used) return;
    hldRiSnap.used = false;
    Instance* inst = hldRiSnap.inst;
    bool same = inst->x == hldRiSnap.x && inst->y == hldRiSnap.y && inst->imageIndex == hldRiSnap.image &&
                inst->spriteIndex == hldRiSnap.sprite && inst->maskIndex == hldRiSnap.mask && inst->visible == hldRiSnap.visible &&
                memcmp(&inst->depth, &hldRiSnap.depth, sizeof(hldRiSnap.depth)) == 0;
    int now = 0;
    for (uint32_t i = 0; i < inst->selfVars.capacity; ++i) if (inst->selfVars.entries[i].key != INT_RVALUE_HASHMAP_EMPTY_KEY) ++now;
    if (now != hldRiSnap.count) same = false;
    for (int k = 0; k < hldRiSnap.count; ++k) {
        const RValue* v = IntRValueHashMap_findSlot(&inst->selfVars, hldRiSnap.keys[k]);
        const RValue w = hldRiSnap.values[k];
        bool ok = v != nullptr && v->type == w.type;
        if (ok && w.type == RVALUE_REAL) ok = memcmp(&v->real, &w.real, sizeof(w.real)) == 0;
        else if (ok && (w.type == RVALUE_INT32 || w.type == RVALUE_BOOL)) ok = v->int32 == w.int32;
        else if (ok && w.type == RVALUE_STRING) ok = v->string == w.string || (v->string && w.string && strcmp(v->string, w.string) == 0);
        else if (ok && w.type == RVALUE_ARRAY) ok = v->array == w.array;
        if (!ok) {
            same = false;
            if (hldRiDiffs < 30) logError("HLD recess check inst=%u var=%d type %d->%d\n", inst->instanceId, hldRiSnap.keys[k], w.type,
                                          v ? v->type : -1);
        }
    }
    ++hldRiChecks;
    if (!same) ++hldRiDiffs;
    if (hldRiChecks % 5000 == 0) logInfo("HLD recess check: %u compared, %u differences\n", hldRiChecks, hldRiDiffs);
}
#endif

static RValue builtin_hld_recess_idle(VMContext* ctx, MAYBE_UNUSED RValue* args, MAYBE_UNUSED int32_t argCount) {
    Instance* inst = ctx->currentCallFrame->self;
    hldRiLastWhy = 15;
    const bool idle = hldRiPredict(ctx, inst);
    if (idle) ++hldRiIdle; else { ++hldRiRun; ++hldRiWhy[hldRiLastWhy & 15]; }
    if (ctx->runner->frameCount % 900 == 0 && hldRiIdle + hldRiRun > 0) {
        static int reported = -1;
        if (reported != ctx->runner->frameCount) {
            reported = ctx->runner->frameCount;
            logInfo("Vita resting recess frame=%d idle=%u run=%u why", ctx->runner->frameCount, hldRiIdle, hldRiRun);
            for (int k = 0; k < 16; ++k) if (hldRiWhy[k]) logInfo(" %d:%u", k, hldRiWhy[k]);
            logInfo("\n");
            hldRiIdle = hldRiRun = 0;
            memset(hldRiWhy, 0, sizeof(hldRiWhy));
        }
    }
#ifdef HLD_RECESS_CHECK
    hldRiCompare();  // the previous block's update has run
    if (idle) {
        hldRiSnap.used = true;
        hldRiSnap.inst = inst;
        hldRiSnap.count = 0;
        for (uint32_t i = 0; i < inst->selfVars.capacity && hldRiSnap.count < 512; ++i) {
            if (inst->selfVars.entries[i].key == INT_RVALUE_HASHMAP_EMPTY_KEY) continue;
            hldRiSnap.keys[hldRiSnap.count] = inst->selfVars.entries[i].key;
            hldRiSnap.values[hldRiSnap.count++] = inst->selfVars.entries[i].value;
        }
        hldRiSnap.x = inst->x; hldRiSnap.y = inst->y; hldRiSnap.image = inst->imageIndex; hldRiSnap.depth = inst->depth;
        hldRiSnap.sprite = inst->spriteIndex; hldRiSnap.mask = inst->maskIndex; hldRiSnap.visible = inst->visible;
    }
    return RValue_makeBool(false);
#else
    return RValue_makeBool(idle);
#endif
}
'''


def enabled():
    return os.environ.get("HLDC_RECESS_IDLE", "1") == "1"


def with_recess_idle_builtins(code):
    if os.environ.get("HLDC_RECESS_CHECK") == "1":
        code = "#define HLD_RECESS_CHECK\n" + code
    anchor = "static RValue builtin_place_meeting(VMContext* ctx, RValue* args, int32_t argCount) {"
    code = replace_once(code, anchor, BUILTINS + "\n" + anchor)
    register = '    VM_registerBuiltin(ctx, "place_meeting", builtin_place_meeting);'
    return replace_once(code, register, register + '\n    VM_registerBuiltin(ctx, "hld_recess_idle", builtin_hld_recess_idle);')


def gml_source_rewrite(name, text):
    if name != ENTRY or not enabled():
        return text
    return "if (hld_recess_idle())\n{\n    exit;\n}\n" + text
