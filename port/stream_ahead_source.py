"""Music and ambience streams decode their next buffer ahead, so the game seldom waits for the audio worker.

The audio worker runs each frame's audio update while the main thread draws; the next frame's first audio call waits
for it (hldAudioFence). In East Lab the update decodes about nine Vorbis streams (five music layers, ambience beds):
5-7 ms on core 2, and the main thread waited 0.1-1.4 ms a frame for it, varying from run to run.

Now, after the update has finished and before it reports done, the worker decodes each playing stream's next buffer
into a side buffer, checking between streams whether the main thread wants the audio system; the fence asks it to
stop and waits for the buffer in progress at most (about 0.6 ms). The next update's refill takes that buffer instead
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

// Audio worker, after the update: decode each playing stream's next chunk in pieces of HLD_AHEAD_PIECE samples,
// stopping between pieces as soon as the main thread asks for the audio system.
#define HLD_AHEAD_PIECE 512
void hldStreamDecodeAhead(AudioSystem* audio, volatile bool* stop) {
    AlAudioSystem* ma = (AlAudioSystem*) audio;
    hldAheadSystem = ma;
    for (int slot = 0; slot < MAX_SOUND_INSTANCES; ++slot) {
        SoundInstance* inst = &ma->instances[slot];
        if (!inst->active || !inst->streaming || inst->vorbis == nullptr || inst->wavFile != nullptr || inst->streamEnded ||
            inst->decodeScratch == nullptr || inst->streamChannels <= 0) continue;
        if (hldStreamBase != NULL && hldStreamJobs[slot] != NULL && !hldStreamJobs[slot]->installed) continue;  // loading
        const HldLayer* layer = hldLayerOf(inst);
        if (layer != nullptr && __atomic_load_n(&layer->state, __ATOMIC_ACQUIRE) != HLD_LAYER_ACTIVE) continue;
        HldAhead* a = hldAheadSlot(inst);
        if (a == nullptr) continue;
        while (!a->done) {
            if (__atomic_load_n(stop, __ATOMIC_ACQUIRE)) { ++hldAheadStopped; goto report; }
            hldChunkPiece(inst, a, HLD_AHEAD_PIECE);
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
    return code + HELPER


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
            if (hldStreamDecodeAhead != NULL) hldStreamDecodeAhead(audio, &audioAheadStop);  // stream_ahead_source
        }
        sceKernelSignalSema(audioUpdateDone, 1);''')
    code = replace_once(code, "    audioUpdatePending = sceKernelSignalSema(audioUpdateStart, 1) >= 0;",
                        "    __atomic_store_n(&audioAheadStop, false, __ATOMIC_RELEASE);\n"
                        "    audioUpdatePending = sceKernelSignalSema(audioUpdateStart, 1) >= 0;")
    code = replace_once(code, "    const uint64_t beforeWait = nowNanos();\n    int result = sceKernelWaitSema(audioUpdateDone, 1, NULL);",
                        "    const uint64_t beforeWait = nowNanos();\n    __atomic_store_n(&audioAheadStop, true, __ATOMIC_RELEASE);\n"
                        "    int result = sceKernelWaitSema(audioUpdateDone, 1, NULL);")
    return code
