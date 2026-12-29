"""SCREEN's End step: its pass over every Scenery instance runs as one native loop.

Each frame SCREEN_Step_2 walks all Scenery (East Lab: about 1,100): a quarter of them update deactivateInstance from
the view and visible from Scenery_IsVisible(0); recessing blocks run RecessingScenery_Step, the others Scenery_Step;
the active ones are appended to the seven global.ScDraw_* draw lists. The bytecode interpreter's fast paths run the
event in about 3.0 ms. hld_scenery_pass does the same walk natively, over the same snapshot in the same order, with the
same script calls; Scenery_Step is skipped only where it provably does nothing (no safe child, not a sticker, editor
off), and a value that is already right is not written again.

The GML becomes `if (!hld_scenery_pass(group, vx1, vx2, vy1, vy2)) { with (Scenery) { ...original... } }`: the native
pass declines (and the original loop runs) while editing or when a value it reads is not a number. That type check
reads twelve variables of every instance (4.9 ms), so it runs while a room starts, when the number of instances
changes, and after a read met something else, not every frame.

HLDC_SCENERY_PASS=0 turns it off and leaves the event to the interpreter: translated without the pass, it is slower
than the interpreter's fast paths. Most of the walk was waiting for memory: each instance's flags, variable table address and variables are asked for a few
instances ahead (East Lab: 2.3 -> 1.6 ms).

HLDC_SCENERY_CHECK=1 builds a checking version: the original loop and the native
pass take turns, 300 frames each, and hld_scenery_check recomputes what either should have produced (group flags,
visibility, the seven lists) and logs any difference.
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

// Slots of the variables the pass reads, per variable layout: scenery instances share a handful of layouts, so one
// lookup per instance replaces a hash per read.
enum { HLD_SF_DEACTIVATE, HLD_SF_X1, HLD_SF_X2, HLD_SF_Y1, HLD_SF_Y2, HLD_SF_HIDDEN, HLD_SF_BG, HLD_SF_FLR, HLD_SF_FG,
       HLD_SF_LVL, HLD_SF_CHILD, HLD_SF_STICKER, HLD_SF_COUNT };
typedef struct { const IntRValueShape* shape; int32_t slot[HLD_SF_COUNT]; } HldScLayout;
static HldScLayout hldScLayouts[64];

static __attribute__((noinline)) void hldScFillLayout(HldScLayout* layout, const IntRValueShape* shape) {
    const int32_t vars[HLD_SF_COUNT] = {hldSc.deactivate, hldSc.x1, hldSc.x2, hldSc.y1, hldSc.y2, hldSc.editorHidden,
                                        hldSc.bg, hldSc.flr, hldSc.fg, hldSc.lvl, hldSc.safeChild, hldSc.sticker};
    layout->shape = shape;
    for (int k = 0; k < HLD_SF_COUNT; ++k) layout->slot[k] = shape != nullptr ? IntRValueShape_slotOf(shape, vars[k]) : -1;
}

static inline const HldScLayout* hldScLayout(const Instance* inst) {
    const IntRValueShape* shape = inst->selfVars.shape;
    HldScLayout* layout = &hldScLayouts[(((uintptr_t) shape >> 4) ^ ((uintptr_t) shape >> 10)) & 63u];
    if (__builtin_expect(layout->shape != shape || shape == nullptr, 0)) hldScFillLayout(layout, shape);
    return layout;
}

static bool hldScUnreadable;  // a value stopped being a number: check every instance again before the next pass
static inline GMLReal hldScField(const HldScLayout* layout, const Instance* inst, int field) {
    GMLReal value = 0;
    const int32_t slot = layout->slot[field];
    if (__builtin_expect(slot < 0 || !hldScNumber(inst->selfVars.entries[slot].value, &value), 0)) hldScUnreadable = true;
    return value;
}

static bool hldScReadyFrame(VMContext* ctx, RValue* args, int32_t argCount, GMLReal* group, GMLReal view[4],
                            bool* printing, GMLReal* roomT) {
    // The per-instance type check reads twelve variables of ~1,100 instances (4.9 ms on a Vita). It runs while a room
    // starts, when the number of scenery instances changed, and after any read below met something else.
    static int32_t checkedCount = -1;
    static bool checkedOk;
    if (hldSc.context != ctx) { hldScBind(ctx); checkedCount = -1; memset(hldScLayouts, 0, sizeof(hldScLayouts)); }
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
    const int32_t count = (int32_t) arrlen(list);
    if (count != checkedCount || !checkedOk || hldScUnreadable || *roomT <= 20) {
        checkedCount = count;
        checkedOk = true;
        hldScUnreadable = false;
        for (int32_t i = 0; i < count && checkedOk; ++i)
            if (list[i]->active && !hldScReadable(list[i])) checkedOk = false;
    }
    return checkedOk;
}

static inline void hldScCallStep(VMContext* ctx, Instance* s, HldcCallee* callee, const char* name) {
    switchToInstance(ctx, s);
    RValue r = hldcCall(ctx, callee, name, nullptr, 0);
    RValue_free(&r);
}

// hld_scenery_pass(group, vx1, vx2, vy1, vy2): true when it did the whole pass.
RValue hldSceneryPass(VMContext* ctx, RValue* args, int32_t argCount) {
    GMLReal group, view[4], roomT;
    bool printing;
    if (!hldScReadyFrame(ctx, args, argCount, &group, view, &printing, &roomT)) { ++hldSc.declines; return hldScResult(false); }
    static HldcCallee recessingStep, sceneryStep;
    int32_t counts[7] = {0};
#ifdef HLD_SCENERY_CHECK
    if (ctx->runner->frameCount / 300 % 2 == 0) return hldScResult(false);  // the original loop runs, and is checked too
#endif
    const GMLReal epsilon = ctx->runner->mathEpsilon;
    const bool starting = hldScCmp(ctx, roomT, 16) <= 0;
    // id % 4 == group, for the whole group numbers t % 4 gives (instance ids are positive).
    const int32_t wanted = (int32_t) group;
    if ((GMLReal) wanted != group || wanted < 0 || wanted > 3) { ++hldSc.declines; return hldScResult(false); }
    // The translated `with`: same snapshot, same order, instances switched off meanwhile passed over (hldcWithNext).
    if (hldcWithBegin(ctx, RValue_makeInt32(hldSc.scenery))) {
        EnvFrame* frame = ctx->envStack;
        Instance* const* const list = frame->instanceList;
        const int32_t n = frame->instanceCount;
        for (int32_t i = 0; i < n; ++i) {
            Instance* s = list[i];
            // Three memory lines per instance, asked for in time: its flags, its variables' address, the variables.
            if (i + 8 < n) { __builtin_prefetch(list[i + 8]); __builtin_prefetch(&list[i + 8]->selfVars); }
            if (i + 4 < n) {
                const Instance* soon = list[i + 4];
                const HldScLayout* ready = &hldScLayouts[(((uintptr_t) soon->selfVars.shape >> 4) ^ ((uintptr_t) soon->selfVars.shape >> 10)) & 63u];
                if (ready->shape == soon->selfVars.shape && ready->shape != nullptr && ready->slot[HLD_SF_DEACTIVATE] >= 0) {
                    __builtin_prefetch(&soon->selfVars.entries[ready->slot[HLD_SF_DEACTIVATE]]);
                    if (((int32_t) soon->instanceId & 3) == wanted && ready->slot[HLD_SF_X2] >= 0)
                        __builtin_prefetch(&soon->selfVars.entries[ready->slot[HLD_SF_X2]]);
                }
            }
            if (i > 0 && !s->active) continue;
            const HldScLayout* layout = hldScLayout(s);
            GMLReal off;
            if (((int32_t) s->instanceId & 3) == wanted) {
                const bool shown = hldScField(layout, s, HLD_SF_X2) - view[0] > epsilon &&
                                   hldScField(layout, s, HLD_SF_X1) - view[1] < -epsilon &&
                                   hldScField(layout, s, HLD_SF_Y2) - view[2] > epsilon &&
                                   hldScField(layout, s, HLD_SF_Y1) - view[3] < -epsilon;
                off = shown ? 0 : 1;
                RValue* slot = layout->slot[HLD_SF_DEACTIVATE] >= 0 ? &s->selfVars.entries[layout->slot[HLD_SF_DEACTIVATE]].value : nullptr;
                if (slot == nullptr || slot->type != RVALUE_INT32 || slot->int32 != (shown ? 0 : 1)) {
                    hldScSetInt(s, hldSc.deactivate, shown ? 0 : 1);
                    layout = hldScLayout(s);
                }
                // Scenery_IsVisible(0)
                s->visible = printing || (shown && !(hldScField(layout, s, HLD_SF_HIDDEN) > 0.5) &&
                                          !(hldScField(layout, s, HLD_SF_BG) > 0.5 || hldScField(layout, s, HLD_SF_FLR) > 0.5 ||
                                            hldScField(layout, s, HLD_SF_FG) > 0.5));
            } else {
                off = hldScField(layout, s, HLD_SF_DEACTIVATE);
            }
            if (s->objectIndex == hldSc.recessing) {
                hldScCallStep(ctx, s, &recessingStep, "RecessingScenery_Step");
                layout = hldScLayout(s);
                off = hldScField(layout, s, HLD_SF_DEACTIVATE);
            } else if (off <= 0.5 || starting) {
                // Scenery_Step does nothing without a safe child, for a non-sticker, with the editor off.
                if (hldScCmp(ctx, hldScField(layout, s, HLD_SF_CHILD), -4) != 0 || hldScField(layout, s, HLD_SF_STICKER) > 0.5) {
                    hldScCallStep(ctx, s, &sceneryStep, "Scenery_Step");
                    layout = hldScLayout(s);
                    off = hldScField(layout, s, HLD_SF_DEACTIVATE);
                }
            }
            // if (deactivateInstance == 0) append id to its list (read after the step scripts ran)
            if (GMLReal_fabs(off) <= epsilon) {
                const int target = hldScList(ctx, s);
                if (target >= 0)
                    hldcWrite(ctx, INSTANCE_GLOBAL, hldSc.lists[target], counts[target]++, false,
                              VMBuiltins_getVariable(ctx, s, BUILTIN_VAR_ID, "id", -1));
            }
        }
    }
    hldcWithEnd(ctx);
    if (++hldSc.passes % 900 == 0) logInfo("HLD: native scenery pass %u passes, %u declined\n", hldSc.passes, hldSc.declines);
    return hldScResult(true);
}

// Checking build: after the pass or the original loop, recompute the result independently and compare.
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
    } else hldcWithEnd(ctx);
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
    return os.environ.get("HLDC_SCENERY_PASS", "1") == "1"


def checking():
    return os.environ.get("HLDC_SCENERY_CHECK") == "1"


def with_scenery_loop_vm(code):
    """Appended to the VM source after the translated runtime (it uses hldcWithBegin, hldcCall, hldcWrite)."""
    assert "bool hldcWithBegin(VMContext* ctx, RValue targetValue) {" in code, "needs the translated runtime"
    return code + "\n" + ("#define HLD_SCENERY_CHECK\n" if checking() else "") + NATIVE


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
    body = "".join("    " + line + "\n" if line else "\n" for line in loop.rstrip("\n").split("\n"))
    replacement = f"if (!hld_scenery_pass({args}))\n{{\n{body}}}\n"
    if checking():
        replacement += f"hld_scenery_check({args});\n"
    return text[:match.start()] + replacement + text[match.end():]
