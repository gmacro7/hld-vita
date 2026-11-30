"""A raised recessing block draws itself from one native call instead of its GML Draw event.

RecessingScenery's Draw runs for ~29 blocks per Bog frame (~64 us each, ~1.9 ms). A block at full height (the common
case) draws itself (DrawWithXRay: draw_self), the level's floor pattern over its top (DrawFloorPattern), the pattern
again with the shader luminosity raised, a faint outline (draw_rectangle_cheap), and resets alpha and luminosity; a
block whose case result changed this frame flashes (draw_self at luminosity 1). Last it stores caseCheckStore in
lastCaseCheck.

hld_recess_draw() does exactly those calls, through the same builtins (draw_self, draw_sprite_part, draw_sprite_ext,
shader_set_uniform_f, draw_set_alpha, draw_get_colour/alpha) with the scripts' arithmetic, in the same order, and
returns true. It returns false without doing anything (the GML runs) for the editor, debug layer view, the tower rooms,
a block that is not at full height, or any value that is not a number. HLDC_RECESS_DRAW=0 turns it off.
"""

import os

from runtime_verification_source import replace_once

ENTRY = "gml_Object_RecessingScenery_Draw_0"

BUILTINS = r'''
// ===[ Raised recessing blocks draw natively (recess_draw_source.py) ]===
static struct {
    bool ready, ok;
    int32_t debugTools, canEdit, roomT, floorBaked, luma, lastCase, caseStore, height, maxHeight, flip, wid, whitePixel;
    BuiltinFunc drawSelf, drawPart, drawExt, uniformF, setAlpha, getColour, getAlpha, spriteExists, spriteWidth, spriteHeight;
    unsigned drawn, declined;
} hldRd;

static int32_t hldRdVar(Runner* runner, const char* name, bool global) {
    int32_t fallback = -1;
    for (uint32_t i = 0; i < runner->dataWin->vari.variableCount; ++i) {
        const Variable* v = &runner->dataWin->vari.variables[i];
        if (strcmp(v->name, name) != 0 || v->instanceType == INSTANCE_LOCAL || v->varID < 0) continue;
        if ((v->instanceType == INSTANCE_GLOBAL) == global) return v->varID;
        if (fallback < 0) fallback = v->varID;
    }
    return fallback;
}

static bool hldRdNum(RValue v, GMLReal* out) {
    if (v.type != RVALUE_REAL && v.type != RVALUE_INT32 && v.type != RVALUE_BOOL) return false;
    *out = RValue_toReal(v);
    return isfinite(*out);
}

static void hldRdBind(VMContext* ctx) {
    hldRd.ready = true;
    Runner* runner = ctx->runner;
    hldRd.debugTools = hldRdVar(runner, "showDebugTools", true);
    hldRd.canEdit = hldRdVar(runner, "canEdit", true);
    hldRd.roomT = hldRdVar(runner, "roomT", true);
    hldRd.floorBaked = hldRdVar(runner, "floorBakedBackground", true);
    hldRd.luma = hldRdVar(runner, "h_Luma", true);
    hldRd.lastCase = hldRdVar(runner, "lastCaseCheck", false);
    hldRd.caseStore = hldRdVar(runner, "caseCheckStore", false);
    hldRd.height = hldRdVar(runner, "height", false);
    hldRd.maxHeight = hldRdVar(runner, "maxHeight", false);
    hldRd.flip = hldRdVar(runner, "flip", false);
    hldRd.wid = hldRdVar(runner, "wid", false);
    hldRd.whitePixel = -1;
    for (uint32_t i = 0; i < ctx->dataWin->sprt.count; ++i)
        if (ctx->dataWin->sprt.sprites[i].name != nullptr && strcmp(ctx->dataWin->sprt.sprites[i].name, "spr_WhitePixel") == 0) hldRd.whitePixel = (int32_t) i;
    hldRd.drawSelf = VM_findBuiltin(ctx, "draw_self");
    hldRd.drawPart = VM_findBuiltin(ctx, "draw_sprite_part");
    hldRd.drawExt = VM_findBuiltin(ctx, "draw_sprite_ext");
    hldRd.uniformF = VM_findBuiltin(ctx, "shader_set_uniform_f");
    hldRd.setAlpha = VM_findBuiltin(ctx, "draw_set_alpha");
    hldRd.getColour = VM_findBuiltin(ctx, "draw_get_colour");
    hldRd.getAlpha = VM_findBuiltin(ctx, "draw_get_alpha");
    hldRd.spriteExists = VM_findBuiltin(ctx, "sprite_exists");
    hldRd.spriteWidth = VM_findBuiltin(ctx, "sprite_get_width");
    hldRd.spriteHeight = VM_findBuiltin(ctx, "sprite_get_height");
    const int32_t ids[] = {hldRd.debugTools, hldRd.canEdit, hldRd.roomT, hldRd.floorBaked, hldRd.luma, hldRd.lastCase,
                           hldRd.caseStore, hldRd.height, hldRd.maxHeight, hldRd.flip, hldRd.wid, hldRd.whitePixel};
    hldRd.ok = hldRd.drawSelf && hldRd.drawPart && hldRd.drawExt && hldRd.uniformF && hldRd.setAlpha && hldRd.getColour && hldRd.getAlpha && hldRd.spriteExists && hldRd.spriteWidth && hldRd.spriteHeight;
    for (size_t i = 0; i < sizeof(ids) / sizeof(*ids); ++i) hldRd.ok = hldRd.ok && ids[i] >= 0;
    logInfo("HLD recess draw bound=%d\n", (int) hldRd.ok);
}

static inline int hldRdCmp(GMLReal a, GMLReal b, GMLReal eps) { const GMLReal d = a - b; return GMLReal_fabs(d) <= eps ? 0 : (d < 0 ? -1 : 1); }
static inline void hldRdCall(VMContext* ctx, BuiltinFunc f, RValue* args, int32_t n) { RValue r = f(ctx, args, n); RValue_free(&r); }

// draw_set_luminosity(v): shader_set_uniform_f(global.h_Luma, min(v, 0.9))
static void hldRdLuminosity(VMContext* ctx, RValue luma, GMLReal v) {
    RValue a[2] = {luma, RValue_makeReal(v < 0.9 ? v : 0.9)};
    hldRdCall(ctx, hldRd.uniformF, a, 2);
}

// DrawFloorPattern(a0..a5) with the script's arithmetic (GML % is fmod for reals; compares use the epsilon).
static void hldRdPattern(VMContext* ctx, RValue baked, GMLReal sprWid, GMLReal sprHei, GMLReal a0, GMLReal a1, GMLReal a2,
                         GMLReal a3, GMLReal a4, GMLReal a5, GMLReal eps) {
    GMLReal drawX = a4, drawY = a5;
    const GMLReal startX = GMLReal_fmod(a0, sprWid), startY = GMLReal_fmod(a1, sprHei);
    GMLReal sx = startX, sy = startY, widLeft = a2, heiLeft = a3;
    while (hldRdCmp(heiLeft, 0, eps) > 0) {
        GMLReal w = sprWid - sx; if (widLeft < w) w = widLeft; if (w < 1) w = 1;
        GMLReal h = sprHei - sy; if (heiLeft < h) h = heiLeft; if (h < 1) h = 1;
        RValue a[8] = {baked, RValue_makeInt32(0), RValue_makeReal(sx), RValue_makeReal(sy), RValue_makeReal(w),
                       RValue_makeReal(h), RValue_makeReal(drawX), RValue_makeReal(drawY)};
        hldRdCall(ctx, hldRd.drawPart, a, 8);
        drawX += w; sx += w; sx = GMLReal_fmod(sx, sprWid); widLeft -= w;
        if (hldRdCmp(widLeft, 0, eps) <= 0) {
            drawX = a0; widLeft = a2; sx = startX; drawY += h; sy += h; sy = GMLReal_fmod(sy, sprHei); heiLeft -= h;
        }
    }
}

__attribute__((optimize("no-fast-math"))) static RValue builtin_hld_recess_draw(VMContext* ctx, MAYBE_UNUSED RValue* args, MAYBE_UNUSED int32_t argCount) {
    Runner* runner = ctx->runner;
    Instance* inst = ctx->currentCallFrame->self;
    if (runner == nullptr || inst == nullptr || inst->objectIndex == STRUCT_OBJECT_INDEX || ctx->globalScopeInstance == nullptr) return RValue_makeBool(false);
    if (!hldRd.ready) hldRdBind(ctx);
    if (!hldRd.ok) return RValue_makeBool(false);
    const GMLReal eps = runner->mathEpsilon;
    Instance* g = ctx->globalScopeInstance;
    if (RValue_toBool(Instance_getSelfVar(g, hldRd.debugTools)) || RValue_toBool(Instance_getSelfVar(g, hldRd.canEdit))) { ++hldRd.declined; return RValue_makeBool(false); }
    const int32_t room = runner->currentRoomIndex;
    if (room == 61 || room == 86 || room == 132 || room == 129 || room == 63 || room == 72) { ++hldRd.declined; return RValue_makeBool(false); }
    GMLReal height, maxHeight, wid, roomT;
    if (!hldRdNum(Instance_getSelfVar(inst, hldRd.height), &height) || !hldRdNum(Instance_getSelfVar(inst, hldRd.maxHeight), &maxHeight) ||
        !hldRdNum(Instance_getSelfVar(inst, hldRd.wid), &wid) || !hldRdNum(Instance_getSelfVar(g, hldRd.roomT), &roomT) ||
        hldRdCmp(height, maxHeight, eps) != 0) { ++hldRd.declined; return RValue_makeBool(false); }
    const RValue lastCase = Instance_getSelfVar(inst, hldRd.lastCase), store = Instance_getSelfVar(inst, hldRd.caseStore);
    GMLReal lastNum, storeNum;
    if (!hldRdNum(lastCase, &lastNum) || !hldRdNum(store, &storeNum)) { ++hldRd.declined; return RValue_makeBool(false); }
    const RValue baked = Instance_getSelfVar(g, hldRd.floorBaked), luma = Instance_getSelfVar(g, hldRd.luma);
    GMLReal bakedNum, lumaNum;
    if (!hldRdNum(baked, &bakedNum) || !hldRdNum(luma, &lumaNum)) { ++hldRd.declined; return RValue_makeBool(false); }
    if (inst->spriteIndex < 0 || (uint32_t) inst->spriteIndex >= ctx->dataWin->sprt.count) { ++hldRd.declined; return RValue_makeBool(false); }
    const bool flash = hldRdCmp(lastNum, storeNum, eps) != 0 && hldRdCmp(roomT, 5, eps) > 0;
    GMLReal x = inst->x;
    if (RValue_toBool(Instance_getSelfVar(inst, hldRd.flip))) x -= wid;
    // sprite_yoffset as the engine answers it: the origin times image_yscale.
    const GMLReal y = inst->y, yoff = (GMLReal) ctx->dataWin->sprt.sprites[inst->spriteIndex].originY * inst->imageYscale;
    RValue bakedArg[1] = {baked};
    RValue existsR = hldRd.spriteExists(ctx, bakedArg, 1);
    const bool bakedExists = RValue_toBool(existsR); RValue_free(&existsR);
    const GMLReal brightness = bakedExists && hldRdCmp(bakedNum, 240, eps) == 0 ? 0.15 : 0.51;
    GMLReal sprWid = 1, sprHei = 1;
    if (bakedExists) {
        RValue wr = hldRd.spriteWidth(ctx, bakedArg, 1), hr = hldRd.spriteHeight(ctx, bakedArg, 1);
        if (!hldRdNum(wr, &sprWid) || !hldRdNum(hr, &sprHei)) { RValue_free(&wr); RValue_free(&hr); ++hldRd.declined; return RValue_makeBool(false); }
        RValue_free(&wr); RValue_free(&hr);
    }

    hldRdCall(ctx, hldRd.drawSelf, nullptr, 0);
    if (bakedExists) hldRdPattern(ctx, baked, sprWid, sprHei, x, y - wid, wid, wid, x, y - yoff, eps);
    hldRdLuminosity(ctx, luma, brightness);
    if (bakedExists) hldRdPattern(ctx, baked, sprWid, sprHei, x, y - wid, wid, wid, x, y - yoff, eps);
    { RValue a[1] = {RValue_makeReal(0.03)}; hldRdCall(ctx, hldRd.setAlpha, a, 1); }
    {   // draw_rectangle_cheap(x, y - yoff, x + wid, (y - yoff) + wid, 1)
        const GMLReal a0 = x, a1 = y - yoff, a2 = x + wid, a3 = (y - yoff) + wid, thick = 1;
        const GMLReal w = a2 - a0, h = a3 - a1;
        RValue c = hldRd.getColour(ctx, nullptr, 0), al = hldRd.getAlpha(ctx, nullptr, 0);
        const RValue s = RValue_makeReal(hldRd.whitePixel), zero = RValue_makeInt32(0);
        RValue e1[9] = {s, zero, RValue_makeReal(a0), RValue_makeReal(a1), RValue_makeReal(w), RValue_makeReal(thick), zero, c, al};
        hldRdCall(ctx, hldRd.drawExt, e1, 9);
        RValue e2[9] = {s, zero, RValue_makeReal(a0), RValue_makeReal((a1 + h) - thick), RValue_makeReal(w), RValue_makeReal(thick), zero, c, al};
        hldRdCall(ctx, hldRd.drawExt, e2, 9);
        RValue e3[9] = {s, zero, RValue_makeReal(a0), RValue_makeReal(a1 + thick), RValue_makeReal(thick), RValue_makeReal(h - 2 * thick), zero, c, al};
        hldRdCall(ctx, hldRd.drawExt, e3, 9);
        RValue e4[9] = {s, zero, RValue_makeReal(a2 - thick), RValue_makeReal(a1 + thick), RValue_makeReal(thick), RValue_makeReal(h - 2 * thick), zero, c, al};
        hldRdCall(ctx, hldRd.drawExt, e4, 9);
        RValue_free(&c); RValue_free(&al);
    }
    { RValue a[1] = {RValue_makeInt32(1)}; hldRdCall(ctx, hldRd.setAlpha, a, 1); }
    hldRdLuminosity(ctx, luma, 0);
    if (flash) {
        hldRdLuminosity(ctx, luma, 1);
        hldRdCall(ctx, hldRd.drawSelf, nullptr, 0);
        hldRdLuminosity(ctx, luma, 0);
    }
    Instance_setSelfVar(inst, hldRd.lastCase, store);
    ++hldRd.drawn;
    if (runner->frameCount % 900 == 0 && hldRd.drawn > 0) {
        logInfo("HLD recess draw frame=%d drawn=%u declined=%u\n", runner->frameCount, hldRd.drawn, hldRd.declined);
        hldRd.drawn = hldRd.declined = 0;
    }
    return RValue_makeBool(true);
}
'''


def enabled():
    return os.environ.get("HLDC_RECESS_DRAW", "1") == "1"


def with_recess_draw_builtins(code):
    anchor = "static RValue builtin_place_meeting(VMContext* ctx, RValue* args, int32_t argCount) {"
    code = replace_once(code, anchor, BUILTINS + "\n" + anchor)
    register = '    VM_registerBuiltin(ctx, "place_meeting", builtin_place_meeting);'
    return replace_once(code, register, register + '\n    VM_registerBuiltin(ctx, "hld_recess_draw", builtin_hld_recess_draw);')


def gml_source_rewrite(name, text):
    if name != ENTRY or not enabled():
        return text
    return "if (hld_recess_draw())\n{\n    exit;\n}\n" + text
