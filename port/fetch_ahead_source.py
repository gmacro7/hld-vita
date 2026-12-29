"""The runner's per-object loops ask for the next objects' memory a little early.

Previous positions, animation, motion and event dispatch visit every object in the room every frame (East Lab: about
1,700). The objects lie all over the heap, so nearly every visit waited for memory. A prefetch changes no value and no
order. The marker ux0:data/hld-vm/no-fetch-ahead turns it off for a comparison. HLDC_FETCH_AHEAD=0 builds without it.
"""

import os

from runtime_verification_source import replace_once

HELPERS = r'''
// ===[ Fetching the next objects early (fetch_ahead_source.py) ]===
static inline bool hldFetchAhead(void) {
    static int on = -1;
    if (__builtin_expect(on < 0, 0)) {
        FILE* marker = fopen("ux0:data/hld-vm/no-fetch-ahead", "rb");
        on = marker == NULL;
        if (marker != NULL) fclose(marker);
    }
    return on != 0;
}

// The fields the per-frame passes read: the first two 32-byte lines of an instance.
static inline void hldFetchFields(Instance* const* list, int32_t index, int32_t count) {
    if (index >= count) return;
    const char* at = (const char*) list[index];
    __builtin_prefetch(at);
    __builtin_prefetch(at + 32);
}

// Before an event: the fields and the variables' address of the object after next, the variables of the next.
static inline void hldFetchEvent(Instance* const* list, int32_t index, int32_t count) {
    if (index + 2 < count) {
        hldFetchFields(list, index + 2, count);
        __builtin_prefetch(&list[index + 2]->selfVars);
    }
    if (index + 1 < count) {
        const char* entries = (const char*) list[index + 1]->selfVars.entries;
        __builtin_prefetch(entries);
        __builtin_prefetch(entries + 32);
        __builtin_prefetch(entries + 64);
    }
}

'''


def enabled():
    return os.environ.get("HLDC_FETCH_AHEAD", "1") == "1"


def with_fetch_ahead(code):
    anchor = "void Runner_executeEventForAll(Runner* runner, int32_t eventType, int32_t eventSubtype) {"
    code = replace_once(code, anchor, HELPERS + anchor)
    line = "            Instance* inst = scratch[i];\n"
    code = replace_once(code, "\n" + line, "\n            if (fetchAhead) hldFetchEvent(scratch, (int32_t) i, snapshotCount);\n" + line)
    line = "        int32_t snapshotCount = (int32_t) arrlen(scratch);\n"
    code = replace_once(code, line, line + "        const bool fetchAhead = hldFetchAhead();\n")
    for count, index in (("prevCount", "i"), ("animCount", "i"), ("motionCount", "mi")):
        head = f"    repeat({count}, {index}) {{\n        Instance* inst = runner->instances[{index}];\n"
        code = replace_once(code, head, f"    repeat({count}, {index}) {{\n"
                            f"        if (hldFetchAhead()) hldFetchFields(runner->instances, (int32_t) {index} + 6, {count});\n"
                            f"        Instance* inst = runner->instances[{index}];\n")
    return code
