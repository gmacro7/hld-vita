"""Idle frogs far from the view do only their per-frame bookkeeping, natively, in the same order.

In a wave fight (a Hoarde exists) SCREEN stops switching off enemies far from the view, so every idle frog in the room
runs the whole enemy update each frame (BogTempleCamp: 4-6 of them, ~0.5 ms each). An idle (state 0.5)
NinjaStarFrog or SpiralBombFrog that is unhurt, still, far from the view and from the player changes only:
  Begin step: one random draw (dice(30); frogs are not ranked enemies, so nothing follows from it);
  Step: shakedir += 180, image_index += imgspd / freeze, lifeT += 1, t += 1, and
    NinjaStarFrog: image_index >= 4 -> 0, and every 5th t faces the player (xs = tx > x ? 1 : -1);
    SpiralBombFrog: every 10th t one random draw, and xs = -xs when dice(4) == 0;
  plus scratch values every enemy recomputes before reading them (target, pdis, tx, ...), as for resting hidden
  enemies. Those changes are made at the frog's own Begin and Step slots, so random draws keep their order and every
  variable another instance can read is current. End step and Draw still run.
Conditions are checked at its Begin step (and its nearFrog again at its Step, where the AI would look for a new one).

HLDC_FROG_CHECK=1 builds a checking version: the frog's Begin and Step run as usual, and the result (all variables
but the scratch ones, and the random generator's state) is compared with the prediction each frame.
HLDC_FROG_REST=0 turns it off.
"""

import os

FROG = r'''
// ===[ Idle frogs (frog_rest_source.py) ]===
static struct {
    bool ready, ok;
    int32_t objNinja, objSpiral, objChar, objCrystal, objDecoy, sprNinjaIdle, sprSpiralIdle;
    int32_t hp, maxhp, isHologram, nearFrog, xs, xFlip, rWep, re, rankedMax, crystalDeathTimer, wasParried, bleed, parryFlash,
            imgspd, flying, animLoop, xshift, yshift;
    unsigned rests, wakes, why[24];
} hldFrog;
#define HLD_FROG_WHY(n) do { ++hldFrog.why[n]; return false; } while (0)
typedef struct { uint32_t key; int32_t lastFrame; } HldFrogEntry;
static HldFrogEntry* hldFrogResting;

static void hldFrogBind(Runner* runner) {
    hldFrog.ready = true;
    hldFrog.objNinja = hldRestObject(runner, "NinjaStarFrog");
    hldFrog.objSpiral = hldRestObject(runner, "SpiralBombFrog");
    hldFrog.objChar = hldRestObject(runner, "char");
    hldFrog.objCrystal = hldRestObject(runner, "Crystal");
    hldFrog.objDecoy = hldRestObject(runner, "Decoy");
    hldFrog.sprNinjaIdle = hldFrog.sprSpiralIdle = -1;
    for (uint32_t i = 0; i < runner->dataWin->sprt.count; ++i) {
        const char* name = runner->dataWin->sprt.sprites[i].name;
        if (name == nullptr) continue;
        if (strcmp(name, "spr_BareFrogHopRight") == 0) hldFrog.sprNinjaIdle = (int32_t) i;
        if (strcmp(name, "spr_JarFrogIdle") == 0) hldFrog.sprSpiralIdle = (int32_t) i;
    }
    hldFrog.hp = hldRestVar(runner, "hp", false);
    hldFrog.maxhp = hldRestVar(runner, "maxhp", false);
    hldFrog.isHologram = hldRestVar(runner, "isHologram", false);
    hldFrog.nearFrog = hldRestVar(runner, "nearFrog", false);
    hldFrog.xs = hldRestVar(runner, "xs", false);
    hldFrog.xFlip = hldRestVar(runner, "xFlip", false);
    hldFrog.rWep = hldRestVar(runner, "R_Wep", false);
    hldFrog.re = hldRestVar(runner, "RE", false);
    hldFrog.rankedMax = hldRestVar(runner, "rankedEnemiesMax", true);
    hldFrog.crystalDeathTimer = hldRestVar(runner, "crystalDeathTimer", false);
    hldFrog.wasParried = hldRestVar(runner, "wasParriedThisFrame", false);
    hldFrog.bleed = hldRestVar(runner, "bleed", false);
    hldFrog.parryFlash = hldRestVar(runner, "parryFlash", false);
    hldFrog.imgspd = hldRestVar(runner, "imgspd", false);
    hldFrog.flying = hldRestVar(runner, "flying", false);
    hldFrog.animLoop = hldRestVar(runner, "animLoop", false);
    hldFrog.xshift = hldRestVar(runner, "xshift", false);
    hldFrog.yshift = hldRestVar(runner, "yshift", false);
    const int32_t* ids = &hldFrog.hp;
    hldFrog.ok = hldFrog.objNinja >= 0 && hldFrog.objSpiral >= 0 && hldFrog.objChar >= 0 && hldFrog.sprNinjaIdle >= 0 &&
                 hldFrog.sprSpiralIdle >= 0 && hldRest.enemyState >= 0 && hldRest.t >= 0 && hldRest.lifeT >= 0 && hldRest.shakedir >= 0;
    for (int i = 0; i < 18; ++i) hldFrog.ok = hldFrog.ok && ids[i] >= 0;
    logInfo("Vita idle frog rest %s\n", hldFrog.ok ? "bound" : "not bound");
}

static bool hldFrogIs(Runner* runner, const Instance* inst) {
    if (!hldFrog.ready) hldFrogBind(runner);
    return hldFrog.ok && (inst->objectIndex == hldFrog.objNinja || inst->objectIndex == hldFrog.objSpiral);
}

static Instance* hldFrogPlayer(Runner* runner) {  // the one player (find_target's target), or none
    Instance** players = runner->instancesByObject[hldFrog.objChar];
    Instance* found = nullptr;
    for (int32_t i = 0; i < (int32_t) arrlen(players); ++i) {
        if (!players[i]->active) continue;
        if (found != nullptr) return nullptr;
        found = players[i];
    }
    return found;
}

// Shift() (a moving platform, a push) leaves xshift/yshift for its next Step's movement.
static bool hldFrogUnshifted(Instance* inst) {
    return hldRestIs(inst, hldFrog.xshift, 0) && hldRestIs(inst, hldFrog.yshift, 0);
}

static bool hldFrogNearFrogExists(Runner* runner, Instance* inst) {
    GMLReal id;
    if (!hldRestNum(inst, hldFrog.nearFrog, &id)) return false;
    const int32_t target = (int32_t) id;
    if ((GMLReal) target != id || target < INSTANCE_ID_BASE) return false;
    Instance* other = hldLookupInstanceId(runner, (uint32_t) target);
    return other != nullptr && other->active;
}

// Whether this idle frog may rest this frame (decided at its Begin step).
static bool hldFrogMay(Runner* runner, Instance* inst) {
    if (!hldRest.frameOn) HLD_FROG_WHY(1);
    const bool ninja = inst->objectIndex == hldFrog.objNinja;
    if (!hldRestIs(inst, hldRest.enemyState, 0.5) || !hldRestIs(inst, hldRest.deactivate, 0) || !hldRestIs(inst, hldRest.editorHidden, 0))
        HLD_FROG_WHY(2);
    if (inst->spriteIndex != (ninja ? hldFrog.sprNinjaIdle : hldFrog.sprSpiralIdle)) HLD_FROG_WHY(3);
    // far from the view and from the player (Enemy_Activated: within 150 px and on screen)
    if (!hldRestFar(runner, inst->x, inst->y, 160)) HLD_FROG_WHY(4);
    Instance* player = hldFrogPlayer(runner);
    if (player == nullptr || fabsf(player->x - inst->x) < 200 && fabsf(player->y - inst->y) < 200) HLD_FROG_WHY(5);
    for (int k = 0; k < 2; ++k) {  // targets other than the player
        const int32_t o = k == 0 ? hldFrog.objCrystal : hldFrog.objDecoy;
        if (o >= 0 && arrlen(runner->instancesByObject[o]) > 0) HLD_FROG_WHY(6);
    }
    GMLReal hp, maxhp, re, rankedMax;
    if (!hldRestNum(inst, hldFrog.hp, &hp) || !hldRestNum(inst, hldFrog.maxhp, &maxhp) || hp < maxhp) HLD_FROG_WHY(7);
    if (!hldRestIs(inst, hldFrog.isHologram, 0) || !hldRestIs(inst, hldRest.selectedInEditor, 0) || !hldRestIs(inst, hldRest.damageThisFrame, 0) ||
        !hldRestIs(inst, hldFrog.crystalDeathTimer, 0) || !hldRestIs(inst, hldFrog.wasParried, 0) || !hldRestIs(inst, hldFrog.bleed, 0))
        HLD_FROG_WHY(8);
    GMLReal parry;
    if (!hldRestNum(inst, hldFrog.parryFlash, &parry) || parry > 0) HLD_FROG_WHY(9);
    // dice(30) == 1 runs IsRankedEnemy, which leaves RE at rankedEnemiesMax + 1 (frogs are not ranked)
    if (!hldRestNum(inst, hldFrog.re, &re) || !hldRestNum(runner->vmContext->globalScopeInstance, hldFrog.rankedMax, &rankedMax) ||
        re != rankedMax + 1) HLD_FROG_WHY(10);
    // the rest of a still enemy's update (as for resting hidden enemies)
    if (!hldRestIs(inst, hldRest.pause, 0) || !hldRestIs(inst, hldRest.fireTimer, 0) || !hldRestIs(inst, hldRest.freeze, 1) ||
        !hldRestIs(inst, hldRest.xspd, 0) || !hldRestIs(inst, hldRest.yspd, 0) || !hldRestIs(inst, hldRest.zspd, 0) ||
        !hldRestIs(inst, hldRest.moveInDir, 0) || !hldRestIs(inst, hldRest.moveToGoal, 0) || !hldRestIs(inst, hldRest.invincTimer, 0) ||
        !hldRestIs(inst, hldRest.offAmt, 0) || !hldRestIs(inst, hldRest.shake, 0) || !hldRestIs(inst, hldRest.lowAudioEffect, 0))
        HLD_FROG_WHY(11);
    GMLReal z, floorZ, lifeT, t, shakedir;
    if (!hldRestNum(inst, hldRest.z, &z) || !hldRestNum(inst, hldRest.floorZ, &floorZ) || z != floorZ) HLD_FROG_WHY(12);
    if (!hldRestNum(inst, hldRest.lifeT, &lifeT) || lifeT < 10 || lifeT > 1e8) HLD_FROG_WHY(13);
    if (!hldRestNum(inst, hldRest.t, &t) || t < 2 || t > 1e8 || !hldRestNum(inst, hldRest.shakedir, &shakedir)) HLD_FROG_WHY(14);
    if (inst->imageSpeed != 0.0f || runner->dataWin->sprt.sprites[inst->spriteIndex].specialType) HLD_FROG_WHY(15);
    if (!hldRestIs(inst, hldFrog.animLoop, 1) || !hldFrogUnshifted(inst)) HLD_FROG_WHY(16);
    for (int k = 0; k < 2; ++k) {  // moving platforms and blocks carry and push enemies: none within 32 px of it
        const int32_t o = k == 0 ? hldRest.objMovingPlatform : hldRest.objMovingBlock;
        if (o < 0) continue;
        Instance** list = runner->instancesByObject[o];
        for (int32_t i = 0; i < (int32_t) arrlen(list); ++i) {
            if (!list[i]->active) continue;
            const InstanceBBox box = Collision_computeBBox(runner, list[i]);
            if (!box.valid) HLD_FROG_WHY(17);
            if ((GMLReal) inst->x > box.left - 32 && (GMLReal) inst->x < box.right + 32 &&
                (GMLReal) inst->y > box.top - 32 && (GMLReal) inst->y < box.bottom + 32) HLD_FROG_WHY(17);
        }
    }
    if (ninja) {
        if (!hldRestIs(inst, hldFrog.imgspd, 0.1) || !hldRestIs(inst, hldFrog.flying, 0) || !hldRestIs(inst, hldFrog.xFlip, 0)) HLD_FROG_WHY(18);
    } else {
        if (!hldRestIs(inst, hldFrog.rWep, -999999)) HLD_FROG_WHY(19);  // Enemy_InDanger rewrites it (off screen: no danger)
    }
    // Without a nearFrog its AI looks for one every 30th t: run that frame.
    if (!hldFrogNearFrogExists(runner, inst) && ((int64_t) t + 1) % 30 == 0) HLD_FROG_WHY(23);
    return true;
}

// GML's numeric comparison: equal within the math epsilon, else by sign.
static inline int hldFrogCompare(Runner* runner, GMLReal a, GMLReal b) {
    const GMLReal diff = a - b;
    return GMLReal_fabs(diff) <= runner->mathEpsilon ? 0 : (diff < 0 ? -1 : 1);
}

static inline void hldFrogAdd(RValue* slot, int32_t amount) {
    if (slot->type == RVALUE_INT32) slot->int32 += amount;
    else slot->real += (GMLReal) amount;
}

// Begin step: dice(30).
static void hldFrogBegin(Runner* runner) { (void) Random_nextUInt32(&runner->random); }

// Step: as described above. Returns false (run the Step) when its nearFrog is gone.
static bool hldFrogNormal(Runner* runner, Instance* inst) {
    {   // without a nearFrog its AI looks for one every 30th t
        GMLReal tNow;
        if (!hldRestNum(inst, hldRest.t, &tNow) || (!hldFrogNearFrogExists(runner, inst) && ((int64_t) tNow + 1) % 30 == 0)) return false;
        if (!hldFrogUnshifted(inst)) return false;  // shifted since its Begin step
    }
    RValue* shakedir = IntRValueHashMap_findSlot(&inst->selfVars, hldRest.shakedir);
    RValue* lifeT = IntRValueHashMap_findSlot(&inst->selfVars, hldRest.lifeT);
    RValue* t = IntRValueHashMap_findSlot(&inst->selfVars, hldRest.t);
    if (shakedir == nullptr || lifeT == nullptr || t == nullptr) return false;
    hldFrogAdd(shakedir, 180);
    GMLReal imgspd = 0, freeze = 1;
    hldRestNum(inst, hldRest.imgspd, &imgspd);
    hldRestNum(inst, hldRest.freeze, &freeze);
    inst->imageIndex = (float) ((GMLReal) inst->imageIndex + imgspd / freeze);  // (animLoop 1: no clamp)
    hldFrogAdd(lifeT, 1);
    hldFrogAdd(t, 1);
    const int64_t now = (int64_t) RValue_toReal(*t);
    if (inst->objectIndex == hldFrog.objNinja) {
        if (hldFrogCompare(runner, (GMLReal) inst->imageIndex, 4) >= 0) inst->imageIndex = 0.0f;  // image_index >= 4
        if (now % 5 == 0) {
            Instance* player = hldFrogPlayer(runner);
            if (player != nullptr)  // tx > x (tx: the target's x)
                Instance_setSelfVar(inst, hldFrog.xs, RValue_makeInt32(hldFrogCompare(runner, (GMLReal) player->x, (GMLReal) inst->x) > 0 ? 1 : -1));  // xs = 1 / xs = -1
        }
    } else if (now % 10 == 0) {
        const uint32_t draw = Random_nextUInt32(&runner->random);
        if (floor(((GMLReal) draw / (GMLReal) BS_RAND_MAX) * 4) == 0) {
            RValue* xs = IntRValueHashMap_findSlot(&inst->selfVars, hldFrog.xs);
            if (xs != nullptr && (xs->type == RVALUE_INT32 || xs->type == RVALUE_REAL))
                Instance_setSelfVar(inst, hldFrog.xs, RValue_makeReal(-RValue_toReal(*xs)));  // xs = -xs: GML negation gives a real
        }
    }
    return true;
}

#ifdef HLD_FROG_CHECK
// Checking build: run the frog's event, then compare with the prediction made on copies.
static const char* const hldFrogScratch[] = {"pdis", "pdir", "pAheadDir", "tx", "ty", "tdir", "tdis", "tadis", "txspd", "tyspd",
    "collision", "oldImg", "lastPlat", "target", "decoyTarget", "crystalCol", "i", "R_Dir", "R_DirDif", "R_DodgeDir", "onMaterial"};
static unsigned hldFrogChecks, hldFrogDiffs;
static const char* hldFrogVarName(Runner* runner, int32_t key) {
    for (uint32_t i = 0; i < runner->dataWin->vari.variableCount; ++i)
        if (runner->dataWin->vari.variables[i].varID == key) return runner->dataWin->vari.variables[i].name;
    return "?";
}
static bool hldFrogScratchVar(Runner* runner, int32_t key) {
    enum { N = sizeof(hldFrogScratch) / sizeof(*hldFrogScratch) };
    static int32_t ids[N];
    static bool bound;
    if (!bound) { for (size_t k = 0; k < N; ++k) ids[k] = hldRestVar(runner, hldFrogScratch[k], false); bound = true; }
    for (size_t k = 0; k < N; ++k) if (ids[k] == key) return true;
    return false;
}
static bool hldFrogCheck(Runner* runner, Instance* inst, int32_t subtype) {
    // the prediction, on a copy of the variables and of the random generator
    static int32_t keys[512];
    static RValue values[512];
    int count = 0;
    for (uint32_t i = 0; i < inst->selfVars.capacity && count < 512; ++i) {
        if (inst->selfVars.entries[i].key == INT_RVALUE_HASHMAP_EMPTY_KEY) continue;
        keys[count] = inst->selfVars.entries[i].key;
        values[count++] = inst->selfVars.entries[i].value;
    }
    const Random rngBefore = runner->random;
    const float imageBefore = inst->imageIndex, xBefore = inst->x, yBefore = inst->y;
    const GMLReal depthBefore = inst->depth;
    const int32_t spriteBefore = inst->spriteIndex;
    bool predicted = true;
    if (subtype == STEP_BEGIN) hldFrogBegin(runner);
    else predicted = hldFrogNormal(runner, inst);
    // the predicted state, then restore and run the real event
    static RValue want[512];
    for (int k = 0; k < count; ++k) {
        const RValue* v = IntRValueHashMap_findSlot(&inst->selfVars, keys[k]);
        want[k] = v != nullptr ? *v : RValue_makeUndefined();
    }
    const Random rngWant = runner->random;
    const float imageWant = inst->imageIndex;
    for (int k = 0; k < count; ++k) { RValue* v = IntRValueHashMap_findSlot(&inst->selfVars, keys[k]); if (v != nullptr) *v = values[k]; }
    runner->random = rngBefore;
    inst->imageIndex = imageBefore;
    Runner_executeEvent(runner, inst, EVENT_STEP, subtype);
    if (!predicted) return true;
    bool same = memcmp(&runner->random, &rngWant, sizeof(rngWant)) == 0 && inst->imageIndex == imageWant && inst->x == xBefore &&
                inst->y == yBefore && inst->spriteIndex == spriteBefore && inst->active && !inst->destroyed;
    if (!same && hldFrogDiffs < 30)
        logError("HLD frog check inst=%u sub=%d rng=%d image %.9g/%.9g x %g/%g\n", inst->instanceId, subtype,
                 memcmp(&runner->random, &rngWant, sizeof(rngWant)) == 0, (double) inst->imageIndex, (double) imageWant, inst->x, xBefore);
    (void) depthBefore;
    for (int k = 0; k < count; ++k) {
        if (hldFrogScratchVar(runner, keys[k])) continue;
        const RValue* v = IntRValueHashMap_findSlot(&inst->selfVars, keys[k]);
        const RValue w = want[k];
        bool ok = v != nullptr && v->type == w.type;
        if (ok && w.type == RVALUE_REAL) ok = memcmp(&v->real, &w.real, sizeof(w.real)) == 0;
        else if (ok && (w.type == RVALUE_INT32 || w.type == RVALUE_BOOL)) ok = v->int32 == w.int32;
        else if (ok && w.type == RVALUE_STRING) ok = v->string == w.string || (v->string && w.string && strcmp(v->string, w.string) == 0);
        else if (ok && w.type == RVALUE_ARRAY) ok = v->array == w.array;
        if (!ok) {
            same = false;
            if (hldFrogDiffs < 30) logError("HLD frog check inst=%u sub=%d %s: type %d->%d %.17g/%.17g\n", inst->instanceId, subtype,
                                            hldFrogVarName(runner, keys[k]), w.type, v ? v->type : -1,
                                            (double) (w.type == RVALUE_REAL || w.type == RVALUE_INT32 ? RValue_toReal(w) : 0),
                                            (double) (v && (v->type == RVALUE_REAL || v->type == RVALUE_INT32) ? RValue_toReal(*v) : 0));
        }
    }
    ++hldFrogChecks;
    if (!same) ++hldFrogDiffs;
    if (hldFrogChecks % 500 == 0) logInfo("HLD frog check: %u compared, %u differences\n", hldFrogChecks, hldFrogDiffs);
    return true;
}
#endif

static void hldFrogReport(void) {
    logInfo(" frogs=%u/%u why", hldFrog.rests, hldFrog.wakes);
    for (int k = 0; k < 24; ++k) if (hldFrog.why[k]) logInfo(" %d:%u", k, hldFrog.why[k]);
    hldFrog.rests = hldFrog.wakes = 0;
    memset(hldFrog.why, 0, sizeof(hldFrog.why));
}

// Begin decides for the frame; Step and End Step follow it.
static bool hldFrogStep(Runner* runner, Instance* inst, int32_t subtype) {
    const ptrdiff_t at = hmgeti(hldFrogResting, inst->instanceId);
    if (subtype == STEP_BEGIN) {
        const bool may = hldFrogMay(runner, inst);
        if (!may) {
            if (at >= 0) { (void) hmdel(hldFrogResting, inst->instanceId); ++hldFrog.wakes; }
            return false;
        }
        const HldFrogEntry entry = {inst->instanceId, runner->frameCount};
        hmputs(hldFrogResting, entry);
#ifdef HLD_FROG_CHECK
        ++hldFrog.rests;
        return hldFrogCheck(runner, inst, STEP_BEGIN);
#else
        hldFrogBegin(runner);
        ++hldFrog.rests;
        return true;
#endif
    }
    if (at < 0 || hldFrogResting[at].lastFrame != runner->frameCount) return false;
    if (subtype == STEP_NORMAL) {
#ifdef HLD_FROG_CHECK
        GMLReal tNow;
        if (!hldRestNum(inst, hldRest.t, &tNow) || (!hldFrogNearFrogExists(runner, inst) && ((int64_t) tNow + 1) % 30 == 0) ||
            !hldFrogUnshifted(inst)) {
            (void) hmdel(hldFrogResting, inst->instanceId);
            return false;
        }
        return hldFrogCheck(runner, inst, STEP_NORMAL);
#else
        if (!hldFrogNormal(runner, inst)) { (void) hmdel(hldFrogResting, inst->instanceId); ++hldFrog.wakes; return false; }
        return true;
#endif
    }
#ifdef HLD_FROG_CHECK
    return false;  // End step: run it (checked frames compare Begin and Step only)
#else
    return true;   // End step: settling on its floor, which is where it is
#endif
}
'''


def enabled():
    return os.environ.get("HLDC_FROG_REST", "1") == "1"


def with_frog_rest(code):
    """runner.c, after the far-rest helper (it uses its predicates) and before the dispatch."""
    if os.environ.get("HLDC_FROG_CHECK") == "1":
        code = "#define HLD_FROG_CHECK\n" + code
    anchor = "// Draw: a resting hidden mite's Draw event is skipped"
    assert code.count(anchor) == 1, "frog rest: anchor"
    code = code.replace(anchor, FROG + "\n" + anchor)
    dispatch = '''    if (kind == HLD_REST_ENEMY && ((o == hldRest.objGrump && hldRest.objGrump >= 0) || (o == hldRest.objMelty && hldRest.objMelty >= 0))) {'''
    assert code.count(dispatch) == 1, "frog rest: dispatch"
    code = code.replace(dispatch, '''    if (kind == HLD_REST_ENEMY && hldFrogIs(runner, inst)) {
        bool off = false;
        if (!(hldRestTruth(inst, hldRest.deactivate, &off) && off)) return hldFrogStep(runner, inst, subtype);
    }
''' + dispatch)
    report = '''        logInfo(" hidden=%u/%u near=%u", hldRest.ambushRests, hldRest.ambushWakes, hldRest.nearRests);'''
    assert code.count(report) == 1, "frog rest: report"
    code = code.replace(report, report + "\n        hldFrogReport();")
    facts = "static void hldRestFrameFacts("
    assert code.count(facts) == 1, "frog rest: frame facts"
    code = code.replace(facts, "static void hldFrogReport(void);\n" + facts)
    return code
