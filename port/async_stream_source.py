"""Music and ambience streams open in the background and play from memory.

Every music layer and positional ambience loop is a Vorbis stream. Starting one opened the .ogg on the game's thread
and decoded its first four buffers there (40-65 ms each; town starts about six at once), and every refill afterwards
read the file from the memory card on the audio thread. When the card was busy (a texture page loading, sounds being
prefetched) a refill could wait 0.4-2.2 s, and the game waited for the audio thread.

Now starting a stream only creates its voice; a loader thread (core 2) reads the whole .ogg into memory (they are
40 KB-1.7 MB; town's ten or so streams hold about 7 MB) and decodes the first buffers. The audio update installs it
and starts the voice with the next batch of stream starts, a frame or two later; until then the voice counts as
playing (streams always do) and reports position 0. From then on refills decode from memory and never touch the card.
The file's memory is freed with the voice.
"""

from runtime_verification_source import replace_once

HELPER = r'''
// ===[ Streams opened in the background, played from memory ]===
static bool hldBgRead(FILE* file, void* buffer, size_t bytes);  // effect_buffer_cache_source
enum { HLD_STREAM_LOADING = 1, HLD_STREAM_READY = 2, HLD_STREAM_FAILED = 3, HLD_STREAM_CANCELLED = 4 };
typedef struct {
    volatile int state;
    bool installed;
    char path[256];
    uint8_t* data;          // the whole .ogg (stb_vorbis_open_memory reads it in place)
    stb_vorbis* decoder;
    int16_t* pcm;           // the first buffers, decoded by the loader
    int frames, channels, rate;
} HldStreamJob;
static HldStreamJob* hldStreamJobs[MAX_SOUND_INSTANCES];
static SoundInstance* hldStreamBase;
static HldStreamJob* volatile hldStreamQueue[64];
static volatile unsigned hldStreamHead, hldStreamTail;
static SceUID hldStreamThread = -1;
static unsigned hldStreamLoads;

static void hldStreamJobFree(HldStreamJob* job) {
    if (job == NULL) return;
    if (!job->installed && job->decoder != NULL) stb_vorbis_close(job->decoder);
    free(job->pcm);
    free(job->data);
    free(job);
}

static int hldStreamWorker(SceSize args, void* argp) {
    (void) args; (void) argp;
    for (;;) {
        if (hldStreamHead == __atomic_load_n(&hldStreamTail, __ATOMIC_ACQUIRE)) { sceKernelDelayThread(2000); continue; }
        HldStreamJob* job = hldStreamQueue[hldStreamHead % 64];
        __atomic_store_n(&hldStreamHead, hldStreamHead + 1, __ATOMIC_RELEASE);
        const uint64_t start = nowNanos();
        bool ok = false;
        FILE* file = fopen(job->path, "rb");
        long size = -1;
        if (file != NULL && fseek(file, 0, SEEK_END) == 0) { size = ftell(file); fseek(file, 0, SEEK_SET); }
        if (size > 0 && size < (32l << 20)) job->data = (uint8_t*) malloc((size_t) size);
        if (job->data != NULL && hldBgRead(file, job->data, (size_t) size)) {
            int error = 0;
            job->decoder = stb_vorbis_open_memory(job->data, (int) size, &error, NULL);
            if (job->decoder != NULL) {
                const stb_vorbis_info info = stb_vorbis_get_info(job->decoder);
                job->channels = info.channels;
                job->rate = (int) info.sample_rate;
                const int capacity = AL_STREAM_BUFFER_COUNT * AL_STREAM_BUFFER_SAMPLES;
                job->pcm = (int16_t*) malloc((size_t) capacity * (size_t) (job->channels > 0 ? job->channels : 1) * sizeof(int16_t));
                if (job->pcm != NULL && job->channels > 0 && job->rate > 0) {
                    job->frames = stb_vorbis_get_samples_short_interleaved(job->decoder, job->channels, job->pcm, capacity * job->channels);
                    ok = job->frames > 0;
                }
            }
        }
        if (file != NULL) fclose(file);
        int loading = HLD_STREAM_LOADING;
        if (!__atomic_compare_exchange_n(&job->state, &loading, ok ? HLD_STREAM_READY : HLD_STREAM_FAILED, false,
                                         __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE))
            hldStreamJobFree(job);  // its voice was stopped meanwhile
        if (hldStreamLoads++ < 16)
            logInfo("Audio: stream %s loaded in background ok=%d bytes=%ld ms=%.1f\n", job->path, (int) ok, size, (nowNanos() - start) * 1e-6);
    }
    return 0;
}

// maPlaySound, streaming branch: set the voice up without its decoder and queue the file. False: open it here.
static bool hldStreamDefer(AlAudioSystem* ma, SoundInstance* slot, const char* path, bool loop) {
    if (path == NULL || strlen(path) >= sizeof(((HldStreamJob*) 0)->path)) return false;
    const size_t length = strlen(path);
    if (length < 4 || strcmp(path + length - 4, ".ogg") != 0) return false;  // WAV streams keep their file path
    if (hldStreamThread < 0) {
        hldStreamBase = ma->instances;
        hldStreamThread = sceKernelCreateThread("HldStreamLoad", hldStreamWorker, 105, 0x10000, 0, SCE_KERNEL_CPU_MASK_USER_2, NULL);
        if (hldStreamThread >= 0 && sceKernelStartThread(hldStreamThread, 0, NULL) < 0) {
            sceKernelDeleteThread(hldStreamThread);
            hldStreamThread = -1;
        }
        if (hldStreamThread < 0) return false;
    }
    if (hldStreamTail - __atomic_load_n(&hldStreamHead, __ATOMIC_ACQUIRE) >= 63) return false;
    HldStreamJob* job = (HldStreamJob*) calloc(1, sizeof(HldStreamJob));
    if (job == NULL) return false;
    snprintf(job->path, sizeof(job->path), "%s", path);
    job->state = HLD_STREAM_LOADING;
    alGetError();
    alGenSources(1, &slot->alSource);
    alGenBuffers(AL_STREAM_BUFFER_COUNT, slot->streamBuffers);
    if (alGetError() != AL_NO_ERROR) { free(job); return false; }
    slot->streaming = true;
    slot->loop = loop;
    slot->vorbis = nullptr;
    slot->wavFile = nullptr;
    slot->decodeScratch = nullptr;
    slot->streamChannels = 0;
    slot->streamSampleRate = 0;  // position reads say 0 and seeks do nothing until the file is in
    slot->streamLengthSamples = 0;
    slot->streamLengthSeconds = 0.0f;
    hldStreamJobs[slot - ma->instances] = job;
    hldStreamQueue[hldStreamTail % 64] = job;
    __atomic_store_n(&hldStreamTail, hldStreamTail + 1, __ATOMIC_RELEASE);
    return true;
}

// Audio update, streaming voices: true while the file is still loading (nothing to refill yet).
static bool hldStreamResolve(AlAudioSystem* ma, SoundInstance* inst) {
    if (hldStreamBase == NULL) return false;
    HldStreamJob* job = hldStreamJobs[inst - ma->instances];
    if (job == NULL || job->installed) return false;
    const int state = __atomic_load_n(&job->state, __ATOMIC_ACQUIRE);
    if (state == HLD_STREAM_LOADING) return true;
    if (state != HLD_STREAM_READY) {  // the file could not be read: the voice ends
        inst->streamEnded = true;
        inst->loop = false;
        return false;
    }
    inst->vorbis = job->decoder;
    inst->streamChannels = job->channels;
    inst->streamSampleRate = job->rate;
    inst->streamFormat = job->channels == 2 ? AL_FORMAT_STEREO16 : AL_FORMAT_MONO16;
    inst->streamLengthSamples = HLD_VORBIS_LENGTH_UNREAD;  // measured on first need, from memory
    inst->streamLengthSeconds = 0.0f;
    inst->decodeScratch = (int16_t*) safeMalloc((size_t) AL_STREAM_BUFFER_SAMPLES * job->channels * sizeof(int16_t));
    inst->playedSamples = 0;
    inst->streamEnded = false;
    job->installed = true;
    int queued = 0;
    for (int i = 0, at = 0; i < AL_STREAM_BUFFER_COUNT && at < job->frames; ++i) {
        const int frames = job->frames - at < AL_STREAM_BUFFER_SAMPLES ? job->frames - at : AL_STREAM_BUFFER_SAMPLES;
        alBufferData(inst->streamBuffers[i], inst->streamFormat, job->pcm + (size_t) at * job->channels,
                     frames * job->channels * (ALsizei) sizeof(int16_t), job->rate);
        alSourceQueueBuffers(inst->alSource, 1, &inst->streamBuffers[i]);
        at += frames;
        ++queued;
    }
    for (int i = queued; i < AL_STREAM_BUFFER_COUNT; ++i) {  // a short sound: the rest refill as usual (loops wrap)
        if (!streamFillBuffer(inst, inst->streamBuffers[i])) { inst->streamEnded = true; break; }
        alSourceQueueBuffers(inst->alSource, 1, &inst->streamBuffers[i]);
    }
    free(job->pcm);
    job->pcm = NULL;
    if (!inst->paused) inst->pendingStart = true;  // with this update's batched stream starts
    return true;
}

// releaseInstance: a stream still loading is left to the loader to free; a loaded one frees its file memory.
static void hldStreamRelease(SoundInstance* inst) {
    if (hldStreamBase == NULL) return;
    const ptrdiff_t slot = inst - hldStreamBase;
    if (slot < 0 || slot >= MAX_SOUND_INSTANCES || hldStreamJobs[slot] == NULL) return;
    HldStreamJob* job = hldStreamJobs[slot];
    hldStreamJobs[slot] = NULL;
    int loading = HLD_STREAM_LOADING;
    if (__atomic_compare_exchange_n(&job->state, &loading, HLD_STREAM_CANCELLED, false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) return;
    if (job->installed) {
        if (inst->vorbis != nullptr) stb_vorbis_close((stb_vorbis*) inst->vorbis);  // before its data goes
        inst->vorbis = nullptr;
    }
    hldStreamJobFree(job);
}

'''


def with_async_streams(code):
    assert "static bool hldBgRead(FILE*" in code, "needs effect_buffer_cache_source (hldBgRead)"
    anchor = "static void maUpdate(AudioSystem* audio, float deltaTime) {"
    code = replace_once(code, anchor, HELPER + anchor)
    # Play: asset and audio_create_stream streams of .ogg files open in the background.
    code = replace_once(code, "    if (streamPath != nullptr) {\n        if (resolverStart != 0) decoderStart = nowNanos();\n",
                        "    if (streamPath != nullptr && hldStreamDefer(ma, slot, streamPath, loop)) {\n"
                        "        free(assetStreamPath);\n"
                        "        assetStreamPath = nullptr;\n"
                        "    } else if (streamPath != nullptr) {\n        if (resolverStart != 0) decoderStart = nowNanos();\n")
    # Update: a stream waits for its file before anything else touches it.
    code = replace_once(code, "        if (inst->streaming) {\n            if (hldStreamDormancy(ma, inst, deltaTime)) continue;\n",
                        "        if (inst->streaming) {\n            if (hldStreamResolve(ma, inst)) continue;\n"
                        "            if (hldStreamDormancy(ma, inst, deltaTime)) continue;\n")
    # Release: forward declaration (releaseInstance comes first in the file) and the hook.
    code = replace_once(code, "    if (!inst->active)\n        return;\n    hldLayerRelease(inst);\n",
                        "    if (!inst->active)\n        return;\n    hldLayerRelease(inst);\n    hldStreamRelease(inst);\n")
    code = replace_once(code, "static bool hldLayerBusy(const SoundInstance* inst);\n",
                        "static bool hldLayerBusy(const SoundInstance* inst);\nstatic void hldStreamRelease(SoundInstance* inst);\n")
    prefetch = "    if (!hldPrefetchAmbience || data == nullptr"
    if prefetch in code:
        code = replace_once(code, prefetch, "    if (1 /* streams load themselves in the background */ || !hldPrefetchAmbience || data == nullptr")
    return code
