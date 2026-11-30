#include <math.h>
#include "spatial_grid.h"
#include "stb_ds.h"

enum { MAX_TEST_ROUTE_LEGS = 600 };

static struct {
    char room[64];
    int count;
    struct {
        int first, end, x, y;
        uint32_t buttons;
    } legs[MAX_TEST_ROUTE_LEGS];
    int lastSample;
    unsigned movingFrames;
    bool recordActions;
    int32_t playerObject, dashVar, swordVar;
    unsigned dashFrames, swordFrames;
} testRoute;

static void loadTestRoute(void) {
    testRoute.count = 0;
    FILE* input = fopen("ux0:data/hld-vm/test-route.txt", "r");
    if (input == NULL) return;

    char line[96], extra;
    int count = 0;
    bool valid = fgets(line, sizeof line, input) != NULL &&
                 sscanf(line, "%63s %3d %c", testRoute.room, &count, &extra) == 2 &&
                 count > 0 && count <= MAX_TEST_ROUTE_LEGS;
    int previousEnd = 180;
    bool recordActions = false;
    for (int i = 0; valid && i < count; ++i) {
        int first, end, x, y;
        char button[8];
        const int fields = fgets(line, sizeof line, input) != NULL
            ? sscanf(line, "%4d %4d %3d %3d %7s %c", &first, &end, &x, &y, button, &extra) : 0;
        valid = (fields == 4 || fields == 5) &&
                first >= previousEnd && end > first && end <= 5400 &&
                x >= 0 && x <= 255 && y >= 0 && y <= 255;
        if (!valid) break;
        uint32_t buttons = 0;
        if (fields == 5) {
            if (strcmp(button, "cross") == 0) buttons = SCE_CTRL_CROSS;
            else if (strcmp(button, "square") == 0) buttons = SCE_CTRL_SQUARE;
            else if (strcmp(button, "select") == 0) buttons = SCE_CTRL_SELECT;
            else if (strcmp(button, "start") == 0) buttons = SCE_CTRL_START;
            else if (strcmp(button, "triangl") == 0) buttons = SCE_CTRL_TRIANGLE;
            else if (strcmp(button, "circle") == 0) buttons = SCE_CTRL_CIRCLE;
            else if (strcmp(button, "dleft") == 0) buttons = SCE_CTRL_LEFT;
            else if (strcmp(button, "dright") == 0) buttons = SCE_CTRL_RIGHT;
            else if (strcmp(button, "rtrig") == 0) buttons = SCE_CTRL_RTRIGGER;
            else if (strcmp(button, "ltrig") == 0) buttons = SCE_CTRL_LTRIGGER;
            else {
                valid = false;
                break;
            }
            recordActions = true;
        }
        testRoute.legs[i].first = first;
        testRoute.legs[i].end = end;
        testRoute.legs[i].x = x;
        testRoute.legs[i].y = y;
        testRoute.legs[i].buttons = buttons;
        previousEnd = end;
    }
    valid = valid && fscanf(input, " %c", &extra) == EOF;
    fclose(input);

    if (!valid) {
        logWarn("Vita test route was invalid\n");
        return;
    }
    testRoute.count = count;
    testRoute.lastSample = -1;
    testRoute.recordActions = recordActions;
    testRoute.movingFrames = testRoute.dashFrames = testRoute.swordFrames = 0;
    if (recordActions) {
        testRoute.playerObject = -1;
        testRoute.dashVar = -1;
        testRoute.swordVar = -1;
        for (uint32_t i = 0; i < activeRunner->dataWin->objt.count; ++i) {
            if (strcmp(activeRunner->dataWin->objt.objects[i].name, "char") != 0) continue;
            testRoute.playerObject = (int32_t)i;
            break;
        }
        VMContext* vm = activeRunner->vmContext;
        if (shgeti(vm->varNameMap, "dashing") >= 0) testRoute.dashVar = shget(vm->varNameMap, "dashing");
        if (shgeti(vm->varNameMap, "meleeAttacking") >= 0) testRoute.swordVar = shget(vm->varNameMap, "meleeAttacking");
    }
    logInfo("Vita test route room=%s legs=%d\n", testRoute.room, count);
}

static void reportTestRoute(int frame) {
    const char* actor = "absent";
    float x = 0, y = 0;
    for (ptrdiff_t index = 0; index < arrlen(activeRunner->instances); ++index) {
        const Instance* instance = activeRunner->instances[index];
        if (!instance->active || instance->objectIndex < 0 ||
            (uint32_t)instance->objectIndex >= activeRunner->dataWin->objt.count) continue;
        const char* name = activeRunner->dataWin->objt.objects[instance->objectIndex].name;
        if (strcmp(name, "char") != 0) continue;
        actor = "present";
        x = instance->x;
        y = instance->y;
        break;
    }
    GMLCamera* camera = Runner_getCameraForView(activeRunner, 0);
    if (camera == NULL) {
        logInfo("Vita route frame=%d moved=%u actor=%s x=%f y=%f camera=absent\n",
                frame, testRoute.movingFrames, actor, (double)x, (double)y);
    } else {
        logInfo("Vita route frame=%d moved=%u actor=%s x=%f y=%f camera=%f,%f\n",
                frame, testRoute.movingFrames, actor, (double)x, (double)y,
                (double)camera->viewX, (double)camera->viewY);
    }
    testRoute.movingFrames = 0;
    if (testRoute.recordActions) {
        logInfo("Vita route effects frame=%d dash_frames=%u sword_frames=%u\n",
                frame, testRoute.dashFrames, testRoute.swordFrames);
        testRoute.dashFrames = testRoute.swordFrames = 0;
    }
}

static void countTestRouteEffects(void) {
    if (testRoute.playerObject < 0 || activeRunner->instancesByExactObject == NULL) return;
    Instance** players = activeRunner->instancesByExactObject[testRoute.playerObject];
    for (ptrdiff_t index = 0; index < arrlen(players); ++index) {
        Instance* player = players[index];
        if (!player->active) continue;
        if (testRoute.dashVar >= 0) testRoute.dashFrames += RValue_toBool(Instance_getSelfVar(player, testRoute.dashVar));
        if (testRoute.swordVar >= 0) testRoute.swordFrames += RValue_toBool(Instance_getSelfVar(player, testRoute.swordVar));
        return;
    }
}

static bool applyTestRoute(SceCtrlData* pad) {
    if (testRoute.count == 0 || activeRunner->currentRoom == NULL ||
        strcmp(activeRunner->currentRoom->name, testRoute.room) != 0) return false;

    const int frame = activeRunner->frameCount;
    pad->buttons = 0;
    pad->lx = pad->ly = pad->rx = pad->ry = 128;
    for (int i = 0; i < testRoute.count; ++i) {
        if (frame < testRoute.legs[i].first) break;
        if (frame >= testRoute.legs[i].end) continue;
        pad->lx = (uint8_t)testRoute.legs[i].x;
        pad->ly = (uint8_t)testRoute.legs[i].y;
        pad->buttons = testRoute.legs[i].buttons;
        break;
    }

    if (frame != testRoute.lastSample) {
        if (frame > 0 && frame % 90 == 0) reportTestRoute(frame);
        testRoute.lastSample = frame;
        testRoute.movingFrames += pad->lx != 128 || pad->ly != 128;
        if (testRoute.recordActions) countTestRouteEffects();
    }
    return true;
}

// ===[ Input recording and replay ]===
// Recording (marker ux0:data/hld-vm/record-input): each game frame's controller state, as the game sees it (buttons
// after the rear-touch heal and D-pad shoulder mapping, both sticks) and the player's position before the frame's
// step, 16 bytes per frame, to input-record.bin; every room change is logged with its record index
// ("Vita input record index=N room=...").
// Replay (ux0:data/hld-vm/input-replay.txt: "<room> <first index> <count>", data in input-replay.bin): once that room
// is current, each game frame takes the next recorded state instead of the controller, and the player is placed where
// it was (so the path cannot drift when enemies or timing differ). A diagnostic tool for reproducing a play session.
enum { HLD_INPUT_RECORD_BYTES = 16 };
static int32_t inputPlayerObject = -2;

static Instance* inputPlayer(void) {
    if (inputPlayerObject == -2) {
        inputPlayerObject = -1;
        for (uint32_t i = 0; i < activeRunner->dataWin->objt.count; ++i)
            if (strcmp(activeRunner->dataWin->objt.objects[i].name, "char") == 0) { inputPlayerObject = (int32_t) i; break; }
    }
    if (inputPlayerObject < 0) return NULL;
    Instance** list = activeRunner->instancesByObject[inputPlayerObject];
    for (ptrdiff_t i = 0; i < arrlen(list); ++i) if (list[i]->active) return list[i];
    return NULL;
}
static FILE* inputRecord;
static int inputRecordState = -1, inputRecordLastFrame = -1;
static uint32_t inputRecordIndex;
static char inputRecordRoom[64];

static void recordInput(bool connected, uint32_t buttons, const SceCtrlData* pad) {
    if (inputRecordState < 0) {
        FILE* marker = fopen("ux0:data/hld-vm/record-input", "r");
        inputRecordState = 0;
        if (marker != NULL) {
            fclose(marker);
            inputRecord = fopen("ux0:data/hld-vm/input-record.bin", "wb");
            if (inputRecord != NULL) {
                setvbuf(inputRecord, NULL, _IOFBF, 32768);
                inputRecordState = 1;
                logInfo("Vita input recording on\n");
            }
        }
    }
    if (inputRecordState != 1 || activeRunner == NULL || activeRunner->frameCount == inputRecordLastFrame) return;
    inputRecordLastFrame = activeRunner->frameCount;
    const char* room = activeRunner->currentRoom != NULL ? activeRunner->currentRoom->name : "";
    if (strncmp(room, inputRecordRoom, sizeof(inputRecordRoom) - 1) != 0) {
        snprintf(inputRecordRoom, sizeof(inputRecordRoom), "%s", room);
        logInfo("Vita input record index=%u room=%s frame=%d\n", (unsigned) inputRecordIndex, room, activeRunner->frameCount);
        fflush(inputRecord);
    }
    uint8_t record[HLD_INPUT_RECORD_BYTES];
    const uint32_t seen = connected ? buttons : 0;
    memcpy(record, &seen, 4);
    record[4] = pad->lx; record[5] = pad->ly; record[6] = pad->rx; record[7] = pad->ry;
    const Instance* player = inputPlayer();
    const float position[2] = {player != NULL ? player->x : NAN, player != NULL ? player->y : NAN};
    memcpy(record + 8, position, 8);
    fwrite(record, sizeof(record), 1, inputRecord);
    if ((++inputRecordIndex & 127) == 0) fflush(inputRecord);  // at most ~4 s lost when the app is closed
}

static uint8_t* inputReplay;
static uint32_t inputReplayCount, inputReplayPos;
static int inputReplayLastFrame = -1;
static char inputReplayRoom[64];
static uint32_t inputReplayHeld;

static void loadInputReplay(void) {
    FILE* spec = fopen("ux0:data/hld-vm/input-replay.txt", "r");
    if (spec == NULL) return;
    unsigned first = 0, count = 0;
    const int fields = fscanf(spec, "%63s %u %u", inputReplayRoom, &first, &count);
    fclose(spec);
    if (fields != 3 || count == 0) return;
    FILE* data = fopen("ux0:data/hld-vm/input-replay.bin", "rb");
    if (data == NULL) return;
    inputReplay = (uint8_t*) malloc((size_t) count * HLD_INPUT_RECORD_BYTES);
    if (inputReplay != NULL && fseek(data, (long) first * HLD_INPUT_RECORD_BYTES, SEEK_SET) == 0)
        inputReplayCount = (uint32_t) fread(inputReplay, HLD_INPUT_RECORD_BYTES, count, data);
    fclose(data);
    logInfo("Vita input replay room=%s first=%u frames=%u\n", inputReplayRoom, first, (unsigned) inputReplayCount);
}

static bool applyInputReplay(SceCtrlData* pad) {
    if (inputReplay == NULL || activeRunner == NULL || activeRunner->currentRoom == NULL ||
        strcmp(activeRunner->currentRoom->name, inputReplayRoom) != 0) return false;
    if (activeRunner->frameCount != inputReplayLastFrame) {  // the next recorded frame
        if (inputReplayPos >= inputReplayCount) return false;
        inputReplayLastFrame = activeRunner->frameCount;
        if (activeRunner->frameCount > 0 && activeRunner->frameCount % 90 == 0) reportTestRoute(activeRunner->frameCount);
        float position[2];
        memcpy(position, inputReplay + (size_t) inputReplayPos * HLD_INPUT_RECORD_BYTES + 8, 8);
        Instance* player = inputPlayer();
        if (player != NULL && isfinite(position[0]) && isfinite(position[1]) && (player->x != position[0] || player->y != position[1])) {
            player->x = position[0];  // where the recorded player was before this frame's step
            player->y = position[1];
            SpatialGrid_markInstanceAsDirty(activeRunner->spatialGrid, player);
        }
        if (++inputReplayPos == inputReplayCount) logInfo("Vita input replay finished at frame %d\n", activeRunner->frameCount);
    }
    const uint8_t* record = inputReplay + (size_t) (inputReplayPos - 1) * HLD_INPUT_RECORD_BYTES;  // every poll in a frame sees the same state
    memcpy(&inputReplayHeld, record, 4);
    pad->buttons = inputReplayHeld;
    pad->lx = record[4]; pad->ly = record[5]; pad->rx = record[6]; pad->ry = record[7];
    return true;
}
