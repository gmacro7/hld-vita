"""The game's cinematics (intro, mid-game, ending) on the Vita's hardware video decoder.

On PC the game plays cttVideoPlayer/*.webm through a Windows-only extension (fnvideoPlayerOpen/Draw/Stop, called by
the scripts cttVideoStart/Draw/Stop). The port had no such functions, so the calls returned nothing and the game went
on as if each video had already finished. scripts/prepare_game.py converts the videos to H.264 + AAC
(work/vita/video/*.mp4, uploaded to ux0:data/hld-vm/video/) and this module implements the extension functions on
SceAvPlayer:

- fnvideoPlayerOpen starts the player (the file name's stem picks video/<stem>.mp4; a missing file ends at once, so
  the game carries on exactly as before).
- fnvideoPlayerDraw returns -4001 once the video has ended (the scripts then stop it), else 0: the audio is played
  here on its own output port rather than through the game's audio queue, and global.video_playing is set while a
  frame is on screen (the game blocks pausing on it, as on PC).
- fnvideoPlayerStop (end, or the skip button) stops it.

The picture is drawn on the graphics thread just before each swap, full screen at 960x544 over the game's black
frame: the decoder's NV12 frames are given to the GPU as they are (no copy or conversion). Frame memory is released
a few frames after the player closes, once the GPU can no longer be reading it.
"""

import os

from runtime_verification_source import replace_once

BUILTINS = r'''
// ===[ Cinematics: the cttVideoPlayer extension on SceAvPlayer (video_player_source.py) ]===
extern void hldVideoOpen(const char* path);
extern int hldVideoState(void);
extern void hldVideoStop(void);

static int32_t hldVideoGlobalVar(VMContext* ctx, const char* name) {
    for (uint32_t i = 0; i < ctx->dataWin->vari.variableCount; ++i) {
        const Variable* v = &ctx->dataWin->vari.variables[i];
        if (v->instanceType == INSTANCE_GLOBAL && v->varID >= 0 && strcmp(v->name, name) == 0) return v->varID;
    }
    return -1;
}

// The test hook (HLD Test builds) sets the globals cttVideoStart would.
void hldVideoSetGlobal(VMContext* ctx, const char* name, GMLReal value) {
    const int32_t id = hldVideoGlobalVar(ctx, name);
    if (id >= 0 && ctx->globalScopeInstance != nullptr) Instance_setSelfVar(ctx->globalScopeInstance, id, RValue_makeReal(value));
}

static RValue builtin_fnvideoPlayerOpen(MAYBE_UNUSED VMContext* ctx, RValue* args, int32_t argCount) {
    hldVideoOpen(argCount >= 3 && args[2].type == RVALUE_STRING ? args[2].string : "");
    return RValue_makeReal(0);
}

static RValue builtin_fnvideoPlayerDraw(VMContext* ctx, MAYBE_UNUSED RValue* args, MAYBE_UNUSED int32_t argCount) {
    const int state = hldVideoState();
    if (state == 2) return RValue_makeReal(-4001);
    if (state == 1 && ctx->globalScopeInstance != nullptr) {
        static int32_t playing = -2;
        if (playing == -2) playing = hldVideoGlobalVar(ctx, "video_playing");
        if (playing >= 0) Instance_setSelfVar(ctx->globalScopeInstance, playing, RValue_makeReal(1));
    }
    return RValue_makeReal(0);
}

static RValue builtin_fnvideoPlayerStop(MAYBE_UNUSED VMContext* ctx, MAYBE_UNUSED RValue* args, MAYBE_UNUSED int32_t argCount) {
    hldVideoStop();
    return RValue_makeReal(0);
}

static RValue builtin_fnvideoPlayerNothing(MAYBE_UNUSED VMContext* ctx, MAYBE_UNUSED RValue* args, MAYBE_UNUSED int32_t argCount) {
    return RValue_makeReal(0);
}
'''

REGISTER = '''
    VM_registerBuiltin(ctx, "fnvideoPlayerOpen", builtin_fnvideoPlayerOpen);
    VM_registerBuiltin(ctx, "fnvideoPlayerDraw", builtin_fnvideoPlayerDraw);
    VM_registerBuiltin(ctx, "fnvideoPlayerStop", builtin_fnvideoPlayerStop);
    VM_registerBuiltin(ctx, "fnvideoPlayerConfig", builtin_fnvideoPlayerNothing);
    VM_registerBuiltin(ctx, "fnvideoPlayerSetPaused", builtin_fnvideoPlayerNothing);
    VM_registerBuiltin(ctx, "window_device", builtin_fnvideoPlayerNothing);
    VM_registerBuiltin(ctx, "window_handle", builtin_fnvideoPlayerNothing);'''

PLATFORM = r'''
// ===[ Cinematics on SceAvPlayer (video_player_source.py) ]===
#include <psp2/avplayer.h>
#include <psp2/audioout.h>
#include <psp2/sysmodule.h>
#include <psp2/kernel/sysmem.h>
#include <psp2/gxm.h>
#include <psp2/kernel/processmgr.h>
#include <malloc.h>
#include <string.h>

static SceAvPlayerHandle hldVideoPlayer;
static bool hldVideoOpened;          // hldVideoPlayer is valid (the handle is an address: it can look negative)
static int hldVideoActive;          // a player is open (main writes; graphics thread reads)
static int hldVideoShown;           // the graphics thread has a frame on screen
static int hldVideoEnded;
static int hldVideoAudioStop;
static SceUID hldVideoAudioThread = -1;
static int hldVideoAudioPort = -1;
static bool hldVideoModule;
static SceUInt64 hldVideoOpenedAt;     // the decoder is not active for a moment after opening
static GLuint hldVideoTexture;
static bool hldVideoHasFrame;       // graphics thread only
static unsigned hldVideoAudioFrames, hldVideoVideoFrames, hldVideoPolls, hldVideoAudioErrors;
static uint64_t hldVideoAudioTime, hldVideoVideoTime;
static int hldVideoAudioGrain;

// Frame buffers: 0 free slot, 1 in use by the decoder, 2 released (freed by the graphics thread 3 frames later).
#define HLD_VIDEO_FRAMES 24
static struct { int state; void* frame; void* base; SceUID block; uint32_t releasedAt; } hldVideoFrames[HLD_VIDEO_FRAMES];

static volatile int hldVideoWhere[3];   // diagnostics: what the main, graphics and audio threads are doing
static unsigned hldVideoAllocs, hldVideoAllocFails, hldVideoFrees;
static uint64_t hldVideoAllocBytes;

static void* hldVideoAlloc(void* arg, uint32_t alignment, uint32_t size) {
    (void)arg;
    void* p = memalign(alignment < 16 ? 16 : alignment, size);
    if (p == NULL) {
        ++hldVideoAllocFails;
        logError("HLD video: out of memory for %u bytes (align %u)\n", (unsigned)size, (unsigned)alignment);
    } else {
        ++hldVideoAllocs;
        hldVideoAllocBytes += size;
    }
    return p;
}

static void hldVideoDealloc(void* arg, void* pointer) {
    (void)arg;
    free(pointer);
}

static void* hldVideoAllocFrame(void* arg, uint32_t alignment, uint32_t size) {
    (void)arg;
    int slot = -1;
    for (int i = 0; i < HLD_VIDEO_FRAMES && slot < 0; ++i)
        if (__atomic_load_n(&hldVideoFrames[i].state, __ATOMIC_ACQUIRE) == 0) slot = i;
    if (slot < 0) return NULL;
    if (alignment < 1024) alignment = 1024;
    // The decoder needs its own physically contiguous block (main.c leaves 18 MB of it with the system); CDRAM next.
    uint32_t blockSize = (size + 0xFFFFF) & ~0xFFFFFu;
    void* base = NULL;
    const char* kind = "phycont block";
    SceUID block = sceKernelAllocMemBlock("HldVideoFrame", SCE_KERNEL_MEMBLOCK_TYPE_USER_MAIN_PHYCONT_NC_RW, blockSize, NULL);
    if (block < 0) {
        kind = "cdram block";
        blockSize = (size + 0x3FFFF) & ~0x3FFFFu;
        block = sceKernelAllocMemBlock("HldVideoFrame", SCE_KERNEL_MEMBLOCK_TYPE_USER_CDRAM_RW, blockSize, NULL);
    }
    if (block >= 0) {
        sceKernelGetMemBlockBase(block, &base);
        if (sceGxmMapMemory(base, blockSize, SCE_GXM_MEMORY_ATTRIB_READ | SCE_GXM_MEMORY_ATTRIB_WRITE) < 0) {
            sceKernelFreeMemBlock(block);
            block = -1;
            base = NULL;
        }
    }
    void* frame = base;
    if (base == NULL) {  // vitaGL's pools are already mapped for the GPU
        kind = "vitaGL pool";
        base = vglAlloc(size + alignment, VGL_MEM_VRAM);
        if (base == NULL) base = vglAlloc(size + alignment, VGL_MEM_RAM);
        if (base == NULL) {
            logError("HLD video: no memory for a %u byte frame\n", (unsigned)size);
            return NULL;
        }
        frame = (void*)(((uintptr_t)base + alignment - 1) & ~(uintptr_t)(alignment - 1));
    }
    logInfo("HLD video: frame buffer %u bytes align %u in %s\n", (unsigned)size, (unsigned)alignment, kind);
    hldVideoFrames[slot].frame = frame;
    hldVideoFrames[slot].base = base;
    hldVideoFrames[slot].block = block;
    __atomic_store_n(&hldVideoFrames[slot].state, 1, __ATOMIC_RELEASE);
    return frame;
}

static void hldVideoFreeFrame(void* arg, void* frame) {
    (void)arg;
    ++hldVideoFrees;
    for (int i = 0; i < HLD_VIDEO_FRAMES; ++i) {
        if (__atomic_load_n(&hldVideoFrames[i].state, __ATOMIC_ACQUIRE) == 1 && hldVideoFrames[i].frame == frame) {
            hldVideoFrames[i].releasedAt = vglGetFrameNumber();
            __atomic_store_n(&hldVideoFrames[i].state, 2, __ATOMIC_RELEASE);
            return;
        }
    }
}

static int hldVideoAudioMain(SceSize size, void* arg) {
    (void)size;
    (void)arg;
    int grain = 1024, rate = 48000, mode = SCE_AUDIO_OUT_MODE_STEREO;
    while (!__atomic_load_n(&hldVideoAudioStop, __ATOMIC_ACQUIRE)) {
        SceAvPlayerFrameInfo audio;
        hldVideoWhere[2] = 1;
        const SceBool gotAudio = sceAvPlayerGetAudioData(hldVideoPlayer, &audio);
        hldVideoWhere[2] = 0;
        if (!gotAudio || audio.pData == NULL) {
            sceKernelDelayThread(2000);
            continue;
        }
        const int channels = audio.details.audio.channelCount == 1 ? 1 : 2;
        const int samples = (int)(audio.details.audio.size / (2u * channels));
        const int frameMode = channels == 1 ? SCE_AUDIO_OUT_MODE_MONO : SCE_AUDIO_OUT_MODE_STEREO;
        if (samples <= 0) continue;
        if (samples != grain || (int)audio.details.audio.sampleRate != rate || frameMode != mode) {
            grain = samples;
            rate = (int)audio.details.audio.sampleRate;
            mode = frameMode;
            sceAudioOutSetConfig(hldVideoAudioPort, grain, rate, mode);
        }
        // The player hands out audio ahead of its clock; holding each frame until it is due (less the ~40 ms the
        // output queue adds) keeps the sound on the picture instead of 0.1-0.2 s ahead of it.
        // At the end (or a stall) the clock stops short of the last frame: give up after 100 ms of a still clock.
        uint64_t clock = sceAvPlayerCurrentTime(hldVideoPlayer);
        int stillClock = 0;
        while (!__atomic_load_n(&hldVideoAudioStop, __ATOMIC_ACQUIRE) && audio.timeStamp > clock + 40 && stillClock < 50) {
            sceKernelDelayThread(2000);
            const uint64_t now = sceAvPlayerCurrentTime(hldVideoPlayer);
            stillClock = now == clock ? stillClock + 1 : 0;
            clock = now;
        }
        hldVideoWhere[2] = 2;
        if (sceAudioOutOutput(hldVideoAudioPort, audio.pData) < 0) ++hldVideoAudioErrors;
        hldVideoWhere[2] = 0;
        ++hldVideoAudioFrames;
        hldVideoAudioTime = audio.timeStamp;
        hldVideoAudioGrain = grain;
    }
    sceAudioOutOutput(hldVideoAudioPort, NULL);
    return 0;
}

static SceUID hldVideoWatchdog = -1;
static int hldVideoWatchdogStop;

static int hldVideoWatchdogMain(SceSize size, void* arg) {
    (void)size;
    (void)arg;
    int lastFrame = -1, still = 0;
    while (!__atomic_load_n(&hldVideoWatchdogStop, __ATOMIC_ACQUIRE)) {
        sceKernelDelayThread(500000);
        const int frame = activeRunner != NULL ? activeRunner->frameCount : -1;
        still = frame == lastFrame ? still + 1 : 0;
        lastFrame = frame;
        if (still == 6 || still == 40) {  // written with sceIo: the shared log's lock may be what is stuck
            char line[256];
            const int n = snprintf(line, sizeof line, "stalled at frame %d: main=%d graphics=%d audio=%d polls=%u "
                                   "video_ms=%llu audio_ms=%llu allocs=%u fails=%u\n", frame, hldVideoWhere[0],
                                   hldVideoWhere[1], hldVideoWhere[2], hldVideoPolls, (unsigned long long)hldVideoVideoTime,
                                   (unsigned long long)hldVideoAudioTime, hldVideoAllocs, hldVideoAllocFails);
            SceUID fd = sceIoOpen("ux0:data/hld-vm/video-watchdog.txt", SCE_O_WRONLY | SCE_O_CREAT | SCE_O_APPEND, 0666);
            if (fd >= 0) {
                sceIoWrite(fd, line, n);
                sceIoClose(fd);
            }
        }
    }
    return 0;
}

void hldVideoStop(void) {
    if (!hldVideoOpened) return;
    const SceUInt64 stopStart = sceKernelGetProcessTimeWide();
    hldWaitForSwap();  // the graphics thread is idle until this frame's next submission
    __atomic_store_n(&hldVideoActive, 0, __ATOMIC_RELEASE);
    if (hldVideoAudioThread >= 0) {
        __atomic_store_n(&hldVideoAudioStop, 1, __ATOMIC_RELEASE);
        sceKernelWaitThreadEnd(hldVideoAudioThread, NULL, NULL);
        sceKernelDeleteThread(hldVideoAudioThread);
        hldVideoAudioThread = -1;
    }
    if (hldVideoWatchdog >= 0) {
        __atomic_store_n(&hldVideoWatchdogStop, 1, __ATOMIC_RELEASE);
        sceKernelWaitThreadEnd(hldVideoWatchdog, NULL, NULL);
        sceKernelDeleteThread(hldVideoWatchdog);
        hldVideoWatchdog = -1;
    }
    if (hldVideoAudioPort >= 0) sceAudioOutReleasePort(hldVideoAudioPort);
    hldVideoAudioPort = -1;
    sceAvPlayerStop(hldVideoPlayer);
    sceAvPlayerClose(hldVideoPlayer);
    hldVideoOpened = false;
    hldVideoHasFrame = false;
    __atomic_store_n(&hldVideoShown, 0, __ATOMIC_RELEASE);
    logInfo("HLD video: stopped in %.1f ms\n", (sceKernelGetProcessTimeWide() - stopStart) / 1000.0);
}

void hldVideoOpen(const char* path) {
    hldVideoStop();
    hldVideoEnded = 0;
    const char* slash = strrchr(path, '/');
    const char* stem = slash != NULL ? slash + 1 : path;
    char name[96];
    snprintf(name, sizeof name, "%s", stem);
    char* dot = strrchr(name, '.');
    if (dot != NULL) *dot = 0;
    char file[160];
    snprintf(file, sizeof file, "ux0:data/hld-vm/video/%s.mp4", name);
    SceIoStat stat;
    if (sceIoGetstat(file, &stat) < 0) {
        logInfo("HLD video: %s not found, skipped\n", file);
        hldVideoEnded = 1;
        return;
    }
    if (!hldVideoModule) {
        int loaded = sceSysmoduleLoadModule(SCE_SYSMODULE_AVPLAYER);
        if (loaded < 0) {
            logError("HLD video: AvPlayer module failed %08x\n", (unsigned)loaded);
            hldVideoEnded = 1;
            return;
        }
        hldVideoModule = true;
    }
    SceAvPlayerInitData init;
    memset(&init, 0, sizeof init);
    init.memoryReplacement.allocate = hldVideoAlloc;
    init.memoryReplacement.deallocate = hldVideoDealloc;
    init.memoryReplacement.allocateTexture = hldVideoAllocFrame;
    init.memoryReplacement.deallocateTexture = hldVideoFreeFrame;
    init.basePriority = 0xA0;
    init.numOutputVideoFrameBuffers = 2;
    init.autoStart = SCE_TRUE;
    hldVideoPlayer = sceAvPlayerInit(&init);
    if (hldVideoPlayer == 0 || ((uint32_t)hldVideoPlayer & 0xFF000000u) == 0x80000000u) {  // SCE error codes
        logError("HLD video: AvPlayer init failed %08x\n", (unsigned)hldVideoPlayer);
        hldVideoEnded = 1;
        return;
    }
    hldVideoOpened = true;
    hldVideoAudioFrames = hldVideoVideoFrames = hldVideoPolls = hldVideoAudioErrors = 0;
    hldVideoAudioTime = hldVideoVideoTime = 0;
    hldVideoOpenedAt = sceKernelGetProcessTimeWide();
    int added = sceAvPlayerAddSource(hldVideoPlayer, file);
    if (added < 0) {
        logError("HLD video: %s could not be opened %08x\n", file, (unsigned)added);
        sceAvPlayerClose(hldVideoPlayer);
        hldVideoOpened = false;
        hldVideoEnded = 1;
        return;
    }
    hldVideoAudioPort = sceAudioOutOpenPort(SCE_AUDIO_OUT_PORT_TYPE_BGM, 1024, 48000, SCE_AUDIO_OUT_MODE_STEREO);
    if (hldVideoAudioPort < 0)
        hldVideoAudioPort = sceAudioOutOpenPort(SCE_AUDIO_OUT_PORT_TYPE_MAIN, 1024, 48000, SCE_AUDIO_OUT_MODE_STEREO);
    if (hldVideoAudioPort >= 0) {
        int volume[2] = {SCE_AUDIO_VOLUME_0DB, SCE_AUDIO_VOLUME_0DB};
        sceAudioOutSetVolume(hldVideoAudioPort, SCE_AUDIO_VOLUME_FLAG_L_CH | SCE_AUDIO_VOLUME_FLAG_R_CH, volume);
        hldVideoAudioStop = 0;
        hldVideoAudioThread = sceKernelCreateThread("HldVideoAudio", hldVideoAudioMain, 0x40, 0x4000, 0, 0, NULL);
        if (hldVideoAudioThread >= 0 && sceKernelStartThread(hldVideoAudioThread, 0, NULL) < 0) {
            sceKernelDeleteThread(hldVideoAudioThread);
            hldVideoAudioThread = -1;
        }
    } else {
        logError("HLD video: no audio port %08x\n", (unsigned)hldVideoAudioPort);
    }
    hldVideoWatchdogStop = 0;
    hldVideoWatchdog = sceKernelCreateThread("HldVideoWatch", hldVideoWatchdogMain, 0x40, 0x2000, 0, 0, NULL);
    if (hldVideoWatchdog >= 0 && sceKernelStartThread(hldVideoWatchdog, 0, NULL) < 0) {
        sceKernelDeleteThread(hldVideoWatchdog);
        hldVideoWatchdog = -1;
    }
    __atomic_store_n(&hldVideoActive, 1, __ATOMIC_RELEASE);
    logInfo("HLD video: playing %s (audio port %d)\n", file, hldVideoAudioPort);
}

void hldVideoJump(int ms) {
    if (!hldVideoOpened) return;
    int result = sceAvPlayerJumpToTime(hldVideoPlayer, (uint64_t)ms);
    logInfo("HLD video: jump to %d ms result=%08x\n", ms, (unsigned)result);
}

int hldVideoState(void) {
    if (hldVideoEnded || !hldVideoOpened) return 2;
    // Nobody presses a button during a cinematic: keep the Vita from dimming, turning the screen off and suspending
    // (the game stalled on its display wait ~2.5 minutes after the last input).
    sceKernelPowerTick(SCE_KERNEL_POWER_TICK_DEFAULT);
    const bool shown = __atomic_load_n(&hldVideoShown, __ATOMIC_ACQUIRE) != 0;
    hldVideoWhere[0] = 1;
    const SceBool active = sceAvPlayerIsActive(hldVideoPlayer);
    hldVideoWhere[0] = 0;
    // The player can stay "active" on its last frame; a clock that has not moved for 1.5 s after frames were shown
    // also means the video is over.
    static uint64_t lastClock;
    static SceUInt64 clockMovedAt;
    const SceUInt64 nowUs = sceKernelGetProcessTimeWide();
    const uint64_t clock = sceAvPlayerCurrentTime(hldVideoPlayer);
    if (clock != lastClock || !shown) {
        lastClock = clock;
        clockMovedAt = nowUs;
    }
    const bool stopped = shown && nowUs - clockMovedAt > 1500000;
    if (((shown || nowUs - hldVideoOpenedAt > 5000000) && !active) || stopped) {
        logInfo("HLD video: finished (shown=%d active=%d clock_ms=%llu)\n", (int)shown, (int)active,
                (unsigned long long)clock);
        hldVideoEnded = 1;
        return 2;
    }
    return __atomic_load_n(&hldVideoShown, __ATOMIC_ACQUIRE) ? 1 : 0;
}

static void hldVideoReleaseFrames(void) {
    const uint32_t now = vglGetFrameNumber();
    for (int i = 0; i < HLD_VIDEO_FRAMES; ++i) {
        if (__atomic_load_n(&hldVideoFrames[i].state, __ATOMIC_ACQUIRE) != 2 || now - hldVideoFrames[i].releasedAt < 3) continue;
        if (hldVideoFrames[i].block >= 0) {
            sceGxmUnmapMemory(hldVideoFrames[i].base);
            sceKernelFreeMemBlock(hldVideoFrames[i].block);
        } else {
            vglFree(hldVideoFrames[i].base);
        }
        hldVideoFrames[i].frame = hldVideoFrames[i].base = NULL;
        __atomic_store_n(&hldVideoFrames[i].state, 0, __ATOMIC_RELEASE);
    }
}

// Graphics thread, just before each swap: the current video frame over the whole screen.
void hldVideoSwapHook(void) {
    static bool pending;
    if (pending || hldVideoActive) {
        pending = false;
        for (int i = 0; i < HLD_VIDEO_FRAMES; ++i) if (__atomic_load_n(&hldVideoFrames[i].state, __ATOMIC_ACQUIRE) == 2) pending = true;
        if (pending) hldVideoReleaseFrames();
    }
    if (!__atomic_load_n(&hldVideoActive, __ATOMIC_ACQUIRE)) return;
    GLint activeTexture = GL_TEXTURE0, boundTexture = 0, program = 0, framebuffer = 0, viewport[4] = {0, 0, 960, 544};
    __real_glGetIntegerv(GL_ACTIVE_TEXTURE, &activeTexture);
    __real_glActiveTexture(GL_TEXTURE0);
    __real_glGetIntegerv(GL_TEXTURE_BINDING_2D, &boundTexture);
    if (hldVideoTexture == 0) {
        glGenTextures(1, &hldVideoTexture);
        __real_glBindTexture(GL_TEXTURE_2D, hldVideoTexture);
        glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA, 8, 8, 0, GL_RGBA, GL_UNSIGNED_BYTE, NULL);
    }
    __real_glBindTexture(GL_TEXTURE_2D, hldVideoTexture);
    SceAvPlayerFrameInfo video;
    hldVideoWhere[1] = 1;
    const SceBool gotVideo = sceAvPlayerGetVideoData(hldVideoPlayer, &video);
    hldVideoWhere[1] = 0;
    if (gotVideo && video.pData != NULL) {
        SceGxmTexture* texture = vglGetGxmTexture(GL_TEXTURE_2D);
        sceGxmTextureInitLinear(texture, video.pData, SCE_GXM_TEXTURE_FORMAT_YVU420P2_CSC0,
                                video.details.video.width, video.details.video.height, 0);
        sceGxmTextureSetMinFilter(texture, SCE_GXM_TEXTURE_FILTER_LINEAR);
        sceGxmTextureSetMagFilter(texture, SCE_GXM_TEXTURE_FILTER_LINEAR);
        if (!hldVideoHasFrame) logInfo("HLD video: first frame %ux%u\n", video.details.video.width, video.details.video.height);
        hldVideoHasFrame = true;
        ++hldVideoVideoFrames;
        hldVideoVideoTime = video.timeStamp;
        __atomic_store_n(&hldVideoShown, 1, __ATOMIC_RELEASE);
    }
    if (++hldVideoPolls % 60 == 0)
        logInfo("HLD video: polls=%u video_frames=%u audio_frames=%u active=%d video_ms=%llu audio_ms=%llu clock_ms=%llu "
                "grain=%d audio_errors=%u\n", hldVideoPolls, hldVideoVideoFrames, hldVideoAudioFrames,
                (int)sceAvPlayerIsActive(hldVideoPlayer), (unsigned long long)hldVideoVideoTime,
                (unsigned long long)hldVideoAudioTime, (unsigned long long)sceAvPlayerCurrentTime(hldVideoPlayer),
                hldVideoAudioGrain, hldVideoAudioErrors);
    if (hldVideoPolls % 300 == 0)
        logInfo("HLD video: allocs=%u bytes=%llu fails=%u frame_frees=%u\n", hldVideoAllocs,
                (unsigned long long)hldVideoAllocBytes, hldVideoAllocFails, hldVideoFrees);
    if (hldVideoHasFrame) {
        __real_glGetIntegerv(GL_CURRENT_PROGRAM, &program);
        __real_glGetIntegerv(GL_FRAMEBUFFER_BINDING, &framebuffer);
        __real_glGetIntegerv(GL_VIEWPORT, viewport);
        const GLboolean blend = __real_glIsEnabled(GL_BLEND), scissor = __real_glIsEnabled(GL_SCISSOR_TEST);
        const GLboolean depth = __real_glIsEnabled(GL_DEPTH_TEST), cull = __real_glIsEnabled(GL_CULL_FACE);
        const GLboolean textured = __real_glIsEnabled(GL_TEXTURE_2D);
        __real_glBindFramebuffer(GL_FRAMEBUFFER, 0);
        __real_glViewport(0, 0, 960, 544);
        __real_glDisable(GL_BLEND);
        __real_glDisable(GL_SCISSOR_TEST);
        __real_glDisable(GL_DEPTH_TEST);
        __real_glDisable(GL_CULL_FACE);
        __real_glEnable(GL_TEXTURE_2D);
        __real_glUseProgram(0);
        glMatrixMode(GL_PROJECTION);
        glPushMatrix();
        glLoadIdentity();
        glOrthof(0, 960, 544, 0, -1, 1);
        glMatrixMode(GL_MODELVIEW);
        glPushMatrix();
        glLoadIdentity();
        glTexEnvi(GL_TEXTURE_ENV, GL_TEXTURE_ENV_MODE, GL_REPLACE);
        glColor4f(1, 1, 1, 1);
        glBegin(GL_TRIANGLE_STRIP);
        glTexCoord2f(0, 0); glVertex2f(0, 0);
        glTexCoord2f(1, 0); glVertex2f(960, 0);
        glTexCoord2f(0, 1); glVertex2f(0, 544);
        glTexCoord2f(1, 1); glVertex2f(960, 544);
        glEnd();
        glMatrixMode(GL_PROJECTION);
        glPopMatrix();
        glMatrixMode(GL_MODELVIEW);
        glPopMatrix();
        if (!textured) __real_glDisable(GL_TEXTURE_2D);
        if (blend) __real_glEnable(GL_BLEND);
        if (scissor) __real_glEnable(GL_SCISSOR_TEST);
        if (depth) __real_glEnable(GL_DEPTH_TEST);
        if (cull) __real_glEnable(GL_CULL_FACE);
        __real_glUseProgram((GLuint)program);
        __real_glBindFramebuffer(GL_FRAMEBUFFER, (GLuint)framebuffer);
        __real_glViewport(viewport[0], viewport[1], viewport[2], viewport[3]);
    }
    __real_glBindTexture(GL_TEXTURE_2D, (GLuint)boundTexture);
    __real_glActiveTexture((GLenum)activeTexture);
}
'''


TEST_PLATFORM = r'''
// HLD Test builds: ux0:data/hld-vm/video-test.txt ("<video name> <frame>") starts that cinematic at that frame, as
// cttVideoStart would, so the playback, end and stop paths run from the title screen without touching any save.
int hldVideoTestJump;  // ms to jump to after opening (test spec's third field)

void hldVideoTestTick(void) {
    static int state = -1, startFrame;
    static char name[64];
    if (state == -1) {
        state = 0;
        FILE* spec = fopen("ux0:data/hld-vm/video-test.txt", "r");
        if (spec == NULL) return;
        if (fscanf(spec, "%63s %d %d", name, &startFrame, &hldVideoTestJump) >= 2) state = 1;
        fclose(spec);
        logInfo("HLD video test: %s at frame %d\n", name, startFrame);
    }
    if (state != 1 || activeRunner == NULL || activeRunner->frameCount < startFrame) return;
    state = 2;
    extern void hldVideoSetGlobal(VMContext*, const char*, GMLReal);
    VMContext* ctx = activeRunner->vmContext;
    hldVideoSetGlobal(ctx, "video_sound_buffer", -1);
    hldVideoSetGlobal(ctx, "video_queue", -1);
    hldVideoSetGlobal(ctx, "video_playing", 0);
    hldVideoSetGlobal(ctx, "video_paused", 0);
    hldVideoSetGlobal(ctx, "video_cp", 0);
    char path[128];
    snprintf(path, sizeof path, "cttvideoplayer/%s.webm", name);
    hldVideoOpen(path);
    if (hldVideoTestJump > 0) {
        extern void hldVideoJump(int ms);
        hldVideoJump(hldVideoTestJump);
    }
    hldVideoSetGlobal(ctx, "video_started", 1);
}
'''


def with_video_builtins(code):
    anchor = "static RValue builtin_place_meeting(VMContext* ctx, RValue* args, int32_t argCount) {"
    code = replace_once(code, anchor, BUILTINS + "\n" + anchor)
    # The engine's stand-in (every video reports finished at once) gives way to the player.
    code = replace_once(code, '    VM_registerBuiltin(ctx, "fnvideoPlayerDraw", builtin_ctt_video_complete);\n', "")
    register ='    VM_registerBuiltin(ctx, "place_meeting", builtin_place_meeting);'
    return replace_once(code, register, register + REGISTER)


def with_video_platform(code):
    code = replace_once(code, "    measuringSwap = true;\n    vglSwapBuffers(GL_FALSE);",
                        "    { extern void hldVideoSwapHook(void); hldVideoSwapHook(); }\n"
                        "    measuringSwap = true;\n    vglSwapBuffers(GL_FALSE);")
    code += PLATFORM
    if os.environ.get("HLD_TITLE_ID", "HLDV00001") == "HLDVMTEST":
        code = replace_once(code, "bool platformHandleEvents(void) {\n",
                            "bool platformHandleEvents(void) {\n    { extern void hldVideoTestTick(void); hldVideoTestTick(); }\n")
        code += TEST_PLATFORM
    return code
