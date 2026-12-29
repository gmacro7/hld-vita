"""Texture pages from texturez.bin (tools/make_packed_textures.py): the pages of textures.bin as LZ4 strips.

A 2048x2048 BC3 page is 4 MB and reading it takes the card ~325 ms; the pages kept lossless are PNGs that textures.bin
serves through fread and a one-core PNG decoder (~1 s each). Town draws ten of these pages in its first frames. Packed,
most pages are 0.4-0.8 MB, and the strip decoder (engine_speedups_source) unpacks them on three cores.

The list of pages each room draws (page-learn.txt) decides which pages stay in memory at a room change. It never
worked, because entries were written with a literal backslash-n and read back line by line; old files still count.
(Reading a room's pages ahead during its start code was tried: the card is busy then, so the start took as much longer
as the first draw got shorter, and a music stream ran dry.)

The marker ux0:data/hld-vm/no-packed-pages keeps textures.bin in use. A page missing from texturez.bin, or any failure, takes the previous path."""

from runtime_verification_source import replace_once

STRIP_LOAD = "bool hldStripLoad(GLRenderer* gl, uint32_t pageId) {\n"

PACKED = r"""
// ===[ Packed texture pages (texturez.bin) ]===
extern int hldExternalPage; extern uint32_t hldExternalBytes;
enum { HLD_PACKED_PAGES = 1024 };
static struct { uint32_t offset, bytes; } hldPackedTable[HLD_PACKED_PAGES];
static uint32_t hldPackedCount;
static SceUID hldPackedFile = -1;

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

bool hldPackedLoad(GLRenderer* gl, uint32_t pageId) {
    if (gl->textureFormat != GL_RGBA || !hldPackedInit() || pageId >= hldPackedCount || !hldStripInit()) return false;
    const uint32_t bytes = hldPackedTable[pageId].bytes;
    if (bytes < 16) return false;
    const uint64_t start = nowNanos();
    uint8_t* record = (uint8_t*) malloc(bytes);
    uint32_t have = bytes < (256u << 10) ? bytes : 256u << 10;
    if (record == NULL || !hldPackedRead(pageId, record, 0, have)) { free(record); return false; }
    uint32_t head[4];
    memcpy(head, record, sizeof head);
    const bool blocks = memcmp(head, "HLB1", 4) == 0;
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
        if (blocks) pixels = (uint8_t*) malloc(size);
        else {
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
    if (blocks) {
        if (ok) glCompressedTexImage2D(GL_TEXTURE_2D, 0, GL_COMPRESSED_RGBA_S3TC_DXT5_EXT, (GLsizei) width, (GLsizei) height, 0, (GLsizei) size, pixels);
        free(pixels);
    }
    if (!ok) { logWarn("GL: packed page %u failed, using textures.bin\n", pageId); return false; }
    gl->textureWidths[pageId] = (int32_t) width;
    gl->textureHeights[pageId] = (int32_t) height;
    const bool pot = (width & (width - 1)) == 0 && (height & (height - 1)) == 0;
    GLCommon_applyTexFilter(gl->base.texFilter);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, pot ? GL_REPEAT : GL_CLAMP_TO_EDGE);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, pot ? GL_REPEAT : GL_CLAMP_TO_EDGE);
    hldExternalPage = (int) pageId;
    hldExternalBytes = size;
    logInfo("GL: packed page %u (%ux%u%s) ms=%.1f read_ms=%.1f frame=%d\n", pageId, width, height, blocks ? "" : " lossless",
            (nowNanos() - start) * 1e-6, (readDone - start) * 1e-6, gl->base.runner != NULL ? gl->base.runner->frameCount : -1);
    return true;
}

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
    code = code[:at] + PACKED.lstrip("\n") + code[at:]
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
    # A page not loaded yet this session counts with its real size, not 16 MB, when making room.
    code = replace_once(code, "            else need += hldPageBytesSeen[i] ? hldPageBytesSeen[i] : (size_t) 16 << 20;\n",
                        "            else { size_t packed = hldPageBytesSeen[i] ? hldPageBytesSeen[i] : hldPackedMemory(i); need += packed ? packed : (size_t) 16 << 20; }\n")
    return code
