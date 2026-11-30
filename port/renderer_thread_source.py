"""Run the Renderer's work on the graphics worker: a proxy Renderer records each vtable call for the worker.

Stage A (this file, HLDC_RENDER_THREAD=1, enabled at runtime by the marker ux0:data/hld-vm/renderer-thread): every
vtable entry of the real GL renderer gets a proxy. A call that returns nothing and whose arguments can be copied
(scalars, matrices, strings, small arrays, a tile) is recorded into a packed chunk; the worker (the existing
HldSwapWorker, through hldQueueVitaBatch) replays the chunk against the real renderer, whose GL calls then go straight
to VitaGL (GL-level recording is off while the proxy is active). Every other call (a return value, an out pointer, a
pointer that cannot be copied) first drains the worker and then runs on the main thread against the real renderer.

Main reads and writes the proxy's base fields (draw colour, alpha, font, alignment...). Before a recorded call the
proxy sends its base fields when they changed; after any call executes, the fields the renderer itself owns (matrices,
current shader, port size, blend factors, texture filter) are copied back to the proxy.

Stage A drains after every recorded call (marker renderer-thread-sync or HLDC_RENDER_THREAD_SYNC=1 default), so the
worker and main never run renderer code at the same time: it proves the marshalling with pixel captures. Stage B
removes the per-call drain.
"""

import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SCALAR_TYPES = {"int32_t", "uint32_t", "float", "bool", "uint8_t", "int16_t", "uint16_t", "double"}


def parse_vtable():
    text = (ROOT / "engine" / "src" / "renderer.h").read_text()
    start = text.index("typedef struct {", text.index("} VertexBuffer;"))
    end = text.index("} RendererVtable;", start)
    entries = []
    for line in text[start:end].splitlines():
        m = re.match(r"\s*([A-Za-z_][\w\s\*]*?)\s*\(\*\s*(\w+)\)\((.*)\);", line)
        if not m:
            continue
        ret, name, params = m.group(1).strip(), m.group(2), m.group(3).strip()
        plist = []
        if params and params != "void":
            for p in params.split(","):
                p = p.strip()
                pm = re.match(r"(.*?)(\w+)$", p)
                ptype, pname = pm.group(1).strip(), pm.group(2)
                plist.append((ptype, pname))
        entries.append((ret, name, plist))
    return entries


def classify(ret, name, params):
    """'record' (copyable, void), 'mirror' (answered from main's surface table) or 'sync'."""
    if name == "setRenderTarget":
        return "record"
    if name in ("surfaceExists", "getSurfaceWidth", "getSurfaceHeight"):
        return "mirror"
    if ret != "void" or name in ("init", "destroy", "drawVertexBuffer", "surfaceUploadPixels", "surfaceCopy"):
        return "sync"
    if not params or params[0][0].replace(" ", "") != "Renderer*":
        return "sync"
    for ptype, pname in params[1:]:
        t = ptype.replace(" ", "")
        if t in SCALAR_TYPES or t == "Matrix4f" or t in ("constMatrix4f*", "constchar*", "RoomTile*"):
            continue
        if t == "float*" and name == "shaderSetUniformFArray":
            continue
        return "sync"
    return "record"


def generate():
    entries = parse_vtable()
    out = [r'''
// ===[ Renderer on the graphics worker (renderer_thread_source.py) ]===
#include <psp2/kernel/threadmgr.h>
extern bool hldQueueVitaBatch(void (*submit)(void*), void* packet);
extern void hldWaitForSwap(void);
extern bool hldVitaBatchWorkerEnabled(void);
extern volatile bool hldVitaGraphicsRecording;
bool hldRendererProxyActive;
static bool hldRtSync = true;
static Renderer* hldRtReal;
static Renderer hldRtProxy;
static RendererVtable hldRtVtable;
static unsigned hldRtRecorded, hldRtChunkCount, hldRtSyncCalls, hldRtBaseSends;
static uint64_t hldRtWaitNanos, hldRtSubmitWaitNanos, hldRtEndWaitNanos, hldRtWorkerNanos;
static bool hldRtBusyMain;
static unsigned hldRtSyncByFn[128];
static int hldRtCurrentFn = -1;
static SceUID hldRtMainThread = -1;
// Main's stack range: "am I on main" without a kernel call (each proxy asks).
static uintptr_t hldRtMainStackLow, hldRtMainStackHigh;
static inline bool hldRtOffMain(void) {
    const uintptr_t sp = (uintptr_t) __builtin_frame_address(0);
    return sp < hldRtMainStackLow || sp >= hldRtMainStackHigh;
}
// Real renderer code running on main (a sync call, a chunk replayed on main) calls back into runner->renderer: pass through.
static int hldRtInReal;
// Main's copy of the surface table (exists/width/height), as the real glSurfaceExists/glGetSurfaceWidth answer.
enum { HLD_RT_SURFACES = 256 };
static uint32_t hldRtSurfCount;
static bool hldRtSurfLive[HLD_RT_SURFACES];
static int32_t hldRtSurfW[HLD_RT_SURFACES], hldRtSurfH[HLD_RT_SURFACES];
static void hldRtSurfRefresh(void) {
    GLRenderer* gl = (GLRenderer*) hldRtReal;
    hldRtSurfCount = gl->surfaceCount < HLD_RT_SURFACES ? gl->surfaceCount : HLD_RT_SURFACES;
    for (uint32_t i = 0; i < hldRtSurfCount; ++i) { hldRtSurfLive[i] = gl->surfaces[i] != 0; hldRtSurfW[i] = gl->surfaceWidth[i]; hldRtSurfH[i] = gl->surfaceHeight[i]; }
}
static inline bool hldRtSurfKnown(void) { return ((GLRenderer*) hldRtReal)->surfaceCount <= HLD_RT_SURFACES; }
static const char* hldRtNames[128];
uint64_t nowNanos(void);

// The base fields main sets, sent before a recorded call when they changed.
typedef struct {
    uint32_t drawColor; float drawAlpha; int32_t drawFont, drawHalign, drawValign, circlePrecision;
    int32_t cameraCurrent; float drawDepth; bool legacyTextureCoordinates; Matrix4f world;
} HldRtBase;
static HldRtBase hldRtSent;
static bool hldRtSentValid;
static inline HldRtBase hldRtBaseOf(const Renderer* r) {
    HldRtBase b; memset(&b, 0, sizeof(b));
    b.drawColor = r->drawColor; b.drawAlpha = r->drawAlpha; b.drawFont = r->drawFont; b.drawHalign = r->drawHalign;
    b.drawValign = r->drawValign; b.circlePrecision = r->circlePrecision; b.cameraCurrent = r->cameraCurrent;
    b.drawDepth = r->drawDepth; b.legacyTextureCoordinates = r->legacyTextureCoordinates;
    b.world = r->gmlMatrices[MATRIX_WORLD];
    return b;
}
static inline void hldRtApplyBase(Renderer* r, const HldRtBase* b) {
    r->drawColor = b->drawColor; r->drawAlpha = b->drawAlpha; r->drawFont = b->drawFont; r->drawHalign = b->drawHalign;
    r->drawValign = b->drawValign; r->circlePrecision = b->circlePrecision; r->cameraCurrent = b->cameraCurrent;
    r->drawDepth = b->drawDepth; r->legacyTextureCoordinates = b->legacyTextureCoordinates;
    r->gmlMatrices[MATRIX_WORLD] = b->world;
}
// Fields the renderer itself changes, copied back to the proxy after a call ran (worker idle).
static void hldRtSurfRefresh(void);
static void hldRtCopyBack(void) {
    Renderer* p = &hldRtProxy; const Renderer* r = hldRtReal;
    if (hldRtInReal > 0) --hldRtInReal;
    hldRtSurfRefresh();
    memcpy(p->gmlMatrices, r->gmlMatrices, sizeof(p->gmlMatrices));
    p->currentShader = r->currentShader; p->CPortX = r->CPortX; p->CPortY = r->CPortY; p->CPortW = r->CPortW; p->CPortH = r->CPortH;
    p->blendFactors = r->blendFactors; p->previousViewMatrix = r->previousViewMatrix; p->texFilter = r->texFilter;
    // Main owns the other base fields; what the worker holds now is what was last sent, the world matrix included.
    hldRtSent = hldRtBaseOf(r); hldRtSentValid = true;
}

enum { HLD_RT_CHUNK_BYTES = 16 * 1024 };
typedef struct { size_t bytes; unsigned char data[HLD_RT_CHUNK_BYTES]; } HldRtChunk;
static HldRtChunk hldRtChunks[2];
static HldRtChunk* hldRtRecording = &hldRtChunks[0];
static bool hldRtWorkerBusy;
enum { HLD_RT_BASE = 0xFFFF };
typedef struct { uint16_t fn; uint16_t size; } HldRtHeader;
''']
    # argument structs and executors
    cases = []
    for index, (ret, name, params) in enumerate(entries):
        if classify(ret, name, params) != "record":
            continue
        fields = []
        for ptype, pname in params[1:]:
            t = ptype.replace(" ", "")
            if t == "constMatrix4f*":
                fields.append(f"Matrix4f {pname}; bool {pname}Null;")
            elif t == "constchar*":
                fields.append(f"uint32_t {pname}Off;")
            elif t == "RoomTile*":
                fields.append(f"RoomTile {pname};")
            elif t == "float*":
                fields.append(f"uint32_t {pname}Off;")
            else:
                fields.append(f"{ptype} {pname};")
        out.append(f"typedef struct {{ {' '.join(fields) or 'int unused;'} }} HldRtArgs_{name};")
        call = []
        for ptype, pname in params[1:]:
            t = ptype.replace(" ", "")
            if t == "constMatrix4f*":
                call.append(f"a->{pname}Null ? NULL : &a->{pname}")
            elif t == "constchar*":
                call.append(f"(const char*) (payload + a->{pname}Off)")
            elif t == "RoomTile*":
                call.append(f"&a->{pname}")
            elif t == "float*":
                call.append(f"(float*) (payload + a->{pname}Off)")
            else:
                call.append(f"a->{pname}")
        cases.append(f"            case {index}: {{ HldRtArgs_{name}* a = (HldRtArgs_{name}*) payload; hldRtReal->vtable->{name}({', '.join(['hldRtReal'] + call)}); break; }}")
    out.append(r'''
static void hldRtExecute(void* data) {
    HldRtChunk* chunk = data;
    const uint64_t workerStart = nowNanos();
    const bool onMain = !hldRtOffMain();
    if (onMain) ++hldRtInReal;
    size_t at = 0;
    while (at < chunk->bytes) {
        HldRtHeader* h = (HldRtHeader*) (chunk->data + at);
        unsigned char* payload = chunk->data + at + sizeof(HldRtHeader);
        switch (h->fn) {
            case HLD_RT_BASE: hldRtApplyBase(hldRtReal, (const HldRtBase*) payload); break;
''' + "\n".join(cases) + r'''
            default: logError("HLD renderer thread: unknown command %u\n", (unsigned) h->fn); abort();
        }
        at += sizeof(HldRtHeader) + h->size;
    }
    chunk->bytes = 0;
    if (onMain) --hldRtInReal;
    else {
        const uint64_t spent = nowNanos() - workerStart;
        __atomic_add_fetch(&hldRtWorkerNanos, spent, __ATOMIC_RELAXED);
        if (spent > 20000000ull) logInfo("HLD renderer thread: long chunk on worker %.1f ms\n", spent / 1e6);
    }
}

// Wait until the worker has replayed everything recorded so far (main thread only).
static void hldRtDrain(void) {
    if (hldRtBusyMain) return;
    hldRtBusyMain = true;
    const uint64_t start = nowNanos();
    hldWaitForSwap(); hldRtWorkerBusy = false;
    if (hldRtRecording->bytes > 0) {
        HldRtChunk* chunk = hldRtRecording;
        if (hldQueueVitaBatch(hldRtExecute, chunk)) {
            hldWaitForSwap();
            ++hldRtChunkCount;
        } else {
            hldRtExecute(chunk);
        }
        chunk->bytes = 0;
    }
    const uint64_t waited = nowNanos() - start;
    hldRtWaitNanos += waited;
    if (waited > 20000000ull)
        logInfo("HLD renderer thread: long drain %.1f ms frame=%d call=%s\n", waited / 1e6, hldRtProxy.runner ? hldRtProxy.runner->frameCount : -1,
                hldRtCurrentFn >= 0 && hldRtCurrentFn < 128 && hldRtNames[hldRtCurrentFn] ? hldRtNames[hldRtCurrentFn] : "?");
    hldRtCurrentFn = -1;
    hldRtBusyMain = false;
}
// Hand the recorded chunk to the worker and keep recording into the other one (waits only if the worker still has one).
static void hldRtSubmit(void) {
    if (hldRtBusyMain || hldRtRecording->bytes == 0) return;
    const uint64_t start = nowNanos();
    hldWaitForSwap(); hldRtWorkerBusy = false;
    hldRtWaitNanos += nowNanos() - start;
    hldRtSubmitWaitNanos += nowNanos() - start;
    HldRtChunk* chunk = hldRtRecording;
    if (hldQueueVitaBatch(hldRtExecute, chunk)) {
        hldRtWorkerBusy = true;
        ++hldRtChunkCount;
        hldRtRecording = &hldRtChunks[chunk == &hldRtChunks[0] ? 1 : 0];
        hldRtRecording->bytes = 0;
    } else {
        hldRtBusyMain = true;
        hldRtExecute(chunk);
        hldRtBusyMain = false;
    }
}
// Make the proxy's renderer-owned fields current (a reader on main that needs the live projection).
void hldRendererThreadSyncState(void) {
    if (!hldRendererProxyActive || hldRtBusyMain) return;
    hldRtDrain();
    hldRtCopyBack();
}
volatile bool hldRendererInSwapReport;
void hldRendererThreadDrain(void) { if (hldRendererProxyActive && !hldRtBusyMain && !hldRendererInSwapReport) hldRtDrain(); }
bool hldRendererThreadPending(void) { return hldRendererProxyActive && !hldRtBusyMain && (hldRtWorkerBusy || hldRtRecording->bytes > 0); }
static HldRtChunk* volatile hldRtTail;
// Runs on the worker at the start of the present: the frame's last commands, then the swap.
void hldRendererThreadTail(void) {
    HldRtChunk* tail = __atomic_exchange_n(&hldRtTail, NULL, __ATOMIC_ACQ_REL);
    if (tail != NULL) hldRtExecute(tail);
}
void hldRendererThreadEndFrame(void) {
    if (!hldRendererProxyActive || hldRtBusyMain) return;
    const uint64_t start = nowNanos();
    hldWaitForSwap(); hldRtWorkerBusy = false;  // the previous chunk; the other one is free again
    if (hldRtRecording->bytes > 0) {
        if (hldVitaBatchWorkerEnabled()) {
            __atomic_store_n(&hldRtTail, hldRtRecording, __ATOMIC_RELEASE);
            hldRtRecording = &hldRtChunks[hldRtRecording == &hldRtChunks[0] ? 1 : 0];
            hldRtRecording->bytes = 0;
        } else {
            hldRtDrain();
        }
    }
    hldRtEndWaitNanos += nowNanos() - start;
}

static unsigned char* hldRtReserve(uint16_t fn, size_t size) {
    size = (size + 7) & ~(size_t) 7;
    if (sizeof(HldRtHeader) + size > HLD_RT_CHUNK_BYTES) return NULL;
    if (hldRtRecording->bytes + sizeof(HldRtHeader) + size > HLD_RT_CHUNK_BYTES) {
        if (hldRtSync) hldRtDrain(); else hldRtSubmit();
    }
    HldRtHeader* h = (HldRtHeader*) (hldRtRecording->data + hldRtRecording->bytes);
    h->fn = fn; h->size = (uint16_t) size;
    unsigned char* payload = hldRtRecording->data + hldRtRecording->bytes + sizeof(HldRtHeader);
    hldRtRecording->bytes += sizeof(HldRtHeader) + size;
    return payload;
}
static void hldRtSendBase(void) {
    const HldRtBase now = hldRtBaseOf(&hldRtProxy);
    if (hldRtSentValid && memcmp(&now, &hldRtSent, sizeof(now)) == 0) return;
    unsigned char* p = hldRtReserve(HLD_RT_BASE, sizeof(HldRtBase));
    memcpy(p, &now, sizeof(now));
    hldRtSent = now; hldRtSentValid = true; ++hldRtBaseSends;
}
static void hldRtAfterRecord(void) {
    ++hldRtRecorded;
    if (hldRtSync) { hldRtDrain(); hldRtCopyBack(); }
}
// A call that must run now: everything recorded runs first, then the call runs on main against the real renderer.
static void hldRtBeforeSync(void) {
    hldRtDrain();
    ++hldRtInReal;
    if (hldRtCurrentFn >= 0 && hldRtCurrentFn < 128) ++hldRtSyncByFn[hldRtCurrentFn];
    const HldRtBase now = hldRtBaseOf(&hldRtProxy);
    hldRtApplyBase(hldRtReal, &now);
    ++hldRtSyncCalls;
}
''')
    # proxies
    for index, (ret, name, params) in enumerate(entries):
        sig = ", ".join(f"{t} {n}" for t, n in params)
        args = ", ".join(["hldRtReal"] + [n for _, n in params[1:]])
        kind = classify(ret, name, params)
        direct = f"hldRtReal->vtable->{name}({args})"
        passthrough = (f"    if (hldRtInReal > 0 || hldRtOffMain()) {{ {'return ' if ret != 'void' else ''}{direct}; {'' if ret != 'void' else 'return; '}}}\n"
                       if params and params[0][0].replace(" ", "") == "Renderer*" else "")
        if kind == "mirror":
            sid = params[1][1]
            field = {"surfaceExists": f"hldRtSurfLive[{sid}]", "getSurfaceWidth": f"(float) hldRtSurfW[{sid}]",
                     "getSurfaceHeight": f"(float) hldRtSurfH[{sid}]"}[name]
            empty = "false" if name == "surfaceExists" else "0.0f"
            out.append(f"""static {ret} hldRtProxy_{name}({sig}) {{
    (void) renderer;
{passthrough}    if (!hldRtSurfKnown()) {{ hldRtCurrentFn = {index}; hldRtBeforeSync(); {ret} result = {direct}; hldRtCopyBack(); return result; }}
    if (0 > {sid} || (uint32_t) {sid} >= hldRtSurfCount || !hldRtSurfLive[{sid}]) return {empty};
    return {field};
}}""")
            continue
        if kind == "sync":
            if ret == "void":
                body = f"    hldRtBeforeSync();\n    hldRtReal->vtable->{name}({args});\n    hldRtCopyBack();"
            else:
                body = f"    hldRtBeforeSync();\n    {ret} result = hldRtReal->vtable->{name}({args});\n    hldRtCopyBack();\n    return result;"
            # shadersSupported has no Renderer parameter
            if not params or params[0][0].replace(" ", "") != "Renderer*":
                args0 = ", ".join(n for _, n in params)
                body = f"    return hldRtReal->vtable->{name}({args0});" if ret != "void" else f"    hldRtReal->vtable->{name}({args0});"
            out.append(f"static {ret} hldRtProxy_{name}({sig}) {{\n    (void) {params[0][1] if params else '0'};\n{passthrough}    hldRtCurrentFn = {index};\n{body}\n}}")
            continue
        extra, fill = [], []
        for ptype, pname in params[1:]:
            t = ptype.replace(" ", "")
            if t == "constMatrix4f*":
                fill.append(f"    a->{pname}Null = {pname} == NULL; if ({pname} != NULL) a->{pname} = *{pname};")
            elif t == "constchar*":
                extra.append(f"const size_t {pname}Len = {pname} != NULL ? strlen({pname}) + 1 : 1;")
                fill.append(f"    a->{pname}Off = (uint32_t) offset; if ({pname} != NULL) memcpy(payload + offset, {pname}, {pname}Len); else payload[offset] = 0; offset += {pname}Len;")
            elif t == "RoomTile*":
                fill.append(f"    a->{pname} = *{pname};")
            elif t == "float*":
                extra.append(f"const size_t {pname}Len = sizeof(float) * (size_t) count;")
                fill.append(f"    a->{pname}Off = (uint32_t) offset; memcpy(payload + offset, {pname}, {pname}Len); offset += {pname}Len;")
            else:
                fill.append(f"    a->{pname} = {pname};")
        lens = " + ".join([f"{p}Len" for t, p in params[1:] if t.replace(" ", "") in ("constchar*", "float*")]) or "0"
        mirror = []
        if name == "surfaceFree":
            mirror = ["    if (0 <= surfaceID && (uint32_t) surfaceID < hldRtSurfCount && surfaceID != hldRtProxy.runner->applicationSurfaceId) { hldRtSurfLive[surfaceID] = false; hldRtSurfW[surfaceID] = hldRtSurfH[surfaceID] = 0; }"]
        elif name == "surfaceResize":
            mirror = ["    if (0 <= surfaceID && (uint32_t) surfaceID < hldRtSurfCount && hldRtSurfLive[surfaceID]) { hldRtSurfW[surfaceID] = width; hldRtSurfH[surfaceID] = height; }"]
        elif name == "setRenderTarget":
            mirror = ["    { Runner* rn = hldRtProxy.runner; const int32_t vc = rn->viewsEnabled ? rn->viewCurrent : 0;",
                      "      hldRtProxy.cameraCurrent = rn->views[vc].cameraId; hldRtSent.cameraCurrent = hldRtProxy.cameraCurrent; }"]
        ret_line, early = [], []
        if ret != "void":
            ret_line = ["    return predicted;"]
            sid = params[1][1]
            early = [f"    const bool predicted = 0 <= {sid} && (uint32_t) {sid} < hldRtSurfCount && hldRtSurfLive[{sid}];"]
        fallback_ret = "return predicted;" if ret != "void" else "return;"
        body = "\n".join([
            f"    (void) {params[0][1]};",
            passthrough.rstrip("\n"),
            *(["    if (!hldRtSurfKnown()) { hldRtCurrentFn = %d; hldRtBeforeSync(); const bool r = hldRtReal->vtable->setRenderTarget(%s); hldRtCopyBack(); return r; }" % (index, args)] if name == "setRenderTarget" else []),
            *early,
            *[f"    {e}" for e in extra],
            "    hldRtSendBase();",
            f"    const size_t offset0 = (sizeof(HldRtArgs_{name}) + 7) & ~(size_t) 7;",
            f"    unsigned char* payload = hldRtReserve({index}, offset0 + {lens});",
            f"    if (payload == NULL) {{ hldRtBeforeSync(); hldRtReal->vtable->{name}({args}); hldRtCopyBack(); {fallback_ret} }}",
            f"    HldRtArgs_{name}* a = (HldRtArgs_{name}*) payload; size_t offset = offset0; (void) offset;",
            *fill,
            *mirror,
            *(["    hldRtProxy.currentShader = shaderIndex;"] if name == "gpuSetShader" else []),
            *(["    hldRtProxy.currentShader = -1;"] if name == "gpuResetShader" else []),
            *(["    hldRtProxy.texFilter = enable;"] if name == "gpuSetTexFilter" else []),
            "    hldRtAfterRecord();",
            *ret_line,
        ])
        out.append(f"static {ret} hldRtProxy_{name}({sig}) {{\n{body}\n}}")
    # install
    assigns = "\n".join(f"    hldRtVtable.{name} = real->vtable->{name} != NULL ? hldRtProxy_{name} : NULL; hldRtNames[{i}] = \"{name}\";" for i, (_, name, _) in enumerate(entries))
    out.append(r'''
static void hldRtInstallPredictions(Renderer* real);
Renderer* hldRendererProxyInstall(Runner* runner, Renderer* real) {
    // On by default in builds with HLDC_RENDER_THREAD; marker no-renderer-thread turns it off, renderer-thread-sync
    // replays every call before the next (the stage A check mode).
    FILE* off = fopen("ux0:data/hld-vm/no-renderer-thread", "r");
    if (off != NULL) { fclose(off); logInfo("HLD renderer thread: off (marker)\n"); return real; }
    FILE* sync = fopen("ux0:data/hld-vm/renderer-thread-sync", "r");
    hldRtSync = sync != NULL;
    if (sync != NULL) fclose(sync);
    hldRtReal = real;
    hldRtProxy = *real;
    hldRtMainThread = sceKernelGetThreadId();
    { SceKernelThreadInfo info = {.size = sizeof(info)};
      if (sceKernelGetThreadInfo(hldRtMainThread, &info) >= 0 && info.stack != NULL && info.stackSize > 0) {
          hldRtMainStackLow = (uintptr_t) info.stack; hldRtMainStackHigh = (uintptr_t) info.stack + (uintptr_t) info.stackSize;
      }
      const uintptr_t here = (uintptr_t) __builtin_frame_address(0);
      if (!(here >= hldRtMainStackLow && here < hldRtMainStackHigh)) {
          logError("HLD renderer thread: main stack range unknown (%p) - proxy not installed\n", (void*) here);
          return real;
      }
      logInfo("HLD renderer thread: main stack %p-%p\n", (void*) hldRtMainStackLow, (void*) hldRtMainStackHigh); }
    hldRtSurfRefresh();
''' + assigns + r'''
    hldRtInstallPredictions(real);
    hldRtProxy.vtable = &hldRtVtable;
    runner->renderer = &hldRtProxy;
    hldRendererProxyActive = true;
    hldVitaGraphicsRecording = false;
    logInfo("HLD renderer thread: proxy installed sync=%d\n", (int) hldRtSync);
    return &hldRtProxy;
}

void hldReportRendererThread(int frame) {
    if (!hldRendererProxyActive || frame <= 0 || frame % 90 != 0) return;
    logInfo("HLD renderer thread frame=%d recorded=%u chunks=%u sync_calls=%u base_sends=%u wait_ms=%.3f submit_wait_ms=%.3f end_wait_ms=%.3f worker_ms=%.3f\n", frame,
            hldRtRecorded, hldRtChunkCount, hldRtSyncCalls, hldRtBaseSends, hldRtWaitNanos / 90e6, hldRtSubmitWaitNanos / 90e6,
            hldRtEndWaitNanos / 90e6, hldRtWorkerNanos / 90e6);
    hldRtSubmitWaitNanos = hldRtEndWaitNanos = 0; __atomic_store_n(&hldRtWorkerNanos, 0, __ATOMIC_RELAXED);
    for (int rank = 0; rank < 8; ++rank) { int best = -1; unsigned most = 0;
        for (int i = 0; i < 128; ++i) if (hldRtSyncByFn[i] > most) { most = hldRtSyncByFn[i]; best = i; }
        if (best < 0) break;
        logInfo("HLD renderer thread sync %s %u\n", hldRtNames[best] ? hldRtNames[best] : "?", most); hldRtSyncByFn[best] = 0; }
    memset(hldRtSyncByFn, 0, sizeof(hldRtSyncByFn));
    hldRtRecorded = hldRtChunkCount = hldRtSyncCalls = hldRtBaseSends = 0; hldRtWaitNanos = 0;
}
''')
    out.append(PREDICTED)
    out.append(ENTRY_WRAPPERS)
    return "\n".join(out)


ENTRY_POINTS = (
    "int32_t hldStripSpriteCreate(Renderer* renderer, const char* path, bool smooth, int32_t xorig, int32_t yorig) {",
    "void hldVitaButtonIcons(Renderer* renderer) {",
    "void hldUnloadTexturePages(Renderer* renderer) {",
)

PREDICTED = r'''
// Answers main can give without the worker (the real functions' logic over main's surface mirror and learned page sizes).
static int32_t hldRtPageW[4096], hldRtPageH[4096];
static bool hldRtPageOf(uint32_t handle, int32_t* page) {
    DataWin* dw = hldRtReal->dataWin;
    const int32_t tpag = (int32_t) handle - 1;
    if (tpag < 0 || (uint32_t) tpag >= dw->tpag.count) return false;
    const int32_t id = dw->tpag.items[tpag].texturePageId;
    if (id < 0 || id >= 4096 || (uint32_t) id >= ((GLRenderer*) hldRtReal)->textureCount) return false;
    *page = id;
    return true;
}
static uint32_t hldRtPredict_spriteGetTexture(Renderer* renderer, int32_t tpagIndex) {
    int32_t page;
    if (hldRtInReal > 0 || hldRtOffMain() || !hldRtPageOf((uint32_t) tpagIndex + 1, &page))
        return hldRtProxy_spriteGetTexture(renderer, tpagIndex);
    return (uint32_t) (tpagIndex + 1);
}
static uint32_t hldRtPredict_surfaceGetTexture(Renderer* renderer, int32_t surfaceID) {
    if (hldRtInReal > 0 || hldRtOffMain() || !hldRtSurfKnown()) return hldRtProxy_surfaceGetTexture(renderer, surfaceID);
    if (surfaceID < 0 || (uint32_t) surfaceID >= hldRtSurfCount || !hldRtSurfLive[surfaceID]) return 0;
    return GL_SURFACE_TEXTURE_FLAG | (uint32_t) surfaceID;
}
static float hldRtTexel(Renderer* renderer, uint32_t handle, bool width) {
    if (hldRtInReal > 0 || hldRtOffMain())
        return width ? hldRtProxy_textureGetTexelWidth(renderer, handle) : hldRtProxy_textureGetTexelHeight(renderer, handle);
    if (handle == 0) return 1.0f;
    if (handle & GL_SURFACE_TEXTURE_FLAG) {
        const uint32_t sid = handle & ~GL_SURFACE_TEXTURE_FLAG;
        if (hldRtSurfKnown()) {
            if (sid >= hldRtSurfCount || !hldRtSurfLive[sid]) return 1.0f;
            const int32_t size = width ? hldRtSurfW[sid] : hldRtSurfH[sid];
            return 0 >= size ? 1.0f : 1.0f / (float) size;
        }
    } else {
        int32_t page;
        if (hldRtPageOf(handle, &page) && hldRtPageW[page] > 0) return 1.0f / (float) (width ? hldRtPageW[page] : hldRtPageH[page]);
        if (hldRtPageOf(handle, &page)) {
            const float r = width ? hldRtProxy_textureGetTexelWidth(renderer, handle) : hldRtProxy_textureGetTexelHeight(renderer, handle);
            GLRenderer* gl = (GLRenderer*) hldRtReal;  // the sync call loaded the page; its size is fixed for the data file
            if (gl->textureLoaded[page] && gl->textureWidths[page] > 0) { hldRtPageW[page] = gl->textureWidths[page]; hldRtPageH[page] = gl->textureHeights[page]; }
            return r;
        }
    }
    return width ? hldRtProxy_textureGetTexelWidth(renderer, handle) : hldRtProxy_textureGetTexelHeight(renderer, handle);
}
static float hldRtPredict_textureGetTexelWidth(Renderer* renderer, uint32_t handle) { return hldRtTexel(renderer, handle, true); }
static float hldRtPredict_textureGetTexelHeight(Renderer* renderer, uint32_t handle) { return hldRtTexel(renderer, handle, false); }
static int32_t hldRtPredict_ensureApplicationSurface(Renderer* renderer, int32_t width, int32_t height) {
    const int32_t id = hldRtProxy.runner->applicationSurfaceId;
    if (hldRtInReal > 0 || hldRtOffMain() || !hldRtSurfKnown() ||
        id < 0 || (uint32_t) id >= hldRtSurfCount || !hldRtSurfLive[id])
        return hldRtProxy_ensureApplicationSurface(renderer, width, height);
    if (hldRtSurfW[id] != width || hldRtSurfH[id] != height) hldRtVtable.surfaceResize(renderer, id, width, height);
    return id;
}
static void hldRtInstallPredictions(Renderer* real) {
    if (real->vtable->spriteGetTexture) hldRtVtable.spriteGetTexture = hldRtPredict_spriteGetTexture;
    if (real->vtable->surfaceGetTexture) hldRtVtable.surfaceGetTexture = hldRtPredict_surfaceGetTexture;
    if (real->vtable->textureGetTexelWidth) hldRtVtable.textureGetTexelWidth = hldRtPredict_textureGetTexelWidth;
    if (real->vtable->textureGetTexelHeight) hldRtVtable.textureGetTexelHeight = hldRtPredict_textureGetTexelHeight;
    if (real->vtable->ensureApplicationSurface && real->vtable->surfaceResize) hldRtVtable.ensureApplicationSurface = hldRtPredict_ensureApplicationSurface;
}
'''

ENTRY_WRAPPERS = r'''
int32_t hldStripSpriteCreateImpl(Renderer* renderer, const char* path, bool smooth, int32_t xorig, int32_t yorig);
void hldVitaButtonIconsImpl(Renderer* renderer);
void hldUnloadTexturePagesImpl(Renderer* renderer);
// Begin/end running real renderer code on main for a caller that holds the proxy.
static Renderer* hldRtEnterReal(Renderer* renderer) {
    if (!hldRendererProxyActive || renderer != &hldRtProxy) return NULL;
    hldRtNames[127] = "entry point (sprite_add strips / texture flush)"; hldRtCurrentFn = 127;
    hldRtDrain();
    const HldRtBase now = hldRtBaseOf(&hldRtProxy);
    hldRtApplyBase(hldRtReal, &now);
    ++hldRtInReal;
    return hldRtReal;
}
int32_t hldStripSpriteCreate(Renderer* renderer, const char* path, bool smooth, int32_t xorig, int32_t yorig) {
    Renderer* real = hldRtEnterReal(renderer);
    if (real == NULL) return hldStripSpriteCreateImpl(renderer, path, smooth, xorig, yorig);
    const int32_t result = hldStripSpriteCreateImpl(real, path, smooth, xorig, yorig);
    hldRtCopyBack();
    return result;
}
void hldVitaButtonIcons(Renderer* renderer) {
    static bool ran;  // the implementation does its work once (its own static flag); later calls return at once
    if (ran) return;
    ran = true;
    Renderer* real = hldRtEnterReal(renderer);
    if (real == NULL) { hldVitaButtonIconsImpl(renderer); return; }
    hldVitaButtonIconsImpl(real);
    hldRtCopyBack();
}
void hldUnloadTexturePages(Renderer* renderer) {
    Renderer* real = hldRtEnterReal(renderer);
    if (real == NULL) { hldUnloadTexturePagesImpl(renderer); return; }
    hldUnloadTexturePagesImpl(real);
    hldRtCopyBack();
}
'''


def enabled():
    return os.environ.get("HLDC_RENDER_THREAD", "0") == "1"


if __name__ == "__main__":
    for ret, name, params in parse_vtable():
        print(classify(ret, name, params), ret, name, [p for p in params])
