"""SCREEN's per-enemy loops pass over the enemies their bodies would do nothing for.

Four `with (enemy)` loops in SCREEN's events visit all ~43 East Lab enemies every frame, though most are switched off
(deactivateInstance) and their bodies then only test a condition: the camera's enemy weighting (Step), the
character-surface silhouettes and the shadow pass (Draw_72), and the enemy HP bars (Draw_64). Entering each
instance costs more than the test, about 0.9 ms a frame in all.

`hld_with_skip(kind)` placed just before such a `with` names a filter; the translated `with` asks it about each
instance at the moment it reaches it (the same moment the body would test its condition), and passes over one the
filter proves the body leaves unchanged:
  1  Step_0 camera weighting: not a boss and switched off (`if (boss && ...) ... else if (!deactivateInstance && ...)`).
  2  Draw_72 silhouettes: switched off (`if (!deactivateInstance && ...)`).
  3  Draw_72 shadows: drawToShadowSurf false or switched off (`if (drawToShadowSurf && !deactivateInstance && ...)`).
  4  Draw_64 HP bars, with no scan ping (_ghost == noone): showHp false, or the bar idle: hpUIPinged is the real 0 that
     approach(0, 0, 1) writes back, hpUIPingedCounter the integer 0 the body writes back, and no big hurt enemy
     (maxhp > 12 && hp < maxhp is false).
Truthiness is RValue_toBool, as the translated conditions use; a value that is not a number never skips.

HLDC_WITH_CHECK=1 builds a checking version: nothing is skipped; each instance the filter would skip is snapshotted
and compared after its body ran (all variables and the built-ins), and differences are logged.
HLDC_WITH_FILTER=0 turns it off (the hooks stay, unused).
"""

import os
import re

from runtime_verification_source import replace_once

BUILTINS = r'''
// ===[ Filtered `with` loops (with_filter_source.py) ]===
extern int hldcPendingWithFilter;
static struct { bool ready; int32_t deact, boss, drawToShadowSurf, showHp, ping, pingCount, maxhp, hp; } hldWf;
static GMLReal hldWfGhost;
static unsigned hldWfSkipped[5], hldWfVisited[5];

static int32_t hldWfVar(Runner* runner, const char* name) {
    int32_t fallback = -1;
    for (uint32_t i = 0; i < runner->dataWin->vari.variableCount; ++i) {
        const Variable* v = &runner->dataWin->vari.variables[i];
        if (strcmp(v->name, name) != 0 || v->instanceType == INSTANCE_LOCAL || v->varID < 0) continue;
        if (v->instanceType != INSTANCE_GLOBAL) return v->varID;
        if (fallback < 0) fallback = v->varID;
    }
    return fallback;
}

static inline bool hldWfNum(Instance* inst, int32_t var, RValue* out) {
    if (var < 0) return false;
    *out = Instance_getSelfVar(inst, var);
    return out->type == RVALUE_REAL || out->type == RVALUE_INT32 || out->type == RVALUE_BOOL;
}

static bool hldWfPredict(VMContext* ctx, int kind, Instance* inst) {
    if (!hldWf.ready) {
        Runner* runner = ctx->runner;
        hldWf.deact = hldWfVar(runner, "deactivateInstance");
        hldWf.boss = hldWfVar(runner, "boss");
        hldWf.drawToShadowSurf = hldWfVar(runner, "drawToShadowSurf");
        hldWf.showHp = hldWfVar(runner, "showHp");
        hldWf.ping = hldWfVar(runner, "hpUIPinged");
        hldWf.pingCount = hldWfVar(runner, "hpUIPingedCounter");
        hldWf.maxhp = hldWfVar(runner, "maxhp");
        hldWf.hp = hldWfVar(runner, "hp");
        hldWf.ready = true;
    }
    RValue a, b, c, d;
    switch (kind) {
        case 1:
            return hldWfNum(inst, hldWf.boss, &a) && !RValue_toBool(a) && hldWfNum(inst, hldWf.deact, &b) && RValue_toBool(b);
        case 2:
            return hldWfNum(inst, hldWf.deact, &a) && RValue_toBool(a);
        case 3:
            if (!hldWfNum(inst, hldWf.drawToShadowSurf, &a)) return false;
            if (!RValue_toBool(a)) return true;
            return hldWfNum(inst, hldWf.deact, &b) && RValue_toBool(b);
        case 4: {
            if (hldWfGhost != -4) return false;
            if (!hldWfNum(inst, hldWf.showHp, &a)) return false;
            if (!RValue_toBool(a)) return true;
            if (!hldWfNum(inst, hldWf.ping, &b) || b.type != RVALUE_REAL || b.real != 0 || signbit(b.real)) return false;
            if (!hldWfNum(inst, hldWf.pingCount, &c) || c.type != RVALUE_INT32 || c.int32 != 0) return false;
            if (!hldWfNum(inst, hldWf.maxhp, &d)) return false;
            const GMLReal maxhp = RValue_toReal(d);
            if (maxhp <= 11.99) return true;
            RValue hp;
            return hldWfNum(inst, hldWf.hp, &hp) && RValue_toReal(hp) >= maxhp;  // hp < maxhp is false
        }
    }
    return false;
}

#ifdef HLD_WITH_CHECK
typedef struct { bool used; int depth, kind; Instance* inst; int count; int32_t keys[512]; RValue values[512];
                 float x, y, image; GMLReal depthValue; int32_t sprite; bool visible; } HldWfSnap;
static HldWfSnap hldWfSnaps[4];
static unsigned hldWfChecks, hldWfDiffs;

static void hldWfCompare(HldWfSnap* s) {
    Instance* inst = s->inst;
    bool same = inst->x == s->x && inst->y == s->y && inst->imageIndex == s->image && inst->spriteIndex == s->sprite &&
                inst->visible == s->visible && memcmp(&inst->depth, &s->depthValue, sizeof(s->depthValue)) == 0;
    int now = 0;
    for (uint32_t i = 0; i < inst->selfVars.capacity; ++i) if (inst->selfVars.entries[i].key != INT_RVALUE_HASHMAP_EMPTY_KEY) ++now;
    if (now != s->count) same = false;
    for (int k = 0; k < s->count; ++k) {
        const RValue* v = IntRValueHashMap_findSlot(&inst->selfVars, s->keys[k]);
        const RValue w = s->values[k];
        bool ok = v != nullptr && v->type == w.type;
        if (ok && w.type == RVALUE_REAL) ok = memcmp(&v->real, &w.real, sizeof(w.real)) == 0;
        else if (ok && (w.type == RVALUE_INT32 || w.type == RVALUE_BOOL)) ok = v->int32 == w.int32;
        else if (ok && w.type == RVALUE_STRING) ok = v->string == w.string || (v->string && w.string && strcmp(v->string, w.string) == 0);
        else if (ok && w.type == RVALUE_ARRAY) ok = v->array == w.array;
        if (!ok) {
            same = false;
            if (hldWfDiffs < 30) logError("HLD with check kind=%d inst=%u var=%d type %d->%d\n", s->kind, inst->instanceId, s->keys[k], w.type,
                                          v ? v->type : -1);
        }
    }
    ++hldWfChecks;
    if (!same) ++hldWfDiffs;
    if (hldWfChecks % 20000 == 0) logInfo("HLD with check: %u compared, %u differences\n", hldWfChecks, hldWfDiffs);
    s->used = false;
}

void hldWithCheckFlush(VMContext* ctx, int depth) {
    (void) ctx;
    for (int i = 0; i < 4; ++i) if (hldWfSnaps[i].used && hldWfSnaps[i].depth == depth) hldWfCompare(&hldWfSnaps[i]);
}

bool hldWithSkips(VMContext* ctx, int kind, Instance* inst, int depth) {
    hldWithCheckFlush(ctx, depth);  // the previous instance's body has run
    if (!hldWfPredict(ctx, kind, inst)) return false;
    HldWfSnap* s = nullptr;
    for (int i = 0; i < 4; ++i) if (!hldWfSnaps[i].used) { s = &hldWfSnaps[i]; break; }
    if (s == nullptr) return false;
    s->used = true; s->depth = depth; s->kind = kind; s->inst = inst; s->count = 0;
    for (uint32_t i = 0; i < inst->selfVars.capacity && s->count < 512; ++i) {
        if (inst->selfVars.entries[i].key == INT_RVALUE_HASHMAP_EMPTY_KEY) continue;
        s->keys[s->count] = inst->selfVars.entries[i].key;
        s->values[s->count++] = inst->selfVars.entries[i].value;
    }
    s->x = inst->x; s->y = inst->y; s->image = inst->imageIndex; s->sprite = inst->spriteIndex; s->visible = inst->visible;
    s->depthValue = inst->depth;
    return false;
}
#else
void hldWithCheckFlush(VMContext* ctx, int depth) { (void) ctx; (void) depth; }

bool hldWithSkips(VMContext* ctx, int kind, Instance* inst, int depth) {
    (void) depth;
    const bool skip = hldWfPredict(ctx, kind, inst);
    if (kind >= 1 && kind <= 4) { ++hldWfVisited[kind]; if (skip) ++hldWfSkipped[kind]; }
    return skip;
}
#endif

static RValue builtin_hld_with_skip(VMContext* ctx, RValue* args, int32_t argCount) {
    const int kind = argCount >= 1 ? RValue_toInt32(args[0]) : 0;
    hldWfGhost = argCount >= 2 && (args[1].type == RVALUE_REAL || args[1].type == RVALUE_INT32) ? RValue_toReal(args[1]) : 0;
    hldcPendingWithFilter = kind;
    if (kind == 1 && ctx->runner->frameCount % 900 == 0) {
        logInfo("Vita with filter frame=%d", ctx->runner->frameCount);
        for (int k = 1; k <= 4; ++k) logInfo(" k%d=%u/%u", k, hldWfSkipped[k], hldWfVisited[k]);
        logInfo("\n");
        memset(hldWfSkipped, 0, sizeof(hldWfSkipped));
        memset(hldWfVisited, 0, sizeof(hldWfVisited));
    }
    return RValue_makeUndefined();
}
'''

REWRITES = {
    "gml_Object_SCREEN_Step_0": [("            var enMark = 0;\n            with (enemy)\n",
                                  "            var enMark = 0;\n            hld_with_skip(1);\n            with (enemy)\n")],
    "gml_Object_SCREEN_Draw_72": [("        with (enemy)\n        {\n            if (!deactivateInstance && type != 3",
                                   "        hld_with_skip(2);\n        with (enemy)\n        {\n            if (!deactivateInstance && type != 3"),
                                  ("        with (enemy)\n        {\n            if (drawToShadowSurf && !deactivateInstance",
                                   "        hld_with_skip(3);\n        with (enemy)\n        {\n            if (drawToShadowSurf && !deactivateInstance")],
    "gml_Object_SCREEN_Draw_64": [("with (enemy)\n{\n    if (_ghost != -4 && !boss",
                                   "hld_with_skip(4, _ghost);\nwith (enemy)\n{\n    if (_ghost != -4 && !boss")],
}


def enabled():
    return os.environ.get("HLDC_WITH_FILTER", "1") == "1"


def with_filter_builtins(code):
    if os.environ.get("HLDC_WITH_CHECK") == "1":
        code = "#define HLD_WITH_CHECK\n" + code
    anchor = "static RValue builtin_place_meeting(VMContext* ctx, RValue* args, int32_t argCount) {"
    code = replace_once(code, anchor, BUILTINS + "\n" + anchor)
    register = '    VM_registerBuiltin(ctx, "place_meeting", builtin_place_meeting);'
    return replace_once(code, register, register + '\n    VM_registerBuiltin(ctx, "hld_with_skip", builtin_hld_with_skip);')


def gml_source_rewrite(name, text):
    if not enabled() or name not in REWRITES:
        return text
    for before, after in REWRITES[name]:
        assert text.count(before) == 1, f"{name}: filtered with not found"
        text = text.replace(before, after)
    return text
