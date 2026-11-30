"""Silent music layers stop decoding until they are faded in; waking one never stalls the game.

The game's music is a sync group of layers (town: one per district) that all play from the start; the MUSIC object
fades layers in and out with audio_sound_gain. On the Vita each layer is a Vorbis stream, and every stream used to be
decoded on the audio worker each frame whether it could be heard or not: in town ~20 ms per frame, ~13 ms of which
the main thread waited for (30 -> 24 fps).

A looping Vorbis stream whose gain is 0 (and is not fading up) goes dormant: its AL source is stopped and its queue
dropped, and its position keeps advancing with the frame time, so track position reads and its place in the song stay
right (the game still sees it as playing: streaming instances always report playing).

Waking one means finding the song's length and seeking a multi-megabyte Vorbis file, which took 50-330 ms; done in the
audio update that stalled the game. So when a dormant layer's gain rises, a helper thread (core 2, below the audio
worker) seeks to where the song will be a little later, HLD_WAKE_LEAD_SECONDS ahead, and decodes the first buffers.
The audio update keeps advancing the layer's position; once it reaches the prepared point it queues the decoded audio,
trimmed by however far it has passed that point, so the layer rejoins in sample-accurate step with the others (at
worst a third of a second into its fade-in, which starts from silence).
"""

from runtime_verification_source import replace_once

FORWARD = r'''
static bool hldLayerBusy(const SoundInstance* inst);
static void hldLayerRelease(SoundInstance* inst);
'''

HELPER = r'''
// ===[ Dormant silent music layers, woken in the background ]===
#define HLD_WAKE_LEAD_SECONDS 0.4
enum { HLD_LAYER_ACTIVE = 0, HLD_LAYER_DORMANT = 1, HLD_LAYER_WAKING = 2, HLD_LAYER_PREPARED = 3 };
typedef struct {
    int32_t instanceId;          // the play this state belongs to (slots are reused)
    volatile int state;
    double fraction;             // sub-sample remainder of the advancing position
    uint64_t target;             // sample the prepared audio starts at
    int16_t* pcm;                // prepared interleaved samples (helper -> audio update)
    int frames;                  // prepared frames
} HldLayer;
static HldLayer hldLayers[MAX_SOUND_INSTANCES];
static AlAudioSystem* hldLayerSystem;
static SceUID hldLayerThread = -1;
static unsigned hldDormantWakes, hldDormantSleeps;

static HldLayer* hldLayerOf(const SoundInstance* inst) {
    if (hldLayerSystem == nullptr) return nullptr;
    const ptrdiff_t slot = inst - hldLayerSystem->instances;
    if (slot < 0 || slot >= MAX_SOUND_INSTANCES) return nullptr;
    HldLayer* layer = &hldLayers[slot];
    return layer->instanceId == inst->instanceId ? layer : nullptr;
}

// While the helper owns a layer's decoder nothing else may touch it (ensureVorbisLength checks this).
static bool hldLayerBusy(const SoundInstance* inst) {
    const HldLayer* layer = hldLayerOf(inst);
    return layer != nullptr && __atomic_load_n(&layer->state, __ATOMIC_ACQUIRE) == HLD_LAYER_WAKING;
}

// releaseInstance: wait out a helper still using this decoder, then drop prepared audio.
static void hldLayerRelease(SoundInstance* inst) {
    HldLayer* layer = hldLayerOf(inst);
    if (layer == nullptr) return;
    while (__atomic_load_n(&layer->state, __ATOMIC_ACQUIRE) == HLD_LAYER_WAKING) sceKernelDelayThread(500);
    free(layer->pcm);
    layer->pcm = nullptr;
    layer->instanceId = 0;
    layer->state = HLD_LAYER_ACTIVE;
}

// Track position set on a stream: it seeks the decoder itself, so take the layer back to plain streaming first.
static void hldLayerReset(SoundInstance* inst) {
    HldLayer* layer = hldLayerOf(inst);
    if (layer == nullptr) return;
    while (__atomic_load_n(&layer->state, __ATOMIC_ACQUIRE) == HLD_LAYER_WAKING) sceKernelDelayThread(500);
    free(layer->pcm);
    layer->pcm = nullptr;
    layer->state = HLD_LAYER_ACTIVE;
}

// Helper thread: seek each waking layer to its target and decode its first buffers.
static int hldLayerWorker(SceSize args, void* argp) {
    (void) args; (void) argp;
    for (;;) {
        bool worked = false;
        for (int slot = 0; slot < MAX_SOUND_INSTANCES; ++slot) {
            HldLayer* layer = &hldLayers[slot];
            if (__atomic_load_n(&layer->state, __ATOMIC_ACQUIRE) != HLD_LAYER_WAKING) continue;
            SoundInstance* inst = &hldLayerSystem->instances[slot];
            stb_vorbis* v = (stb_vorbis*) inst->vorbis;
            if (inst->streamLengthSamples == HLD_VORBIS_LENGTH_UNREAD) {
                inst->streamLengthSamples = stb_vorbis_stream_length_in_samples(v);
                inst->streamLengthSeconds = (float) inst->streamLengthSamples / (float) inst->streamSampleRate;
            }
            uint64_t target = layer->target;
            if (inst->streamLengthSamples > 0) target %= inst->streamLengthSamples;
            stb_vorbis_seek(v, (unsigned int) target);
            const int channels = inst->streamChannels;
            const int capacity = AL_STREAM_BUFFER_COUNT * AL_STREAM_BUFFER_SAMPLES;
            int16_t* pcm = (int16_t*) malloc((size_t) capacity * channels * sizeof(int16_t));
            int frames = 0, empty = 0;
            while (pcm != nullptr && frames < capacity && empty < 2) {
                const int got = stb_vorbis_get_samples_short_interleaved(v, channels, pcm + (size_t) frames * channels,
                                                                         (capacity - frames) * channels);
                if (got <= 0) { ++empty; stb_vorbis_seek_start(v); continue; }  // end of the song: it loops
                empty = 0;
                frames += got;
                if (frames < capacity) stb_vorbis_seek_start(v);
            }
            layer->pcm = pcm;
            layer->frames = frames;
            __atomic_store_n(&layer->state, HLD_LAYER_PREPARED, __ATOMIC_RELEASE);
            worked = true;
        }
        sceKernelDelayThread(worked ? 1000 : 4000);
    }
    return 0;
}

// Audio update: returns true while the stream is dormant or waking (skip the normal refill).
static bool hldStreamDormancy(AlAudioSystem* ma, SoundInstance* inst, float deltaTime) {
    if (hldLayerSystem == nullptr) {
        hldLayerSystem = ma;
        hldLayerThread = sceKernelCreateThread("HldLayerWake", hldLayerWorker, 110, 0x10000, 0, SCE_KERNEL_CPU_MASK_USER_2, NULL);
        if (hldLayerThread >= 0 && sceKernelStartThread(hldLayerThread, 0, NULL) < 0) {
            sceKernelDeleteThread(hldLayerThread);
            hldLayerThread = -1;
        }
    }
    if (hldLayerThread < 0 || inst->vorbis == nullptr || !inst->loop || inst->streamSampleRate <= 0) return false;
    const int slot = (int) (inst - ma->instances);
    HldLayer* layer = &hldLayers[slot];
    if (layer->instanceId != inst->instanceId) {
        if (__atomic_load_n(&layer->state, __ATOMIC_ACQUIRE) == HLD_LAYER_WAKING) return false;  // old play, helper busy
        free(layer->pcm);
        *layer = (HldLayer) {.instanceId = inst->instanceId, .state = HLD_LAYER_ACTIVE};
    }
    const float gain = inst->currentGain * AudioSystem_soundGroupGain(&ma->base, inst->soundIndex);
    const bool silent = gain <= 0.0f && !(inst->fadeTimeRemaining > 0.0f && inst->targetGain > 0.0f);
    const int state = __atomic_load_n(&layer->state, __ATOMIC_ACQUIRE);
    if (state == HLD_LAYER_ACTIVE) {
        if (!silent || inst->paused || inst->pendingStart) return false;
        ALint offset = 0;
        alGetSourcei(inst->alSource, AL_SAMPLE_OFFSET, &offset);
        alSourceStop(inst->alSource);
        alSourcei(inst->alSource, AL_BUFFER, 0);  // drops the queue (all buffers are processed once stopped)
        inst->playedSamples += (uint64_t) (offset > 0 ? offset : 0);
        layer->fraction = 0.0;
        layer->state = HLD_LAYER_DORMANT;
        if (hldDormantSleeps++ < 8) logInfo("Audio: silent layer %d dormant\n", inst->soundIndex);
        return true;
    }
    if (!inst->paused) {  // the layer's place in the song keeps moving while it is not decoded
        const double advance = (double) deltaTime * inst->streamSampleRate + layer->fraction;
        const uint64_t whole = (uint64_t) advance;
        layer->fraction = advance - (double) whole;
        inst->playedSamples += whole;
    }
    if (state == HLD_LAYER_DORMANT) {
        if (silent) return true;
        layer->target = inst->playedSamples + (uint64_t) (HLD_WAKE_LEAD_SECONDS * inst->streamSampleRate);
        __atomic_store_n(&layer->state, HLD_LAYER_WAKING, __ATOMIC_RELEASE);
        return true;
    }
    if (state == HLD_LAYER_WAKING) return true;
    // Prepared. Silent again: drop it and stay dormant. Otherwise start once the song reaches the prepared point.
    if (silent) {
        free(layer->pcm);
        layer->pcm = nullptr;
        layer->state = HLD_LAYER_DORMANT;
        return true;
    }
    if (inst->playedSamples < layer->target) return true;
    const int channels = inst->streamChannels;
    const uint64_t late = inst->playedSamples - layer->target;
    if (late >= (uint64_t) layer->frames) {  // the helper took too long: aim again from where the song is now
        free(layer->pcm);
        layer->pcm = nullptr;
        layer->state = HLD_LAYER_DORMANT;
        return true;
    }
    int skip = (int) late;
    int queued = 0;
    for (int i = 0; i < AL_STREAM_BUFFER_COUNT && skip < layer->frames; ++i) {
        const int frames = layer->frames - skip < AL_STREAM_BUFFER_SAMPLES ? layer->frames - skip : AL_STREAM_BUFFER_SAMPLES;
        alBufferData(inst->streamBuffers[i], inst->streamFormat, layer->pcm + (size_t) skip * channels,
                     frames * channels * (ALsizei) sizeof(int16_t), inst->streamSampleRate);
        alSourceQueueBuffers(inst->alSource, 1, &inst->streamBuffers[i]);
        skip += frames;
        ++queued;
    }
    free(layer->pcm);
    layer->pcm = nullptr;
    // Buffers that got no audio (it was late by more than the prepared amount) refill from the decoder as usual.
    for (int i = queued; i < AL_STREAM_BUFFER_COUNT; ++i) {
        if (!streamFillBuffer(inst, inst->streamBuffers[i])) break;
        alSourceQueueBuffers(inst->alSource, 1, &inst->streamBuffers[i]);
    }
    inst->streamEnded = false;
    if (!inst->paused) inst->pendingStart = true;  // started with this update's batched stream starts
    layer->state = HLD_LAYER_ACTIVE;
    if (hldDormantWakes++ < 8)
        logInfo("Audio: layer %d rejoined at sample %llu (%llu late)\n", inst->soundIndex,
                (unsigned long long) inst->playedSamples, (unsigned long long) late);
    return true;
}

'''


def with_silent_stream_dormancy(code):
    anchor = "static void ensureVorbisLength(SoundInstance* inst) {\n"
    code = replace_once(code, anchor, FORWARD + anchor + "    if (hldLayerBusy(inst)) return;  // its helper is seeking\n")
    anchor = "static void maUpdate(AudioSystem* audio, float deltaTime) {"
    code = replace_once(code, anchor, HELPER + anchor)
    code = replace_once(code, "    if (!inst->active)\n        return;\n\n    alSourceStop(inst->alSource);\n",
                        "    if (!inst->active)\n        return;\n    hldLayerRelease(inst);\n\n    alSourceStop(inst->alSource);\n")
    code = replace_once(code, "    if (inst->streamSampleRate <= 0) return;\n    ensureVorbisLength(inst);\n    double requestedFrame",
                        "    if (inst->streamSampleRate <= 0) return;\n    hldLayerReset(inst);\n    ensureVorbisLength(inst);\n"
                        "    double requestedFrame")
    return replace_once(code, "        if (inst->streaming) {\n            // Recycle any buffers AL has finished with",
                        "        if (inst->streaming) {\n            if (hldStreamDormancy(ma, inst, deltaTime)) continue;\n"
                        "            // Recycle any buffers AL has finished with")
