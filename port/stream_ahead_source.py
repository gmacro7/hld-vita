"""Music and ambience streams decode their next buffer ahead, so the game seldom waits for the audio worker.

The audio worker runs each frame's audio update while the main thread draws; the next frame's first audio call waits
for it (hldAudioFence). In East Lab the update decodes about nine Vorbis streams (five music layers, ambience beds):
5-7 ms on core 2, and the main thread waited 0.1-1.4 ms a frame for it, varying from run to run.

Now, after the update has finished and reported done, the worker decodes each playing stream's next buffer into a side
buffer while the game carries on, until the next update is queued. So the game waits for the update itself but not
for decoding: rooms with many streams (Docks Lab) decode 12-15 ms per frame, longer than the draw the worker used to
have to itself, and the main thread waited about 6 ms a frame for it.

Decoding ahead uses only the stream's own decoder and side buffer, no OpenAL. The game calls that open, close or
move a decoder (play, stop, track position, lengths, destroy) take hldDecodeLock, which the worker holds for one
piece of HLD_AHEAD_PIECE samples at a time. The next update's refill takes the side buffer instead
of decoding: it is exactly what the refill would have decoded (the same decoder, the same next chunk, the same loop
handling, in one shared function), so the sound is unchanged. A buffer is discarded wherever the decoder is closed or
repositioned before it is used: the voice released, a track position set, a silent layer going dormant (it seeks when
it wakes). Dormant and waking layers, streams still loading, and WAV streams are not decoded ahead.

HLDC_STREAM_AHEAD=0 turns it off.
"""

import os

from runtime_verification_source import replace_once

FORWARD = r'''
// stream_ahead_source.py
static int hldStreamChunk(SoundInstance* inst, const int16_t** pcm);
static void hldAheadDrop(SoundInstance* inst);
static void hldDecodeGuard(AudioSystemVtable* vtable);
'''

HELPER = r'''
// ===[ Stream decode-ahead (stream_ahead_source.py) ]===
// A stream's next chunk, decoded in pieces: by the audio worker ahead of time, finished by the refill.
typedef struct {
    int32_t instanceId;
    bool done, wrapped;
    int filled, samples;
    int16_t* pcm;
    size_t capacity;
    void* decoder;
    int offset;
} HldAhead;
static HldAhead hldAheads[MAX_SOUND_INSTANCES];
static AlAudioSystem* hldAheadSystem;
static unsigned hldAheadUsed, hldAheadPieces, hldAheadAhead, hldAheadDropped, hldAheadStopped, hldAheadReports;

static HldAhead* hldAheadSlot(SoundInstance* inst) {
    if (hldAheadSystem == nullptr) return nullptr;
    const ptrdiff_t slot = inst - hldAheadSystem->instances;
    if (slot < 0 || slot >= MAX_SOUND_INSTANCES) return nullptr;
    HldAhead* a = &hldAheads[slot];
    const size_t need = (size_t) AL_STREAM_BUFFER_SAMPLES * (size_t) inst->streamChannels;
    if (a->capacity < need) {
        free(a->pcm);
        a->pcm = (int16_t*) malloc(need * sizeof(int16_t));
        a->capacity = a->pcm != nullptr ? need : 0;
        a->instanceId = 0;
        if (a->pcm == nullptr) return nullptr;
    }
    if (a->instanceId != inst->instanceId) {  // another play in this slot: start afresh
        a->instanceId = inst->instanceId;
        a->done = a->wrapped = false;
        a->filled = a->samples = 0;
    }
    return a;
}

// One step of the refill's decode: up to `piece` more samples of the chunk, or the seek to the start when a looping
// stream ran out before any sample of this chunk. Decoding a chunk in pieces gives exactly the samples one call gives
// (the decoder only returns fewer than asked at the end of the stream), so a chunk is: up to AL_STREAM_BUFFER_SAMPLES
// samples; at the end of the stream what was left; none left: from the start again if it loops, else nothing.
static void hldChunkPiece(SoundInstance* inst, HldAhead* a, int piece) {
    stb_vorbis* v = (stb_vorbis*) inst->vorbis;
    const int channels = inst->streamChannels;
    const int left = AL_STREAM_BUFFER_SAMPLES - a->filled;
    if (piece > left) piece = left;
    const int got = stb_vorbis_get_samples_short_interleaved(v, channels, a->pcm + (size_t) a->filled * channels, piece * channels);
    if (got > 0) a->filled += got;
    ++hldAheadPieces;
    if (a->filled == AL_STREAM_BUFFER_SAMPLES) {
        a->done = true;
        a->samples = a->filled;
    } else if (got < piece) {  // the end of the stream
        if (a->filled > 0) {
            a->done = true;
            a->samples = a->filled;
        } else if (!a->wrapped && inst->loop) {
            stb_vorbis_seek_start(v);
            a->wrapped = true;
        } else {
            a->done = true;
            a->samples = 0;
        }
    }
    a->decoder = inst->vorbis;
    a->offset = stb_vorbis_get_sample_offset(v);
}

// The refill: finish this stream's chunk (whatever the worker decoded of it already) and hand it over.
// Returns its sample count (0: the stream ended); -1 when there is no slot (decode as before).
static int hldStreamChunk(SoundInstance* inst, const int16_t** pcm) {
    HldAhead* a = hldAheadSlot(inst);
    if (a == nullptr) return -1;
#ifdef HLD_AHEAD_CHECK
    // Checking build: nothing may have moved the decoder since the worker's last piece.
    static unsigned checks, moved;
    if (a->filled > 0 || a->done || a->wrapped) {
        const int offset = stb_vorbis_get_sample_offset((stb_vorbis*) inst->vorbis);
        ++checks;
        if (a->decoder != inst->vorbis || a->offset != offset) {
            if (++moved <= 20) logError("HLD stream ahead check: sound %d decoder %p/%p offset %d/%d\n", inst->soundIndex, a->decoder,
                                        inst->vorbis, a->offset, offset);
        }
        if (checks % 1000 == 0) logInfo("HLD stream ahead check: %u resumed, %u moved\n", checks, moved);
    }
#endif
    if (a->done || a->filled > 0) ++hldAheadAhead;
    while (!a->done) hldChunkPiece(inst, a, AL_STREAM_BUFFER_SAMPLES);
    ++hldAheadUsed;
    const int samples = a->samples;
    a->done = a->wrapped = false;
    a->filled = a->samples = 0;
    *pcm = a->pcm;
    return samples;
}

// The decoder is closed or moved: what was decoded ahead is no longer the next chunk.
static void hldAheadDrop(SoundInstance* inst) {
    if (hldAheadSystem == nullptr) return;
    const ptrdiff_t slot = inst - hldAheadSystem->instances;
    if (slot < 0 || slot >= MAX_SOUND_INSTANCES) return;
    HldAhead* a = &hldAheads[slot];
    if (a->instanceId != inst->instanceId) return;
    if (a->filled > 0 || a->done || a->wrapped) ++hldAheadDropped;
    a->instanceId = 0;
    a->done = a->wrapped = false;
    a->filled = a->samples = 0;
}

// The decoders, between the worker decoding ahead and the game calls that open, close or move one. Recursive.
static SceKernelLwMutexWork hldDecodeLock __attribute__((aligned(8)));
static volatile bool* hldAheadStop;
static AudioSystemVtable hldUnguarded;
static void hldDecodeEnter(void) { sceKernelLockLwMutex(&hldDecodeLock, 1, NULL); }
static void hldDecodeLeave(void) { sceKernelUnlockLwMutex(&hldDecodeLock, 1); }

static int32_t hldGuardPlay(AudioSystem* audio, int32_t sound, int32_t priority, bool loop) {
    hldDecodeEnter(); const int32_t r = hldUnguarded.playSound(audio, sound, priority, loop); hldDecodeLeave(); return r;
}
static int32_t hldGuardPlayEncoded(AudioSystem* audio, const uint8_t* data, size_t bytes, bool loop) {
    hldDecodeEnter(); const int32_t r = hldUnguarded.playEncoded(audio, data, bytes, loop); hldDecodeLeave(); return r;
}
static void hldGuardStop(AudioSystem* audio, int32_t sound) {
    hldDecodeEnter(); hldUnguarded.stopSound(audio, sound); hldDecodeLeave();
}
static void hldGuardStopAll(AudioSystem* audio) { hldDecodeEnter(); hldUnguarded.stopAll(audio); hldDecodeLeave(); }
static float hldGuardGetPosition(AudioSystem* audio, int32_t sound) {
    hldDecodeEnter(); const float r = hldUnguarded.getTrackPosition(audio, sound); hldDecodeLeave(); return r;
}
static void hldGuardSetPosition(AudioSystem* audio, int32_t sound, float seconds) {
    hldDecodeEnter(); hldUnguarded.setTrackPosition(audio, sound, seconds); hldDecodeLeave();
}
static float hldGuardGetLength(AudioSystem* audio, int32_t sound) {
    hldDecodeEnter(); const float r = hldUnguarded.getSoundLength(audio, sound); hldDecodeLeave(); return r;
}
static bool hldGuardDestroyStream(AudioSystem* audio, int32_t stream) {
    hldDecodeEnter(); const bool r = hldUnguarded.destroyStream(audio, stream); hldDecodeLeave(); return r;
}
static void hldGuardDestroy(AudioSystem* audio) {
    if (hldAheadStop != NULL) __atomic_store_n(hldAheadStop, true, __ATOMIC_RELEASE);
    hldDecodeEnter(); hldAheadSystem = nullptr; hldUnguarded.destroy(audio); hldDecodeLeave();
}
static void hldDecodeGuard(AudioSystemVtable* vtable) {
    static bool created;
    if (!created) created = sceKernelCreateLwMutex(&hldDecodeLock, "HldDecodeLock", 2 /* recursive */, 0, NULL) >= 0;
    hldUnguarded = *vtable;
    vtable->playSound = hldGuardPlay;
    vtable->playEncoded = hldGuardPlayEncoded;
    vtable->stopSound = hldGuardStop;
    vtable->stopAll = hldGuardStopAll;
    vtable->getTrackPosition = hldGuardGetPosition;
    vtable->setTrackPosition = hldGuardSetPosition;
    vtable->getSoundLength = hldGuardGetLength;
    vtable->destroyStream = hldGuardDestroyStream;
    vtable->destroy = hldGuardDestroy;
}

// One piece of this slot's next chunk; false when it needs none. Called with hldDecodeLock held: between pieces the
// game may have stopped the sound, moved it or started another one in the slot, so everything is read again.
#define HLD_AHEAD_PIECE 512
static bool hldAheadPiece(AlAudioSystem* ma, int slot) {
    SoundInstance* inst = &ma->instances[slot];
    if (!inst->active || !inst->streaming || inst->vorbis == nullptr || inst->wavFile != nullptr || inst->streamEnded ||
        inst->decodeScratch == nullptr || inst->streamChannels <= 0) return false;
    if (hldStreamBase != NULL && hldStreamJobs[slot] != NULL && !hldStreamJobs[slot]->installed) return false;  // loading
    const HldLayer* layer = hldLayerOf(inst);
    if (layer != nullptr && __atomic_load_n(&layer->state, __ATOMIC_ACQUIRE) != HLD_LAYER_ACTIVE) return false;
    HldAhead* a = hldAheadSlot(inst);
    if (a == nullptr || a->done) return false;
    hldChunkPiece(inst, a, HLD_AHEAD_PIECE);
    return true;
}

// Audio worker, after it reported the update done: decode each playing stream's next chunk alongside the game, until
// the next update is queued.
void hldStreamDecodeAhead(AudioSystem* audio, volatile bool* stop) {
    AlAudioSystem* ma = (AlAudioSystem*) audio;
    hldAheadStop = stop;
    for (int slot = 0; slot < MAX_SOUND_INSTANCES; ++slot) {
        for (bool more = true; more;) {
            hldDecodeEnter();
            const bool stopped = __atomic_load_n(stop, __ATOMIC_ACQUIRE);
            if (!stopped) {
                hldAheadSystem = ma;
                more = hldAheadPiece(ma, slot);
            }
            hldDecodeLeave();
            if (stopped) { ++hldAheadStopped; goto report; }
        }
    }
report:
    if (++hldAheadReports % 900 == 0) {
        logInfo("Vita stream ahead updates=900 chunks=%u ahead=%u pieces=%u dropped=%u stopped=%u\n", hldAheadUsed, hldAheadAhead,
                hldAheadPieces, hldAheadDropped, hldAheadStopped);
        hldAheadUsed = hldAheadAhead = hldAheadPieces = hldAheadDropped = hldAheadStopped = 0;
    }
}
'''


def enabled():
    return os.environ.get("HLDC_STREAM_AHEAD", "1") == "1"


def with_stream_ahead(code):
    """al_audio_system.c (after the async-stream and silent-stream transforms)."""
    if os.environ.get("HLDC_AHEAD_CHECK") == "1":
        code = "#define HLD_AHEAD_CHECK\n" + code
    anchor = "static void hldLayerRelease(SoundInstance* inst);\n"  # silent_stream_source's forward declarations
    code = code.replace(anchor, anchor + FORWARD, 1)
    assert FORWARD in code, "stream ahead: forward declarations not placed"
    code = replace_once(code, '''    stb_vorbis* v = (stb_vorbis*) inst->vorbis;
    int samples = stb_vorbis_get_samples_short_interleaved(v, inst->streamChannels, inst->decodeScratch, AL_STREAM_BUFFER_SAMPLES * inst->streamChannels);
    if (0 >= samples) {
        if (!inst->loop) return false;
        stb_vorbis_seek_start(v);
        samples = stb_vorbis_get_samples_short_interleaved(v, inst->streamChannels, inst->decodeScratch, AL_STREAM_BUFFER_SAMPLES * inst->streamChannels);
        if (0 >= samples) return false;
    }
    alBufferData(buf, inst->streamFormat, inst->decodeScratch, samples * inst->streamChannels * (ALsizei) sizeof(int16_t), inst->streamSampleRate);
    return true;''', '''    const int16_t* pcm = inst->decodeScratch;
    int samples = hldStreamChunk(inst, &pcm);  // the next chunk, partly or wholly decoded ahead by the audio worker
    if (samples < 0) {  // no slot yet: decode it here, as before
        stb_vorbis* v = (stb_vorbis*) inst->vorbis;
        pcm = inst->decodeScratch;
        samples = stb_vorbis_get_samples_short_interleaved(v, inst->streamChannels, inst->decodeScratch, AL_STREAM_BUFFER_SAMPLES * inst->streamChannels);
        if (0 >= samples) {
            if (!inst->loop) return false;
            stb_vorbis_seek_start(v);
            samples = stb_vorbis_get_samples_short_interleaved(v, inst->streamChannels, inst->decodeScratch, AL_STREAM_BUFFER_SAMPLES * inst->streamChannels);
        }
    }
    if (0 >= samples) return false;
    alBufferData(buf, inst->streamFormat, pcm, samples * inst->streamChannels * (ALsizei) sizeof(int16_t), inst->streamSampleRate);
    return true;''')
    # Discard where the decoder is closed or repositioned.
    code = replace_once(code, '''        if (inst->vorbis != nullptr) {
            stb_vorbis_close((stb_vorbis*) inst->vorbis);
            inst->vorbis = nullptr;
        }''', '''        hldAheadDrop(inst);
        if (inst->vorbis != nullptr) {
            stb_vorbis_close((stb_vorbis*) inst->vorbis);
            inst->vorbis = nullptr;
        }''')
    code = replace_once(code, "        if (inst->vorbis != nullptr) stb_vorbis_close((stb_vorbis*) inst->vorbis);  // before its data goes",
                        "        hldAheadDrop(inst);\n"
                        "        if (inst->vorbis != nullptr) stb_vorbis_close((stb_vorbis*) inst->vorbis);  // before its data goes")
    code = replace_once(code, "    hldLayerReset(inst);\n    ensureVorbisLength(inst);",
                        "    hldLayerReset(inst);\n    hldAheadDrop(inst);\n    ensureVorbisLength(inst);")
    code = replace_once(code, "        layer->state = HLD_LAYER_DORMANT;\n        if (hldDormantSleeps++ < 8)",
                        "        hldAheadDrop(inst);\n        layer->state = HLD_LAYER_DORMANT;\n        if (hldDormantSleeps++ < 8)")
    code = replace_once(code, "    ma->base.vtable = &AlAudioSystemVtable;",
                        "    hldDecodeGuard(&AlAudioSystemVtable);\n    ma->base.vtable = &AlAudioSystemVtable;")
    return code + HELPER


# A stream has four queued buffers, 0.28-0.37 s. While a room loads the game thread is busy for up to several seconds
# (sprite_add, texture pages in the first draw) and queued no update, so the music ran dry. Now, when no update has been
# queued for HLD_FEED_USEC and the game thread has not taken the audio back with hldAudioFence, the worker updates again.
# It passes the time that really went by, so fades and the positions of silent layers stay with the music.
KEEP_FED = r"""// Streams kept fed through a stall (stream_ahead_source).
#include <psp2/kernel/error.h>
#define HLD_FEED_USEC 60000
static SceKernelLwMutexWork hldFeedLock __attribute__((aligned(8)));
static bool hldFeedReady;
static volatile bool hldMainOwnsAudio = true;
static uint64_t hldLastAudioUpdate;  // written by the thread that owns the audio
static unsigned hldFedSinceUpdate;

static float hldSinceAudioUpdate(void) {
    const float dt = (float) ((nowNanos() - hldLastAudioUpdate) * 1e-9);
    return dt > 0.1f ? 0.1f : dt;
}
// Main thread, owning the audio: the time a normal update has to pass on; after feeding only what is left of it.
static float hldAudioDelta(float dt) {
    if (hldFedSinceUpdate == 0) return dt;
    hldFedSinceUpdate = 0;
    return hldSinceAudioUpdate();
}
static void hldTakeAudio(void) {
    if (!hldFeedReady) return;
    sceKernelLockLwMutex(&hldFeedLock, 1, NULL);
    __atomic_store_n(&hldMainOwnsAudio, true, __ATOMIC_RELEASE);
    sceKernelUnlockLwMutex(&hldFeedLock, 1);
}
// Audio worker: waits for the next queued update, feeding the streams while none comes. False on a wait error.
static bool hldNextAudioJob(void) {
    for (;;) {
        SceUInt timeout = HLD_FEED_USEC;
        const int result = sceKernelWaitSema(audioUpdateStart, 1, hldFeedReady ? &timeout : NULL);
        if (result >= 0) return true;
        if (result != (int) SCE_KERNEL_ERROR_WAIT_TIMEOUT) return false;
        sceKernelLockLwMutex(&hldFeedLock, 1, NULL);
        AudioSystem* audio = __atomic_load_n(&audioJob.audio, __ATOMIC_ACQUIRE);
        if (!__atomic_load_n(&hldMainOwnsAudio, __ATOMIC_ACQUIRE) && audio != nullptr && audioJobSucceeded) {
            const float dt = hldSinceAudioUpdate();
            hldLastAudioUpdate = nowNanos();
            audio->vtable->update(audio, dt);
            ++hldFedSinceUpdate;
        }
        sceKernelUnlockLwMutex(&hldFeedLock, 1);
    }
}
"""

# The game thread, before something slow that touches no audio: give the audio to the worker until the next fence.
KEEP_FED_REST = r"""bool hldQueueAudioUpdate(Runner* runner, float dt);
bool hldAudioLoading;  // from a room change until the next frame's own update
void hldAudioRest(Runner* runner) {
    if (audioUpdatePending || !hldFeedReady || hldLastAudioUpdate == 0) return;
    const float dt = hldSinceAudioUpdate();
    hldFedSinceUpdate = 0;
    if (hldQueueAudioUpdate(runner, dt)) hldFedSinceUpdate = 1;  // the frame's own update passes on only the rest
}
// Before an event of a room that is loading: the events before it may have taken the audio back to play a sound.
void hldAudioRestLoading(Runner* runner) {
    if (!audioUpdatePending && nowNanos() - hldLastAudioUpdate > HLD_FEED_USEC * 1000ull) hldAudioRest(runner);
}
"""


def with_stream_ahead_worker(code):
    """native_platform.c, the audio worker (deferred variant)."""
    code = replace_once(code, "static bool audioWorkerContextUnavailable;",
                        "static bool audioWorkerContextUnavailable;\nstatic volatile bool audioAheadStop;\n"
                        "void hldStreamDecodeAhead(AudioSystem* audio, volatile bool* stop) __attribute__((weak));")
    code = replace_once(code, '''            audio->vtable->update(audio, audioJob.dt);
            audioJobNanos = nowNanos() - start;
        }
        sceKernelSignalSema(audioUpdateDone, 1);''', '''            audio->vtable->update(audio, audioJob.dt);
            audioJobNanos = nowNanos() - start;
        }
        const bool decodeAhead = audioJobSucceeded && hldStreamDecodeAhead != NULL;
        sceKernelSignalSema(audioUpdateDone, 1);
        if (decodeAhead) hldStreamDecodeAhead(audio, &audioAheadStop);  // alongside the game (stream_ahead_source)''')
    code = replace_once(code, "        audioJobSucceeded = alcGetCurrentContext() == audioJob.context;",
                        "        __atomic_store_n(&audioAheadStop, false, __ATOMIC_RELEASE);\n"
                        "        audioJobSucceeded = alcGetCurrentContext() == audioJob.context;")
    # Queueing the next update, or closing the worker, ends the decoding ahead.
    code = replace_once(code, "    audioUpdatePending = sceKernelSignalSema(audioUpdateStart, 1) >= 0;",
                        "    __atomic_store_n(&audioAheadStop, true, __ATOMIC_RELEASE);\n"
                        "    audioUpdatePending = sceKernelSignalSema(audioUpdateStart, 1) >= 0;")
    code = replace_once(code, "        __atomic_store_n(&audioJob.audio, nullptr, __ATOMIC_RELEASE);",
                        "        __atomic_store_n(&audioJob.audio, nullptr, __ATOMIC_RELEASE);\n"
                        "        __atomic_store_n(&audioAheadStop, true, __ATOMIC_RELEASE);")
    # Keep the streams fed through a long stall (see KEEP_FED).
    code = replace_once(code, "static int runAudioUpdateWorker(SceSize size, void* args) {",
                        KEEP_FED + "\nstatic int runAudioUpdateWorker(SceSize size, void* args) {")
    code = replace_once(code, "    while (sceKernelWaitSema(audioUpdateStart, 1, NULL) >= 0) {",
                        "    while (hldNextAudioJob()) {")
    code = replace_once(code, "            audio->vtable->update(audio, audioJob.dt);\n            audioJobNanos",
                        "            hldLastAudioUpdate = start;\n"
                        "            audio->vtable->update(audio, audioJob.dt);\n            audioJobNanos")
    code = replace_once(code, "    audioJob.dt = dt;", "    audioJob.dt = hldAudioDelta(dt);")
    code = replace_once(code, "    audioUpdatePending = sceKernelSignalSema(audioUpdateStart, 1) >= 0;",
                        "    __atomic_store_n(&hldMainOwnsAudio, false, __ATOMIC_RELEASE);\n"
                        "    audioUpdatePending = sceKernelSignalSema(audioUpdateStart, 1) >= 0;")
    code = replace_once(code, "    audioWaitNanos += nowNanos() - beforeWait;",
                        "    hldTakeAudio();\n    audioWaitNanos += nowNanos() - beforeWait;")
    code = replace_once(code, "static void closeAudioUpdateWorker(void) {", KEEP_FED_REST + "\nstatic void closeAudioUpdateWorker(void) {")
    code = replace_once(code, "    if (audioUpdateStart >= 0 && audioUpdateDone >= 0) {",
                        "    hldFeedReady = sceKernelCreateLwMutex(&hldFeedLock, \"HldFeedLock\", 0, 0, NULL) >= 0;\n"
                        "    if (audioUpdateStart >= 0 && audioUpdateDone >= 0) {")
    return code
