"""Profiling builds only (HLDC_RENDER_PROFILE=1): main-thread time spent inside each renderer entry point.

Every RendererVtable function is wrapped (outermost call timed; calls the renderer makes into its own vtable count
toward the caller). Every 90 frames: total renderer ms per frame and the costliest entries with their call counts.
It answers how much drawing work a render thread could take off the game thread.
"""

import re
from pathlib import Path

from runtime_verification_source import replace_once

DECL = re.compile(r"^\s*(?P<ret>[A-Za-z_][\w ]*?\*?)\s*\(\*(?P<name>\w+)\)\((?P<params>[^;]*)\);", re.MULTILINE)


def _entries(header):
    end = header.index("} RendererVtable;")
    body = header[header.rindex("typedef struct {", 0, end):end]
    out = []
    for m in DECL.finditer(body):
        params = m.group("params").strip()
        names = [] if params == "void" else [re.split(r"[\s\*]+", p.strip())[-1] for p in params.split(",")]
        out.append((m.group("ret").strip(), m.group("name"), params, names))
    return out


def with_renderer_profile(code, header_text):
    entries = _entries(header_text)
    assert len(entries) > 60, len(entries)
    lines = ["// ===[ Renderer entry profile (renderer_profile_source.py) ]===",
             "uint64_t nowNanos(void);",
             f"enum {{ HLD_RP_COUNT = {len(entries)} }};",
             "static RendererVtable hldRpOrig;",
             "static uint64_t hldRpNanos[HLD_RP_COUNT];",
             "static unsigned hldRpCalls[HLD_RP_COUNT];",
             "static int hldRpDepth;",
             "static const char* const hldRpNames[HLD_RP_COUNT] = {" + ", ".join(f'"{e[1]}"' for e in entries) + "};",
             "static void hldRpReport(Renderer* renderer);"]
    for index, (ret, name, params, names) in enumerate(entries):
        call = f"hldRpOrig.{name}({', '.join(names)})"
        report = "hldRpReport(renderer); " if name == "endFrameEnd" else ""
        if ret == "void":
            body = (f"{{ const bool outer = hldRpDepth++ == 0; const uint64_t t = outer ? nowNanos() : 0; {call}; "
                    f"if (outer) {{ hldRpNanos[{index}] += nowNanos() - t; ++hldRpCalls[{index}]; }} --hldRpDepth; {report}}}")
        else:
            body = (f"{{ const bool outer = hldRpDepth++ == 0; const uint64_t t = outer ? nowNanos() : 0; {ret} r = {call}; "
                    f"if (outer) {{ hldRpNanos[{index}] += nowNanos() - t; ++hldRpCalls[{index}]; }} --hldRpDepth; {report}return r; }}")
        lines.append(f"static {ret} hldRp_{name}({params}) {body}")
    lines.append("static void hldRpInstall(RendererVtable* vtable) {")
    lines.append("    hldRpOrig = *vtable;")
    for ret, name, params, names in entries:
        lines.append(f"    if (vtable->{name} != nullptr) vtable->{name} = hldRp_{name};")
    lines.append("}")
    lines.append(r'''static void hldRpReport(Renderer* renderer) {
    const int frame = renderer->runner != nullptr ? renderer->runner->frameCount : 0;
    if (frame <= 0 || frame % 90 != 0) return;
    uint64_t total = 0;
    for (int i = 0; i < HLD_RP_COUNT; ++i) total += hldRpNanos[i];
    logInfo("HLD renderer frame=%d total_ms=%.3f\n", frame, total / 90e6);
    for (int rank = 0; rank < 14; ++rank) {
        int best = -1;
        for (int i = 0; i < HLD_RP_COUNT; ++i) if (hldRpNanos[i] && (best < 0 || hldRpNanos[i] > hldRpNanos[best])) best = i;
        if (best < 0) break;
        logInfo("HLD renderer entry ms=%.3f calls=%.1f %s\n", hldRpNanos[best] / 90e6, hldRpCalls[best] / 90.0, hldRpNames[best]);
        hldRpNanos[best] = 0;
    }
    memset(hldRpNanos, 0, sizeof(hldRpNanos));
    memset(hldRpCalls, 0, sizeof(hldRpCalls));
}''')
    helper = "\n".join(lines) + "\n"
    anchor = "static RendererVtable glVtable;\n"
    code = replace_once(code, anchor, anchor + helper)
    start = code.index("Renderer* GLRenderer_create(void) {")
    ret = code.index("    return (Renderer*) modernGl;\n", start)
    return code[:ret] + "    hldRpInstall(&glVtable);\n" + code[ret:]
