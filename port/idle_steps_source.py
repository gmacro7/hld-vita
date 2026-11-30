"""Run the steps of objects that are only waiting as native C, with every write the GML step would make.

East Lab holds 118 enemy spawners and 36 flame vents; nearly all of them are idle every frame (a spawner whose
enemy is out, a vent nobody touches) yet each ran its whole translated step, 13-20 us apiece. For the idle states
below the native step makes exactly the writes the GML makes (the same values, the same number types, through the
same builtin setters, and the same collision calls, so even the spatial grid syncs at the same moments) and skips
the rest. Any other state, or any value it does not recognise, runs the GML step as before.

  Spawner_Step_0    finished (spawned, nothing left to spawn, not moved, not editing): inWall, visible, canSpawn
                    and the per-frame field copies to and from its child.
  FlameVent_Step_0  waiting (state 0, no flame, nothing touching it): its base follows it, depth, the trigger
                    checks, t++, the base's sprite and animation.

Off by default (HLDC_IDLE_STEPS=1 turns it on): measured in East Lab it is slower than what the build already does.
The bytecode fast paths for finished spawners (idle-spawner.inc) and waiting vents (the Flame Vent transition guard,
which skips the probe loop when no candidate is near) cover the same states more cheaply; step time was 28.3-28.4 ms
with these native steps against 27.0-27.3 ms without (same build, ux0:data/hld-vm/no-idle-steps, alternating runs).
Kept for its checking harness, which compares a native step's writes with the GML's.

HLDC_IDLE_CHECK=1 builds a checking version: the native step only predicts its writes, the GML step runs, and the
self variables and builtins of every instance involved are compared with the prediction (logged, not aborted).
"""

from runtime_verification_source import replace_once

SIGNATURE = ("RValue VM_executeCode(VMContext* ctx, int32_t codeIndex, Instance* selfInstance, Instance* otherInstance, "
             "int32_t eventObjectIndex, int32_t eventType, int32_t eventSubtype, RValue* args, int32_t argCount) {")

IDLE = r'''
// ===[ Native idle steps (idle_steps_source.py) ]===
enum { HLD_IDLE_NONE, HLD_IDLE_SPAWNER, HLD_IDLE_VENT, HLD_IDLE_KINDS };
static const char* const hldIdleNames[HLD_IDLE_KINDS] = {nullptr, "gml_Object_Spawner_Step_0", "gml_Object_FlameVent_Step_0"};

static struct {
    const VMContext* context;
    bool ok;
    int32_t codes[HLD_IDLE_KINDS];
    // globals
    int32_t canEdit, roomHei;
    // spawner
    int32_t inWall, caseLink, canSpawn, spawned, spawnedAmount, spawnAmount, spawnChild, spawnOffScreen;
    int32_t editorSpawner, childX, childY, startingState, caseScript, caseCheck, caseArg, caseDelay, linkID, caseState,
            showMenu;
    // vent
    int32_t flameHurtCollider, base, deactivate, editorHidden, obj, t, state, flameFX;
    int32_t objChar, objEnemy, objStar, objLeap, objWeapon, sprFlame;
    BuiltinFunc placeMeeting, instancePlace;
    unsigned steps[HLD_IDLE_KINDS], fallbacks[HLD_IDLE_KINDS];
} hldIdle;

static unsigned hldIdleWhy[HLD_IDLE_KINDS][16];
#define HLD_IDLE_FAIL(kind, n) do { ++hldIdleWhy[kind][n]; return false; } while (0)

static int32_t hldIdleAsset(VMContext* ctx, bool sprite, const char* name) {
    if (sprite) {
        for (uint32_t i = 0; i < ctx->dataWin->sprt.count; ++i)
            if (ctx->dataWin->sprt.sprites[i].name != nullptr && strcmp(ctx->dataWin->sprt.sprites[i].name, name) == 0) return (int32_t) i;
    } else {
        for (uint32_t i = 0; i < ctx->dataWin->objt.count; ++i)
            if (strcmp(ctx->dataWin->objt.objects[i].name, name) == 0) return (int32_t) i;
    }
    return -1;
}

static void hldIdleBind(VMContext* ctx) {
    memset(&hldIdle, 0, sizeof(hldIdle));
    hldIdle.context = ctx;
    if (ctx->dataWin->gen8.gameID != 742741103 || ctx->dataWin->gen8.wadVersion != 15) return;
    for (int kind = 1; kind < HLD_IDLE_KINDS; ++kind) {
        const ptrdiff_t slot = shgeti(ctx->codeIndexByName, (char*) hldIdleNames[kind]);
        hldIdle.codes[kind] = slot >= 0 ? ctx->codeIndexByName[slot].value : -1;
        if (hldIdle.codes[kind] < 0) return;
    }
    const struct { int32_t* id; const char* name; bool global; } vars[] = {
        {&hldIdle.canEdit, "canEdit", true}, {&hldIdle.roomHei, "roomHei", true},
        {&hldIdle.inWall, "inWall", false}, {&hldIdle.caseLink, "spawnerCaseLink", false},
        {&hldIdle.canSpawn, "canSpawn", false}, {&hldIdle.spawned, "spawned", false},
        {&hldIdle.spawnedAmount, "spawnedAmount", false}, {&hldIdle.spawnAmount, "spawnAmount", false},
        {&hldIdle.spawnChild, "spawnChild", false}, {&hldIdle.spawnOffScreen, "spawnOffScreen", false},
        {&hldIdle.editorSpawner, "editorSpawner", false}, {&hldIdle.childX, "childX", false},
        {&hldIdle.childY, "childY", false}, {&hldIdle.startingState, "startingState", false},
        {&hldIdle.caseScript, "caseScript", false}, {&hldIdle.caseCheck, "caseCheck", false},
        {&hldIdle.caseArg, "caseArg", false}, {&hldIdle.caseDelay, "caseDelay", false},
        {&hldIdle.linkID, "linkID", false}, {&hldIdle.caseState, "caseState", false},
        {&hldIdle.showMenu, "showScriptingMenu", false},
        {&hldIdle.flameHurtCollider, "flameHurtCollider", false}, {&hldIdle.base, "base", false},
        {&hldIdle.deactivate, "deactivateInstance", false}, {&hldIdle.editorHidden, "editorHidden", false},
        {&hldIdle.obj, "obj", false}, {&hldIdle.t, "t", false}, {&hldIdle.state, "state", false},
        {&hldIdle.flameFX, "flameFX", false},
    };
    for (size_t i = 0; i < sizeof(vars) / sizeof(vars[0]); ++i) {
        *vars[i].id = hldVariableId(ctx, vars[i].name, vars[i].global);
        if (*vars[i].id < 0) { logInfo("HLD: idle steps off (no variable %s)\n", vars[i].name); return; }
    }
    hldIdle.objChar = hldIdleAsset(ctx, false, "char");
    hldIdle.objEnemy = hldIdleAsset(ctx, false, "enemy");
    hldIdle.objStar = hldIdleAsset(ctx, false, "NinjaStar");
    hldIdle.objLeap = hldIdleAsset(ctx, false, "LeapFlame");
    hldIdle.objWeapon = hldIdleAsset(ctx, false, "enemyWeaponCol");
    hldIdle.sprFlame = hldIdleAsset(ctx, true, "spr_FlameThrowerFlame");
    hldIdle.placeMeeting = VM_findBuiltin(ctx, "place_meeting");
    hldIdle.instancePlace = VM_findBuiltin(ctx, "instance_place");
    // The vent's GML names its four trigger objects by index; they must be these.
    if (hldIdle.objChar != 419 || hldIdle.objEnemy != 17 || hldIdle.objStar != 240 || hldIdle.objLeap != 437 ||
        hldIdle.objWeapon < 0 || hldIdle.sprFlame < 0 || hldIdle.placeMeeting == nullptr || hldIdle.instancePlace == nullptr) {
        logInfo("HLD: idle steps off (assets)\n");
        return;
    }
    FILE* off = fopen("ux0:data/hld-vm/no-idle-steps", "r");  // measurement switch
    if (off != NULL) {
        fclose(off);
        logInfo("HLD: native idle steps off (no-idle-steps)\n");
        return;
    }
    hldIdle.ok = true;
    logInfo("HLD: bound native idle steps (finished spawners, waiting flame vents)\n");
}

// ---- writes: applied directly, or (checking build) recorded as the prediction ----
enum { HLD_IDLE_MAX_WRITES = 32 };
typedef struct { Instance* inst; int32_t var; int16_t builtin; RValue value; } HldIdleWrite;
static HldIdleWrite hldIdleWrites[HLD_IDLE_MAX_WRITES];
static int hldIdleWriteCount;
static bool hldIdleRecording;

static void hldIdleSetVar(Instance* inst, int32_t var, RValue value) {
    if (hldIdleRecording) {
        if (hldIdleWriteCount < HLD_IDLE_MAX_WRITES) hldIdleWrites[hldIdleWriteCount++] = (HldIdleWrite){inst, var, -1, value};
        return;
    }
    Instance_setSelfVar(inst, var, value);
}

static void hldIdleSetBuiltin(VMContext* ctx, Instance* inst, int16_t builtin, const char* name, RValue value) {
    if (hldIdleRecording) {
        if (hldIdleWriteCount < HLD_IDLE_MAX_WRITES) hldIdleWrites[hldIdleWriteCount++] = (HldIdleWrite){inst, -1, builtin, value};
        return;
    }
    VMBuiltins_setVariable(ctx, inst, builtin, name, value, -1);
}

// A builtin's value as GML reads it, after the writes predicted so far (checking build) or made (direct build).
static RValue hldIdleGetBuiltin(VMContext* ctx, Instance* inst, int16_t builtin, const char* name) {
    if (hldIdleRecording)
        for (int i = hldIdleWriteCount - 1; i >= 0; --i)
            if (hldIdleWrites[i].inst == inst && hldIdleWrites[i].builtin == builtin) return hldIdleWrites[i].value;
    return VMBuiltins_getVariable(ctx, inst, builtin, name, -1);
}

static inline bool hldIdleNumber(Instance* inst, int32_t var, GMLReal* out) {
    const RValue value = Instance_getSelfVar(inst, var);
    if (value.type != RVALUE_REAL && value.type != RVALUE_INT32 && value.type != RVALUE_BOOL) return false;
    *out = RValue_toReal(value);
    return isfinite(*out);
}

static inline bool hldIdleIs(VMContext* ctx, Instance* inst, int32_t var, GMLReal expected) {
    GMLReal value;
    return hldIdleNumber(inst, var, &value) && hldCompare(ctx, value, expected) == 0;
}

// An instance reference held in a variable: the active instance, nullptr for none. False when it is not a plain id.
static bool hldIdleTarget(VMContext* ctx, Instance* inst, int32_t var, Instance** out) {
    GMLReal number;
    if (!hldIdleNumber(inst, var, &number)) return false;
    const int32_t id = RValue_toInt32(Instance_getSelfVar(inst, var));
    if ((GMLReal) id != number) return false;
    if (id == INSTANCE_NOONE || id == -999999) { *out = nullptr; return true; }
    if (id < INSTANCE_ID_BASE) return false;  // an object index or keyword: GML would treat it differently
    Instance* found = VM_findInstanceByTarget(ctx, id);
    if (found != nullptr && (found->objectIndex == STRUCT_OBJECT_INDEX || !found->active)) return false;
    *out = found;  // nullptr: no such instance (destroyed), as GML's with and reads see it
    return true;
}

static bool hldIdleCallScript(VMContext* ctx, Instance* self, bool (*script)(VMContext*, const RValue*, int32_t, RValue*),
                              const RValue* args, int32_t argCount, bool* truth) {
    RValue result;
    hldNativeSelf = self;
    if (!script(ctx, args, argCount, &result)) return false;
    *truth = RValue_toBool(result);
    RValue_free(&result);
    return true;
}

static RValue hldIdleBuiltin(VMContext* ctx, Instance* self, BuiltinFunc fn, RValue* args, int32_t argCount) {
    CallFrame frame = {0};
    frame.parent = ctx->currentCallFrame;
    frame.initialSelf = frame.self = self;
    frame.initialOther = frame.other = self;
    frame.codeIndex = ctx->currentCallFrame != nullptr ? ctx->currentCallFrame->codeIndex : 0;
    ctx->currentCallFrame = &frame;
    RValue result = fn(ctx, args, argCount);
    ctx->currentCallFrame = frame.parent;
    return result;
}

// ---- Spawner_Step_0, finished ----
static bool hldIdleSpawner(VMContext* ctx, Instance* self) {
    Runner* runner = ctx->runner;
    Instance* global = ctx->globalScopeInstance;
    bool editing;
    if (!hldVariableTruth(global, hldIdle.canEdit, &editing) || editing) HLD_IDLE_FAIL(HLD_IDLE_SPAWNER, 1);
    const RValue canEditValue = Instance_getSelfVar(global, hldIdle.canEdit);
    GMLReal link, spawned, already, total, offScreen;
    if (!hldIdleNumber(self, hldIdle.caseLink, &link) || !hldIdleNumber(self, hldIdle.spawned, &spawned) ||
        !hldIdleNumber(self, hldIdle.spawnedAmount, &already) || !hldIdleNumber(self, hldIdle.spawnAmount, &total) ||
        !hldIdleNumber(self, hldIdle.spawnOffScreen, &offScreen)) HLD_IDLE_FAIL(HLD_IDLE_SPAWNER, 2);
    bool canSpawn;
    if (!hldVariableTruth(self, hldIdle.canSpawn, &canSpawn)) HLD_IDLE_FAIL(HLD_IDLE_SPAWNER, 3);
    // if (spawnerCaseLink == -999999 || canSpawn) canSpawn = 1; else (the waiting branch) -> GML
    if (hldCompare(ctx, link, -999999) != 0 && !canSpawn) HLD_IDLE_FAIL(HLD_IDLE_SPAWNER, 4);
    if (hldCompare(ctx, spawned, 0) == 0) HLD_IDLE_FAIL(HLD_IDLE_SPAWNER, 5);               // still to spawn
    if (hldCompare(ctx, already, total) < 0) HLD_IDLE_FAIL(HLD_IDLE_SPAWNER, 6);            // more to spawn
    const GMLReal epsilon = runner->mathEpsilon;
    // the final position block must not run: abs(x - xprevious) > 0 || abs(y - yprevious) > 0
    if (GMLReal_fabs((GMLReal) self->x - self->xprevious) > epsilon || GMLReal_fabs((GMLReal) self->y - self->yprevious) > epsilon) HLD_IDLE_FAIL(HLD_IDLE_SPAWNER, 7);
    Instance* child;
    if (!hldIdleTarget(ctx, self, hldIdle.spawnChild, &child)) HLD_IDLE_FAIL(HLD_IDLE_SPAWNER, 8);
    // onscreen(x, y, 15) is evaluated (it writes nothing); ActionIsPaused() only when the branch is reached.
    RValue where[3] = {RValue_makeReal(self->x), RValue_makeReal(self->y), RValue_makeInt32(15)};
    bool shown, paused;
    if (!hldIdleCallScript(ctx, self, hldOnscreen, where, 3, &shown)) HLD_IDLE_FAIL(HLD_IDLE_SPAWNER, 9);
    const bool branch = (!shown && RValue_toBool(Instance_getSelfVar(self, hldIdle.spawnOffScreen))) ||
                        !RValue_toBool(Instance_getSelfVar(self, hldIdle.spawnOffScreen));
    if (branch && !hldIdleCallScript(ctx, self, hldActionIsPaused, nullptr, 0, &paused)) HLD_IDLE_FAIL(HLD_IDLE_SPAWNER, 10);
    // with (spawnChild): every source must be a value GML can read.
    const int32_t fromSpawner[] = {hldIdle.startingState, hldIdle.caseScript, hldIdle.caseCheck, hldIdle.caseArg,
                                   hldIdle.caseDelay, hldIdle.linkID};
    if (child != nullptr) {
        for (size_t i = 0; i < sizeof(fromSpawner) / sizeof(*fromSpawner); ++i)
            if (IntRValueHashMap_findSlot(&self->selfVars, fromSpawner[i]) == nullptr) HLD_IDLE_FAIL(HLD_IDLE_SPAWNER, 11);
        if (IntRValueHashMap_findSlot(&child->selfVars, hldIdle.caseState) == nullptr ||
            IntRValueHashMap_findSlot(&child->selfVars, hldIdle.showMenu) == nullptr) HLD_IDLE_FAIL(HLD_IDLE_SPAWNER, 12);
        if (child == self) HLD_IDLE_FAIL(HLD_IDLE_SPAWNER, 13);
    }

    // As the bytecode fast path for finished spawners (idle-spawner.inc) has always written them: reals.
    hldIdleSetVar(self, hldIdle.inWall, RValue_makeReal(0.0));
    hldIdleSetBuiltin(ctx, self, BUILTIN_VAR_VISIBLE, "visible", canEditValue);
    hldIdleSetVar(self, hldIdle.canSpawn, RValue_makeReal(1.0));
    if (child != nullptr) {
        hldIdleSetVar(child, hldIdle.editorSpawner, VMBuiltins_getVariable(ctx, self, BUILTIN_VAR_ID, "id", -1));
        hldIdleSetVar(self, hldIdle.childX, VMBuiltins_getVariable(ctx, child, BUILTIN_VAR_X, "x", -1));
        hldIdleSetVar(self, hldIdle.childY, VMBuiltins_getVariable(ctx, child, BUILTIN_VAR_Y, "y", -1));
        for (size_t i = 0; i < sizeof(fromSpawner) / sizeof(*fromSpawner); ++i)
            hldIdleSetVar(child, fromSpawner[i], Instance_getSelfVar(self, fromSpawner[i]));
        hldIdleSetVar(self, hldIdle.caseState, Instance_getSelfVar(child, hldIdle.caseState));
        hldIdleSetVar(self, hldIdle.showMenu, Instance_getSelfVar(child, hldIdle.showMenu));
    }
    return true;
}

// ---- FlameVent_Step_0, waiting ----
static bool hldIdleVent(VMContext* ctx, Instance* self) {
    Instance* global = ctx->globalScopeInstance;
    GMLReal height, t;
    if (!hldIdleNumber(global, hldIdle.roomHei, &height) || height == 0) HLD_IDLE_FAIL(HLD_IDLE_VENT, 1);
    Instance* collider;
    Instance* base;
    if (!hldIdleTarget(ctx, self, hldIdle.flameHurtCollider, &collider) || collider != nullptr) HLD_IDLE_FAIL(HLD_IDLE_VENT, 2);
    if (!hldIdleTarget(ctx, self, hldIdle.base, &base) || base == nullptr || base == self) HLD_IDLE_FAIL(HLD_IDLE_VENT, 3);
    if (!hldIdleIs(ctx, self, hldIdle.deactivate, 0) || !hldIdleIs(ctx, self, hldIdle.editorHidden, 0)) HLD_IDLE_FAIL(HLD_IDLE_VENT, 4);
    if (!hldIdleIs(ctx, self, hldIdle.state, 0) || !hldIdleIs(ctx, self, hldIdle.flameFX, -999999)) HLD_IDLE_FAIL(HLD_IDLE_VENT, 5);
    if (!hldIdleNumber(self, hldIdle.t, &t) || !(t > 1) || t > 1e9) HLD_IDLE_FAIL(HLD_IDLE_VENT, 6);
    const RValue tValue = Instance_getSelfVar(self, hldIdle.t);
    if (tValue.type == RVALUE_INT32 && tValue.int32 == INT32_MAX) HLD_IDLE_FAIL(HLD_IDLE_VENT, 7);
    bool paused;
    if (!hldIdleCallScript(ctx, self, hldActionIsPaused, nullptr, 0, &paused) || paused) HLD_IDLE_FAIL(HLD_IDLE_VENT, 8);
    // The trigger checks, in the GML's order; any hit changes state, which the GML step does.
    const int32_t objects[4] = {419, 17, 240, 437};
    for (int i = 0; i < 4; ++i) {
        RValue query[3] = {RValue_makeReal(self->x), RValue_makeReal(self->y), RValue_makeInt32(objects[i])};
        RValue hit = hldIdleBuiltin(ctx, self, hldIdle.placeMeeting, query, 3);
        const bool touched = RValue_toBool(hit);
        RValue_free(&hit);
        RValue at[3] = {RValue_makeReal(self->x), RValue_makeReal(self->y), RValue_makeInt32(hldIdle.objWeapon)};
        RValue col = hldIdleBuiltin(ctx, self, hldIdle.instancePlace, at, 3);
        const int32_t colId = RValue_toInt32(col);
        const bool colTruth = RValue_toBool(col);
        RValue_free(&col);
        if (touched) HLD_IDLE_FAIL(HLD_IDLE_VENT, 9);
        if (colTruth) {
            Instance* weapon = colId >= INSTANCE_ID_BASE ? VM_findInstanceByTarget(ctx, colId) : nullptr;
            if (weapon == nullptr || weapon->spriteIndex == hldIdle.sprFlame) HLD_IDLE_FAIL(HLD_IDLE_VENT, 10);
        }
    }

    // with (flameHurtCollider) -- none.  visible = false
    hldIdleSetBuiltin(ctx, self, BUILTIN_VAR_VISIBLE, "visible", RValue_makeBool(false));
    // with (base) { x = other.x; y = other.y; }
    hldIdleSetBuiltin(ctx, base, BUILTIN_VAR_X, "x", VMBuiltins_getVariable(ctx, self, BUILTIN_VAR_X, "x", -1));
    hldIdleSetBuiltin(ctx, base, BUILTIN_VAR_Y, "y", VMBuiltins_getVariable(ctx, self, BUILTIN_VAR_Y, "y", -1));
    // setdepth(): if (depth != (-y / global.roomHei)) depth = -y / global.roomHei;   moddepth(1): depth -= 1 / roomHei
    const GMLReal y = (GMLReal) self->y;
    const GMLReal target = -y / height;
    GMLReal depth = RValue_toReal(hldIdleGetBuiltin(ctx, self, BUILTIN_VAR_DEPTH, "depth"));
    if (hldCompare(ctx, depth, target) != 0) {
        hldIdleSetBuiltin(ctx, self, BUILTIN_VAR_DEPTH, "depth", RValue_makeReal(target));
        depth = RValue_toReal(hldIdleGetBuiltin(ctx, self, BUILTIN_VAR_DEPTH, "depth"));
    }
    hldIdleSetBuiltin(ctx, self, BUILTIN_VAR_DEPTH, "depth", RValue_makeReal(depth - 1.0 / height));
    // the loop leaves obj = 437; t++
    hldIdleSetVar(self, hldIdle.obj, RValue_makeReal(437.0));  // the vent step runs as bytecode: stored numbers are reals
    hldIdleSetVar(self, hldIdle.t, tValue.type == RVALUE_INT32 ? RValue_makeInt32(tValue.int32 + 1) : RValue_makeReal(t + 1));
    // case 0: base.sprite_index = sprite_index; base.image_index += 0.5   (t > 2 here, flameFX is none)
    hldIdleSetBuiltin(ctx, base, BUILTIN_VAR_SPRITE_INDEX, "sprite_index",
                      VMBuiltins_getVariable(ctx, self, BUILTIN_VAR_SPRITE_INDEX, "sprite_index", -1));
    const GMLReal frame = RValue_toReal(hldIdleGetBuiltin(ctx, base, BUILTIN_VAR_IMAGE_INDEX, "image_index"));
    hldIdleSetBuiltin(ctx, base, BUILTIN_VAR_IMAGE_INDEX, "image_index", RValue_makeReal(frame + 0.5));
    return true;
}

static int hldIdleKind(VMContext* ctx, int32_t codeIndex) {
    if (hldIdle.context != ctx) hldIdleBind(ctx);
    if (!hldIdle.ok) return HLD_IDLE_NONE;
    if (hldIdle.codes[HLD_IDLE_SPAWNER] == codeIndex) return HLD_IDLE_SPAWNER;
#ifdef HLD_IDLE_VENTS
    // Slower than the bytecode's own vent guard (which skips the probe loop when nothing is near); measurement only.
    if (hldIdle.codes[HLD_IDLE_VENT] == codeIndex) return HLD_IDLE_VENT;
#endif
    return HLD_IDLE_NONE;
}

static bool hldIdleRun(VMContext* ctx, int kind, Instance* self) {
    if (self == nullptr || self->objectIndex == STRUCT_OBJECT_INDEX || ctx->runner == nullptr || ctx->globalScopeInstance == nullptr) return false;
    const GMLReal epsilon = ctx->runner->mathEpsilon;
    if (!(epsilon >= 0.0 && epsilon < 0.5)) return false;
    hldIdleWriteCount = 0;
    const bool done = kind == HLD_IDLE_SPAWNER ? hldIdleSpawner(ctx, self) : hldIdleVent(ctx, self);
    if (done) ++hldIdle.steps[kind]; else ++hldIdle.fallbacks[kind];
    const int frame = ctx->runner->frameCount;
    static int reported = -1;
    if (frame % 900 == 0 && frame != reported) {
        reported = frame;
        logInfo("HLD idle steps frame=%d spawner=%u/%u vent=%u/%u\n", frame, hldIdle.steps[1], hldIdle.fallbacks[1],
                hldIdle.steps[2], hldIdle.fallbacks[2]);
        for (int k = 1; k < HLD_IDLE_KINDS; ++k) {
            logInfo("HLD idle fallbacks %s:", hldIdleNames[k]);
            for (int r = 0; r < 16; ++r) if (hldIdleWhy[k][r]) logInfo(" %d=%u", r, hldIdleWhy[k][r]);
            logInfo("\n");
        }
        memset(hldIdleWhy, 0, sizeof(hldIdleWhy));
        memset(hldIdle.steps, 0, sizeof(hldIdle.steps));
        memset(hldIdle.fallbacks, 0, sizeof(hldIdle.fallbacks));
    }
    return done;
}

#ifndef HLD_CHECK_IDLE_STEPS
static bool hldIdleStep(VMContext* ctx, int32_t codeIndex, Instance* self) {
    const int kind = hldIdleKind(ctx, codeIndex);
    return kind != HLD_IDLE_NONE && hldIdleRun(ctx, kind, self);
}
#else
// ---- checking build: snapshot, predict, let the GML run, compare ----
enum { HLD_IDLE_SNAP_VARS = 160, HLD_IDLE_SNAP_INSTANCES = 3 };
typedef struct { int32_t key; RValue value; } HldIdleVar;
typedef struct {
    Instance* inst;
    int count;
    HldIdleVar vars[HLD_IDLE_SNAP_VARS];
    float x, y, imageIndex, imageXscale, imageYscale, imageAlpha;
    GMLReal depth, imageAngle;
    int32_t spriteIndex, maskIndex;
    bool visible, solid, active;
} HldIdleSnap;
static struct {
    bool pending;
    int32_t codeIndex;
    int kind;
    Instance* self;
    int snaps;
    HldIdleSnap snap[HLD_IDLE_SNAP_INSTANCES];
    HldIdleWrite writes[HLD_IDLE_MAX_WRITES];
    int writeCount;
    uint32_t instanceCount;
} hldIdleCheck;
static unsigned hldIdleChecked, hldIdleMismatches, hldIdleKindChecked[HLD_IDLE_KINDS], hldIdleKindMismatches[HLD_IDLE_KINDS];

static void hldIdleTake(HldIdleSnap* s, Instance* inst) {
    s->inst = inst;
    s->count = 0;
    IntRValueHashMap* map = &inst->selfVars;
    for (uint32_t i = 0; i < map->capacity && s->count < HLD_IDLE_SNAP_VARS; ++i)
        if (map->entries[i].key != INT_RVALUE_HASHMAP_EMPTY_KEY) s->vars[s->count++] = (HldIdleVar){map->entries[i].key, map->entries[i].value};
    s->x = inst->x; s->y = inst->y; s->imageIndex = inst->imageIndex; s->imageXscale = inst->imageXscale;
    s->imageYscale = inst->imageYscale; s->imageAlpha = inst->imageAlpha; s->depth = inst->depth; s->imageAngle = inst->imageAngle;
    s->spriteIndex = inst->spriteIndex; s->maskIndex = inst->maskIndex; s->visible = inst->visible; s->solid = inst->solid;
    s->active = inst->active;
}

static bool hldIdleSame(RValue a, RValue b) {
    if (a.type != b.type) return false;
    switch (a.type) {
        case RVALUE_REAL: return memcmp(&a.real, &b.real, sizeof(a.real)) == 0;
        case RVALUE_INT32: case RVALUE_BOOL: return a.int32 == b.int32;
#ifndef NO_RVALUE_INT64
        case RVALUE_INT64: return a.int64 == b.int64;
#endif
        case RVALUE_STRING: return a.string == b.string || (a.string != nullptr && b.string != nullptr && strcmp(a.string, b.string) == 0);
        case RVALUE_ARRAY: return a.array == b.array;
        case RVALUE_UNDEFINED: return true;
        default: return memcmp(&a, &b, sizeof(a)) == 0;
    }
}

static void hldIdleReport(const char* what, Instance* inst, int32_t key, RValue got, RValue want) {
    ++hldIdleMismatches;
    if (++hldIdleKindMismatches[hldIdleCheck.kind] > 12) return;
    const char* name = "?";
    VMContext* ctx = (VMContext*) hldIdle.context;
    for (uint32_t i = 0; key >= 0 && i < ctx->dataWin->vari.variableCount; ++i)
        if (ctx->dataWin->vari.variables[i].varID == key && ctx->dataWin->vari.variables[i].instanceType != INSTANCE_LOCAL) { name = ctx->dataWin->vari.variables[i].name; break; }
    logError("HLD idle check %s %s inst=%u obj=%s %s: got type %d %.17g, predicted type %d %.17g\n",
             hldIdleNames[hldIdleCheck.kind], what, inst->instanceId, ctx->dataWin->objt.objects[inst->objectIndex].name,
             key >= 0 ? name : "builtin", got.type, (double) (got.type == RVALUE_REAL || got.type == RVALUE_INT32 || got.type == RVALUE_BOOL ? RValue_toReal(got) : -12345),
             want.type, (double) (want.type == RVALUE_REAL || want.type == RVALUE_INT32 || want.type == RVALUE_BOOL ? RValue_toReal(want) : -12345));
}

static void hldIdleExpect(VMContext* ctx, int32_t codeIndex, Instance* self) {
    const int kind = hldIdleKind(ctx, codeIndex);
    if (kind == HLD_IDLE_NONE || hldIdleCheck.pending) return;
    hldIdleRecording = true;
    const bool done = hldIdleRun(ctx, kind, self);
    hldIdleRecording = false;
    if (!done) return;
    hldIdleCheck.pending = true;
    hldIdleCheck.codeIndex = codeIndex;
    hldIdleCheck.kind = kind;
    hldIdleCheck.self = self;
    hldIdleCheck.writeCount = hldIdleWriteCount;
    memcpy(hldIdleCheck.writes, hldIdleWrites, sizeof(HldIdleWrite) * (size_t) hldIdleWriteCount);
    hldIdleCheck.snaps = 0;
    Instance* involved[HLD_IDLE_SNAP_INSTANCES] = {self, nullptr, nullptr};
    int n = 1;
    for (int i = 0; i < hldIdleWriteCount; ++i) {
        Instance* inst = hldIdleWrites[i].inst;
        bool seen = false;
        for (int j = 0; j < n; ++j) seen = seen || involved[j] == inst;
        if (!seen && n < HLD_IDLE_SNAP_INSTANCES) involved[n++] = inst;
    }
    for (int j = 0; j < n; ++j) hldIdleTake(&hldIdleCheck.snap[hldIdleCheck.snaps++], involved[j]);
    hldIdleCheck.instanceCount = (uint32_t) arrlen(ctx->runner->instances);
}

static bool hldIdlePredicted(Instance* inst, int32_t key, int16_t builtin, RValue* out) {
    bool found = false;
    for (int i = 0; i < hldIdleCheck.writeCount; ++i)
        if (hldIdleCheck.writes[i].inst == inst && hldIdleCheck.writes[i].var == key && hldIdleCheck.writes[i].builtin == builtin) {
            *out = hldIdleCheck.writes[i].value;
            found = true;
        }
    return found;
}

static void hldIdleVerify(VMContext* ctx, int32_t codeIndex, Instance* self) {
    if (!hldIdleCheck.pending || hldIdleCheck.codeIndex != codeIndex || hldIdleCheck.self != self) return;
    hldIdleCheck.pending = false;
    for (int s = 0; s < hldIdleCheck.snaps; ++s) {
        HldIdleSnap* before = &hldIdleCheck.snap[s];
        Instance* inst = before->inst;
        HldIdleSnap after;
        hldIdleTake(&after, inst);
        // every variable now present: predicted write, else unchanged
        for (int i = 0; i < after.count; ++i) {
            RValue want = RValue_makeUndefined();
            bool known = hldIdlePredicted(inst, after.vars[i].key, -1, &want);
            if (!known) {
                for (int j = 0; j < before->count; ++j) if (before->vars[j].key == after.vars[i].key) { want = before->vars[j].value; known = true; break; }
            }
            if (!known) { hldIdleReport("new variable", inst, after.vars[i].key, after.vars[i].value, want); continue; }
            if (!hldIdleSame(after.vars[i].value, want)) hldIdleReport("variable", inst, after.vars[i].key, after.vars[i].value, want);
        }
        if (after.count != before->count) {
            int predictedNew = 0;
            for (int i = 0; i < after.count; ++i) {
                bool old = false;
                for (int j = 0; j < before->count; ++j) old = old || before->vars[j].key == after.vars[i].key;
                predictedNew += !old;
            }
            if (after.count - predictedNew != before->count) hldIdleReport("variable count", inst, -1, RValue_makeInt32(after.count), RValue_makeInt32(before->count));
        }
        // builtins: predicted value through the same setter semantics, else unchanged
        RValue want;
        const float px = hldIdlePredicted(inst, -1, BUILTIN_VAR_X, &want) ? (float) RValue_toReal(want) : before->x;
        const float py = hldIdlePredicted(inst, -1, BUILTIN_VAR_Y, &want) ? (float) RValue_toReal(want) : before->y;
        const float pf = hldIdlePredicted(inst, -1, BUILTIN_VAR_IMAGE_INDEX, &want) ? (float) RValue_toReal(want) : before->imageIndex;
        const bool pv = hldIdlePredicted(inst, -1, BUILTIN_VAR_VISIBLE, &want) ? RValue_toBool(want) : before->visible;
        const int32_t ps = hldIdlePredicted(inst, -1, BUILTIN_VAR_SPRITE_INDEX, &want) ? RValue_toInt32(want) : before->spriteIndex;
        GMLReal pd = before->depth;
        for (int i = 0; i < hldIdleCheck.writeCount; ++i)
            if (hldIdleCheck.writes[i].inst == inst && hldIdleCheck.writes[i].builtin == BUILTIN_VAR_DEPTH) {
                const GMLReal d = RValue_toReal(hldIdleCheck.writes[i].value);
                if (!isnan(d)) pd = d;
            }
        if (after.x != px) hldIdleReport("x", inst, -1, RValue_makeReal(after.x), RValue_makeReal(px));
        if (after.y != py) hldIdleReport("y", inst, -1, RValue_makeReal(after.y), RValue_makeReal(py));
        if (memcmp(&after.imageIndex, &pf, sizeof(pf)) != 0) hldIdleReport("image_index", inst, -1, RValue_makeReal(after.imageIndex), RValue_makeReal(pf));
        if (after.visible != pv) hldIdleReport("visible", inst, -1, RValue_makeBool(after.visible), RValue_makeBool(pv));
        if (after.spriteIndex != ps) hldIdleReport("sprite_index", inst, -1, RValue_makeInt32(after.spriteIndex), RValue_makeInt32(ps));
        if (memcmp(&after.depth, &pd, sizeof(pd)) != 0) hldIdleReport("depth", inst, -1, RValue_makeReal(after.depth), RValue_makeReal(pd));
        if (after.imageXscale != before->imageXscale || after.imageYscale != before->imageYscale || after.imageAlpha != before->imageAlpha ||
            after.imageAngle != before->imageAngle || after.maskIndex != before->maskIndex || after.solid != before->solid ||
            after.active != before->active)
            hldIdleReport("other builtin", inst, -1, RValue_makeInt32(0), RValue_makeInt32(1));
    }
    if ((uint32_t) arrlen(ctx->runner->instances) != hldIdleCheck.instanceCount)
        hldIdleReport("instance count", hldIdleCheck.self, -1, RValue_makeInt32((int32_t) arrlen(ctx->runner->instances)),
                      RValue_makeInt32((int32_t) hldIdleCheck.instanceCount));
    ++hldIdleKindChecked[hldIdleCheck.kind];
    if (++hldIdleChecked % 5000 == 0)
        logInfo("HLD idle check: %u steps compared, %u differences (spawner %u/%u, vent %u/%u)\n", hldIdleChecked, hldIdleMismatches,
                hldIdleKindChecked[1], hldIdleKindMismatches[1], hldIdleKindChecked[2], hldIdleKindMismatches[2]);
}
#endif
'''


def with_idle_steps(code, checked=False):
    assert "static bool hldActionIsPaused(" in code, "needs native_scripts_source"
    if checked:
        # Every way out of VM_executeCode is verified: the original becomes the inner function of a wrapper.
        inner = SIGNATURE.replace("RValue VM_executeCode(", "static RValue hldIdleInnerExecute(")
        code = replace_once(code, SIGNATURE, "static void hldIdleExpect(VMContext*, int32_t, Instance*); "
                            "static void hldIdleVerify(VMContext*, int32_t, Instance*); " + inner)
        wrapper = SIGNATURE + """
    hldIdleExpect(ctx, codeIndex, selfInstance);
    RValue hldIdleResult = hldIdleInnerExecute(ctx, codeIndex, selfInstance, otherInstance, eventObjectIndex, eventType,
                                               eventSubtype, args, argCount);
    hldIdleVerify(ctx, codeIndex, selfInstance);
    return hldIdleResult;
}
"""
        return code + "\n#define HLD_CHECK_IDLE_STEPS\n" + IDLE + wrapper
    declarations = "static bool hldIdleStep(VMContext*, int32_t, Instance*); "
    # As a translated entry ends (HLDC_LEAVE): no saved array references, the fallthrough value.
    hook = " if (argCount == 0 && hldIdleStep(ctx, codeIndex, selfInstance)) { ctx->savearefBalance = 0; return scriptFallthroughReturnValue(ctx); }"
    code = replace_once(code, SIGNATURE, declarations + SIGNATURE)
    # First in the body, ahead of the translated fast dispatch and the bytecode fast paths.
    end = code.index(SIGNATURE) + len(SIGNATURE)
    return code[:end] + hook + code[end:] + "\n" + IDLE
