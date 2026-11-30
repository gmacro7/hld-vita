"""Sample root event costs without modifying the trained interpreter."""

from runtime_verification_source import replace_once


PROFILE = r'''
enum { STEP_EVENT_PHASES = 4, STEP_EVENT_REPORT_LIMIT = 25 };  // begin, normal, end, then everything after (draw)

typedef struct {
    uint64_t nanos, farNanos;
    unsigned calls, farCalls, quickCalls;  // quick: under 3 us (a fast path took it)  // far: the instance is more than 80 px outside the camera's view
} StepEventCost;

typedef struct {
    uint64_t nanos, eventNanos;
    unsigned samples, calls;
} StepPhaseCost;

static Runner* stepEventProfileOwner;
static StepEventCost* stepEventCosts;
static StepPhaseCost stepPhaseCosts[STEP_EVENT_PHASES];
static bool stepEventProfileChecked, stepEventProfileEnabled, stepEventTimingRoot;
static StepEventCost* stepEventActiveCosts;
static StepPhaseCost* stepPhaseActiveCost;

static bool shouldProfileStepEvents(int frame) {
    return frame >= 541 && frame <= 720 && frame % 15 == 1;
}

static void profileStepDispatch(Runner* runner, int32_t subtype, unsigned phase) {
    if (!stepEventProfileChecked) {
        FILE* marker = fopen("ux0:data/hld-vm/sample-step-events", "r");
        stepEventProfileEnabled = marker != nullptr;
        stepEventProfileChecked = true;
        if (marker != nullptr) fclose(marker);
    }
    if (!stepEventProfileEnabled || !shouldProfileStepEvents(runner->frameCount + 1)) {
        Runner_executeEventForAll(runner, EVENT_STEP, subtype);
        return;
    }
    const uint32_t count = runner->dataWin->code.count;
    if (stepEventProfileOwner == nullptr) {
        stepEventProfileOwner = runner;
        stepEventCosts = safeCalloc((size_t)count * STEP_EVENT_PHASES, sizeof(*stepEventCosts));
    }
    if (stepEventProfileOwner != runner) {
        Runner_executeEventForAll(runner, EVENT_STEP, subtype);
        return;
    }

    StepPhaseCost* costs = &stepPhaseCosts[phase];
    stepPhaseActiveCost = costs;
    stepEventActiveCosts = stepEventCosts + (size_t)phase * count;
    const uint64_t start = nowNanos();
    Runner_executeEventForAll(runner, EVENT_STEP, subtype);
    costs->nanos += nowNanos() - start;
    ++costs->samples;
    stepEventActiveCosts = nullptr;
    stepPhaseActiveCost = nullptr;
    if (phase == 2) {  // after the End step: sample every root event until the frame's report (the draw events)
        stepPhaseActiveCost = &stepPhaseCosts[3];
        stepEventActiveCosts = stepEventCosts + (size_t)3 * count;
        ++stepPhaseCosts[3].samples;
    }
}
static uint64_t stepEventOverhead;  // one timed event's own timing cost

void hldReportStepEventCosts(Runner* runner) {
    stepEventActiveCosts = nullptr;  // the draw sampling ends with the frame
    stepPhaseActiveCost = nullptr;
    if (stepEventOverhead == 0) {
        const uint64_t a = nowNanos();
        for (int i = 0; i < 2000; ++i) (void) nowNanos();
        stepEventOverhead = (nowNanos() - a) / 2000 + 1;
        logInfo("HLD Step profile timer cost ns=%llu per call\n", (unsigned long long) stepEventOverhead);
    }
    const int frame = runner->frameCount;
    if (stepEventProfileOwner != runner || (frame != 630 && frame != 720)) return;
    const uint32_t count = runner->dataWin->code.count;
    static const char* const names[STEP_EVENT_PHASES] = {"begin", "normal", "end", "draw"};
    for (unsigned phase = 0; phase < STEP_EVENT_PHASES; ++phase) {
        StepPhaseCost* costs = &stepPhaseCosts[phase];
        if (costs->samples == 0) continue;
        const double scale = 1e-6 / costs->samples;
        logInfo("HLD Step cost frame=%d phase=%s samples=%u calls=%u phase_ms=%.3f events_ms=%.3f\n",
                frame, names[phase], costs->samples, costs->calls, costs->nanos * scale, costs->eventNanos * scale);
        StepEventCost* events = stepEventCosts + (size_t)phase * count;
        for (unsigned row = 0; row < STEP_EVENT_REPORT_LIMIT; ++row) {
            uint32_t best = count;
            for (uint32_t code = 0; code < count; ++code) {
                if (events[code].calls != 0 && (best == count || events[code].nanos > events[best].nanos))
                    best = code;
            }
            if (best == count) break;
            const double adjusted = ((double) events[best].nanos - (double) events[best].calls * (double) stepEventOverhead) * scale;
            logInfo("HLD Step event frame=%d phase=%s calls=%u mean_ms=%.3f adj_ms=%.3f far_calls=%u far_ms=%.3f quick=%u code=%s\n",
                    frame, names[phase], events[best].calls, events[best].nanos * scale, adjusted, events[best].farCalls,
                    events[best].farNanos * scale, events[best].quickCalls, runner->dataWin->code.entries[best].name);
            events[best].calls = 0;
        }
        memset(events, 0, (size_t)count * sizeof(*events));
        *costs = (StepPhaseCost){0};
    }
}

// Profiling: once, list the enemies far from the camera and why the game keeps them running.
static int32_t hldProfileVar(Runner* runner, const char* name) {
    for (uint32_t i = 0; i < runner->dataWin->vari.variableCount; ++i)
        if (strcmp(runner->dataWin->vari.variables[i].name, name) == 0 && runner->dataWin->vari.variables[i].varID >= 0)
            return runner->dataWin->vari.variables[i].varID;
    return -1;
}
static double hldProfileNumber(Instance* inst, int32_t var) {
    if (var < 0) return -1;
    const RValue value = Instance_getSelfVar(inst, var);
    return value.type == RVALUE_REAL || value.type == RVALUE_INT32 || value.type == RVALUE_BOOL || value.type == RVALUE_INT64
        ? (double) RValue_toReal(value) : (value.type == RVALUE_ARRAY ? -2 : -3);
}
void hldDumpFarEnemies(Runner* runner) {
    static int enabled = -1;  // diagnostics only: marker ux0:data/hld-vm/dump-enemies (it stalls the frame it runs in)
    if (enabled < 0) {
        FILE* marker = fopen("ux0:data/hld-vm/dump-enemies", "r");
        enabled = marker != NULL;
        if (marker != NULL) fclose(marker);
    }
    if (!enabled || runner->frameCount % 600 != 0) return;
    int32_t enemy = -1;
    for (uint32_t i = 0; i < runner->dataWin->objt.count; ++i)
        if (strcmp(runner->dataWin->objt.objects[i].name, "enemy") == 0) enemy = (int32_t) i;
    const int32_t deact = hldProfileVar(runner, "deactivateInstance"), caseScript = hldProfileVar(runner, "caseScript"),
                  link = hldProfileVar(runner, "linkID"), state = hldProfileVar(runner, "enemyState");
    const GMLCamera* camera = Runner_getCameraForView(runner, 0);
    int listed = 0;
    {
        static const char* const spawnerVars[] = {"spawnerCaseLink", "spawned", "spawnedAmount", "spawnAmount", "spawnChild",
                                                  "canSpawn", "spawnOffScreen", "time"};
        static const char* const ventVars[] = {"state", "t", "flameFX", "base", "flameHurtCollider", "deactivateInstance"};
        int32_t sv[8], vv[6];
        for (int k = 0; k < 8; ++k) sv[k] = hldProfileVar(runner, spawnerVars[k]);
        for (int k = 0; k < 6; ++k) vv[k] = hldProfileVar(runner, ventVars[k]);
        int spawners = 0, vents = 0;
        for (int32_t i = 0; i < (int32_t) arrlen(runner->instances); ++i) {
            Instance* inst = runner->instances[i];
            if (!inst->active || inst->objectIndex < 0 || (uint32_t) inst->objectIndex >= runner->dataWin->objt.count) continue;
            const char* name = runner->dataWin->objt.objects[inst->objectIndex].name;
            if (strcmp(name, "Spawner") == 0 && spawners++ < 40) {
                logInfo("HLD spawner x=%.0f y=%.0f moved=%d", inst->x, inst->y, inst->x != inst->xprevious || inst->y != inst->yprevious);
                for (int k = 0; k < 8; ++k) logInfo(" %s=%g", spawnerVars[k], hldProfileNumber(inst, sv[k]));
                logInfo("\n");
            } else if (strcmp(name, "RisingPlatform") == 0) {
                static const char* const rpVars[] = {"activated", "sinkStallT", "destroyStall", "caseScript", "caseState", "caseCheck",
                                                     "caseArg", "checkCaseWhenStill", "myPlatform", "sturdyFrame", "usesCaseChecking",
                                                     "t", "warnRate", "caseDelay"};
                logInfo("HLD rplat x=%.0f y=%.0f depth=%.9g image=%g sprite=%d", inst->x, inst->y, (double) inst->depth, inst->imageIndex,
                        inst->spriteIndex);
                for (int k = 0; k < 14; ++k) logInfo(" %s=%g", rpVars[k], hldProfileNumber(inst, hldProfileVar(runner, rpVars[k])));
                const RValue l = Instance_getSelfVar(inst, hldProfileVar(runner, "linkID"));
                logInfo(" linkType=%d\n", (int) l.type);
            } else if (strcmp(name, "FlameVent") == 0 && vents++ < 12) {
                logInfo("HLD vent x=%.0f y=%.0f", inst->x, inst->y);
                for (int k = 0; k < 6; ++k) logInfo(" %s=%g", ventVars[k], hldProfileNumber(inst, vv[k]));
                logInfo("\n");
            }
        }
    }
    for (int32_t i = 0; i < (int32_t) arrlen(runner->instances) && listed < 80; ++i) {
        Instance* inst = runner->instances[i];
        if (!inst->active) continue;
        int32_t o = inst->objectIndex;
        while (o >= 0 && o != enemy) o = runner->dataWin->objt.objects[o].parentId;
        if (o != enemy) continue;
        const bool far = camera != nullptr && (inst->x < camera->viewX - 80 || inst->x > camera->viewX + camera->viewWidth + 80 ||
                                               inst->y < camera->viewY - 80 || inst->y > camera->viewY + camera->viewHeight + 80);
        if (strcmp(runner->dataWin->objt.objects[inst->objectIndex].name, "Melty") == 0) {
            const RValue links = Instance_getSelfVar(inst, link);
            logInfo("HLD melty %u x=%.0f y=%.0f caseArg=%g caseCheck=%g caseState=%g links:", inst->instanceId, inst->x, inst->y,
                    hldProfileNumber(inst, hldProfileVar(runner, "caseArg")), hldProfileNumber(inst, hldProfileVar(runner, "caseCheck")),
                    hldProfileNumber(inst, hldProfileVar(runner, "caseState")));
            if (links.type == RVALUE_ARRAY && links.array != nullptr) {
                for (int32_t k = 0; k < GMLArray_length1D(links.array); ++k) {
                    const RValue* e = GMLArray_slot(links.array, k);
                    const int32_t id = e != nullptr ? RValue_toInt32(*e) : -1;
                    Instance* target = id >= INSTANCE_ID_BASE ? hldLookupInstanceId(runner, id) : nullptr;
                    logInfo(" %d=%s@%.0f,%.0f/state%g/active%d", id, target ? runner->dataWin->objt.objects[target->objectIndex].name : "-",
                            target ? target->x : 0, target ? target->y : 0, target ? hldProfileNumber(target, hldProfileVar(runner, "caseState")) : -9,
                            target ? (int) target->active : -1);
                }
            }
            logInfo("\n");
        }
        logInfo("HLD far enemy obj=%s far=%d x=%.0f y=%.0f deactivate=%g caseScript=%g link=%g state=%g\n",
                runner->dataWin->objt.objects[inst->objectIndex].name, (int) far, inst->x, inst->y,
                hldProfileNumber(inst, deact), hldProfileNumber(inst, caseScript), hldProfileNumber(inst, link),
                hldProfileNumber(inst, state));
        ++listed;
    }
}

static void releaseStepEventProfile(Runner* runner) {
    if (stepEventProfileOwner != runner) return;
    free(stepEventCosts);
    stepEventCosts = nullptr;
    stepEventProfileOwner = nullptr;
    memset(stepPhaseCosts, 0, sizeof(stepPhaseCosts));
}
'''


def with_step_event_profile(code):
    profile = PROFILE
    if __import__("os").environ.get("HLDC_STEP_SAMPLE_ALL") == "1":
        # Profiling builds: sample every third frame for the whole run and report every 90 frames (lined up with the
        # "Vita timing" rows), so short spikes such as boss barrages are caught wherever they happen.
        profile = replace_once(profile, "return frame >= 541 && frame <= 720 && frame % 15 == 1;",
                               "return frame >= 180 && frame % 3 == 1;")
        profile = replace_once(profile, "(frame != 630 && frame != 720)", "(frame < 270 || frame % 90 != 0)")
    start = code.index("static void Runner_executeResolvedEvent(")
    end = code.index("\nvoid Runner_executeEventFromObject(", start)
    event = code[start:end]
    anchor = "    VM_executeCodeIgnoreInvalidCodeIndices("
    event = replace_once(event, anchor, r'''    const bool sampleRoot = runner == stepEventProfileOwner && stepEventActiveCosts != nullptr &&
        !stepEventTimingRoot && (uint32_t)codeId < runner->dataWin->code.count;
    uint64_t eventStart = 0;
    if (sampleRoot) {
        stepEventTimingRoot = true;
        eventStart = nowNanos();
    }

''' + anchor)
    anchor = "    vm->actionRelativeFlag = savedActionRelativeFlag;"
    event = replace_once(event, anchor, r'''    if (sampleRoot) {
        const uint64_t elapsed = nowNanos() - eventStart;
        stepEventTimingRoot = false;
        StepEventCost* cost = &stepEventActiveCosts[codeId];
        ++cost->calls;
        cost->nanos += elapsed;
        if (elapsed < 3000) ++cost->quickCalls;
        const GMLCamera* camera = Runner_getCameraForView(runner, 0);
        if (camera != nullptr && (instance->x < camera->viewX - 80 || instance->x > camera->viewX + camera->viewWidth + 80 ||
                                  instance->y < camera->viewY - 80 || instance->y > camera->viewY + camera->viewHeight + 80)) {
            ++cost->farCalls;
            cost->farNanos += elapsed;
        }
        ++stepPhaseActiveCost->calls;
        stepPhaseActiveCost->eventNanos += elapsed;
    }

''' + anchor)
    code = code[:start] + profile + "\n" + event + code[end:]
    for phase, subtype in enumerate(("STEP_BEGIN", "STEP_NORMAL", "STEP_END")):
        code = replace_once(code, f"    Runner_executeEventForAll(runner, EVENT_STEP, {subtype});",
                            f"    profileStepDispatch(runner, {subtype}, {phase});")
    anchor = "void Runner_free(Runner* runner) {"
    return replace_once(code, anchor, anchor + "\n    releaseStepEventProfile(runner);")


def with_step_event_report(code):
    anchor = "            hldReportVitaGraphics(runner->frameCount);"
    return replace_once(code, anchor, anchor + """
            extern void hldReportStepEventCosts(Runner*);
            hldReportStepEventCosts(runner);
            extern void hldDumpFarEnemies(Runner*);
            hldDumpFarEnemies(runner);""")
