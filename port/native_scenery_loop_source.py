"""SCREEN's End step: its pass over every Scenery instance runs as one native loop.

Each frame SCREEN_Step_2 walks all Scenery (East Lab: about 1,100): a quarter of them update deactivateInstance from
the view and visible from Scenery_IsVisible(0); recessing blocks run RecessingScenery_Step, the others Scenery_Step;
the active ones are appended to the seven global.ScDraw_* draw lists. Interpreted with the bytecode fast paths this
took about 2.3 ms besides the scripts it calls. hld_scenery_pass does the same walk natively, in the same order (the
translated `with` iteration itself), with the same writes and the same script calls; Scenery_Step is skipped only
where it provably does nothing (no safe child, not a sticker, editor off).

The GML becomes `if (!hld_scenery_pass(group, vx1, vx2, vy1, vy2)) { with (Scenery) { ...original... } }`: the native
pass declines (and the original loop runs) while editing or when a value it reads is not a number. SCREEN_Step_2 must
be translated (it is added to the translated entries when this is on).

HLDC_SCENERY_CHECK=1 builds a checking version: the original loop runs, then hld_scenery_check recomputes what the
native pass would have produced (group flags, visibility, the seven lists) and logs any difference.
"""

import os
import re

from runtime_verification_source import replace_once

ENTRY = "gml_Object_SCREEN_Step_2"

NATIVE = r'''
// ===[ Native Scenery pass for SCREEN's End step (native_scenery_loop_source.py) ]===
static struct {
    const VMContext* context;
    bool ok;
    int32_t scenery, recessing;
    int32_t deactivate, x1, x2, y1, y2, editorHidden, bg, flr, fg, lvl, safeChild, sticker;
    int32_t canEdit, roomPrinting, roomT;
    uint32_t lists[7];  // flr0, flr1, flr05, bg0, bg1, fg0, fg1
    unsigned passes, declines;
} hldSc;
enum { HLD_SC_FLR0, HLD_SC_FLR1, HLD_SC_FLR05, HLD_SC_BG0, HLD_SC_BG1, HLD_SC_FG0, HLD_SC_FG1 };
static const char* const hldScListNames[7] = {"ScDraw_flr0", "ScDraw_flr1", "ScDraw_flr05", "ScDraw_bg0", "ScDraw_bg1",
                                              "ScDraw_fg0", "ScDraw_fg1"};

static int32_t hldScVar(VMContext* ctx, const char* name, bool global) {
    int32_t fallback = -1;
    for (uint32_t i = 0; i < ctx->dataWin->vari.variableCount; ++i) {
        const Variable* v = &ctx->dataWin->vari.variables[i];
        if (strcmp(v->name, name) != 0 || v->instanceType == INSTANCE_LOCAL || v->varID < 0) continue;
        if ((v->instanceType == INSTANCE_GLOBAL) == global) return v->varID;
        if (fallback < 0) fallback = v->varID;
    }
    return fallback;
}

static void hldScBind(VMContext* ctx) {
    memset(&hldSc, 0, sizeof(hldSc));
    hldSc.context = ctx;
    hldSc.scenery = hldSc.recessing = -1;
    for (uint32_t i = 0; i < ctx->dataWin->objt.count; ++i) {
        if (strcmp(ctx->dataWin->objt.objects[i].name, "Scenery") == 0) hldSc.scenery = (int32_t) i;
        if (strcmp(ctx->dataWin->objt.objects[i].name, "RecessingScenery") == 0) hldSc.recessing = (int32_t) i;
    }
    struct { int32_t* id; const char* name; bool global; } vars[] = {
        {&hldSc.deactivate, "deactivateInstance", false}, {&hldSc.x1, "x1", false}, {&hldSc.x2, "x2", false},
        {&hldSc.y1, "y1", false}, {&hldSc.y2, "y2", false}, {&hldSc.editorHidden, "editorHidden", false},
        {&hldSc.bg, "bg", false}, {&hldSc.flr, "flr", false}, {&hldSc.fg, "fg", false}, {&hldSc.lvl, "lvl", false},
        {&hldSc.safeChild, "safeChild", false}, {&hldSc.sticker, "sticker", false},
        {&hldSc.canEdit, "canEdit", true}, {&hldSc.roomPrinting, "roomPrinting", true}, {&hldSc.roomT, "roomT", true},
    };
    for (size_t i = 0; i < sizeof(vars) / sizeof(*vars); ++i) {
        *vars[i].id = hldScVar(ctx, vars[i].name, vars[i].global);
        if (*vars[i].id < 0) { logInfo("HLD: scenery pass off (no variable %s)\n", vars[i].name); return; }
    }
    for (int k = 0; k < 7; ++k) hldSc.lists[k] = hldcVarRef(ctx, hldScListNames[k], true);
    hldSc.ok = hldSc.scenery >= 0 && hldSc.recessing >= 0;
    logInfo("HLD: native scenery pass %s\n", hldSc.ok ? "bound" : "off (objects)");
}

static inline bool hldScNumber(RValue value, GMLReal* out) {
    if (value.type != RVALUE_REAL && value.type != RVALUE_INT32 && value.type != RVALUE_BOOL) return false;
    *out = RValue_toReal(value);
    return true;
}

// Variable slots by (layout, variable), as translated code caches them per site: a hash lookup per read cost
// about 0.4 us here, which over 1,100 instances was slower than the loop it replaced.
typedef struct { const IntRValueShape* shape; int32_t var; int32_t slot; } HldScSlotCache;
static HldScSlotCache hldScSlots[512];

static inline RValue* hldScSlot(Instance* inst, int32_t var) {
    const IntRValueShape* shape = inst->selfVars.shape;
    if (shape == nullptr) return nullptr;
    HldScSlotCache* c = &hldScSlots[(((uintptr_t) shape >> 4) * 31u + (uint32_t) var * 2654435761u) & 511u];
    if (c->shape != shape || c->var != var) {
        c->shape = shape;
        c->var = var;
        c->slot = IntRValueShape_slotOf(shape, var);
    }
    return c->slot >= 0 ? &inst->selfVars.entries[c->slot].value : nullptr;
}

static inline bool hldScGet(Instance* inst, int32_t var, GMLReal* out) {
    const RValue* slot = hldScSlot(inst, var);
    return slot != nullptr && hldScNumber(*slot, out);
}

// deactivateInstance = n, as translated code writes a variable the instance already has (else the engine's insert).
static inline void hldScSetInt(Instance* inst, int32_t var, int32_t value) {
    RValue* slot = hldScSlot(inst, var);
    if (slot == nullptr) { Instance_setSelfVar(inst, var, RValue_makeInt32(value)); return; }
    RValue_free(slot);
    *slot = RValue_makeInt32(value);
}

static inline int hldScCmp(VMContext* ctx, GMLReal a, GMLReal b) {
    const GMLReal epsilon = ctx->runner->mathEpsilon;
    const GMLReal diff = a - b;
    return GMLReal_fabs(diff) <= epsilon ? 0 : diff < 0 ? -1 : 1;
}

// Every value the pass reads must be a number (GML would treat anything else differently or fail).
static bool hldScReadable(Instance* s) {
    const int32_t vars[] = {hldSc.x1, hldSc.x2, hldSc.y1, hldSc.y2, hldSc.editorHidden, hldSc.bg, hldSc.flr, hldSc.fg,
                            hldSc.lvl, hldSc.safeChild, hldSc.sticker, hldSc.deactivate};
    GMLReal n;
    for (size_t i = 0; i < sizeof(vars) / sizeof(*vars); ++i) if (!hldScGet(s, vars[i], &n)) return false;
    return true;
}

// The draw list an active scenery instance joins, or -1 (the GML's if/else chain on flr, bg, fg and lvl).
static int hldScList(VMContext* ctx, Instance* s) {
    GMLReal flr = 0, bg = 0, fg = 0, lvl = 0;
    hldScGet(s, hldSc.flr, &flr);
    hldScGet(s, hldSc.bg, &bg);
    hldScGet(s, hldSc.fg, &fg);
    hldScGet(s, hldSc.lvl, &lvl);
    if (flr > 0.5) {
        if (hldScCmp(ctx, lvl, 0) == 0) return HLD_SC_FLR0;
        if (hldScCmp(ctx, lvl, 1) == 0) return HLD_SC_FLR1;
        if (hldScCmp(ctx, lvl, 0.5) == 0) return HLD_SC_FLR05;
    } else if (bg > 0.5) {
        if (hldScCmp(ctx, lvl, 0) == 0) return HLD_SC_BG0;
        if (hldScCmp(ctx, lvl, 1) == 0) return HLD_SC_BG1;
    } else if (fg > 0.5) {
        if (hldScCmp(ctx, lvl, 0) == 0) return HLD_SC_FG0;
        if (hldScCmp(ctx, lvl, 1) == 0) return HLD_SC_FG1;
    }
    return -1;
}

static bool hldScInGroup(VMContext* ctx, Instance* s, GMLReal group) {
    return hldScCmp(ctx, fmod((GMLReal) s->instanceId, 4.0), group) == 0;  // (id % 4) == _sceneryGroup
}

// deactivateInstance = 1; if (x2 > _vx1 && x1 < _vx2 && y2 > _vy1 && y1 < _vy2) deactivateInstance = 0;
static int32_t hldScDeactivated(VMContext* ctx, Instance* s, const GMLReal view[4]) {
    GMLReal x1 = 0, x2 = 0, y1 = 0, y2 = 0;
    hldScGet(s, hldSc.x1, &x1); hldScGet(s, hldSc.x2, &x2); hldScGet(s, hldSc.y1, &y1); hldScGet(s, hldSc.y2, &y2);
    const bool shown = hldScCmp(ctx, x2, view[0]) > 0 && hldScCmp(ctx, x1, view[1]) < 0 &&
                       hldScCmp(ctx, y2, view[2]) > 0 && hldScCmp(ctx, y1, view[3]) < 0;
    return shown ? 0 : 1;
}

// Scenery_IsVisible(0)
static bool hldScVisible(Instance* s, int32_t deactivated, bool printing) {
    if (printing) return true;
    GMLReal hidden = 0, bg = 0, flr = 0, fg = 0;
    hldScGet(s, hldSc.editorHidden, &hidden);
    if (deactivated || hidden > 0.5) return false;
    hldScGet(s, hldSc.bg, &bg); hldScGet(s, hldSc.flr, &flr); hldScGet(s, hldSc.fg, &fg);
    return !(bg > 0.5 || flr > 0.5 || fg > 0.5);
}

static bool hldScArgs(VMContext* ctx, RValue* args, int32_t argCount, GMLReal* group, GMLReal view[4], bool* printing,
                      GMLReal* roomT) {
    if (hldSc.context != ctx) hldScBind(ctx);
    if (!hldSc.ok || argCount != 5 || ctx->runner == nullptr || ctx->globalScopeInstance == nullptr) return false;
    const GMLReal epsilon = ctx->runner->mathEpsilon;
    if (!(epsilon >= 0.0 && epsilon < 0.5)) return false;
    if (!hldScNumber(args[0], group)) return false;
    for (int i = 0; i < 4; ++i) if (!hldScNumber(args[1 + i], &view[i])) return false;
    Instance* global = ctx->globalScopeInstance;
    GMLReal editing, print;
    if (!hldScGet(global, hldSc.canEdit, &editing) || editing > 0.5) return false;
    if (!hldScGet(global, hldSc.roomPrinting, &print) || !hldScGet(global, hldSc.roomT, roomT)) return false;
    *printing = print > 0.5;
    Instance** list = ctx->runner->instancesByObject[hldSc.scenery];
    for (int32_t i = 0; i < (int32_t) arrlen(list); ++i)
        if (list[i]->active && !hldScReadable(list[i])) return false;
    return true;
}

static RValue hldScResult(bool value) {
    RValue result = RValue_makeBool(value);
    result.gmlStackType = GML_TYPE_VARIABLE;
    return result;
}

// hld_scenery_pass(group, vx1, vx2, vy1, vy2): true when it did the whole pass.
static uint64_t hldScTime[5];  // profiling: args, loop, recessing, scenery_step, appends
static unsigned hldScCounts[4]; // instances, recessing calls, scenery_step calls, appends
uint64_t nowNanos(void);
RValue hldSceneryPass(VMContext* ctx, RValue* args, int32_t argCount) {
    GMLReal group, view[4], roomT;
    bool printing;
    const uint64_t t0 = nowNanos();
    if (!hldScArgs(ctx, args, argCount, &group, view, &printing, &roomT)) { ++hldSc.declines; return hldScResult(false); }
    const uint64_t t1 = nowNanos();
    hldScTime[0] += t1 - t0;
    {   // profiling: what touching the instances costs by itself
        static uint64_t touch[4];
        static unsigned frames;
        Instance** list = ctx->runner->instancesByObject[hldSc.scenery];
        const int32_t n = (int32_t) arrlen(list);
        volatile uint32_t sink = 0;
        uint64_t a = nowNanos();
        for (int32_t i = 0; i < n; ++i) sink += list[i]->instanceId + (uint32_t) list[i]->active;
        uint64_t b = nowNanos();
        GMLReal v;
        for (int32_t i = 0; i < n; ++i) { if (hldScGet(list[i], hldSc.deactivate, &v)) sink += (uint32_t) v; }
        uint64_t c = nowNanos();
        for (int32_t i = 0; i < n; ++i) { GMLReal q; hldScGet(list[i], hldSc.x1, &q); hldScGet(list[i], hldSc.y2, &q); hldScGet(list[i], hldSc.lvl, &q); hldScGet(list[i], hldSc.sticker, &q); sink += (uint32_t) q; }
        uint64_t d = nowNanos();
        // the same four-variable loop, prefetching: instance structs 8 ahead, then their variable slots 4 ahead
        for (int32_t i = 0; i < n; ++i) {
            if (i + 8 < n) __builtin_prefetch(list[i + 8]), __builtin_prefetch((const char*) list[i + 8] + 64);
            if (i + 4 < n) {
                Instance* ahead = list[i + 4];
                const int32_t vars[4] = {hldSc.x1, hldSc.y2, hldSc.lvl, hldSc.sticker};
                for (int k = 0; k < 4; ++k) { const RValue* slot = hldScSlot(ahead, vars[k]); if (slot) __builtin_prefetch(slot); }
            }
            GMLReal q; hldScGet(list[i], hldSc.x1, &q); hldScGet(list[i], hldSc.y2, &q); hldScGet(list[i], hldSc.lvl, &q); hldScGet(list[i], hldSc.sticker, &q); sink += (uint32_t) q;
        }
        uint64_t e = nowNanos();
        touch[0] += b - a; touch[1] += c - b; touch[2] += d - c; touch[3] += e - d;
        if (++frames % 90 == 0) {
            logInfo("HLD scenery touch n=%d struct_ms=%.3f one_var_ms=%.3f four_vars_ms=%.3f four_prefetched_ms=%.3f\n", n,
                    touch[0] / 90e6, touch[1] / 90e6, touch[2] / 90e6, touch[3] / 90e6);
            memset(touch, 0, sizeof(touch));
        }
    }
    static HldcCallee recessingStep, sceneryStep;
    int32_t counts[7] = {0};
    if (hldcWithBegin(ctx, RValue_makeInt32(hldSc.scenery))) {
        do {
            Instance* s = (Instance*) ctx->currentCallFrame->self;
            ++hldScCounts[0];
            if (hldScInGroup(ctx, s, group)) {
                const int32_t off = hldScDeactivated(ctx, s, view);
                hldScSetInt(s, hldSc.deactivate, off);
                VMBuiltins_setVariable(ctx, s, BUILTIN_VAR_VISIBLE, "visible", RValue_makeBool(hldScVisible(s, off, printing)), -1);
            }
            GMLReal off = 0;
            if (s->objectIndex == hldSc.recessing) {
                const uint64_t a = nowNanos();
                RValue r = hldcCall(ctx, &recessingStep, "RecessingScenery_Step", nullptr, 0);
                RValue_free(&r);
                hldScTime[2] += nowNanos() - a; ++hldScCounts[1];
            } else if (!hldScGet(s, hldSc.deactivate, &off) || off <= 0.5 || hldScCmp(ctx, roomT, 16) <= 0) {
                GMLReal child = 0, sticker = 0;
                // Scenery_Step does nothing without a safe child, for a non-sticker, with the editor off.
                if (!hldScGet(s, hldSc.safeChild, &child) || hldScCmp(ctx, child, -4) != 0 ||
                    !hldScGet(s, hldSc.sticker, &sticker) || sticker > 0.5) {
                    const uint64_t a = nowNanos();
                    RValue r = hldcCall(ctx, &sceneryStep, "Scenery_Step", nullptr, 0);
                    RValue_free(&r);
                    hldScTime[3] += nowNanos() - a; ++hldScCounts[2];
                }
            }
            // if (deactivateInstance == 0) append id to its list (read after the step scripts ran)
            if (hldScGet(s, hldSc.deactivate, &off) && hldScCmp(ctx, off, 0) == 0) {
                const int list = hldScList(ctx, s);
                if (list >= 0) {
                    const uint64_t a = nowNanos();
                    hldcWrite(ctx, INSTANCE_GLOBAL, hldSc.lists[list], counts[list]++, false,
                              VMBuiltins_getVariable(ctx, s, BUILTIN_VAR_ID, "id", -1));
                    hldScTime[4] += nowNanos() - a; ++hldScCounts[3];
                }
            }
        } while (hldcWithNext(ctx));
    }
    hldScTime[1] += nowNanos() - t1;
    if (++hldSc.passes % 90 == 0) {
        logInfo("HLD scenery pass profile per frame: args_ms=%.3f loop_ms=%.3f recessing_ms=%.3f (%u) scenery_step_ms=%.3f (%u) "
                "appends_ms=%.3f (%u) instances=%u\n", hldScTime[0] / 90e6, hldScTime[1] / 90e6, hldScTime[2] / 90e6,
                hldScCounts[1] / 90, hldScTime[3] / 90e6, hldScCounts[2] / 90, hldScTime[4] / 90e6, hldScCounts[3] / 90,
                hldScCounts[0] / 90);
        memset(hldScTime, 0, sizeof(hldScTime));
        memset(hldScCounts, 0, sizeof(hldScCounts));
    }
    if (hldSc.passes % 900 == 0) logInfo("HLD: native scenery pass %u passes, %u declined\n", hldSc.passes, hldSc.declines);
    return hldScResult(true);
}

// Checking build: after the original loop, recompute what the native pass would have produced and compare.
RValue hldSceneryCheck(VMContext* ctx, RValue* args, int32_t argCount) {
    static unsigned checks, differences;
    GMLReal group, view[4], roomT;
    bool printing;
    if (!hldScArgs(ctx, args, argCount, &group, view, &printing, &roomT)) return hldScResult(false);
    int32_t counts[7] = {0};
    if (hldcWithBegin(ctx, RValue_makeInt32(hldSc.scenery))) {
        do {
            Instance* s = (Instance*) ctx->currentCallFrame->self;
            GMLReal off = 0;
            hldScGet(s, hldSc.deactivate, &off);
            if (hldScInGroup(ctx, s, group) && s->objectIndex != hldSc.recessing) {
                const int32_t want = hldScDeactivated(ctx, s, view);
                if (hldScCmp(ctx, off, want) != 0 && ++differences <= 20)
                    logError("HLD scenery check: inst %u deactivate %g, native %d\n", s->instanceId, (double) off, want);
                const bool visible = hldScVisible(s, want, printing);
                if (s->visible != visible && ++differences <= 20)
                    logError("HLD scenery check: inst %u visible %d, native %d\n", s->instanceId, (int) s->visible, (int) visible);
            }
            if (hldScCmp(ctx, off, 0) == 0) {
                const int k = hldScList(ctx, s);
                if (k >= 0) {
                    RValue got = hldcRead(ctx, INSTANCE_GLOBAL, hldSc.lists[k], counts[k], false);
                    RValue want = VMBuiltins_getVariable(ctx, s, BUILTIN_VAR_ID, "id", -1);
                    if ((got.type != want.type || RValue_toReal(got) != RValue_toReal(want)) && ++differences <= 20)
                        logError("HLD scenery check: %s[%d] = %g (type %d), native %g (type %d)\n", hldScListNames[k], counts[k],
                                 (double) RValue_toReal(got), got.type, (double) RValue_toReal(want), want.type);
                    RValue_free(&got);
                    RValue_free(&want);
                    counts[k]++;
                }
            }
        } while (hldcWithNext(ctx));
    }
    for (int k = 0; k < 7; ++k) {  // and each list exactly that long
        RValue value = hldcRead(ctx, INSTANCE_GLOBAL, hldSc.lists[k], INT32_MIN, false);
        const int32_t length = value.type == RVALUE_ARRAY && value.array != nullptr ? GMLArray_length1D(value.array) : 0;
        if (length != counts[k] && ++differences <= 20)
            logError("HLD scenery check: %s length %d, native %d\n", hldScListNames[k], length, counts[k]);
        RValue_free(&value);
    }
    (void) roomT;
    if (++checks % 300 == 0) logInfo("HLD scenery check: %u frames compared, %u differences\n", checks, differences);
    return hldScResult(true);
}
'''

BUILTINS = r'''
RValue hldSceneryPass(VMContext* ctx, RValue* args, int32_t argCount);
RValue hldSceneryCheck(VMContext* ctx, RValue* args, int32_t argCount);
static RValue builtin_hld_scenery_pass(VMContext* ctx, RValue* args, int32_t argCount) { return hldSceneryPass(ctx, args, argCount); }
static RValue builtin_hld_scenery_check(VMContext* ctx, RValue* args, int32_t argCount) { return hldSceneryCheck(ctx, args, argCount); }
'''


def enabled():
    return os.environ.get("HLDC_SCENERY_PASS", "0") == "1"


def checking():
    return os.environ.get("HLDC_SCENERY_CHECK") == "1"


def with_scenery_loop_vm(code):
    """Appended to the VM source after the translated runtime (it uses hldcWithBegin, hldcCall, hldcWrite)."""
    assert "bool hldcWithBegin(VMContext* ctx, RValue targetValue) {" in code, "needs the translated runtime"
    return code + "\n" + NATIVE


def with_scenery_loop_builtins(code):
    anchor = "static RValue builtin_place_meeting(VMContext* ctx, RValue* args, int32_t argCount) {"
    code = replace_once(code, anchor, BUILTINS + "\n" + anchor)
    register = '    VM_registerBuiltin(ctx, "place_meeting", builtin_place_meeting);'
    return replace_once(code, register, register + '\n    VM_registerBuiltin(ctx, "hld_scenery_pass", builtin_hld_scenery_pass);'
                        '\n    VM_registerBuiltin(ctx, "hld_scenery_check", builtin_hld_scenery_check);')


_LOOP = re.compile(r"^with \(Scenery\)\n\{\n.*?^\}\n", re.MULTILINE | re.DOTALL)


def gml_source_rewrite(name, text):
    if name != ENTRY or not enabled():
        return text
    match = _LOOP.search(text)
    assert match, "SCREEN_Step_2: Scenery loop not found"
    loop = match.group(0)
    args = "_sceneryGroup, _vx1, _vx2, _vy1, _vy2"
    if checking():
        replacement = loop + f"hld_scenery_check({args});\n"
    else:
        body = "".join("    " + line + "\n" if line else "\n" for line in loop.rstrip("\n").split("\n"))
        replacement = f"if (!hld_scenery_pass({args}))\n{{\n{body}}}\n"
    return text[:match.start()] + replacement + text[match.end():]
