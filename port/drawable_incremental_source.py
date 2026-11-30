"""The sorted draw list is updated for created and destroyed instances instead of rebuilt from every instance.

Any instance created or destroyed marks the draw list's structure dirty, and the next draw rebuilt it from all ~1,700
instances and re-sorted it: 2.1 ms a frame in East Lab, where something is created or destroyed nearly every frame.
The order is total (depth, layer order, type, then a unique id), so the sorted list is unique and can be reached
from the previous one: drop the destroyed instances, append the created ones, refresh depths as the sort-dirty path
does, and insertion-sort the nearly sorted result. Every other structural change (room start and reset, tiles,
layers, particle systems, bullet trails) still rebuilds in full.

Depth refreshes are selective too: before sorting, every instance drawable's depth was re-read from its instance
(a cache miss for each of ~1,700 instances). The `depth` setter is the only way an existing instance's depth changes
during play, so it logs the instance; the refresh re-reads only logged instances (plus the few non-instance
drawables). Any other site that dirties the sort order, or a long log, refreshes everything as before.

HLDC_INCREMENTAL_DRAWABLES=0 turns it off.
"""

import os

from runtime_verification_source import replace_once

GLOBALS = r'''
// ===[ Incremental draw list (drawable_incremental_source.py) ]===
bool hldDrawFull = true;                 // the next structural rebuild must be complete
static Instance** hldDrawAdded;          // created since the last rebuild
static uint32_t* hldDrawAddedIds;
static uint32_t* hldDrawRemovedIds;      // destroyed (and freed) since the last rebuild
static unsigned hldDrawIncremental, hldDrawComplete;
bool hldDepthAll = true;                 // the next depth refresh must read every instance
static Instance** hldDepthLog;           // instances whose depth the setter changed since the last refresh

void hldNoteDepthChange(void* instance) {
    if (hldDepthAll) return;
    if (arrlen(hldDepthLog) >= 4096) { hldDepthAll = true; arrsetlen(hldDepthLog, 0); return; }
    arrput(hldDepthLog, (Instance*) instance);
}
'''

INCREMENTAL = r'''
// refreshDrawableDepths, re-reading only the instances in the depth log (the others' depths are unchanged).
static void hldRefreshDepths(Runner* runner, Drawable* items, int32_t count) {
    const int32_t logged = (int32_t) arrlen(hldDepthLog);
    if (hldDepthAll || logged * 4 > count || DataWin_isVersionAtLeast(runner->dataWin, 2, 0, 0, 0)) {
        refreshDrawableDepths(runner, items, count);
    } else {
        static Instance* set[16384];
        uint32_t mask = 63;
        while (mask + 1 < (uint32_t) logged * 4 && mask < 16383) mask = mask * 2 + 1;
        memset(set, 0, sizeof(Instance*) * (mask + 1));
        for (int32_t i = 0; i < logged; ++i) {
            uint32_t h = (uint32_t) (((uintptr_t) hldDepthLog[i] >> 5) * 2654435761u) & mask;
            while (set[h] != nullptr && set[h] != hldDepthLog[i]) h = (h + 1) & mask;
            set[h] = hldDepthLog[i];
        }
        for (int32_t i = 0; i < count; ++i) {
            Drawable* d = &items[i];
            if (d->type != DRAWABLE_INSTANCE) { refreshDrawableDepths(runner, d, 1); continue; }
            uint32_t h = (uint32_t) (((uintptr_t) d->instance >> 5) * 2654435761u) & mask;
            while (set[h] != nullptr) {
                if (set[h] == d->instance) { d->depth = d->instance->depth; break; }
                h = (h + 1) & mask;
            }
        }
#ifdef HLD_CHECK_INCREMENTAL_DRAWABLES
        static unsigned refreshes, stale;
        for (int32_t i = 0; i < count; ++i)
            if (items[i].type == DRAWABLE_INSTANCE && memcmp(&items[i].depth, &items[i].instance->depth, sizeof(items[i].depth)) != 0) ++stale;
        if (++refreshes % 300 == 0) logInfo("HLD depth refresh check: %u selective refreshes, %u stale depths, logged=%d\n", refreshes, stale, logged);
#endif
    }
    hldDepthAll = false;
    arrsetlen(hldDepthLog, 0);
}

static int hldCompareU32(const void* a, const void* b) {
    const uint32_t x = *(const uint32_t*) a, y = *(const uint32_t*) b;
    return (x > y) - (x < y);
}

static inline bool hldDrawRemoved(uint32_t id, const uint32_t* ids, int32_t count) {
    return count > 0 && bsearch(&id, ids, (size_t) count, sizeof(uint32_t), hldCompareU32) != nullptr;
}

// compareDrawables, reading instance ids from the drawable (DRAWABLE_INSTANCE ids never change).
static inline DrawKey hldDrawKey(const Drawable* d) {
    if (d->type == DRAWABLE_INSTANCE) {
        DrawKey k = { d->depth, d->type, (int32_t) d->hldInstanceId, d->layerOrder, d->elementOrder };
        return k;
    }
    return drawableKey(d);
}

static bool hldIncrementalDrawables(Runner* runner) {
    Drawable* items = runner->cachedDrawables;
    int32_t count = (int32_t) arrlen(items);
    const int32_t removedCount = (int32_t) arrlen(hldDrawRemovedIds);
    if (removedCount > 1) qsort(hldDrawRemovedIds, (size_t) removedCount, sizeof(uint32_t), hldCompareU32);
    int32_t kept = 0;
    for (int32_t i = 0; i < count; ++i) {
        if (items[i].type == DRAWABLE_INSTANCE && hldDrawRemoved(items[i].hldInstanceId, hldDrawRemovedIds, removedCount)) continue;
        items[kept++] = items[i];
    }
    arrsetlen(runner->cachedDrawables, kept);
    for (int32_t i = 0; i < (int32_t) arrlen(hldDrawAdded); ++i) {
        if (hldDrawRemoved(hldDrawAddedIds[i], hldDrawRemovedIds, removedCount)) continue;  // created and destroyed already
        Instance* inst = hldDrawAdded[i];
        Drawable d;
        ZERO_STRUCT(d);
        d.type = DRAWABLE_INSTANCE;
        d.depth = inst->depth;
        d.instance = inst;
        d.hldInstanceId = inst->instanceId;
        refreshDrawableLayerOrder(runner, &d);
        arrput(runner->cachedDrawables, d);
    }
    arrsetlen(hldDrawAdded, 0);
    arrsetlen(hldDrawAddedIds, 0);
    arrsetlen(hldDrawRemovedIds, 0);
    items = runner->cachedDrawables;
    count = (int32_t) arrlen(items);
    hldRefreshDepths(runner, items, count);
    // Insertion sort: the list is the previous sorted order plus a few new entries and moved depths.
    for (int32_t i = 1; i < count; ++i) {
        const DrawKey key = hldDrawKey(&items[i]);
        DrawKey before = hldDrawKey(&items[i - 1]);
        if (compareDrawKeys(&before, &key) <= 0) continue;
        const Drawable moving = items[i];
        int32_t j = i - 1;
        do {
            items[j + 1] = items[j];
            --j;
            if (j < 0) break;
            before = hldDrawKey(&items[j]);
        } while (compareDrawKeys(&before, &key) > 0);
        items[j + 1] = moving;
    }
    ++hldDrawIncremental;
#ifdef HLD_CHECK_INCREMENTAL_DRAWABLES
    static unsigned checks, mismatches;
    if (runner->frameCount % 300 == 0) {  // the complete rebuild's list, sorted with the original comparator
        Drawable* full = nullptr;
        for (int32_t i = 0; i < (int32_t) arrlen(runner->instances); ++i) {
            Drawable d; ZERO_STRUCT(d);
            d.type = DRAWABLE_INSTANCE; d.depth = runner->instances[i]->depth; d.instance = runner->instances[i];
            d.hldInstanceId = runner->instances[i]->instanceId;
            refreshDrawableLayerOrder(runner, &d);
            arrput(full, d);
        }
        for (int32_t i = 0; i < count; ++i) if (items[i].type != DRAWABLE_INSTANCE) arrput(full, items[i]);
        qsort(full, (size_t) arrlen(full), sizeof(Drawable), compareDrawables);
        bool same = arrlen(full) == count;
        for (int32_t i = 0; same && i < count; ++i)
            same = full[i].type == items[i].type && (items[i].type != DRAWABLE_INSTANCE || full[i].instance == items[i].instance) &&
                   full[i].depth == items[i].depth;
        ++checks;
        if (!same) ++mismatches;
        logInfo("HLD incremental drawables check frame=%d count=%d full=%d same=%d (checks=%u mismatches=%u incremental=%u complete=%u)\n",
                runner->frameCount, count, (int) arrlen(full), (int) same, checks, mismatches, hldDrawIncremental, hldDrawComplete);
        arrfree(full);
    }
#endif
    return true;
}
'''


def enabled():
    return os.environ.get("HLDC_INCREMENTAL_DRAWABLES", "1") == "1"


_DIRTY = __import__("re").compile(r"((?:\w+->)*runner->drawableListStructureDirty = true)")
_SORT_DIRTY = __import__("re").compile(r"((?:\w+->)*runner->drawableListSortDirty = true)")


def with_incremental_drawables_runner(code):
    if os.environ.get("HLDC_DRAWABLE_CHECK") == "1":
        code = "#define HLD_CHECK_INCREMENTAL_DRAWABLES\n" + code
    # Draw keys read the instance id cached in the drawable (every instance drawable records it) instead of from the
    # instance, which is a cache miss per drawable in the sorted check after a depth refresh.
    code = replace_once(code, "        case DRAWABLE_INSTANCE: k.order = (int32_t) d->instance->instanceId;  break;\n",
                        "        case DRAWABLE_INSTANCE: k.order = (int32_t) d->hldInstanceId;  break;\n")
    # Every site that dirties the sort order refreshes every depth (the depth setter's logging is in vm_builtins.c).
    code = "extern _Bool hldDepthAll;\n" + _SORT_DIRTY.sub(r"hldDepthAll = true, \1", code)
    # Globals before the function holding the first use of the dirty flag.
    first = code.index("runner->drawableListStructureDirty = true")
    start = code.rindex("\n}\n", 0, first) + 3
    code = code[:start] + GLOBALS + code[start:]
    # Every structural change asks for a complete rebuild ...
    code = _DIRTY.sub(r"hldDrawFull = true, \1", code)
    # ... except instance creation and destruction, which are recorded.
    create = "    Runner_addInstanceToObjectLists(runner, inst);\n    hldDrawFull = true, runner->drawableListStructureDirty = true;\n"
    code = replace_once(code, create, "    Runner_addInstanceToObjectLists(runner, inst);\n    runner->drawableListStructureDirty = true;\n"
                        "    arrput(hldDrawAdded, inst);\n    arrput(hldDrawAddedIds, inst->instanceId);\n")
    destroy = ("            Instance_free(inst);\n            // Cached drawables hold raw Instance* that we just freed; force a rebuild before the next draw.\n"
               "            hldDrawFull = true, runner->drawableListStructureDirty = true;\n")
    code = replace_once(code, destroy, "            arrput(hldDrawRemovedIds, inst->instanceId);\n            Instance_free(inst);\n"
                        "            // Cached drawables hold raw Instance* that we just freed; force a rebuild before the next draw.\n"
                        "            runner->drawableListStructureDirty = true;\n")
    # The rebuild: incremental when only creations and destructions happened.
    anchor = "static void rebuildDrawableCacheIfDirty(Runner* runner) {\n    if (runner->drawableListStructureDirty) {\n"
    code = replace_once(code, anchor, INCREMENTAL + "\n" + anchor +
                        "        if (!hldDrawFull && runner->cachedDrawables != nullptr && hldIncrementalDrawables(runner)) {\n"
                        "            runner->drawableListStructureDirty = false;\n"
                        "            runner->drawableListSortDirty = false;\n"
                        "            return;\n"
                        "        }\n")
    # The complete rebuild records instance ids and starts a fresh change log.
    code = replace_once(code, "            d.type = DRAWABLE_INSTANCE;\n            d.depth = inst->depth;\n            d.instance = inst;\n",
                        "            d.type = DRAWABLE_INSTANCE;\n            d.depth = inst->depth;\n            d.instance = inst;\n"
                        "            d.hldInstanceId = inst->instanceId;\n")
    done = ("        runner->drawableListStructureDirty = false;\n        runner->drawableListSortDirty = false;\n        return;\n"
            "    }\n\n    if (runner->drawableListSortDirty) {")
    code = replace_once(code, "    if (runner->drawableListSortDirty) {\n        int32_t count = (int32_t) arrlen(runner->cachedDrawables);\n"
                        "        refreshDrawableDepths(runner, runner->cachedDrawables, count);\n",
                        "    if (runner->drawableListSortDirty) {\n        int32_t count = (int32_t) arrlen(runner->cachedDrawables);\n"
                        "        hldRefreshDepths(runner, runner->cachedDrawables, count);\n")
    code = replace_once(code, done, "        hldDrawFull = false;\n        arrsetlen(hldDrawAdded, 0);\n        arrsetlen(hldDrawAddedIds, 0);\n"
                        "        arrsetlen(hldDrawRemovedIds, 0);\n        ++hldDrawComplete;\n"
                        "        hldDepthAll = false;\n        arrsetlen(hldDepthLog, 0);\n" + done)
    return code


def with_incremental_drawables_builtins(code):
    code = _DIRTY.sub(r"hldDrawFull = true, \1", code)
    code = _SORT_DIRTY.sub(r"hldDepthAll = true, \1", code)
    # The GMS 1 depth setter logs the instance instead.
    code = replace_once(code, "                if (!isnan(newDepth) && newDepth != inst->depth) {\n                    inst->depth = newDepth;\n"
                        "                    hldDepthAll = true, runner->drawableListSortDirty = true;\n",
                        "                if (!isnan(newDepth) && newDepth != inst->depth) {\n                    inst->depth = newDepth;\n"
                        "                    hldNoteDepthChange(inst), runner->drawableListSortDirty = true;\n")
    return "extern _Bool hldDrawFull;\nextern _Bool hldDepthAll;\nvoid hldNoteDepthChange(void*);\n" + code
