"""Measurement only (HLDC_MEMTEST=1): does scattered memory cost more through the TLB than through the cache?

At startup, chases a pointer cycle of 2,000 nodes after flushing the caches: (A) packed into 64 pages,
(B) one node per page over 16 MB, (C) 16 nodes per page over 125 pages. Logs ns per hop.
"""

from runtime_verification_source import replace_once

HELPER = r'''
#include <stdlib.h>
#include <psp2/kernel/sysmem.h>
uint64_t nowNanos(void);
static char hldMemText[2048];
static size_t hldMemLen;
static double hldChase(void** start, int hops) {
    void** p = start;
    const uint64_t a = nowNanos();
    for (int i = 0; i < hops; ++i) p = (void**) *p;
    const uint64_t b = nowNanos();
    if (p == NULL) logInfo("never\n");
    return (double) (b - a) / hops;
}
static void hldFlush(volatile uint8_t* flush, size_t bytes) {
    uint32_t s = 0;
    for (size_t i = 0; i < bytes; i += 32) s += flush[i];
    if (s == 12345) logInfo("x\n");
}
static void hldMemTestRegion(const char* region, uint8_t* buf, size_t big) {
    enum { N = 2000 };
    static uint32_t order[N];
    static uintptr_t addr[N];
    static uint8_t flush[2u << 20];
    memset(buf, 0, big);
    memset(flush, 1, sizeof(flush));
    uint32_t seed = 12345;
    const char* names[3] = {"packed64pages", "onePerPage", "16perPage125pages"};
    for (int test = 0; test < 3; ++test) {
        for (int i = 0; i < N; ++i) {
            size_t off;
            if (test == 0) off = (size_t) (i % 64) * 4096 + (size_t) (i / 64) * 128;
            else if (test == 1) off = ((size_t) i * 3 * 4096 + (((size_t) i * 2654435761u) >> 7 & 127) * 32) % big;  // a page each, random line
            else off = (size_t) (i / 16) * 4096 * 7 % big + (size_t) (i % 16) * 256;
            addr[i] = (uintptr_t) (buf + off);
        }
        for (int i = 0; i < N; ++i) order[i] = (uint32_t) i;
        for (int i = N - 1; i > 0; --i) { seed = seed * 1103515245u + 12345u; const int j = (int) ((seed >> 8) % (uint32_t) (i + 1)); uint32_t t = order[i]; order[i] = order[j]; order[j] = t; }
        for (int i = 0; i < N; ++i) *(void**) addr[order[i]] = (void*) addr[order[(i + 1) % N]];
        double best = 1e9;
        for (int rep = 0; rep < 5; ++rep) {
            hldFlush(flush, sizeof(flush));
            const double ns = hldChase((void**) addr[order[0]], N);
            if (ns < best) best = ns;
        }
        const double warm = hldChase((void**) addr[order[0]], N);
        hldMemLen += snprintf(hldMemText + hldMemLen, sizeof(hldMemText) - hldMemLen,
                              "Vita memtest %s %s cold_ns=%.1f warm_ns=%.1f\n", region, names[test], best, warm);
    }
}
static void hldMemTest(void) {
    const size_t big = 16u << 20;
    uint8_t* heap = (uint8_t*) malloc(big);
    if (heap != NULL) { hldMemTestRegion("heap", heap, big); free(heap); }
    const int types[2] = {SCE_KERNEL_MEMBLOCK_TYPE_USER_MAIN_PHYCONT_RW, SCE_KERNEL_MEMBLOCK_TYPE_USER_RW};
    const char* typeNames[2] = {"phycont", "user_rw_block"};
    for (int t = 0; t < 2; ++t) {
        SceUID block = sceKernelAllocMemBlock("HldMemTest", types[t], big, NULL);
        if (block < 0) { hldMemLen += snprintf(hldMemText + hldMemLen, sizeof(hldMemText) - hldMemLen, "Vita memtest %s alloc failed 0x%08x\n", typeNames[t], (unsigned) block); continue; }
        void* base = NULL;
        sceKernelGetMemBlockBase(block, &base);
        hldMemTestRegion(typeNames[t], (uint8_t*) base, big);
        sceKernelFreeMemBlock(block);
    }
}
'''


def with_memtest(code):
    anchor = "int main(int argc, char* argv[]) {"
    code = replace_once(code, anchor, HELPER + "\n" + anchor)
    start = code.index(anchor) + len(anchor)
    code = code[:start] + "\n    hldMemTest();" + code[start:]
    battery = '    logInfo("Vita battery percent=%d charging=%d\\n", scePowerGetBatteryLifePercent(), (int) scePowerIsBatteryCharging());\n'
    return replace_once(code, battery, battery + '    logInfo("%s", hldMemText);\n')
