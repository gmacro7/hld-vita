"""Texture pages load strip by strip, as sprites on them are first drawn.

A texture page is a 2048x2048 atlas of hundreds of sprites. Drawing any one of them used to read and decode the whole
page from the memory card on the game's thread: 190 ms for page 12 when a fuel tank first exploded (for its fire
sprites), 700-1300 ms each for town's big pages on entering it. The pages are stored as strips of rows
(pagez/pNNN.hlz: a strip table, then each strip LZ4-compressed), so a strip can be read and decoded on its own.

Now a page's first use only allocates its texture and reads the strip table. Every draw through a texture page item
(sprites, backgrounds and tiles, fonts and glyphs) first makes sure the strips under that item's rows are loaded,
reading only those. A plain whole-page request (shader samplers via sprite_get_texture, the page preloaders) loads
whatever is still missing, so nothing ever samples an unloaded strip. The decoded rows are byte for byte what the
whole-page load produced.
"""

from runtime_verification_source import replace_once

LAZY = r'''
// ===[ Lazy page strips ]===
typedef struct {
    uint8_t* dst;
    uint32_t width, height, strips;
    HlzStrip strip[HLZ_MAX_STRIPS];
    uint32_t offset[HLZ_MAX_STRIPS];
    uint64_t loaded;
    bool filtered;   // "HLZ2": every strip filtered
} HldLazyPage;
static HldLazyPage* hldLazyPages[4096];
bool hldLazyRowsWanted;  // set by hldEnsureTextureRows around the page load it triggers
static unsigned hldLazyLoads, hldLazyStripReads;

void hldLazyForget(uint32_t page) {
    if (page >= 4096 || hldLazyPages[page] == NULL) return;
    free(hldLazyPages[page]);
    hldLazyPages[page] = NULL;
}

// The first use of a page with strips: texture allocated, strip table read, no pixels yet.
static bool hldLazyLoad(GLRenderer* gl, uint32_t pageId) {
    if (pageId >= 4096 || gl->textureFormat != GL_RGBA) return false;
    char path[64];
    snprintf(path, sizeof path, "ux0:data/hld-vm/pagez/p%03u.hlz", pageId);
    const SceUID file = sceIoOpen(path, SCE_O_RDONLY, 0);
    if (file < 0) return false;
    HldLazyPage* lazy = (HldLazyPage*) calloc(1, sizeof(HldLazyPage));
    uint32_t head[4];
    bool ok = lazy != NULL && hldStripRead(file, head, sizeof head) &&
              (memcmp(head, "HLZ1", 4) == 0 || memcmp(head, "HLZ2", 4) == 0 || memcmp(head, "HLZ3", 4) == 0) &&
              head[3] > 0 && head[3] <= HLZ_MAX_STRIPS && head[1] > 0 && head[2] > 0 && head[1] <= 4096 &&
              head[2] <= 4096 && (head[1] & 7) == 0;
    if (ok) ok = hldStripRead(file, lazy->strip, sizeof(HlzStrip) * head[3]);
    sceIoClose(file);
    if (ok) {
        lazy->width = head[1];
        lazy->height = head[2];
        lazy->strips = head[3];
        lazy->filtered = memcmp(head, "HLZ2", 4) == 0;
        const bool perStrip = memcmp(head, "HLZ3", 4) == 0;
        uint32_t at = 16 + (uint32_t) sizeof(HlzStrip) * head[3], rows = 0;
        for (uint32_t i = 0; ok && i < lazy->strips; ++i) {
            HlzStrip* strip = &lazy->strip[i];
            if (perStrip && (strip->rowCount & HLZ_FILTERED)) { strip->rowCount &= ~HLZ_FILTERED; strip->firstRow |= HLZ_FILTERED; }
            ok = (strip->firstRow & ~HLZ_FILTERED) == rows && strip->rowCount > 0 && strip->compressedBytes > 0;
            rows += strip->rowCount;
            lazy->offset[i] = at;
            at += strip->compressedBytes;
        }
        ok = ok && rows == lazy->height;
    }
    if (ok) {
        glBindTexture(GL_TEXTURE_2D, gl->glTextures[pageId]);
        glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, (GLsizei) lazy->width, (GLsizei) lazy->height, 0, GL_RGBA, GL_UNSIGNED_BYTE, NULL);
        lazy->dst = (uint8_t*) vglGetTexDataPointer(GL_TEXTURE_2D);
        ok = lazy->dst != NULL;
    }
    if (!ok) { free(lazy); return false; }
    hldLazyForget(pageId);
    hldLazyPages[pageId] = lazy;
    gl->textureWidths[pageId] = (int32_t) lazy->width;
    gl->textureHeights[pageId] = (int32_t) lazy->height;
    const bool pot = (lazy->width & (lazy->width - 1)) == 0 && (lazy->height & (lazy->height - 1)) == 0;
    GLCommon_applyTexFilter(gl->base.texFilter);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, pot ? GL_REPEAT : GL_CLAMP_TO_EDGE);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, pot ? GL_REPEAT : GL_CLAMP_TO_EDGE);
    ++hldLazyLoads;
    return true;
}

// Reads and decodes the strips of a lazily loaded page that cover rows [top, bottom).
static void hldLazyRows(GLRenderer* gl, uint32_t pageId, int32_t top, int32_t bottom) {
    if (pageId >= 4096 || hldLazyPages[pageId] == NULL || !gl->textureLoaded[pageId]) return;
    HldLazyPage* lazy = hldLazyPages[pageId];
    const uint64_t all = lazy->strips >= 64 ? ~0ull : ((1ull << lazy->strips) - 1);
    if (lazy->loaded == all) return;
    if (top < 0) top = 0;
    if (bottom > (int32_t) lazy->height) bottom = (int32_t) lazy->height;
    uint64_t wanted = 0;
    for (uint32_t i = 0; i < lazy->strips; ++i) {
        const int32_t first = (int32_t) (lazy->strip[i].firstRow & ~HLZ_FILTERED), last = first + (int32_t) lazy->strip[i].rowCount;
        if (first < bottom && last > top) wanted |= 1ull << i;
    }
    wanted &= ~lazy->loaded;
    if (wanted == 0) return;
    const uint64_t start = nowNanos();
    char path[64];
    snprintf(path, sizeof path, "ux0:data/hld-vm/pagez/p%03u.hlz", pageId);
    const SceUID file = sceIoOpen(path, SCE_O_RDONLY, 0);
    if (file < 0) return;
    const size_t rowBytes = (size_t) lazy->width * 4;
    unsigned read = 0;
    for (uint32_t i = 0; i < lazy->strips; ++i) {
        if (!(wanted & (1ull << i))) continue;
        const HlzStrip* strip = &lazy->strip[i];
        uint8_t* input = (uint8_t*) malloc(strip->compressedBytes);
        const uint32_t first = strip->firstRow & ~HLZ_FILTERED;
        bool ok = input != NULL && sceIoLseek(file, lazy->offset[i], SCE_SEEK_SET) == (SceOff) lazy->offset[i] &&
                  hldStripRead(file, input, strip->compressedBytes) &&
                  hlzDecompress(input, strip->compressedBytes, lazy->dst + (size_t) first * rowBytes, (size_t) strip->rowCount * rowBytes);
        if (ok && (lazy->filtered || (strip->firstRow & HLZ_FILTERED)))
            hlzUnfilter(lazy->dst + (size_t) first * rowBytes, strip->rowCount, rowBytes);
        free(input);
        if (!ok) {
            memset(lazy->dst + (size_t) first * rowBytes, 0, (size_t) strip->rowCount * rowBytes);  // transparent, never garbage
            logWarn("GL: page %u strip %u failed to load\n", pageId, i);
        }
        lazy->loaded |= 1ull << i;
        ++read;
    }
    sceIoClose(file);
    hldLazyStripReads += read;
    const double ms = (nowNanos() - start) * 1e-6;
    if (ms > 4.0 || hldLazyStripReads <= 24)
        logInfo("GL: page %u +%u strips (rows %d-%d) ms=%.1f frame=%d\n", pageId, read, top, bottom, ms,
                gl->base.runner != NULL ? gl->base.runner->frameCount : -1);
}

// A whole-page request (no rows known): load whatever is still missing.
void hldLazyComplete(GLRenderer* gl, uint32_t pageId) {
    if (pageId < 4096 && hldLazyPages[pageId] != NULL) hldLazyRows(gl, pageId, 0, (int32_t) hldLazyPages[pageId]->height);
}

// Draws through a texture page item: only the strips under its rows (plus a margin for filtering).
bool hldEnsureTextureRows(GLRenderer* gl, uint32_t pageId, int32_t y, int32_t height) {
    hldLazyRowsWanted = true;
    const bool ok = GLRenderer_ensureTextureLoaded(gl, pageId);
    hldLazyRowsWanted = false;
    if (ok) hldLazyRows(gl, pageId, y - 2, y + height + 2);
    return ok;
}
'''


def with_lazy_page_strips(code):
    assert "bool hldStripLoad(GLRenderer* gl, uint32_t pageId) {" in code, "needs the page strips (engine_speedups_source)"
    # Page loads: lazily when a draw asked for rows; every (re)load forgets an older lazy state of that page.
    code = replace_once(code, "bool hldStripLoad(GLRenderer* gl, uint32_t pageId) {\n",
                        "static bool hldLazyLoad(GLRenderer* gl, uint32_t pageId);\nextern bool hldLazyRowsWanted;\n"
                        "bool hldStripLoad(GLRenderer* gl, uint32_t pageId) {\n"
                        "    if (hldLazyRowsWanted && hldLazyLoad(gl, pageId)) {\n"
                        "        logInfo(\"GL: page %u ready for strips frame=%d\\n\", pageId, gl->base.runner != NULL ? gl->base.runner->frameCount : -1);\n"
                        "        return true;\n    }\n")
    code = replace_once(code, "static bool loadTexturePage(GLRenderer* gl, uint32_t pageId) {\n",
                        "void hldLazyForget(uint32_t page);\nstatic bool loadTexturePage(GLRenderer* gl, uint32_t pageId) {\n"
                        "    hldLazyForget(pageId);\n")
    code = replace_once(code, "bool GLRenderer_ensureTextureLoaded(GLRenderer* gl, uint32_t pageId) {\n",
                        "extern bool hldLazyRowsWanted; void hldLazyComplete(GLRenderer*, uint32_t);\n"
                        "bool GLRenderer_ensureTextureLoaded(GLRenderer* gl, uint32_t pageId) {\n"
                        "    if (gl->textureLoaded[pageId] && !hldLazyRowsWanted) hldLazyComplete(gl, pageId);\n")
    # A page the background decoder finished whole replaces any lazy state.
    code = replace_once(code, "    ++hldPagePrefetched;\n", "    ++hldPagePrefetched;\n    { void hldLazyForget(uint32_t); hldLazyForget(pageId); }\n")
    # Draws through texture page items ask for their rows.
    rows = "bool hldEnsureTextureRows(GLRenderer* gl, uint32_t pageId, int32_t y, int32_t height);\n"
    code = replace_once(code, "static bool resolveSpriteTexture(GLRenderer* gl, int32_t tpagIndex,", rows +
                        "static bool resolveSpriteTexture(GLRenderer* gl, int32_t tpagIndex,")
    code = replace_once(code, "    if (!GLRenderer_ensureTextureLoaded(gl, (uint32_t) pageId)) return false;\n    *outTpag = tpag;",
                        "    if (!hldEnsureTextureRows(gl, (uint32_t) pageId, tpag->sourceY, tpag->sourceHeight)) return false;\n    *outTpag = tpag;")
    code = replace_once(code, "    if (!GLRenderer_ensureTextureLoaded(gl, (uint32_t) pageId)) return;\n",
                        "    if (!hldEnsureTextureRows(gl, (uint32_t) pageId, tpag->sourceY, tpag->sourceHeight)) return;\n")
    code = replace_once(code, "        if (!GLRenderer_ensureTextureLoaded(gl, (uint32_t) pageId)) return false;\n\n        state->texId",
                        "        if (!hldEnsureTextureRows(gl, (uint32_t) pageId, state->fontTpag->sourceY, state->fontTpag->sourceHeight)) return false;\n\n        state->texId")
    code = replace_once(code, "        if (!GLRenderer_ensureTextureLoaded(gl, (uint32_t) pid)) return false;\n",
                        "        if (!hldEnsureTextureRows(gl, (uint32_t) pid, glyphTpag->sourceY, glyphTpag->sourceHeight)) return false;\n")
    return code + LAZY


def with_foreground_page_reads(code):
    """Texture page loads and layer sprite loads are reads the game waits for: background loaders give way to them
    (hldForegroundIO, effect_buffer_cache_source)."""
    loaded = "    bool loaded = loadTexturePage(gl, pageId);\n"
    code = replace_once(code, loaded, "    extern volatile int hldForegroundIO; __atomic_add_fetch(&hldForegroundIO, 1, __ATOMIC_ACQ_REL);\n"
                        + loaded + "    __atomic_sub_fetch(&hldForegroundIO, 1, __ATOMIC_ACQ_REL);\n")
    signature = "int32_t hldStripSpriteCreate(Renderer* renderer, const char* path, bool smooth, int32_t xorig, int32_t yorig) {"
    if signature in code:  # the first definition is the Vita one (the second is the non-Vita stub)
        at = code.index(signature)
        code = code[:at] + code[at:].replace(signature, "static int32_t hldStripSpriteCreateInner(Renderer* renderer, const char* path, bool smooth, int32_t xorig, int32_t yorig);\n"
                            + signature + "\n    extern volatile int hldForegroundIO; __atomic_add_fetch(&hldForegroundIO, 1, __ATOMIC_ACQ_REL);\n"
                            "    const int32_t created = hldStripSpriteCreateInner(renderer, path, smooth, xorig, yorig);\n"
                            "    __atomic_sub_fetch(&hldForegroundIO, 1, __ATOMIC_ACQ_REL);\n    return created;\n}\n"
                            "static int32_t hldStripSpriteCreateInner(Renderer* renderer, const char* path, bool smooth, int32_t xorig, int32_t yorig) {", 1)
    return code
