typedef struct {
    const VMContext* context;
    const CodeEntry* code;
    int32_t inWall, canEdit, caseLink, canSpawn, spawned, spawnedAmount, spawnAmount, child;
    uint32_t block;
    bool copyBound;
} IdleSpawner;

static IdleSpawner idleSpawner;
static void forgetSpawnerLayouts(void);

static void bindIdleSpawner(VMContext* ctx) {
    const CodeEntry* code = matchHldCode(ctx, "gml_Object_Spawner_Step_0", 2784, 0x5b7fb46eu);
    if (code == nullptr) return;
    // The visibility and pause helpers perform no writes. Only omit their
    // evaluation when the loaded versions match the audited routines.
    if (matchHldCode(ctx, "gml_Script_onscreen", 316, 0xa0a24addu) == nullptr ||
        matchHldCode(ctx, "gml_Script_ActionIsPaused", 96, 0x14535ff1u) == nullptr) return;
    const uint8_t* bytes = codeBytes(ctx, code);
    const uint16_t operands[] = {0x08, 0x10, 0x188, 0x1bc, 0x318, 0x8c8, 0x8d0, 0x940};
    int32_t ids[sizeof(operands) / sizeof(*operands)];
    repeat(sizeof(operands) / sizeof(*operands), i) {
        ids[i] = resolveVarDef(ctx, resolveVarOperand(bytes + operands[i]))->varID;
        if (ids[i] < 0) return;
    }
    forgetSpawnerLayouts();
    idleSpawner = (IdleSpawner){.context = ctx, .code = code, .inWall = ids[0], .canEdit = ids[1],
        .caseLink = ids[2], .canSpawn = ids[3], .spawned = ids[4], .spawnedAmount = ids[5],
        .spawnAmount = ids[6], .child = ids[7]};
}

static void bindIdleSpawnerCopies(VMContext* ctx) {
    if (idleSpawner.context != ctx) return;
    const OpWord env = {BinaryUtils_readUint32Aligned(codeBytes(ctx, idleSpawner.code) + 0x948)};
    if (OpWord_opcode(env) != OP_PACKED_COPY_BLOCK) return;
    idleSpawner.block = (env.value >> COPY_BLOCK_BITS) & COPY_BLOCK_MASK;
    idleSpawner.copyBound = true;
    logInfo("HLD: bound the finished spawner path and its ordered field copies\n");
}

#ifdef HLD_COMPARE_IDLE_SPAWNERS
static unsigned idleSpawnerSteps;

static inline bool useIdleSpawner(int frame) {
    return frame >= 180 && (frame / 180) % 2 != 0;
}

void hldReportIdleSpawners(int frame) {
    if (frame <= 0 || frame % 90 != 0) return;
    logInfo("Vita idle spawners frame=%d enabled=%d steps=%u\n",
            frame, (int)useIdleSpawner(frame - 1), idleSpawnerSteps);
    idleSpawnerSteps = 0;
}
#elif defined(HLD_CHECK_IDLE_SPAWNER_REACH)
static unsigned idleSpawnerSteps;
#endif

static inline bool spawnerNumber(Instance* inst, int32_t id, GMLReal* out) {
    const RValue value = Instance_getSelfVar(inst, id);
    if (value.type != RVALUE_REAL && value.type != RVALUE_INT32) return false;
    *out = RValue_toReal(value);
    return isfinite(*out);
}

static bool tryIdleSpawnerInner(VMContext* ctx, Instance* inst) {
    if (!idleSpawner.copyBound || copyBlockContext != ctx || ctx->runner == nullptr ||
        inst == nullptr || inst->objectIndex == STRUCT_OBJECT_INDEX || ctx->globalScopeInstance == nullptr) return false;
#ifdef HLD_COMPARE_IDLE_SPAWNERS
    if (!useIdleSpawner(ctx->runner->frameCount)) return false;
#endif
    const GMLReal epsilon = ctx->runner->mathEpsilon;
    if (!(epsilon >= 0.0 && epsilon < 0.5) ||
        RValue_toBool(Instance_getSelfVar(ctx->globalScopeInstance, idleSpawner.canEdit))) return false;

    // Keep the movement and spawn paths in the interpreter. Doing this
    // before any write lets changes in the guard take effect on this step.
    if (!(GMLReal_fabs((GMLReal)inst->x - inst->xprevious) <= epsilon &&
          GMLReal_fabs((GMLReal)inst->y - inst->yprevious) <= epsilon)) return false;
    GMLReal link, spawned, already, total, target;
    if (!spawnerNumber(inst, idleSpawner.caseLink, &link)) return false;
    if (!spawnerNumber(inst, idleSpawner.spawned, &spawned)) return false;
    if (GMLReal_fabs(link + 999999.0) > epsilon) return false;
    if (GMLReal_fabs(spawned) <= epsilon) return false;
    if (!spawnerNumber(inst, idleSpawner.spawnedAmount, &already) ||
        !spawnerNumber(inst, idleSpawner.spawnAmount, &total) || total - already > epsilon) return false;
    if (!spawnerNumber(inst, idleSpawner.child, &target) || target < INSTANCE_ID_BASE || target > INT32_MAX) return false;
    const int32_t id = (int32_t)target;
    if ((GMLReal)id != target) return false;
    Instance* child = hmget(ctx->runner->instancesById, id);
    if (child != nullptr && child->objectIndex == STRUCT_OBJECT_INDEX) return false;

    Instance_setSelfVar(inst, idleSpawner.inWall, RValue_makeReal(0.0));
    VMBuiltins_setVariable(ctx, inst, BUILTIN_VAR_VISIBLE, "visible", RValue_makeBool(false), -1);
    Instance_setSelfVar(inst, idleSpawner.canSpawn, RValue_makeReal(1.0));
    if (child != nullptr && child->active) copyInstanceFields(ctx, inst, child, idleSpawner.block);
#ifdef HLD_COMPARE_IDLE_SPAWNERS
    ++idleSpawnerSteps;
#elif defined(HLD_CHECK_IDLE_SPAWNER_REACH)
    if (++idleSpawnerSteps == 1000) logInfo("HLD: executed 1,000 finished spawner steps directly\n");
#endif
    return true;
}

// Where a layout (IntRValueShape, never freed) keeps the fields below, so that a step costs no hash lookups: looking them
// up took most of the 13 us of a finished spawner (East Lab has 118).
enum { SPAWNER_FIELDS = 8, SPAWNER_LAYOUTS = 64 };
typedef struct {
    const IntRValueShape* shape;
    bool complete;
    int16_t own[SPAWNER_FIELDS];              // the spawner's own fields, in the order of IdleSpawner
    int16_t copied[COPY_BLOCK_MAX_FIELDS];    // this side of each copied field; -1 for a builtin
} SpawnerLayout;
static SpawnerLayout spawnerLayouts[2][SPAWNER_LAYOUTS];  // [0] spawners, [1] their children

static void forgetSpawnerLayouts(void) { memset(spawnerLayouts, 0, sizeof(spawnerLayouts)); }

static const SpawnerLayout* spawnerLayout(const Instance* inst, bool parent) {
    const IntRValueShape* shape = inst->selfVars.shape;
    if (shape == nullptr) return nullptr;
    SpawnerLayout* layout = &spawnerLayouts[parent ? 0 : 1][(((uintptr_t) shape >> 4) ^ ((uintptr_t) shape >> 10)) % SPAWNER_LAYOUTS];
    if (__builtin_expect(layout->shape != shape, 0)) {
        const int32_t own[SPAWNER_FIELDS] = {idleSpawner.inWall, idleSpawner.canEdit, idleSpawner.caseLink, idleSpawner.canSpawn,
                                             idleSpawner.spawned, idleSpawner.spawnedAmount, idleSpawner.spawnAmount, idleSpawner.child};
        const FieldCopyBlock block = copyBlocks[idleSpawner.block];
        layout->shape = shape;
        layout->complete = true;
        for (int i = 0; i < SPAWNER_FIELDS; ++i) {
            const int32_t slot = parent ? IntRValueShape_slotOf(shape, own[i]) : 0;
            if (parent && i != 1 && slot < 0) layout->complete = false;  // canEdit is a global
            layout->own[i] = (int16_t) slot;
        }
        for (uint32_t i = 0; i < block.count; ++i) {
            const FieldCopy* copy = &copyFields[block.first + i];
            const CopyField* side = copy->read.parent == parent ? &copy->read : &copy->write;
            if (copy->read.parent == copy->write.parent) layout->complete = false;
            const int32_t slot = side->builtin >= 0 ? -1 : IntRValueShape_slotOf(shape, side->id);
            if (side->builtin < 0 && slot < 0) layout->complete = false;
            layout->copied[i] = (int16_t) slot;
        }
    }
    return layout->complete ? layout : nullptr;
}

// Whether the slot already holds exactly this value, so that storing it again would change nothing.
static inline bool spawnerHolds(const RValue* slot, const RValue* value) {
    if (slot->type != value->type || slot->assetRefType != value->assetRefType || slot->gmlStackType != value->gmlStackType) return false;
    switch (value->type) {
        case RVALUE_REAL: return memcmp(&slot->real, &value->real, sizeof(slot->real)) == 0;
        case RVALUE_INT32: case RVALUE_BOOL: return slot->int32 == value->int32;
        case RVALUE_ARRAY: return slot->array == value->array && slot->ownsReference;
        default: return false;
    }
}

static inline bool spawnerSlotNumber(const Instance* inst, int slot, GMLReal* out) {
    const RValue* value = &inst->selfVars.entries[slot].value;
    if (value->type != RVALUE_REAL && value->type != RVALUE_INT32) return false;
    *out = RValue_toReal(*value);
    return isfinite(*out);
}

static inline void spawnerStore(Instance* inst, int slot, int32_t id, RValue value) {
    if (!spawnerHolds(&inst->selfVars.entries[slot].value, &value)) Instance_setSelfVar(inst, id, value);
}

// The finished step by layout. 1 done, 0 not finished (the GML runs), -1 a layout this does not know.
static int trySpawnerByLayout(VMContext* ctx, Instance* inst) {
    const SpawnerLayout* layout = spawnerLayout(inst, true);
    if (layout == nullptr) return -1;
    const GMLReal epsilon = ctx->runner->mathEpsilon;
    if (!(GMLReal_fabs((GMLReal) inst->x - inst->xprevious) <= epsilon &&
          GMLReal_fabs((GMLReal) inst->y - inst->yprevious) <= epsilon)) return 0;
    GMLReal link, spawned, already, total, target;
    if (!spawnerSlotNumber(inst, layout->own[2], &link) || GMLReal_fabs(link + 999999.0) > epsilon ||
        !spawnerSlotNumber(inst, layout->own[4], &spawned) || GMLReal_fabs(spawned) <= epsilon ||
        !spawnerSlotNumber(inst, layout->own[5], &already) ||
        !spawnerSlotNumber(inst, layout->own[6], &total) || total - already > epsilon ||
        !spawnerSlotNumber(inst, layout->own[7], &target) || target < INSTANCE_ID_BASE || target > INT32_MAX) return 0;
    const int32_t id = (int32_t) target;
    if ((GMLReal) id != target) return 0;
    Instance* child = hldLookupInstanceId(ctx->runner, (uint32_t) id);
    if (child != nullptr && child->objectIndex == STRUCT_OBJECT_INDEX) return 0;
    const bool copies = child != nullptr && child->active;
    const SpawnerLayout* childLayout = copies ? spawnerLayout(child, false) : nullptr;
    if (copies && (childLayout == nullptr || child == inst)) return -1;

    spawnerStore(inst, layout->own[0], idleSpawner.inWall, RValue_makeReal(0.0));
    inst->visible = false;
    spawnerStore(inst, layout->own[3], idleSpawner.canSpawn, RValue_makeReal(1.0));
    if (!copies) return 1;
    const FieldCopyBlock block = copyBlocks[idleSpawner.block];
    const FieldCopy* fields = copyFields + block.first;
    for (uint32_t i = 0; i < block.count; ++i) {
        const FieldCopy* copy = &fields[i];
        Instance* from = copy->read.parent ? inst : child;
        Instance* to = copy->write.parent ? inst : child;
        RValue value;
        if (copy->read.builtin >= 0) {
            value = VMBuiltins_getVariable(ctx, from, copy->read.builtin, nullptr, -1);
        } else {
            value = from->selfVars.entries[(copy->read.parent ? layout : childLayout)->copied[i]].value;
            value.ownsReference = false;
        }
        value.gmlStackType = GML_TYPE_VARIABLE;
        if (copy->write.builtin >= 0) VMBuiltins_setVariable(ctx, to, copy->write.builtin, nullptr, value, -1);
        else spawnerStore(to, (copy->write.parent ? layout : childLayout)->copied[i], copy->write.id, value);
    }
    return 1;
}

static bool tryIdleSpawner(VMContext* ctx, Instance* inst) {
#ifndef HLD_COMPARE_IDLE_SPAWNERS
    if (idleSpawner.copyBound && copyBlockContext == ctx && ctx->runner != nullptr && inst != nullptr &&
        inst->objectIndex != STRUCT_OBJECT_INDEX && ctx->globalScopeInstance != nullptr &&
        ctx->runner->mathEpsilon >= 0.0 && ctx->runner->mathEpsilon < 0.5 &&
        !RValue_toBool(Instance_getSelfVar(ctx->globalScopeInstance, idleSpawner.canEdit))) {
        const int result = trySpawnerByLayout(ctx, inst);
        if (result >= 0) return result == 1;
    }
#endif
    return tryIdleSpawnerInner(ctx, inst);
}
