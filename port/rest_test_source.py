"""Measurement only (HLDC_REST_TEST=1): skip the step events of chosen objects while they are far from the camera.

ux0:data/hld-vm/rest-test.txt lists object names, one per line (read at the first step); a line "margin N" sets the
distance in pixels (default 1.5 views). Their Begin/Step/End step
events do not run while the instance is more than 1.5 views outside the camera's view. This changes game behaviour;
it exists to measure what each kind of far object really costs (compare step_ms with and without it), not to ship.
"""

from runtime_verification_source import replace_once

HELPER = r'''
// ===[ Rest test (rest_test_source.py, measurement only) ]===
static bool* hldRestObjects;
static int hldRestState;  // 0 unread, 1 on, 2 off
static unsigned hldRestSkips;
static float hldRestMargin = -1;  // pixels; -1: 1.5 views

static bool hldRestSkip(Runner* runner, Instance* inst) {
    if (hldRestState == 0) {
        hldRestState = 2;
        FILE* list = fopen("ux0:data/hld-vm/rest-test.txt", "r");
        if (list != NULL) {
            hldRestObjects = safeCalloc(runner->dataWin->objt.count, sizeof(bool));
            char line[96];
            while (fgets(line, sizeof(line), list) != NULL) {
                if (strncmp(line, "margin ", 7) == 0) { hldRestMargin = (float) atof(line + 7); continue; }
                line[strcspn(line, "\r\n ")] = '\0';
                for (uint32_t i = 0; i < runner->dataWin->objt.count; ++i)
                    if (strcmp(runner->dataWin->objt.objects[i].name, line) == 0) { hldRestObjects[i] = true; logInfo("Vita rest test: %s\n", line); }
            }
            fclose(list);
            hldRestState = 1;
        }
    }
    if (hldRestState != 1 || inst->objectIndex < 0 || (uint32_t) inst->objectIndex >= runner->dataWin->objt.count ||
        !hldRestObjects[inst->objectIndex]) return false;
    const GMLCamera* camera = Runner_getCameraForView(runner, 0);
    if (camera == nullptr) return false;
    const float mx = hldRestMargin >= 0 ? hldRestMargin : camera->viewWidth * 1.5f;
    const float my = hldRestMargin >= 0 ? hldRestMargin : camera->viewHeight * 1.5f;
    const bool far = inst->x < camera->viewX - mx || inst->x > camera->viewX + camera->viewWidth + mx ||
                     inst->y < camera->viewY - my || inst->y > camera->viewY + camera->viewHeight + my;
    if (far && ++hldRestSkips % 30000 == 0) logInfo("Vita rest test skipped %u steps\n", hldRestSkips);
    return far;
}

'''


def with_rest_test(code):
    anchor = "void Runner_executeEventForAll(Runner* runner, int32_t eventType, int32_t eventSubtype) {"
    code = replace_once(code, anchor, HELPER + anchor)
    return replace_once(code, "            if (!inst->active) continue;\n            Runner_executeEvent(runner, inst, eventType, eventSubtype);",
                        "            if (!inst->active) continue;\n            if (eventType == EVENT_STEP && hldRestSkip(runner, inst)) continue;\n"
                        "            Runner_executeEvent(runner, inst, eventType, eventSubtype);")
