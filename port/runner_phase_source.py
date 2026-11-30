"""Profiling builds only (HLDC_RUNNER_PHASES=1): time the engine's own per-instance work inside Runner_step.

Logs every 90 frames the per-frame ms of: saving x/yprevious, animation, alarms, the motion loop (friction, gravity,
speed), outside-room/view events, view following, and destroyed-instance cleanup.
"""

from runtime_verification_source import replace_once


def with_runner_phases(code):
    marks = [
        ("    // Save xprevious/yprevious and path_positionprevious for all active instances\n", 0),
        ("    // Advance image_index by image_speed for all active instances\n", 1),
        ("    // Scroll backgrounds\n    Runner_scrollBackgrounds(runner);\n", 2),
        ("    // Execute Begin Step for all instances\n", 3),
        ("    // Process alarms.", 4),
        ("    RunnerKeyboardState* kb = runner->keyboard;\n", 5),
        ("    // Apply motion: friction, gravity, then x += hspeed, y += vspeed\n", 6),
        ("    Physics_step(runner);\n", 7),
        ("    // Dispatch collision events\n", 8),
        ("    // Update view following\n    updateViews(runner);\n", 9),
        ("    Runner_cleanupDestroyedInstances(runner);\n", 10),
        ("    Runner_sweepDeadStructs(runner);\n", 11),
    ]
    names = ["prev", "anim", "scroll_layers_timers", "begin_step", "alarms", "input_normal_step", "motion",
             "physics_outside_async", "collision_end_step", "views", "cleanup"]
    header = ('static uint64_t hldPhaseNs[16], hldPhaseAt;\nstatic int hldPhaseLast = -1;\nstatic const char* const hldPhaseNames[] = {'
              + ", ".join(f'"{n}"' for n in names) + '};\n'
              'static inline void hldPhase(int mark) {\n'
              '    const uint64_t now = nowNanos();\n'
              '    if (hldPhaseLast >= 0) hldPhaseNs[hldPhaseLast] += now - hldPhaseAt;\n'
              '    hldPhaseLast = mark; hldPhaseAt = now;\n}\n'
              'static void hldPhaseReport(Runner* runner) {\n'
              '    hldPhaseLast = -1;\n'
              '    if (runner->frameCount <= 0 || runner->frameCount % 90 != 0) return;\n'
              '    logInfo("Vita runner phases frame=%d", runner->frameCount);\n'
              f'    for (int i = 0; i < {len(names)}; ++i) logInfo(" %s=%.3f", hldPhaseNames[i], hldPhaseNs[i] / 90e6);\n'
              '    logInfo(" instances=%d\\n", (int) arrlen(runner->instances));\n'
              '    memset(hldPhaseNs, 0, sizeof(hldPhaseNs));\n}\n')
    pre = """    rebuildDrawableCacheIfDirty(runner);
    Drawable* drawables = runner->cachedDrawables;
    int32_t drawableCount = (int32_t) arrlen(drawables);

    // The default target for Pre Draw precedes the application surface pass.
    beginGuiPass(runner, windowW, windowH, windowW, windowH, RENDER_TARGET_HOST_FRAMEBUFFER);
    fireDrawSubtype(runner, drawables, drawableCount, DRAW_PRE);
    endGuiPass(runner);
}"""
    if pre in code:
        code = replace_once(code, pre, """    static uint64_t hldPreNs[4]; static unsigned hldPreFrames;
    uint64_t hldT0 = nowNanos();
    rebuildDrawableCacheIfDirty(runner);
    Drawable* drawables = runner->cachedDrawables;
    int32_t drawableCount = (int32_t) arrlen(drawables);
    uint64_t hldT1 = nowNanos();

    // The default target for Pre Draw precedes the application surface pass.
    beginGuiPass(runner, windowW, windowH, windowW, windowH, RENDER_TARGET_HOST_FRAMEBUFFER);
    uint64_t hldT2 = nowNanos();
    fireDrawSubtype(runner, drawables, drawableCount, DRAW_PRE);
    uint64_t hldT3 = nowNanos();
    endGuiPass(runner);
    uint64_t hldT4 = nowNanos();
    hldPreNs[0] += hldT1 - hldT0; hldPreNs[1] += hldT2 - hldT1; hldPreNs[2] += hldT3 - hldT2; hldPreNs[3] += hldT4 - hldT3;
    if (++hldPreFrames % 90 == 0) {
        logInfo("Vita draw pre rebuild=%.3f begin_gui=%.3f pre_events=%.3f end_gui=%.3f drawables=%d\\n", hldPreNs[0] / 90e6,
                hldPreNs[1] / 90e6, hldPreNs[2] / 90e6, hldPreNs[3] / 90e6, drawableCount);
        memset(hldPreNs, 0, sizeof(hldPreNs));
    }
}""")
    anchor = "void Runner_step(Runner* runner) {"
    code = replace_once(code, anchor, header + anchor)
    start = code.index(anchor)
    for text, mark in marks:
        position = code.index(text, start)
        if mark < len(names):
            # the phase that starts here; the next mark ends it
            code = code[:position] + f"    hldPhase({mark});\n" + code[position:]
        else:
            code = code[:position + len(text)] + "    hldPhaseReport(runner);\n" + code[position + len(text):]
    return code
