"""Texture pages from texturez.bin (tools/make_packed_textures.py): the pages of textures.bin as LZ4 strips.

A 2048x2048 BC3 page is 4 MB and reading it takes the card ~325 ms; the pages kept lossless are PNGs that textures.bin
serves through fread and a one-core PNG decoder (~1 s each). Town draws ten of these pages in its first frames. Packed,
most pages are 0.4-0.8 MB, and the strip decoder (engine_speedups_source) unpacks them on three cores.

The list of pages each room draws (page-learn.txt) decides which pages stay in memory at a room change. It never
worked, because entries were written with a literal backslash-n and read back line by line; old files still count.
The same list is read ahead: while the room's start code runs, a thread reads those pages' packed bytes in 64 KB pieces
and stops whenever the game waits for a read of its own. (Whole pages at a time made the start code's reads queue behind
them: the start got as much longer as the first draw got shorter, and a music stream ran dry.)

The marker ux0:data/hld-vm/no-packed-pages keeps textures.bin in use, no-page-ahead turns the reading ahead off. A page missing from texturez.bin, or any failure, takes the previous path."""

import os

from runtime_verification_source import replace_once

STRIP_LOAD = "bool hldStripLoad(GLRenderer* gl, uint32_t pageId) {\n"

PACKED = r"""
// ===[ Packed texture pages (texturez.bin) ]===
extern int hldExternalPage; extern uint32_t hldExternalBytes;
enum { HLD_PACKED_PAGES = 1024, HLD_AHEAD_BUDGET = 16 << 20, HLD_AHEAD_PIECE = 64 << 10 };
enum { HLD_AHEAD_IDLE, HLD_AHEAD_QUEUED, HLD_AHEAD_RUNNING, HLD_AHEAD_DONE };
static struct { uint32_t offset, bytes; } hldPackedTable[HLD_PACKED_PAGES];
static uint32_t hldPackedCount;
static SceUID hldPackedFile = -1;

static struct { int state; uint8_t* data; } hldAhead[HLD_PACKED_PAGES];
static uint32_t hldAheadQueue[HLD_PACKED_PAGES], hldAheadHead, hldAheadTail;
static SceUID hldAheadSema = -1;
static int hldAheadWanted = -1;  // the page the renderer is waiting for: read on without giving way
static unsigned hldAheadUsed, hldAheadWaited;

static bool hldPackedInit(void) {
    static int state;  // 0 untried, 1 ready, -1 off
    if (state != 0) return state > 0;
    state = -1;
    FILE* off = fopen("ux0:data/hld-vm/no-packed-pages", "rb");
    if (off != NULL) { fclose(off); return false; }
    hldPackedFile = sceIoOpen("ux0:data/hld-vm/texturez.bin", SCE_O_RDONLY, 0);
    uint32_t head[2];
    if (hldPackedFile < 0) return false;
    if (!hldStripRead(hldPackedFile, head, sizeof head) || memcmp(head, "HLZB", 4) != 0 || head[1] == 0 ||
        head[1] > HLD_PACKED_PAGES || !hldStripRead(hldPackedFile, hldPackedTable, head[1] * 8)) {
        sceIoClose(hldPackedFile);
        hldPackedFile = -1;
        logWarn("GL: texturez.bin is not usable\n");
        return false;
    }
    hldPackedCount = head[1];
    state = 1;
    logInfo("GL: packed texture pages on, %u pages\n", hldPackedCount);
    return true;
}

static bool hldPackedRead(uint32_t page, uint8_t* to, uint32_t from, uint32_t bytes) {
    while (bytes > 0) {
        const int got = sceIoPread(hldPackedFile, to, bytes, (SceOff) hldPackedTable[page].offset + from);
        if (got <= 0) return false;
        to += got; from += (uint32_t) got; bytes -= (uint32_t) got;
    }
    return true;
}

// Reads queued pages in small pieces, giving way to every read the game waits for.
static int hldAheadWorker(SceSize argSize, void* argp) {
    (void) argSize; (void) argp;
    extern volatile int hldForegroundIO;
    for (;;) {
        sceKernelWaitSema(hldAheadSema, 1, NULL);
        const uint32_t index = hldAheadHead;
        if (index == __atomic_load_n(&hldAheadTail, __ATOMIC_ACQUIRE)) continue;
        const uint32_t page = hldAheadQueue[index % HLD_PACKED_PAGES];
        __atomic_store_n(&hldAheadHead, index + 1, __ATOMIC_RELEASE);
        int expected = HLD_AHEAD_QUEUED;
        if (!__atomic_compare_exchange_n(&hldAhead[page].state, &expected, HLD_AHEAD_RUNNING, false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) continue;
        const uint32_t bytes = hldPackedTable[page].bytes;
        uint8_t* data = (uint8_t*) malloc(bytes);
        for (uint32_t at = 0; data != NULL && at < bytes; at += HLD_AHEAD_PIECE) {
            while (__atomic_load_n(&hldForegroundIO, __ATOMIC_ACQUIRE) > 0 &&
                   __atomic_load_n(&hldAheadWanted, __ATOMIC_ACQUIRE) != (int) page) sceKernelDelayThread(500);
            if (!hldPackedRead(page, data + at, at, bytes - at < HLD_AHEAD_PIECE ? bytes - at : HLD_AHEAD_PIECE)) { free(data); data = NULL; }
        }
        hldAhead[page].data = data;
        __atomic_store_n(&hldAhead[page].state, data != NULL ? HLD_AHEAD_DONE : HLD_AHEAD_IDLE, __ATOMIC_RELEASE);
    }
    return 0;
}

// The page's record if it was read ahead (the caller frees it), waiting for a read that is under way.
static uint8_t* hldAheadTake(uint32_t page) {
    int expected = HLD_AHEAD_QUEUED;
    if (__atomic_compare_exchange_n(&hldAhead[page].state, &expected, HLD_AHEAD_IDLE, false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) return NULL;
    if (expected == HLD_AHEAD_IDLE) return NULL;
    if (expected == HLD_AHEAD_RUNNING) {
        ++hldAheadWaited;
        __atomic_store_n(&hldAheadWanted, (int) page, __ATOMIC_RELEASE);
        while (__atomic_load_n(&hldAhead[page].state, __ATOMIC_ACQUIRE) == HLD_AHEAD_RUNNING) sceKernelDelayThread(200);
        __atomic_store_n(&hldAheadWanted, -1, __ATOMIC_RELEASE);
        if (__atomic_load_n(&hldAhead[page].state, __ATOMIC_ACQUIRE) != HLD_AHEAD_DONE) return NULL;
    }
    uint8_t* data = hldAhead[page].data;
    hldAhead[page].data = NULL;
    __atomic_store_n(&hldAhead[page].state, HLD_AHEAD_IDLE, __ATOMIC_RELEASE);
    ++hldAheadUsed;
    return data;
}

// At a room change, before the room's start code: what the last room did not use is released, then the pages the new
// room drew before are queued.
static void hldAheadRoom(GLRenderer* gl, int32_t room) {
    static int off = -1;
    if (off < 0) {
        FILE* marker = fopen("ux0:data/hld-vm/no-page-ahead", "rb");
        off = marker != NULL;
        if (marker != NULL) fclose(marker);
    }
    if (off || !hldPackedInit()) return;
    if (hldAheadSema < 0) {
        hldAheadSema = sceKernelCreateSema("HldPageAhead", 0, 0, HLD_PACKED_PAGES, NULL);
        const SceUID thread = sceKernelCreateThread("HldPageAhead", hldAheadWorker, 170, 0x4000, 0,
                                                    SCE_KERNEL_CPU_MASK_USER_1 | SCE_KERNEL_CPU_MASK_USER_2, NULL);
        if (hldAheadSema < 0 || thread < 0 || sceKernelStartThread(thread, 0, NULL) < 0) { off = 1; return; }
    }
    unsigned unused = 0, queued = 0;
    for (uint32_t page = 0; page < hldPackedCount; ++page) {
        const unsigned used = hldAheadUsed;
        if (__atomic_load_n(&hldAhead[page].state, __ATOMIC_ACQUIRE) == HLD_AHEAD_IDLE) continue;
        free(hldAheadTake(page));
        hldAheadUsed = used;
        ++unused;
    }
    if (hldAheadUsed || unused) logInfo("GL: pages read ahead used=%u waited=%u unused=%u\n", hldAheadUsed, hldAheadWaited, unused);
    hldAheadUsed = hldAheadWaited = 0;
    if (room < 0 || hldPageKnown == NULL || (uint32_t) room >= hldPageRooms) return;
    uint32_t total = 0;
    for (uint32_t page = 0; page < hldPackedCount && page < hldPageCount && page < gl->textureCount; ++page) {
        const uint32_t bytes = hldPackedTable[page].bytes;
        if (!hldPageKnown[(size_t) room * hldPageCount + page] || gl->textureLoaded[page] || bytes == 0 || total + bytes > HLD_AHEAD_BUDGET) continue;
        total += bytes;
        __atomic_store_n(&hldAhead[page].state, HLD_AHEAD_QUEUED, __ATOMIC_RELEASE);
        hldAheadQueue[hldAheadTail % HLD_PACKED_PAGES] = page;
        __atomic_store_n(&hldAheadTail, hldAheadTail + 1, __ATOMIC_RELEASE);
        sceKernelSignalSema(hldAheadSema, 1);
        ++queued;
    }
    if (queued) logInfo("GL: reading %u pages ahead (%.1f MB)\n", queued, total / 1048576.0);
}

#ifdef HLD_CHECK_PACKED
static void hldPackedCheck(uint32_t page, const uint8_t* pixels, uint32_t width, uint32_t height, uint32_t size);
#endif
bool hldPackedLoad(GLRenderer* gl, uint32_t pageId) {
    if (gl->textureFormat != GL_RGBA || !hldPackedInit() || pageId >= hldPackedCount || !hldStripInit()) return false;
    const uint32_t bytes = hldPackedTable[pageId].bytes;
    if (bytes < 16) return false;
    const uint64_t start = nowNanos();
    uint8_t* record = hldAheadTake(pageId);
    const bool ahead = record != NULL;
    uint32_t have = ahead || bytes < (256u << 10) ? bytes : 256u << 10;
    if (!ahead) {
        record = (uint8_t*) malloc(bytes);
        if (record == NULL || !hldPackedRead(pageId, record, 0, have)) { free(record); return false; }
    }
    uint32_t head[4];
    memcpy(head, record, sizeof head);
    const bool blocks = memcmp(head, "HLB2", 4) == 0;
    const uint32_t width = head[1], rowTotal = head[2], strips = head[3], table = 16 + 12 * strips;
    bool ok = (blocks || memcmp(head, "HLZ3", 4) == 0) && strips > 0 && strips <= HLZ_MAX_STRIPS && width > 0 && width <= 4096 &&
              (width & 7) == 0 && rowTotal > 0 && rowTotal <= 4096 && table <= have;
    uint32_t end[HLZ_MAX_STRIPS], rows = 0, at = table;
    size_t largest = 0;
    if (ok) memcpy(hldStripJob.strip, record + 16, sizeof(HlzStrip) * strips);
    for (uint32_t i = 0; ok && i < strips; ++i) {
        HlzStrip* strip = &hldStripJob.strip[i];
        if (strip->rowCount & HLZ_FILTERED) { strip->rowCount &= ~HLZ_FILTERED; strip->firstRow |= HLZ_FILTERED; }
        ok = (strip->firstRow & ~HLZ_FILTERED) == rows && strip->rowCount > 0 && strip->rowCount <= rowTotal &&
             strip->compressedBytes > 0 && strip->compressedBytes <= bytes - at;
        rows += strip->rowCount;
        hldStripJob.src[i] = record + at;
        at += strip->compressedBytes;
        end[i] = at;
        if ((size_t) strip->rowCount * width * 4 > largest) largest = (size_t) strip->rowCount * width * 4;
    }
    ok = ok && rows == rowTotal && at == bytes;
    if (ok && largest > hldStripJob.scratchBytes) {
        for (int i = 0; i < 3; ++i) { free(hldStripJob.scratch[i]); hldStripJob.scratch[i] = (uint8_t*) malloc(largest); ok = ok && hldStripJob.scratch[i] != NULL; }
        hldStripJob.scratchBytes = ok ? largest : 0;
    }
    const uint32_t height = blocks ? rowTotal * 4 : rowTotal, size = width * 4 * rowTotal;
    uint8_t* pixels = NULL;
    if (ok) {
        glBindTexture(GL_TEXTURE_2D, gl->glTextures[pageId]);
        if (blocks) {
            // As the pre-swizzled path of vita_textures.c: a small texture whose storage is then replaced.
            glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, 8, 8, 0, GL_RGBA, GL_UNSIGNED_BYTE, NULL);
            pixels = (uint8_t*) vglForceAlloc(size);
        } else {
            glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, (GLsizei) width, (GLsizei) height, 0, GL_RGBA, GL_UNSIGNED_BYTE, NULL);
            pixels = (uint8_t*) vglGetTexDataPointer(GL_TEXTURE_2D);
        }
    }
    if (pixels == NULL) { free(record); return false; }
    hldStripJob.dst = pixels;
    hldStripJob.rowBytes = width * 4;
    hldStripJob.dstStride = width * 4;
    hldStripJob.mask = NULL;
    hldStripJob.filtered = false;
    hldStripJob.strips = strips;
    hldStripJob.ready = hldStripJob.next = hldStripJob.done = hldStripJob.failed = 0;
    bool read = true;
    for (uint32_t published = 0; published < strips;) {
        while (read && have < end[published]) {
            const uint32_t want = bytes - have < (512u << 10) ? bytes - have : 512u << 10;
            read = hldPackedRead(pageId, record + have, have, want);
            have += want;
        }
        uint32_t next = published;
        if (read) while (next < strips && end[next] <= have) ++next;
        else {
            // The helpers still have to pass every strip: the unread ones become strips that fail to unpack.
            for (; next < strips; ++next) hldStripJob.strip[next].compressedBytes = 0;
        }
        published = next;
        __atomic_store_n(&hldStripJob.ready, (int) published, __ATOMIC_RELEASE);
        if (hldStripHelpers > 0) sceKernelSignalSema(hldStripReady, hldStripHelpers);
        else hldStripWork(2, false);
    }
    const uint64_t readDone = nowNanos();
    hldStripWork(2, false);
    sceKernelWaitSema(hldStripFinished, 1, NULL);
    free(record);
    ok = read && !hldStripJob.failed;
    if (blocks && ok) {
        SceGxmTexture* texture = vglGetGxmTexture(GL_TEXTURE_2D);
        vglFree(vglGetTexDataPointer(GL_TEXTURE_2D));
        sceGxmTextureInitSwizzledArbitrary(texture, pixels, SCE_GXM_TEXTURE_FORMAT_UBC3_ABGR, width, height, 0);
        vglOverloadTexDataPointer(GL_TEXTURE_2D, pixels);
    } else if (blocks) vglFree(pixels);
    if (!ok) { logWarn("GL: packed page %u failed, using textures.bin\n", pageId); return false; }
    gl->textureWidths[pageId] = (int32_t) width;
    gl->textureHeights[pageId] = (int32_t) height;
    const bool pot = (width & (width - 1)) == 0 && (height & (height - 1)) == 0;
    GLCommon_applyTexFilter(gl->base.texFilter);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, pot ? GL_REPEAT : GL_CLAMP_TO_EDGE);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, pot ? GL_REPEAT : GL_CLAMP_TO_EDGE);
    hldExternalPage = (int) pageId;
    hldExternalBytes = size;
#ifdef HLD_CHECK_PACKED
    if (blocks) hldPackedCheck(pageId, pixels, width, height, size);
#endif
    logInfo("GL: packed page %u (%ux%u%s) ms=%.1f read_ms=%.1f ahead=%d frame=%d\n", pageId, width, height, blocks ? "" : " lossless",
            (nowNanos() - start) * 1e-6, (readDone - start) * 1e-6, (int) ahead, gl->base.runner != NULL ? gl->base.runner->frameCount : -1);
    return true;
}

#ifdef HLD_CHECK_PACKED
// The same page uploaded in row order by vitaGL, which arranges it with the GPU, must give the same bytes.
static void hldPackedCheck(uint32_t page, const uint8_t* pixels, uint32_t width, uint32_t height, uint32_t size) {
    static unsigned checked, different;
    GLint previous = 0;
    glGetIntegerv(GL_TEXTURE_BINDING_2D, &previous);
    FILE* bundle = fopen("ux0:data/hld-vm/textures.bin", "rb");
    uint32_t bytes = 0, skip = 0;
    bool ok = bundle != NULL && fread(&skip, 4, 1, bundle) == 1;
    for (uint32_t i = 0; ok && i <= page; ++i) {
        ok = fread(&bytes, 4, 1, bundle) == 1;
        if (ok && i < page) ok = fseek(bundle, (long) bytes, SEEK_CUR) == 0;
    }
    uint8_t* rows = (uint8_t*) malloc(size);
    ok = ok && rows != NULL && bytes == size + 52 && fseek(bundle, 52, SEEK_CUR) == 0 && fread(rows, 1, size, bundle) == size;
    if (bundle != NULL) fclose(bundle);
    GLuint name;
    glGenTextures(1, &name);
    glBindTexture(GL_TEXTURE_2D, name);
    if (ok) glCompressedTexImage2D(GL_TEXTURE_2D, 0, GL_COMPRESSED_RGBA_S3TC_DXT5_EXT, (GLsizei) width, (GLsizei) height, 0, (GLsizei) size, rows);
    sceGxmTransferFinish();
    const bool same = ok && memcmp(vglGetTexDataPointer(GL_TEXTURE_2D), pixels, size) == 0;
    ++checked; different += !same;
    logInfo("HLD packed check page=%u %ux%u read=%d same=%d checked=%u different=%u\n", page, width, height, (int) ok, (int) same, checked, different);
    glBindTexture(GL_TEXTURE_2D, (GLuint) previous);
    glDeleteTextures(1, &name);
    free(rows);
}
#endif

// The texture memory a page will take, or 0 when it is not packed.
static size_t hldPackedMemory(uint32_t page) {
    if (!hldPackedInit() || page >= hldPackedCount || hldPackedTable[page].bytes < 16) return 0;
    static uint32_t known[HLD_PACKED_PAGES];
    if (known[page] == 0) {
        uint32_t head[4];
        if (!hldPackedRead(page, (uint8_t*) head, 0, sizeof head) || head[1] > 4096 || head[2] > 4096) return 0;
        known[page] = head[1] * head[2] * 4;
    }
    return known[page];
}

"""


def with_packed_pages(code):
    at = code.index(STRIP_LOAD)  # the first definition is the Vita one
    check = "#define HLD_CHECK_PACKED\n" if os.environ.get("HLDC_CHECK_PACKED") == "1" else ""
    code = code[:at] + check + PACKED.lstrip("\n") + code[at:]
    # Strips are usable with texturez.bin alone.
    code = replace_once(code, '    FILE* probe = fopen("ux0:data/hld-vm/pagez/p000.hlz", "rb");\n',
                        '    FILE* probe = fopen("ux0:data/hld-vm/pagez/p000.hlz", "rb");\n'
                        '    if (probe == NULL) probe = fopen("ux0:data/hld-vm/texturez.bin", "rb");\n')
    load = "static bool loadTexturePage(GLRenderer* gl, uint32_t pageId) {\n"
    code = replace_once(code, load, "#if defined(PLATFORM_VITA)\nbool hldPackedLoad(GLRenderer* gl, uint32_t pageId);\n#endif\n" + load
                        + "#if defined(PLATFORM_VITA)\n    if (hldPackedLoad(gl, pageId)) return true;\n#endif\n")
    # The learned page list: written with real line ends, and read whole so that older files count too.
    code = replace_once(code, '            fprintf(out, "%s %u\\\\n", gl->base.dataWin->room.rooms',
                        '            fprintf(out, "%s %u\\n", gl->base.dataWin->room.rooms')
    start = code.index('    char line[160];\n    while (learned != NULL && fgets(line, sizeof(line), learned) != NULL) {')
    end = code.index("    if (learned != NULL) fclose(learned);\n    hldPageUseSaved = hldPageUseCount;", start)
    code = code[:start] + r"""    long length = learned != NULL && fseek(learned, 0, SEEK_END) == 0 ? ftell(learned) : 0;
    char* text = length > 0 && length < (4 << 20) && fseek(learned, 0, SEEK_SET) == 0 ? (char*) malloc((size_t) length + 1) : NULL;
    if (text != NULL) {
        length = (long) fread(text, 1, (size_t) length, learned);
        text[length] = '\0';
        for (long i = 0; i + 1 < length; ++i)  // older builds separated entries with a literal backslash-n
            if (text[i] == '\\' && text[i + 1] == 'n') text[i] = text[i + 1] = ' ';
        char* save = NULL;
        for (char* name = strtok_r(text, " \t\r\n", &save); name != NULL; name = strtok_r(NULL, " \t\r\n", &save)) {
            char* number = strtok_r(NULL, " \t\r\n", &save);
            if (number == NULL) break;
            const uint32_t page = (uint32_t) strtoul(number, NULL, 10);
            for (uint32_t r = 0; page < hldPageCount && r < hldPageRooms; ++r)
                if (strcmp(dw->room.rooms[r].name, name) == 0) { hldPageRemember((int32_t) r, page); break; }
        }
        free(text);
    }
""" + code[end:]
    # Reading ahead starts where the room's pages are looked at (its texture flush).
    code = replace_once(code, "    if (getenv(\"HLD_NO_PAGE_PREFETCH\") == NULL) hldPagePrefetchRoom(gl);\n",
                        "    if (getenv(\"HLD_NO_PAGE_PREFETCH\") == NULL) hldPagePrefetchRoom(gl);\n"
                        "#if PLATFORM_VITA\n    hldAheadRoom(gl, gl->base.runner != NULL ? gl->base.runner->currentRoomIndex : -1);\n#endif\n")
    # A page not loaded yet this session counts with its real size, not 16 MB, when making room.
    code = replace_once(code, "            else need += hldPageBytesSeen[i] ? hldPageBytesSeen[i] : (size_t) 16 << 20;\n",
                        "            else { size_t packed = hldPageBytesSeen[i] ? hldPageBytesSeen[i] : hldPackedMemory(i); need += packed ? packed : (size_t) 16 << 20; }\n")
    return code
