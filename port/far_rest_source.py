"""Objects far from the camera that are only waiting skip their step events, and catch up when they wake.

East Lab measured 4.7 ms of step time in objects more than a screen away (resting them all: 27.7 -> 22.9 ms). Each
kind below rests only in a state where its step makes no change that matters while it is out of sight, and wakes
the moment that stops being true; counters it would have advanced (timers, animation frames) are advanced on wake by
the number of frames it rested, unless something else changed them meanwhile. Nothing rests while the game is paused
or the editor is on, or in the first frames of a room.

  enemy (and kinds that use its step events)  switched off by the game (deactivateInstance): its Begin step only
        clears two values that are already clear, its Step and End steps exit at once. Exact.
  EnemyHitMask  its enemy is alive, not a boss and more than 100 px off screen: the End step exits at once. Exact.
  FlameVent     waiting (state 0, no flame), 120 px off screen, nothing that could set it off within 96 px:
        on wake t and its base's animation frame advance as the step would have.
  HealthKit     unused, untouched, on the ground, 120 px off screen: on wake t and the animation advance.
  destructable  switched off by the game, 120 px off screen: hidden, on wake the animation advances.
  WaterFloor    already in its off-screen state, its region unmoved, 120 px off screen. Exact.

ux0:data/hld-vm/no-far-rest turns it off (for comparison runs).
"""

from runtime_verification_source import replace_once

HELPER = r'''
// ===[ Far objects rest (far_rest_source.py) ]===
enum { HLD_REST_NONE, HLD_REST_ENEMY, HLD_REST_HITMASK, HLD_REST_VENT, HLD_REST_KIT, HLD_REST_CRATE, HLD_REST_WATER, HLD_REST_REGION,
       HLD_REST_CASE_ONLY, HLD_REST_PLATFORM, HLD_REST_KINDS };
static const char* const hldRestNames[HLD_REST_KINDS] = {"", "enemy", "hitmask", "vent", "kit", "crate", "water", "region", "caseonly",
                                                         "platform"};
typedef struct { uint32_t key; int32_t frames; GMLReal t; float image; int32_t lastFrame; uint8_t near; } HldRestEntry;
static struct {
    const DataWin* data;
    const void* room;           // the room the resting table belongs to
    bool ok;
    uint8_t* kinds;             // per object
    uint8_t* moverKind;         // per object: 1 always sets off vents, 2 an enemy (unless switched off)
    uint8_t* drawKind;          // per object: 1 Draw is the enemy's (exits when switched off), 2 HealthKit's (only draws)
    int32_t showDebugTools;
    uint8_t* stepMask;          // per object: bit s set when the kind's rule covers step subtype s (0 begin, 1 step, 2 end)
    int32_t gamePause, allPause, roomSelect, canEdit, roomT, screen;
    int32_t deactivate, editorHidden, selectedInEditor, damageThisFrame, owner, boss, state, flameFX, flameHurtCollider, t, base,
            used, active, z, zspd, pressT, collides, imgspd, myRegion, wid, hei, interactiveObj, nearestInteractiveObj,
            distantInteractiveObj;
    int32_t objChar, objEnemy, objStar, objLeap, objWeapon, objKit, objGrump, objMovingPlatform, objMovingBlock;
    int32_t enemyState, pause, fireTimer, lifeT, freeze, floorZ, xspd, yspd, moveInDir, moveToGoal, invincTimer, offAmt, shake,
            lowAudioEffect, shakedir;
    unsigned ambushRests, ambushWakes, ambushChecks, ambushDiffs;
    int32_t justcreated, drag, usesCaseChecking, caseScript, caseState, caseCheck, caseArg, caseTouch;
    int32_t objMelty, linkID, hp, maxhp, caseLinkReact;
    int32_t activated, sinkStallT, destroyStall, myPlatform, warnSoundPitch, upDownSprite, sturdyFrame, roomHei;
    int32_t sprNone, sprBuried, swordPass, bulletPass, canHearShout, shadowSprite, drawToShadowSurf, nonFloor[8];
    unsigned nearRests;
    int frame;                  // frame of the cached per-frame facts
    bool frameOn;               // resting allowed this frame
    float* movers;              // x, y pairs of things that can set off a vent (this frame)
    int moverCount;
    bool moversReady;
    HldRestEntry* resting;      // stb_ds hash by instance id
    unsigned rests[HLD_REST_KINDS], wakes[HLD_REST_KINDS];
} hldRest;

static int32_t hldRestVar(Runner* runner, const char* name, bool global) {
    int32_t fallback = -1;
    for (uint32_t i = 0; i < runner->dataWin->vari.variableCount; ++i) {
        const Variable* v = &runner->dataWin->vari.variables[i];
        if (strcmp(v->name, name) != 0 || v->instanceType == INSTANCE_LOCAL || v->varID < 0) continue;
        if ((v->instanceType == INSTANCE_GLOBAL) == global) return v->varID;
        if (fallback < 0) fallback = v->varID;
    }
    return fallback;
}

static int32_t hldRestObject(Runner* runner, const char* name) {
    for (uint32_t i = 0; i < runner->dataWin->objt.count; ++i)
        if (strcmp(runner->dataWin->objt.objects[i].name, name) == 0) return (int32_t) i;
    return -1;
}

static int32_t hldRestCode(Runner* runner, const char* name) {
    const ptrdiff_t slot = shgeti(runner->vmContext->codeIndexByName, (char*) name);
    return slot >= 0 ? runner->vmContext->codeIndexByName[slot].value : -1;
}

static int32_t hldRestResolved(Runner* runner, int32_t object, int32_t subtype) {
    const int32_t slot = EventSlotMap_lookup(&runner->eventSlotMap, EVENT_STEP, subtype);
    if (slot < 0) return -1;
    int32_t owner = -1;
    return ResolvedEventTable_lookup(&runner->eventTable, object, slot, &owner);
}

static bool hldRestIsA(Runner* runner, int32_t object, int32_t ancestor) {
    for (int guard = 0; object >= 0 && (uint32_t) object < runner->dataWin->objt.count && guard < 64; ++guard) {
        if (object == ancestor) return true;
        object = runner->dataWin->objt.objects[object].parentId;
    }
    return false;
}

static bool hldRestIsEnemy(Runner* runner, int32_t object) { return hldRestIsA(runner, object, hldRest.objEnemy); }

static void hldRestBind(Runner* runner) {
    free(hldRest.kinds);
    free(hldRest.stepMask);
    free(hldRest.moverKind);
    free(hldRest.drawKind);
    arrfree(hldRest.movers);
    hmfree(hldRest.resting);
    memset(&hldRest, 0, sizeof(hldRest));
    hldRest.data = runner->dataWin;
    hldRest.frame = -1;
    FILE* off = fopen("ux0:data/hld-vm/no-far-rest", "r");
    if (off != NULL) { fclose(off); logInfo("Vita far rest off (no-far-rest)\n"); return; }
    if (runner->dataWin->gen8.gameID != 742741103 || runner->dataWin->gen8.wadVersion != 15) return;
    struct { int32_t* id; const char* name; bool global; } vars[] = {
        {&hldRest.gamePause, "gamePause", true}, {&hldRest.allPause, "allPause", true}, {&hldRest.canEdit, "canEdit", true},
        {&hldRest.roomT, "roomT", true}, {&hldRest.roomSelect, "roomSelect", false},
        {&hldRest.deactivate, "deactivateInstance", false}, {&hldRest.editorHidden, "editorHidden", false},
        {&hldRest.selectedInEditor, "selectedInEditor", false}, {&hldRest.damageThisFrame, "damageThisFrame", false},
        {&hldRest.owner, "owner", false}, {&hldRest.boss, "boss", false}, {&hldRest.state, "state", false},
        {&hldRest.flameFX, "flameFX", false}, {&hldRest.flameHurtCollider, "flameHurtCollider", false}, {&hldRest.t, "t", false},
        {&hldRest.base, "base", false}, {&hldRest.used, "used", false}, {&hldRest.active, "active", false},
        {&hldRest.z, "z", false}, {&hldRest.zspd, "zspd", false}, {&hldRest.pressT, "pressT", false},
        {&hldRest.collides, "collides", false}, {&hldRest.imgspd, "imgspd", false}, {&hldRest.myRegion, "myRegion", false},
        {&hldRest.wid, "wid", false}, {&hldRest.hei, "hei", false}, {&hldRest.interactiveObj, "interactiveObj", false},
        {&hldRest.nearestInteractiveObj, "nearestInteractiveObj", false},
        {&hldRest.distantInteractiveObj, "distantInteractiveObj", false},
    };
    for (size_t i = 0; i < sizeof(vars) / sizeof(*vars); ++i) {
        *vars[i].id = hldRestVar(runner, vars[i].name, vars[i].global);
        if (*vars[i].id < 0) { logInfo("Vita far rest off (no variable %s)\n", vars[i].name); return; }
    }
    hldRest.screen = hldRestObject(runner, "SCREEN");
    hldRest.objChar = hldRestObject(runner, "char");
    hldRest.objEnemy = hldRestObject(runner, "enemy");
    hldRest.objStar = hldRestObject(runner, "NinjaStar");
    hldRest.objLeap = hldRestObject(runner, "LeapFlame");
    hldRest.objWeapon = hldRestObject(runner, "enemyWeaponCol");
    hldRest.objKit = hldRestObject(runner, "HealthKit");
    hldRest.objGrump = hldRestObject(runner, "Grumpshroom");
    hldRest.objMelty = hldRestObject(runner, "Melty");
    hldRest.linkID = hldRestVar(runner, "linkID", false);
    hldRest.hp = hldRestVar(runner, "hp", false);
    hldRest.maxhp = hldRestVar(runner, "maxhp", false);
    hldRest.caseLinkReact = hldRestVar(runner, "CASE_LINKCASEREACT", true);
    hldRest.activated = hldRestVar(runner, "activated", false);
    hldRest.sinkStallT = hldRestVar(runner, "sinkStallT", false);
    hldRest.destroyStall = hldRestVar(runner, "destroyStall", false);
    hldRest.myPlatform = hldRestVar(runner, "myPlatform", false);
    hldRest.warnSoundPitch = hldRestVar(runner, "warnSoundPitch", false);
    hldRest.upDownSprite = hldRestVar(runner, "upDownSprite", false);
    hldRest.sturdyFrame = hldRestVar(runner, "sturdyFrame", false);
    hldRest.roomHei = hldRestVar(runner, "roomHei", true);
    hldRest.swordPass = hldRestVar(runner, "swordPass", false);
    hldRest.bulletPass = hldRestVar(runner, "bulletPass", false);
    hldRest.canHearShout = hldRestVar(runner, "canHearShout", false);
    hldRest.shadowSprite = hldRestVar(runner, "shadowSprite", false);
    hldRest.drawToShadowSurf = hldRestVar(runner, "drawToShadowSurf", false);
    hldRest.sprNone = hldRest.sprBuried = -1;
    for (uint32_t i = 0; i < runner->dataWin->sprt.count; ++i) {
        const char* name = runner->dataWin->sprt.sprites[i].name;
        if (name == nullptr) continue;
        if (strcmp(name, "spr_none") == 0) hldRest.sprNone = (int32_t) i;
        if (strcmp(name, "spr_FlameMiteBuried") == 0) hldRest.sprBuried = (int32_t) i;
    }
    {   // global.nonFloorPlatforms: a resting enemy's shadow search (drawToShadowSurf) finds none of these nearby
        static const char* const names[8] = {"MovingPlatform", "RisingPlatform", "PhasePlatform", "DropPlatform", "Button",
                                             "StairsRight", "StairsLeft", "StairsUp"};
        for (int k = 0; k < 8; ++k) hldRest.nonFloor[k] = hldRestObject(runner, names[k]);
    }
    hldRest.objMovingPlatform = hldRestObject(runner, "MovingPlatform");
    hldRest.objMovingBlock = hldRestObject(runner, "MovingBlock");
    hldRest.justcreated = hldRestVar(runner, "justcreated", false);
    hldRest.drag = hldRestVar(runner, "drag", false);
    hldRest.usesCaseChecking = hldRestVar(runner, "usesCaseChecking", false);
    hldRest.caseScript = hldRestVar(runner, "caseScript", false);
    hldRest.caseState = hldRestVar(runner, "caseState", false);
    hldRest.caseCheck = hldRestVar(runner, "caseCheck", false);
    hldRest.caseArg = hldRestVar(runner, "caseArg", false);
    hldRest.caseTouch = hldRestVar(runner, "CASE_TOUCHOBJECT", true);
    {
        struct { int32_t* id; const char* name; } ambushVars[] = {
            {&hldRest.enemyState, "enemyState"}, {&hldRest.pause, "pause"}, {&hldRest.fireTimer, "fireTimer"},
            {&hldRest.lifeT, "lifeT"}, {&hldRest.freeze, "freeze"}, {&hldRest.floorZ, "floorZ"}, {&hldRest.xspd, "xspd"},
            {&hldRest.yspd, "yspd"}, {&hldRest.moveInDir, "moveInDir"}, {&hldRest.moveToGoal, "moveToGoal"},
            {&hldRest.invincTimer, "invincTimer"}, {&hldRest.offAmt, "offAmt"}, {&hldRest.shake, "shake"},
            {&hldRest.lowAudioEffect, "lowAudioEffect"}, {&hldRest.shakedir, "shakedir"},
        };
        for (size_t i = 0; i < sizeof(ambushVars) / sizeof(*ambushVars); ++i) {
            *ambushVars[i].id = hldRestVar(runner, ambushVars[i].name, false);
            if (*ambushVars[i].id < 0) hldRest.objGrump = -1;  // a variable is missing: no hidden-enemy rests
        }
    }
    if (hldRest.screen < 0 || hldRest.objChar < 0 || hldRest.objEnemy < 0 || hldRest.objStar < 0 || hldRest.objLeap < 0 ||
        hldRest.objWeapon < 0 || hldRest.objKit < 0) { logInfo("Vita far rest off (objects)\n"); return; }
    const uint32_t count = runner->dataWin->objt.count;
    hldRest.kinds = safeCalloc(count, 1);
    hldRest.stepMask = safeCalloc(count, 1);
    hldRest.moverKind = safeCalloc(count, 1);
    hldRest.drawKind = safeCalloc(count, 1);
    hldRest.showDebugTools = hldRestVar(runner, "showDebugTools", true);
    {
        const int32_t drawSlot = EventSlotMap_lookup(&runner->eventSlotMap, EVENT_DRAW, DRAW_NORMAL);
        const int32_t enemyDraw = hldRestCode(runner, "gml_Object_enemy_Draw_0"), kitDraw = hldRestCode(runner, "gml_Object_HealthKit_Draw_0");
        for (uint32_t o = 0; drawSlot >= 0 && hldRest.showDebugTools >= 0 && o < count; ++o) {
            int32_t owner = -1;
            const int32_t code = ResolvedEventTable_lookup(&runner->eventTable, (int32_t) o, drawSlot, &owner);
            if (code >= 0 && code == enemyDraw && hldRestIsEnemy(runner, (int32_t) o)) hldRest.drawKind[o] = 1;
            else if (code >= 0 && code == kitDraw && (int32_t) o == hldRest.objKit) hldRest.drawKind[o] = 2;
        }
    }
    for (uint32_t o = 0; o < count; ++o) {
        if (hldRestIsA(runner, (int32_t) o, hldRest.objChar) || hldRestIsA(runner, (int32_t) o, hldRest.objStar) ||
            hldRestIsA(runner, (int32_t) o, hldRest.objLeap) || hldRestIsA(runner, (int32_t) o, hldRest.objWeapon))
            hldRest.moverKind[o] = 1;
        else if (hldRestIsEnemy(runner, (int32_t) o))
            hldRest.moverKind[o] = 2;
    }
    const int32_t enemyCodes[3] = {hldRestCode(runner, "gml_Object_enemy_Step_1"), hldRestCode(runner, "gml_Object_enemy_Step_0"),
                                   hldRestCode(runner, "gml_Object_enemy_Step_2")};
    const struct { const char* object; int kind; int subtype; const char* code; } single[] = {
        {"EnemyHitMask", HLD_REST_HITMASK, STEP_END, "gml_Object_EnemyHitMask_Step_2"},
        {"FlameVent", HLD_REST_VENT, STEP_NORMAL, "gml_Object_FlameVent_Step_0"},
        {"HealthKit", HLD_REST_KIT, STEP_END, "gml_Object_HealthKit_Step_2"},
        {"destructable", HLD_REST_CRATE, STEP_NORMAL, "gml_Object_destructable_Step_0"},
        {"WaterFloor", HLD_REST_WATER, STEP_NORMAL, "gml_Object_WaterFloor_Step_0"},
        {"Region", HLD_REST_REGION, STEP_NORMAL, "gml_Object_Region_Step_0"},
        {"CameraLock", HLD_REST_CASE_ONLY, STEP_NORMAL, "gml_Object_CameraLock_Step_0"},
        {"EmptyObject", HLD_REST_CASE_ONLY, STEP_NORMAL, "gml_Object_EmptyObject_Step_0"},
        {"RisingPlatform", HLD_REST_PLATFORM, STEP_NORMAL, "gml_Object_RisingPlatform_Step_0"},
    };
    const int32_t subtypes[3] = {STEP_BEGIN, STEP_NORMAL, STEP_END};
    unsigned bound = 0;
    for (uint32_t o = 0; o < count; ++o) {
        if (hldRestIsEnemy(runner, (int32_t) o)) {
            // Only the step events the enemy object itself defines; a kind with its own step keeps running that one.
            uint8_t mask = 0;
            for (int s = 0; s < 3; ++s) {
                const int32_t code = hldRestResolved(runner, (int32_t) o, subtypes[s]);
                if (code < 0 || code == enemyCodes[s]) mask |= (uint8_t) (1u << s);  // none at all, or the enemy's own
            }
            if (mask == 7) { hldRest.kinds[o] = HLD_REST_ENEMY; hldRest.stepMask[o] = mask; ++bound; }
            continue;
        }
        for (size_t k = 0; k < sizeof(single) / sizeof(*single); ++k) {
            if (strcmp(runner->dataWin->objt.objects[o].name, single[k].object) != 0) continue;
            const int32_t code = hldRestCode(runner, single[k].code);
            if (code < 0 || hldRestResolved(runner, (int32_t) o, single[k].subtype) != code) {
                logInfo("Vita far rest: %s not bound (code %d resolved %d)\n", single[k].object, code,
                        hldRestResolved(runner, (int32_t) o, single[k].subtype));
                break;
            }
            // every other step event of the object must be absent
            bool others = false;
            for (int s = 0; s < 3; ++s)
                if (subtypes[s] != single[k].subtype && hldRestResolved(runner, (int32_t) o, subtypes[s]) >= 0) others = true;
            // Only the governed event is ever skipped; for the case objects, the others (EditorObj's Begin step, which
            // sets visible) keep running.
            if (single[k].kind == HLD_REST_REGION || single[k].kind == HLD_REST_CASE_ONLY || single[k].kind == HLD_REST_PLATFORM) others = false;
            if (others) {
                logInfo("Vita far rest: %s not bound (other step events)\n", single[k].object);
                break;
            }
            hldRest.kinds[o] = (uint8_t) single[k].kind;
            hldRest.stepMask[o] = (uint8_t) (1u << (single[k].subtype == STEP_BEGIN ? 0 : single[k].subtype == STEP_NORMAL ? 1 : 2));
            ++bound;
            break;
        }
    }
    hldRest.ok = bound > 0;
    logInfo("Vita far rest bound %u object kinds\n", bound);
}

static inline bool hldRestNum(Instance* inst, int32_t var, GMLReal* out) {
    const RValue v = Instance_getSelfVar(inst, var);
    if (v.type != RVALUE_REAL && v.type != RVALUE_INT32 && v.type != RVALUE_BOOL) return false;
    *out = RValue_toReal(v);
    return isfinite(*out);
}

static inline bool hldRestIs(Instance* inst, int32_t var, GMLReal value) {
    GMLReal n;
    return hldRestNum(inst, var, &n) && n == value;
}

static inline bool hldRestTruth(Instance* inst, int32_t var, bool* out) {
    GMLReal n;
    if (!hldRestNum(inst, var, &n)) return false;
    *out = n > 0.5;
    return true;
}

// An instance held in a variable: true with *out (nullptr: none or gone); false when it is not a plain reference.
static bool hldRestTarget(Runner* runner, Instance* inst, int32_t var, Instance** out) {
    GMLReal n;
    if (!hldRestNum(inst, var, &n)) return false;
    const int32_t id = (int32_t) n;
    if ((GMLReal) id != n) return false;
    if (id == INSTANCE_NOONE || id == -999999) { *out = nullptr; return true; }
    if (id < INSTANCE_ID_BASE) return false;
    Instance* found = VM_findInstanceByTarget(runner->vmContext, id);
    if (found != nullptr && (found->objectIndex == STRUCT_OBJECT_INDEX || !found->active)) return false;
    *out = found;
    return true;
}

static bool hldRestFar(Runner* runner, float x, float y, float margin) {
    const GMLCamera* camera = Runner_getCameraForView(runner, 0);
    if (camera == nullptr) return false;
    return x < camera->viewX - margin || x > camera->viewX + camera->viewWidth + margin ||
           y < camera->viewY - margin || y > camera->viewY + camera->viewHeight + margin;
}

static void hldRestFrameFacts(Runner* runner) {
    hldRest.frame = runner->frameCount;
    if (hldRest.room != (const void*) runner->currentRoom) {  // a new room: its instances are new
        hmfree(hldRest.resting);
        hldRest.room = (const void*) runner->currentRoom;
    }
    hldRest.frameOn = false;
    hldRest.moversReady = false;
    Instance* global = runner->vmContext->globalScopeInstance;
    if (global == nullptr) return;
    GMLReal gamePause, allPause, roomT;
    bool editing;
    if (!hldRestNum(global, hldRest.gamePause, &gamePause) || !hldRestNum(global, hldRest.allPause, &allPause) ||
        !hldRestNum(global, hldRest.roomT, &roomT) || !hldRestTruth(global, hldRest.canEdit, &editing)) return;
    Instance* screen = VM_findInstanceByTarget(runner->vmContext, hldRest.screen);
    GMLReal roomSelect;
    if (screen == nullptr || !hldRestNum(screen, hldRest.roomSelect, &roomSelect)) return;
    const GMLReal epsilon = runner->mathEpsilon;
    const bool paused = GMLReal_fabs(gamePause - 1) <= epsilon || allPause > epsilon || GMLReal_fabs(roomSelect - 1) <= epsilon;
    hldRest.frameOn = !paused && !editing && roomT > 12;
    if (hldRest.frame % 900 == 0) {
        logInfo("Vita far rest frame=%d", hldRest.frame);
        for (int k = 1; k < HLD_REST_KINDS; ++k) logInfo(" %s=%u/%u", hldRestNames[k], hldRest.rests[k], hldRest.wakes[k]);
        logInfo(" hidden=%u/%u near=%u", hldRest.ambushRests, hldRest.ambushWakes, hldRest.nearRests);
        hldRest.ambushRests = hldRest.ambushWakes = hldRest.nearRests = 0;
        logInfo(" resting=%d\n", (int) hmlen(hldRest.resting));
        memset(hldRest.rests, 0, sizeof(hldRest.rests));
        memset(hldRest.wakes, 0, sizeof(hldRest.wakes));
    }
}

// Things that can set off a flame vent: the player, enemies the game has not switched off, ninja stars, leap flames
// and enemy weapon colliders.
static void hldRestMovers(Runner* runner) {
    hldRest.moversReady = true;
    hldRest.moverCount = 0;
    const int32_t count = (int32_t) arrlen(runner->instances);
    arrsetlen(hldRest.movers, 0);
    for (int32_t i = 0; i < count; ++i) {
        Instance* inst = runner->instances[i];
        if (!inst->active || inst->objectIndex < 0) continue;
        const int32_t o = inst->objectIndex;
        if ((uint32_t) o >= runner->dataWin->objt.count || hldRest.moverKind[o] == 0) continue;
        // enemies the game switched off do not move (kinds with their own steps always count)
        if (hldRest.moverKind[o] == 2 && hldRest.kinds[o] == HLD_REST_ENEMY && hldRestIs(inst, hldRest.deactivate, 1)) continue;
        arrput(hldRest.movers, inst->x);
        arrput(hldRest.movers, inst->y);
        ++hldRest.moverCount;
    }
}

static bool hldRestMoverNear(Runner* runner, float cx, float cy, float reach) {
    if (!hldRest.moversReady) hldRestMovers(runner);
    for (int i = 0; i < hldRest.moverCount; ++i)
        if (fabsf(hldRest.movers[2 * i] - cx) < reach && fabsf(hldRest.movers[2 * i + 1] - cy) < reach) return true;
    return false;
}

static bool hldPlatformQuiet(Runner* runner, Instance* inst);
static bool hldLinkCaseQuiet(Runner* runner, Instance* inst);

// Whether this instance may skip this step now; fills what to remember for its catch-up.
static bool hldRestMay(Runner* runner, Instance* inst, int kind, int32_t subtype, GMLReal* t, float* image) {
    *t = 0;
    *image = 0;
    switch (kind) {
        case HLD_REST_ENEMY: {
            bool off;
            if (!hldRestTruth(inst, hldRest.deactivate, &off) || !off) return false;
            if (subtype == STEP_BEGIN)  // it writes selectedInEditor = 0 and damageThisFrame = 0 before exiting
                return hldRestIs(inst, hldRest.selectedInEditor, 0) && hldRestIs(inst, hldRest.damageThisFrame, 0);
            return true;
        }
        case HLD_REST_HITMASK: {
            Instance* owner;
            if (!hldRestTarget(runner, inst, hldRest.owner, &owner) || owner == nullptr) return false;  // KillWithOwner acts
            bool boss;
            if (!hldRestTruth(owner, hldRest.boss, &boss) || boss) return false;
            return hldRestFar(runner, owner->x, owner->y, 101);  // !onscreen(owner.x, owner.y, 100)
        }
        case HLD_REST_VENT: {
            if (!hldRestFar(runner, inst->x + 16, inst->y + 16, 120)) return false;
            if (!hldRestIs(inst, hldRest.state, 0) || !hldRestIs(inst, hldRest.flameFX, -999999) ||
                !hldRestIs(inst, hldRest.deactivate, 0) || !hldRestIs(inst, hldRest.editorHidden, 0)) return false;
            Instance* collider;
            Instance* base;
            if (!hldRestTarget(runner, inst, hldRest.flameHurtCollider, &collider) || collider != nullptr) return false;
            if (!hldRestTarget(runner, inst, hldRest.base, &base) || base == nullptr) return false;
            if (!hldRestNum(inst, hldRest.t, t) || *t <= 1 || *t > 1e9) return false;
            if (hldRestMoverNear(runner, inst->x + 16, inst->y + 16, 96)) return false;
            *image = base->imageIndex;
            return true;
        }
        case HLD_REST_KIT: {
            if (!hldRestFar(runner, inst->x, inst->y, 120)) return false;
            if (!hldRestIs(inst, hldRest.used, 0) || !hldRestIs(inst, hldRest.active, 0) || !hldRestIs(inst, hldRest.z, 0) ||
                !hldRestIs(inst, hldRest.zspd, 0) || !hldRestIs(inst, hldRest.pressT, 0) || !hldRestIs(inst, hldRest.collides, 1))
                return false;
            GMLReal speed;
            if (!hldRestNum(inst, hldRest.imgspd, &speed) || !hldRestNum(inst, hldRest.t, t) || *t > 1e9) return false;
            // the player's interaction targets must not be this kit (its step raises the HUD for them)
            for (int32_t i = 0; i < (int32_t) arrlen(runner->instancesByExactObject[hldRest.objChar]); ++i) {
                Instance* player = runner->instancesByExactObject[hldRest.objChar][i];
                const int32_t refs[3] = {hldRest.interactiveObj, hldRest.nearestInteractiveObj, hldRest.distantInteractiveObj};
                for (int r = 0; r < 3; ++r) {
                    GMLReal id;
                    if (!hldRestNum(player, refs[r], &id) || id == (GMLReal) inst->instanceId) return false;
                }
            }
            *image = inst->imageIndex;
            return true;
        }
        case HLD_REST_CRATE: {
            bool off;
            if (!hldRestTruth(inst, hldRest.deactivate, &off) || !off || !hldRestFar(runner, inst->x, inst->y, 120)) return false;
            GMLReal speed;
            if (!hldRestNum(inst, hldRest.imgspd, &speed)) return false;
            *image = inst->imageIndex;
            return true;
        }
        case HLD_REST_REGION:
        case HLD_REST_CASE_ONLY: {
            // CaseCheck(): usesCaseChecking = 1, then nothing for no script (returns -1) or a finished case (state 3);
            // a waiting touch case on a Region does nothing while no player is inside it (and it fires on touch).
            if (hldRest.caseScript < 0 || hldRest.caseState < 0 || hldRest.usesCaseChecking < 0) return false;
            if (!hldRestIs(inst, hldRest.usesCaseChecking, 1)) return false;
            if (kind == HLD_REST_REGION) {
                // Region_Step_0 before CaseCheck: editor dragging only, and drag = 0 when the left button is released.
                if (hldRest.justcreated < 0 || hldRest.drag < 0 || RunnerMouse_checkButtonReleased(runner->mouse, 1)) return false;
                GMLReal created, dragging;
                if (!hldRestNum(inst, hldRest.justcreated, &created) || created == 1 || !hldRestNum(inst, hldRest.drag, &dragging) || dragging == 1)
                    return false;
            }
            GMLReal script, state;
            if (!hldRestNum(inst, hldRest.caseScript, &script) || !hldRestNum(inst, hldRest.caseState, &state)) return false;
            if (script == 0 || state == 3) return true;
            if (hldLinkCaseQuiet(runner, inst)) return true;  // a linked-case reaction whose links have not fired
            if (kind != HLD_REST_REGION || state != 0 || hldRest.caseTouch < 0) return false;
            GMLReal touch, check, arg, w, h;
            if (!hldRestNum(runner->vmContext->globalScopeInstance, hldRest.caseTouch, &touch) || script != touch) return false;
            if (!hldRestNum(inst, hldRest.caseCheck, &check) || check != 1 || !hldRestNum(inst, hldRest.caseArg, &arg) ||
                arg != (GMLReal) hldRest.objChar) return false;
            if (!hldRestNum(inst, hldRest.wid, &w) || !hldRestNum(inst, hldRest.hei, &h)) return false;
            Instance** players = runner->instancesByObject[hldRest.objChar];
            for (int32_t i = 0; i < (int32_t) arrlen(players); ++i) {
                const Instance* c = players[i];
                if (!c->active) continue;
                // PointInRegion(x, y, rx, ry, rx + wid, ry + hei) is false with a margin
                if (c->x > inst->x - 2 && c->x < inst->x + w + 2 && c->y > inst->y - 2 && c->y < inst->y + h + 2) return false;
            }
            return true;
        }
        case HLD_REST_PLATFORM:
            return hldPlatformQuiet(runner, inst);
        case HLD_REST_WATER: {
            if (!hldRestIs(inst, hldRest.deactivate, 1) || inst->visible) return false;
            Instance* region;
            if (!hldRestTarget(runner, inst, hldRest.myRegion, &region) || region == nullptr) return false;
            if (region->x != inst->x || region->y != inst->y) return false;
            GMLReal w, h;
            if (!hldRestNum(inst, hldRest.wid, &w) || !hldRestNum(inst, hldRest.hei, &h)) return false;
            return hldRestFar(runner, inst->x, inst->y, 120 + (float) fmax(w, h));
        }
    }
    return false;
}

// Wake: advance what the skipped steps would have advanced, if nothing else changed it meanwhile.
static void hldRestCatchUp(Runner* runner, Instance* inst, int kind, const HldRestEntry* entry) {
    const int32_t frames = entry->frames;
    if (frames <= 0) return;
    if (kind == HLD_REST_VENT || kind == HLD_REST_KIT) {
        RValue* slot = IntRValueHashMap_findSlot(&inst->selfVars, hldRest.t);
        if (slot != nullptr && (slot->type == RVALUE_REAL || slot->type == RVALUE_INT32) && RValue_toReal(*slot) == entry->t) {
            if (slot->type == RVALUE_INT32) slot->int32 += frames;
            else slot->real += (GMLReal) frames;  // whole numbers: n additions of 1 equal one addition of n
        }
    }
    if (kind == HLD_REST_VENT) {
        Instance* base;
        if (hldRestTarget(runner, inst, hldRest.base, &base) && base != nullptr && base->imageIndex == entry->image)
            for (int32_t i = 0; i < frames; ++i) base->imageIndex = (float) ((GMLReal) base->imageIndex + 0.5);
    } else if (kind == HLD_REST_KIT || kind == HLD_REST_CRATE) {
        GMLReal speed;
        if (inst->imageIndex == entry->image && hldRestNum(inst, hldRest.imgspd, &speed)) {
            GMLReal frameCount = 0;
            if (inst->spriteIndex >= 0 && (uint32_t) inst->spriteIndex < runner->dataWin->sprt.count)
                frameCount = (GMLReal) runner->dataWin->sprt.sprites[inst->spriteIndex].textureCount;
            for (int32_t i = 0; i < frames; ++i) {
                inst->imageIndex = (float) ((GMLReal) inst->imageIndex + speed);  // image_index += imgspd
                if (kind == HLD_REST_KIT && (GMLReal) inst->imageIndex > frameCount)  // Animate(0)'s wrap
                    inst->imageIndex = (float) ((GMLReal) inst->imageIndex - frameCount);
            }
        }
    }
}


#ifdef HLD_AMBUSH_CHECK
// Check build: a hidden Grumpshroom (state 21) far from the camera and from the player "would rest". It keeps running;
// every 60 such frames, and when it stops qualifying, its variables are compared with a snapshot and every change is
// logged, so the catch-up can be written from what actually changes.
typedef struct { uint32_t id; int frames; int count; int32_t keys[320]; RValue values[320];
                 float x, y, imageIndex; GMLReal depth; int32_t sprite; bool visible, used; } HldAmbushSnap;
static HldAmbushSnap hldAmbushSnaps[24];
static int32_t hldAmbushObject = -2, hldAmbushState = -1;
static unsigned hldAmbushLines;

static const char* hldAmbushVarName(Runner* runner, int32_t key) {
    for (uint32_t i = 0; i < runner->dataWin->vari.variableCount; ++i)
        if (runner->dataWin->vari.variables[i].varID == key && runner->dataWin->vari.variables[i].instanceType != INSTANCE_LOCAL)
            return runner->dataWin->vari.variables[i].name;
    return "?";
}

static void hldAmbushTake(HldAmbushSnap* s, Instance* inst) {
    s->used = true; s->id = inst->instanceId; s->frames = 0; s->count = 0;
    IntRValueHashMap* map = &inst->selfVars;
    for (uint32_t i = 0; i < map->capacity && s->count < 320; ++i)
        if (map->entries[i].key != INT_RVALUE_HASHMAP_EMPTY_KEY) { s->keys[s->count] = map->entries[i].key; s->values[s->count++] = map->entries[i].value; }
    s->x = inst->x; s->y = inst->y; s->imageIndex = inst->imageIndex; s->depth = inst->depth; s->sprite = inst->spriteIndex; s->visible = inst->visible;
}

static void hldAmbushCompare(Runner* runner, HldAmbushSnap* s, Instance* inst, const char* why) {
    if (hldAmbushLines > 400) return;
    IntRValueHashMap* map = &inst->selfVars;
    for (uint32_t i = 0; i < map->capacity; ++i) {
        const int32_t key = map->entries[i].key;
        if (key == INT_RVALUE_HASHMAP_EMPTY_KEY) continue;
        const RValue now = map->entries[i].value;
        int at = -1;
        for (int j = 0; j < s->count; ++j) if (s->keys[j] == key) { at = j; break; }
        const RValue was = at >= 0 ? s->values[at] : RValue_makeUndefined();
        bool same = at >= 0 && now.type == was.type;
        if (same && (now.type == RVALUE_REAL)) same = memcmp(&now.real, &was.real, sizeof(now.real)) == 0;
        else if (same && (now.type == RVALUE_INT32 || now.type == RVALUE_BOOL)) same = now.int32 == was.int32;
        else if (same && now.type == RVALUE_STRING) same = now.string == was.string || (now.string && was.string && strcmp(now.string, was.string) == 0);
        else if (same && now.type == RVALUE_ARRAY) same = now.array == was.array;
        if (!same && hldAmbushLines++ < 400)
            logInfo("HLD ambush %s inst=%u frames=%d %s: %d %.17g -> %d %.17g\n", why, inst->instanceId, s->frames, hldAmbushVarName(runner, key),
                    was.type, (double) (was.type == RVALUE_REAL || was.type == RVALUE_INT32 || was.type == RVALUE_BOOL ? RValue_toReal(was) : -12345),
                    now.type, (double) (now.type == RVALUE_REAL || now.type == RVALUE_INT32 || now.type == RVALUE_BOOL ? RValue_toReal(now) : -12345));
    }
    if ((inst->x != s->x || inst->y != s->y || inst->imageIndex != s->imageIndex || inst->depth != s->depth ||
         inst->spriteIndex != s->sprite || inst->visible != s->visible) && hldAmbushLines++ < 400)
        logInfo("HLD ambush %s inst=%u frames=%d builtins x %g->%g y %g->%g image %.9g->%.9g depth %.17g->%.17g sprite %d->%d visible %d->%d\n",
                why, inst->instanceId, s->frames, s->x, inst->x, s->y, inst->y, s->imageIndex, inst->imageIndex, s->depth, inst->depth,
                s->sprite, inst->spriteIndex, s->visible, inst->visible);
}

static bool hldAmbushMay(Runner* runner, Instance* inst);
static void hldAmbushObserve(Runner* runner, Instance* inst) {
    (void) hldAmbushObject; (void) hldAmbushState;
    const bool eligible = hldAmbushMay(runner, inst);
    HldAmbushSnap* snap = nullptr;
    HldAmbushSnap* free = nullptr;
    for (int i = 0; i < 24; ++i) {
        if (hldAmbushSnaps[i].used && hldAmbushSnaps[i].id == inst->instanceId) snap = &hldAmbushSnaps[i];
        else if (!hldAmbushSnaps[i].used && free == nullptr) free = &hldAmbushSnaps[i];
    }
    if (!eligible) {
        if (snap != nullptr) { hldAmbushCompare(runner, snap, inst, "wake"); snap->used = false; }
        return;
    }
    if (snap == nullptr) { if (free != nullptr) hldAmbushTake(free, inst); return; }
    if (++snap->frames % 60 == 0) { hldAmbushCompare(runner, snap, inst, "rest60"); hldAmbushTake(snap, inst); }
}
#endif


// ---- Hidden Grumpshrooms (state 21) far from the camera ----
// A hidden mite appears only when the player is within 75 px and visible, or when it is in danger while on screen
// (Enemy_InDanger returns at once off screen); its hidden state draws no random numbers and calls no CaseCheck.
// While it waits, its steps only advance t, lifeT, shakedir and its animation frame (measured with
// HLDC_AMBUSH_CHECK), and recompute target-tracking values that are recomputed again before anything reads them.
// A Melty's hidden state calls CaseCheck() (a linked-case reaction) and rises when its case fires or it is hurt.
// While it waits (case state 0, expecting 1) and the reaction would find nothing, CaseCheck only rewrites
// usesCaseChecking = 1: the CASE_LINKCASEREACT evaluation below, without writes.
static bool hldLinkCaseQuiet(Runner* runner, Instance* inst) {
    GMLReal script, react, state, check, uses, arg;
    Instance* global = runner->vmContext->globalScopeInstance;
    if (hldRest.linkID < 0 || hldRest.caseLinkReact < 0) return false;
    if (!hldRestNum(inst, hldRest.caseScript, &script) || !hldRestNum(global, hldRest.caseLinkReact, &react) || script != react) return false;
    if (!hldRestNum(inst, hldRest.caseState, &state) || state != 0 || !hldRestNum(inst, hldRest.caseCheck, &check) || check != 1) return false;
    if (!hldRestNum(inst, hldRest.usesCaseChecking, &uses) || uses != 1 || !hldRestNum(inst, hldRest.caseArg, &arg)) return false;
    const RValue links = Instance_getSelfVar(inst, hldRest.linkID);
    if (links.type != RVALUE_ARRAY) return links.type == RVALUE_REAL || links.type == RVALUE_INT32;  // not an array: _ret stays 0
    if (links.array == nullptr) return false;
    const int32_t count = GMLArray_length1D(links.array);
    bool ret = false;
    for (int32_t i = 0; i < count; ++i) {
        const RValue* entry = GMLArray_slot(links.array, i);
        GMLReal idNumber;
        if (entry == nullptr || !(entry->type == RVALUE_REAL || entry->type == RVALUE_INT32)) return false;
        idNumber = RValue_toReal(*entry);
        const int32_t id = (int32_t) idNumber;
        if ((GMLReal) id != idNumber) return false;
        Instance* link = id >= INSTANCE_ID_BASE ? VM_findInstanceByTarget(runner->vmContext, id) : nullptr;
        if (id >= 0 && id < INSTANCE_ID_BASE) return false;  // an object index: instance_exists would mean something else
        if (link == nullptr || !link->active) continue;       // instance_exists(linkID[i]) is false
        GMLReal linkState;
        if (!hldRestNum(link, hldRest.caseState, &linkState)) return false;
        const bool fired = linkState == 2;
        if (arg >= 0) { if ((GMLReal) i == arg && fired) { ret = true; break; } }
        else if (arg == -1) { if (fired) { ret = true; break; } }
        else if (fired) ret = true;
        else { ret = false; break; }
    }
    return !ret;
}

static bool hldMeltyQuiet(Runner* runner, Instance* inst) {
    GMLReal hp, maxhp;
    if (hldRest.hp < 0 || hldRest.maxhp < 0) return false;
    if (!hldRestNum(inst, hldRest.hp, &hp) || !hldRestNum(inst, hldRest.maxhp, &maxhp) || hp < maxhp) return false;
    return hldLinkCaseQuiet(runner, inst);
}

// A sunk RisingPlatform waiting on its linked case: its step rewrites depth to the same value (1002, then moddepth(y)),
// rewrites warnSoundPitch, sprite and image to what they are, and only t changes (t++). Exact for any distance.
static bool hldPlatformQuiet(Runner* runner, Instance* inst) {
    if (hldRest.activated < 0 || hldRest.sinkStallT < 0 || hldRest.destroyStall < 0 || hldRest.myPlatform < 0 ||
        hldRest.warnSoundPitch < 0 || hldRest.upDownSprite < 0 || hldRest.sturdyFrame < 0 || hldRest.roomHei < 0) return false;
    if (!hldRestIs(inst, hldRest.activated, 0) || !hldRestIs(inst, hldRest.sinkStallT, 0) || !hldRestIs(inst, hldRest.destroyStall, 0) ||
        !hldRestIs(inst, hldRest.myPlatform, -4) || !hldRestIs(inst, hldRest.warnSoundPitch, 0.25)) return false;
    GMLReal sprite, sturdy, roomHei;
    if (!hldRestNum(inst, hldRest.upDownSprite, &sprite) || sprite != (GMLReal) inst->spriteIndex) return false;
    if (inst->imageIndex != 0.0f || inst->imageSpeed != 0.0f) return false;
    if (!hldRestNum(inst, hldRest.sturdyFrame, &sturdy) || sturdy < 1) return false;
    if (!hldRestNum(runner->vmContext->globalScopeInstance, hldRest.roomHei, &roomHei) || roomHei == 0) return false;
    const GMLReal depth = (GMLReal) 1002 - (GMLReal) inst->y / roomHei;
    if (memcmp(&depth, &inst->depth, sizeof(depth)) != 0) return false;
    return hldLinkCaseQuiet(runner, inst);
}

// A buried Grumpshroom waiting on its linked case (state 23): its AI calls CaseCheck() and rewrites mask, passes,
// shadow sprite, animation speed and sprite to the values they hold; it rises when the case fires or it is hurt.
static bool hldBuriedQuiet(Runner* runner, Instance* inst) {
    GMLReal hp, maxhp, imgspd;
    if (hldRest.sprNone < 0 || hldRest.sprBuried < 0 || hldRest.swordPass < 0 || hldRest.bulletPass < 0 || hldRest.canHearShout < 0 ||
        hldRest.shadowSprite < 0 || hldRest.hp < 0 || hldRest.maxhp < 0) return false;
    if (inst->maskIndex != hldRest.sprNone || inst->spriteIndex != hldRest.sprBuried) return false;
    if (!hldRestIs(inst, hldRest.swordPass, 1) || !hldRestIs(inst, hldRest.bulletPass, 1) || !hldRestIs(inst, hldRest.canHearShout, 0) ||
        !hldRestIs(inst, hldRest.shadowSprite, 11)) return false;
    if (!hldRestNum(inst, hldRest.imgspd, &imgspd) || imgspd != 0.5) return false;
    if (!hldRestNum(inst, hldRest.hp, &hp) || !hldRestNum(inst, hldRest.maxhp, &maxhp) || hp < maxhp) return false;
    return hldLinkCaseQuiet(runner, inst);
}

// On screen its step also redoes the shadow search: drawToShadowSurf = 1, then 0 if surrounded by one of
// global.nonFloorPlatforms. None within 128 px: it stays 1.
static bool hldNearQuiet(Runner* runner, Instance* inst) {
    if (hldRest.drawToShadowSurf < 0 || !hldRestIs(inst, hldRest.drawToShadowSurf, 1)) return false;
    // On screen its step calls setdepth(): depth = -y / roomHei unless already equal (as GML compares).
    GMLReal roomHei;
    if (hldRest.roomHei < 0 || !hldRestNum(runner->vmContext->globalScopeInstance, hldRest.roomHei, &roomHei) || roomHei == 0) return false;
    if (!(GMLReal_fabs(inst->depth - (-(GMLReal) inst->y / roomHei)) <= runner->mathEpsilon)) return false;
    for (int k = 0; k < 8; ++k) {
        const int32_t o = hldRest.nonFloor[k];
        if (o < 0) continue;
        Instance** list = runner->instancesByObject[o];
        for (int32_t i = 0; i < (int32_t) arrlen(list); ++i) {
            const Instance* other = list[i];
            if (other->active && fabsf(other->x - inst->x) < 128.0f && fabsf(other->y - inst->y) < 128.0f) return false;
        }
    }
    return true;
}

static bool hldAmbushMayAt(Runner* runner, Instance* inst, bool* nearOut) {
    if (nearOut != nullptr) *nearOut = false;
    if (!hldRest.frameOn || inst->objectIndex < 0) return false;
    const bool grump = hldRest.objGrump >= 0 && inst->objectIndex == hldRest.objGrump;
    const bool melty = hldRest.objMelty >= 0 && inst->objectIndex == hldRest.objMelty;
    if (!grump && !melty) return false;
    GMLReal state;
    if (!hldRestNum(inst, hldRest.enemyState, &state)) return false;
    const bool buried = grump && state == 23;
    if (!(state == 21 || buried)) return false;
    if (melty && !hldMeltyQuiet(runner, inst)) return false;
    if (buried && !hldBuriedQuiet(runner, inst)) return false;
    if (!hldRestIs(inst, hldRest.deactivate, 0) || !hldRestIs(inst, hldRest.editorHidden, 0)) return false;
    {   // dice(30) == 1 in its Begin step runs IsRankedEnemy, which leaves RE at rankedEnemiesMax + 1
        static int32_t reVar = -2, maxVar = -2;
        if (reVar == -2) { reVar = hldRestVar(runner, "RE", false); maxVar = hldRestVar(runner, "rankedEnemiesMax", true); }
        GMLReal re, rankedMax;
        if (reVar < 0 || maxVar < 0 || !hldRestNum(inst, reVar, &re) ||
            !hldRestNum(runner->vmContext->globalScopeInstance, maxVar, &rankedMax) || re != rankedMax + 1) return false;
    }
    if (!hldRestFar(runner, inst->x, inst->y, 160)) {
        // Near the view only where nothing nearby can wake it but its case (a hidden Grumpshroom also rises when the
        // player comes close, aims at it or shoots past it): its Draw keeps running.
#ifdef HLD_NO_NEAR_REST
        return false;
#endif
        if (!(buried || melty) || !hldNearQuiet(runner, inst)) return false;
        if (nearOut != nullptr) *nearOut = true;
    }
    if (!hldRestIs(inst, hldRest.pause, 0) || !hldRestIs(inst, hldRest.fireTimer, 0) || !hldRestIs(inst, hldRest.freeze, 1) ||
        !hldRestIs(inst, hldRest.xspd, 0) || !hldRestIs(inst, hldRest.yspd, 0) || !hldRestIs(inst, hldRest.zspd, 0) ||
        !hldRestIs(inst, hldRest.moveInDir, 0) || !hldRestIs(inst, hldRest.moveToGoal, 0) || !hldRestIs(inst, hldRest.invincTimer, 0) ||
        !hldRestIs(inst, hldRest.offAmt, 0) || !hldRestIs(inst, hldRest.shake, 0) || !hldRestIs(inst, hldRest.lowAudioEffect, 0))
        return false;
    GMLReal z, floorZ, lifeT, imgspd, t, shakedir;
    if (!hldRestNum(inst, hldRest.z, &z) || !hldRestNum(inst, hldRest.floorZ, &floorZ) || z != floorZ) return false;
    if (!hldRestNum(inst, hldRest.lifeT, &lifeT) || lifeT < 10 || lifeT > 1e8) return false;
    if (!hldRestNum(inst, hldRest.t, &t) || t < 2 || t > 1e8 || !hldRestNum(inst, hldRest.shakedir, &shakedir)) return false;
    if (!hldRestNum(inst, hldRest.imgspd, &imgspd)) return false;
    if (inst->imageSpeed != 0.0f || inst->spriteIndex < 0 || (uint32_t) inst->spriteIndex >= runner->dataWin->sprt.count) return false;
    if (runner->dataWin->sprt.sprites[inst->spriteIndex].specialType) return false;
    for (int k = 0; k < 2; ++k) {  // moving platforms and blocks push enemies
        const int32_t o = k == 0 ? hldRest.objMovingPlatform : hldRest.objMovingBlock;
        if (o >= 0 && arrlen(runner->instancesByObject[o]) > 0) return false;
    }
    return true;
}

static bool hldAmbushMay(Runner* runner, Instance* inst) { return hldAmbushMayAt(runner, inst, nullptr); }

// Its case can fire earlier in a frame, before its Step would react: still quiet at its Step?
static bool hldAmbushStillQuiet(Runner* runner, Instance* inst) {
    if (inst->objectIndex == hldRest.objMelty) return hldMeltyQuiet(runner, inst);
    GMLReal state;
    if (inst->objectIndex == hldRest.objGrump && hldRestNum(inst, hldRest.enemyState, &state) && state == 23)
        return hldBuriedQuiet(runner, inst);
    return true;
}

// What the skipped frames would have done: t += n, lifeT += n, shakedir += 180 n, and per frame
// image_index += imgspd / freeze followed by the next frame's animation wrap.
static void hldAmbushCatchUp(Runner* runner, Instance* inst, int32_t frames) {
    const int32_t counters[3] = {hldRest.t, hldRest.lifeT, hldRest.shakedir};
    const int32_t step[3] = {1, 1, 180};
    for (int k = 0; k < 3; ++k) {
        RValue* slot = IntRValueHashMap_findSlot(&inst->selfVars, counters[k]);
        if (slot == nullptr) continue;
        if (slot->type == RVALUE_INT32) slot->int32 = (int32_t) ((uint32_t) slot->int32 + (uint32_t) step[k] * (uint32_t) frames);
        else if (slot->type == RVALUE_REAL) slot->real += (GMLReal) step[k] * (GMLReal) frames;  // whole numbers: exact
    }
    GMLReal imgspd = 0, freeze = 1;
    hldRestNum(inst, hldRest.imgspd, &imgspd);
    hldRestNum(inst, hldRest.freeze, &freeze);
    const GMLReal add = imgspd / freeze;
    const float count = (float) runner->dataWin->sprt.sprites[inst->spriteIndex].textureCount;
    for (int32_t i = 0; i < frames; ++i) {
        inst->imageIndex = (float) ((GMLReal) inst->imageIndex + add);
        if (inst->imageIndex >= count) inst->imageIndex -= count;
        else if (0.0f > inst->imageIndex) inst->imageIndex += count;
    }
}

#ifdef HLD_AMBUSH_CHECK
typedef struct { uint32_t id; int frames; GMLReal t, lifeT, shakedir; float image; bool used; } HldAmbushPrediction;
static HldAmbushPrediction hldAmbushPredictions[32];
#endif


#ifdef HLD_AMBUSH_CHECK
// Its state must equal the snapshot plus `frames` frames of catch-up.
static void hldAmbushVerify(Runner* runner, Instance* inst, HldAmbushPrediction* p, int frames) {
    GMLReal t = p->t + frames, lifeT = p->lifeT + frames, shakedir = p->shakedir + 180.0 * frames;
        GMLReal imgspd = 0, freeze = 1, nt, nl, ns;
        hldRestNum(inst, hldRest.imgspd, &imgspd);
        hldRestNum(inst, hldRest.freeze, &freeze);
        const float count = (float) runner->dataWin->sprt.sprites[inst->spriteIndex].textureCount;
        float image = p->image;
        for (int i = 0; i < frames; ++i) {
            image = (float) ((GMLReal) image + imgspd / freeze);
            if (image >= count) image -= count; else if (0.0f > image) image += count;
        }
        hldRestNum(inst, hldRest.t, &nt); hldRestNum(inst, hldRest.lifeT, &nl); hldRestNum(inst, hldRest.shakedir, &ns);
        ++hldRest.ambushChecks;
        if (nt != t || nl != lifeT || ns != shakedir || inst->imageIndex != image) {
            if (++hldRest.ambushDiffs <= 20)
                logError("HLD ambush check inst=%u frames=%d t %.17g/%.17g lifeT %.17g/%.17g shakedir %.17g/%.17g image %.9g/%.9g\n",
                         inst->instanceId, frames, nt, t, nl, lifeT, ns, shakedir, (double) inst->imageIndex, (double) image);
        }
        if (hldRest.ambushChecks % 5 == 0)
            logInfo("HLD ambush check: %u compared, %u differences\n", hldRest.ambushChecks, hldRest.ambushDiffs);
    p->used = false;
}
#endif

// Begin step decides for the frame; Step, End Step and Draw follow it.
static bool hldAmbushStep(Runner* runner, Instance* inst, int32_t subtype) {
    const ptrdiff_t at = hmgeti(hldRest.resting, inst->instanceId);
    if (subtype != STEP_BEGIN) {
#ifdef HLD_AMBUSH_CHECK
        // Checking build: woken earlier in this frame by its case: compare now, before its Step (this frame not rested).
        if (subtype == STEP_NORMAL && !hldAmbushStillQuiet(runner, inst)) {
            for (int i = 0; i < 32; ++i)
                if (hldAmbushPredictions[i].used && hldAmbushPredictions[i].id == inst->instanceId)
                    hldAmbushVerify(runner, inst, &hldAmbushPredictions[i], hldAmbushPredictions[i].frames - 1);
        }
#endif
        if (at < 0 || hldRest.resting[at].lastFrame != runner->frameCount) return false;
#ifndef HLD_AMBUSH_CHECK
        // A Melty's links can fire earlier in this frame, before its Step would have reacted: wake now (this frame's
        // Begin step, which does nothing for a hidden enemy, was the only part skipped).
        if (subtype == STEP_NORMAL && !hldAmbushStillQuiet(runner, inst)) {
            hldAmbushCatchUp(runner, inst, hldRest.resting[at].frames - 1);
            (void) hmdel(hldRest.resting, inst->instanceId);
            ++hldRest.ambushWakes;
            return false;
        }
        // Near the view: this frame's changes now, where its Step would make them (its Draw follows).
        if (subtype == STEP_NORMAL && hldRest.resting[at].near) {
            hldAmbushCatchUp(runner, inst, hldRest.resting[at].frames);
            hldRest.resting[at].frames = 0;
            ++hldRest.nearRests;
        }
#endif
        return true;
    }
    bool near = false;
    const bool may = hldAmbushMayAt(runner, inst, &near);
#ifdef HLD_AMBUSH_CHECK
    // Checking build: it keeps running; its state when it stops qualifying (or every 120 frames) must equal the
    // snapshot plus the catch-up.
    HldAmbushPrediction* p = nullptr;
    HldAmbushPrediction* empty = nullptr;
    for (int i = 0; i < 32; ++i) {
        if (hldAmbushPredictions[i].used && hldAmbushPredictions[i].id == inst->instanceId) p = &hldAmbushPredictions[i];
        else if (!hldAmbushPredictions[i].used && empty == nullptr) empty = &hldAmbushPredictions[i];
    }
    hldAmbushObserve(runner, inst);  // every variable that changes while it would rest
    if (p != nullptr && (!may || p->frames >= 120)) {
        hldAmbushVerify(runner, inst, p, p->frames);
        p = nullptr;
    }
    if (may) {
        if (p == nullptr && empty != nullptr) {
            p = empty;
            *p = (HldAmbushPrediction){inst->instanceId, 1, 0, 0, 0, inst->imageIndex, true};  // this frame is the first skipped one
            hldRestNum(inst, hldRest.t, &p->t); hldRestNum(inst, hldRest.lifeT, &p->lifeT); hldRestNum(inst, hldRest.shakedir, &p->shakedir);
        } else if (p != nullptr) {
            ++p->frames;
        }
    }
    return false;
#else
    if (!may) {
        if (at >= 0) {
            hldAmbushCatchUp(runner, inst, hldRest.resting[at].frames);
            (void) hmdel(hldRest.resting, inst->instanceId);
            ++hldRest.ambushWakes;
        }
        return false;
    }
    if (at < 0) {
        const HldRestEntry entry = {inst->instanceId, 1, 0, 0, runner->frameCount, (uint8_t) near};
        hmputs(hldRest.resting, entry);
    } else {
        HldRestEntry* e = &hldRest.resting[at];
        if (near && !e->near) {  // came near the view: catch up the deferred frames, then one frame at a time
            hldAmbushCatchUp(runner, inst, e->frames);
            e->frames = 0;
        }
        e->near = (uint8_t) near;
        ++e->frames;
        e->lastFrame = runner->frameCount;
    }
    // Its Begin step's dice(30), so later random draws are the ones they would be (an unranked enemy does nothing
    // more with it: IsRankedEnemy leaves RE where it is, checked in hldAmbushMayAt).
    (void) Random_nextUInt32(&runner->random);
    ++hldRest.ambushRests;
    return true;
#endif
}

// Draw: a resting hidden mite's Draw event is skipped (it is off screen; its Draw changes no state).
// Also exact: a switched-off enemy's Draw (enemy_Draw_0) exits at once unless debug drawing is on, and a HealthKit's
// Draw only draws its sprites, which more than 120 px off screen land outside the view.
bool hldFarRestSkipsDraw(Runner* runner, Instance* inst) {
    if (!hldRest.ok || inst->objectIndex < 0 || (uint32_t) inst->objectIndex >= runner->dataWin->objt.count) return false;
    const uint8_t kind = hldRest.drawKind[inst->objectIndex];
    if (kind == 1 || kind == 2) {
        bool debug = true;
        Instance* global = runner->vmContext->globalScopeInstance;
        if (global == nullptr || !hldRestTruth(global, hldRest.showDebugTools, &debug) || debug) return false;
        if (kind == 1) {
            bool off = false;
            if (hldRestTruth(inst, hldRest.deactivate, &off) && off) return true;
        } else if (hldRestFar(runner, inst->x, inst->y, 120)) {
            return true;
        }
    }
    if (!((hldRest.objGrump >= 0 && inst->objectIndex == hldRest.objGrump) || (hldRest.objMelty >= 0 && inst->objectIndex == hldRest.objMelty)))
        return false;
    const ptrdiff_t at = hmgeti(hldRest.resting, inst->instanceId);
    return at >= 0 && hldRest.resting[at].lastFrame == runner->frameCount && !hldRest.resting[at].near;  // near: drawn
}

static bool hldFarRest(Runner* runner, Instance* inst, int32_t subtype) {
    if (hldRest.data != runner->dataWin) hldRestBind(runner);
    if (!hldRest.ok) return false;
    const int32_t o = inst->objectIndex;
    if (o < 0 || (uint32_t) o >= runner->dataWin->objt.count || hldRest.kinds[o] == HLD_REST_NONE) return false;
    const int bit = subtype == STEP_BEGIN ? 0 : subtype == STEP_NORMAL ? 1 : subtype == STEP_END ? 2 : -1;
    if (bit < 0 || !(hldRest.stepMask[o] & (1u << bit))) return false;
    if (hldRest.frame != runner->frameCount) hldRestFrameFacts(runner);
    const int kind = hldRest.kinds[o];
    if (kind == HLD_REST_ENEMY && ((o == hldRest.objGrump && hldRest.objGrump >= 0) || (o == hldRest.objMelty && hldRest.objMelty >= 0))) {
        bool off = false;
        if (!(hldRestTruth(inst, hldRest.deactivate, &off) && off)) return hldAmbushStep(runner, inst, subtype);
    }
    GMLReal t;
    float image;
    const bool may = hldRest.frameOn && hldRestMay(runner, inst, kind, subtype, &t, &image);
#ifdef HLD_AMBUSH_CHECK
    if (kind == HLD_REST_ENEMY && subtype == STEP_NORMAL && !may) hldAmbushObserve(runner, inst);
#endif
    const ptrdiff_t at = hmgeti(hldRest.resting, inst->instanceId);
    if (!may) {
        if (at >= 0) {
            hldRestCatchUp(runner, inst, kind, &hldRest.resting[at]);
            (void) hmdel(hldRest.resting, inst->instanceId);
            ++hldRest.wakes[kind];
        }
        return false;
    }
#ifdef HLD_PLATFORM_CHECK
    if (kind == HLD_REST_PLATFORM) {
        // Checking build: run the step and compare every variable with the prediction (t + 1, everything else equal).
        static unsigned checks, diffs;
        static int32_t keys[512];
        static RValue values[512];
        int count = 0;
        for (uint32_t i = 0; i < inst->selfVars.capacity && count < 512; ++i) {
            if (inst->selfVars.entries[i].key == INT_RVALUE_HASHMAP_EMPTY_KEY) continue;
            keys[count] = inst->selfVars.entries[i].key;
            values[count++] = inst->selfVars.entries[i].value;
        }
        const GMLReal depth = inst->depth;
        const float x = inst->x, y = inst->y, image = inst->imageIndex;
        const int32_t sprite = inst->spriteIndex, instances = (int32_t) arrlen(runner->instances);
        const bool visible = inst->visible;
        Runner_executeEvent(runner, inst, EVENT_STEP, STEP_NORMAL);
        bool same = count < 512 && memcmp(&depth, &inst->depth, sizeof(depth)) == 0 && x == inst->x && y == inst->y &&
                    image == inst->imageIndex && sprite == inst->spriteIndex && visible == inst->visible &&
                    instances == (int32_t) arrlen(runner->instances);
        int now = 0;
        for (uint32_t i = 0; i < inst->selfVars.capacity; ++i) if (inst->selfVars.entries[i].key != INT_RVALUE_HASHMAP_EMPTY_KEY) ++now;
        if (now != count) same = false;
        for (int k = 0; k < count; ++k) {
            const RValue* v = IntRValueHashMap_findSlot(&inst->selfVars, keys[k]);
            RValue want = values[k];
            if (keys[k] == hldRest.t) { if (want.type == RVALUE_INT32) ++want.int32; else want.real += 1.0; }
            bool ok = v != nullptr && v->type == want.type;
            if (ok && want.type == RVALUE_REAL) ok = memcmp(&v->real, &want.real, sizeof(want.real)) == 0;
            else if (ok && (want.type == RVALUE_INT32 || want.type == RVALUE_BOOL)) ok = v->int32 == want.int32;
            else if (ok && want.type == RVALUE_STRING) ok = v->string == want.string || (v->string && want.string && strcmp(v->string, want.string) == 0);
            else if (ok && want.type == RVALUE_ARRAY) ok = v->array == want.array;
            if (!ok) {
                same = false;
                if (diffs < 20) logError("HLD platform check inst=%u var=%d type %d->%d\n", inst->instanceId, keys[k], want.type,
                                         v ? v->type : -1);
            }
        }
        ++checks;
        if (!same) ++diffs;
        if (checks % 2000 == 0) logInfo("HLD platform check: %u compared, %u differences\n", checks, diffs);
        ++hldRest.rests[kind];
        return true;
    }
#endif
    if (kind == HLD_REST_PLATFORM) {
        RValue* slot = IntRValueHashMap_findSlot(&inst->selfVars, hldRest.t);  // t++, the step's one change
        if (slot == nullptr || !(slot->type == RVALUE_REAL || slot->type == RVALUE_INT32)) return false;
        if (slot->type == RVALUE_INT32) {
            if (slot->int32 == INT32_MAX) return false;
            ++slot->int32;
        } else {
            slot->real += 1.0;
        }
        ++hldRest.rests[kind];
        return true;
    }
    if (kind == HLD_REST_ENEMY || kind == HLD_REST_HITMASK || kind == HLD_REST_WATER || kind == HLD_REST_REGION || kind == HLD_REST_CASE_ONLY) {
        ++hldRest.rests[kind];  // exact skips: nothing to catch up
        return true;
    }
    if (at < 0) {
        if (kind == HLD_REST_CRATE) inst->visible = false;  // what its step does while switched off
        const HldRestEntry entry = {inst->instanceId, 1, t, image};
        hmputs(hldRest.resting, entry);
    } else {
        ++hldRest.resting[at].frames;
    }
    ++hldRest.rests[kind];
    return true;
}

'''


def with_far_rest(code):
    code = replace_once(code, "void Runner_drawInstance(Runner* runner, Instance* inst) {\n",
                        "bool hldFarRestSkipsDraw(Runner* runner, Instance* inst);\n"
                        "void Runner_drawInstance(Runner* runner, Instance* inst) {\n    if (hldFarRestSkipsDraw(runner, inst)) return;\n")
    if __import__("os").environ.get("HLDC_AMBUSH_CHECK") == "1":
        code = "#define HLD_AMBUSH_CHECK\n" + code
    anchor = "void Runner_executeEventForAll(Runner* runner, int32_t eventType, int32_t eventSubtype) {"
    code = replace_once(code, anchor, HELPER + anchor)
    return replace_once(code, "            if (!inst->active) continue;\n            Runner_executeEvent(runner, inst, eventType, eventSubtype);",
                        "            if (!inst->active) continue;\n            if (eventType == EVENT_STEP && hldFarRest(runner, inst, eventSubtype)) continue;\n"
                        "            Runner_executeEvent(runner, inst, eventType, eventSubtype);")
