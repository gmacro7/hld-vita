"""A tiled ParallaxObj draws its tiles from a native loop instead of walking the room grid in GML.

ParallaxObj's Draw (run from ScreenSurfDraw and the background draws) tiles its sprite over the whole room: for every
column and row of the room grid it computes four candidate positions and draws those left of the view's right edge
and above its bottom edge (and, mirrored, right of its left edge and below its top edge). In the Bog the walk is a few
thousand GML iterations per frame (~0.8 ms) and most of the tiles it draws lie wholly off screen.

hld_parallax_tiles(...) receives every value the loop reads (computed by the same GML expressions) and repeats the loop
in C with the same comparisons (GameMaker's epsilon compare), the same order, and PostDrawX/PostDrawY's arithmetic
(banker's round). Each tile is drawn with the real draw_sprite_ext and the same arguments, except a tile whose whole
sprite rectangle lies beyond one edge of clip space under the current world-view-projection: such a quad produces no
pixels (every game vertex shader applies that matrix unchanged), so the draw is skipped, as the renderer's quad cull
would. It returns false (and the GML loop runs) when a value is not a number or the projection is not affine 2D.

HLDC_PARALLAX_TILES=0 turns it off.
"""

import os

from runtime_verification_source import replace_once

ENTRY = "gml_Object_ParallaxObj_Draw_0"

BUILTINS = r'''
// ===[ Tiled parallax layers (parallax_tiles_source.py) ]===
static unsigned hldPtDrawn, hldPtSkipped, hldPtCalls;
static inline int hldPtCmp(GMLReal a, GMLReal b, GMLReal eps) {
    const GMLReal d = a - b;
    return GMLReal_fabs(d) <= eps ? 0 : (d < 0 ? -1 : 1);
}
__attribute__((optimize("no-fast-math"))) static RValue builtin_hld_parallax_tiles(VMContext* ctx, RValue* args, int32_t argCount) {
    if (argCount != 27 || ctx->runner == nullptr || ctx->runner->renderer == nullptr) return RValue_makeBool(false);
    GMLReal v[27];
    for (int i = 0; i < 27; ++i) {
        if (args[i].type != RVALUE_REAL && args[i].type != RVALUE_INT32 && args[i].type != RVALUE_BOOL) return RValue_makeBool(false);
        v[i] = RValue_toReal(args[i]);
        if (!isfinite(v[i])) return RValue_makeBool(false);
    }
    static BuiltinFunc drawExt;
    if (drawExt == nullptr) drawExt = VM_findBuiltin(ctx, "draw_sprite_ext");
    if (drawExt == nullptr) return RValue_makeBool(false);
    // With the renderer on the worker the proxy's projection is not current: draw every tile (the worker's quad cull
    // drops the ones off screen) rather than wait for the worker.
    extern bool hldRendererProxyActive __attribute__((weak));
    const bool noCull = &hldRendererProxyActive != NULL && hldRendererProxyActive;
    const Matrix4f* wvp = &ctx->runner->renderer->gmlMatrices[MATRIX_WORLD_VIEW_PROJECTION];
    if (!noCull && !Matrix4f_isAffine2D(wvp)) return RValue_makeBool(false);
    const GMLReal eps = ctx->runner->mathEpsilon;
    const GMLReal w = v[0], h = v[1], viewX = v[2], viewY = v[3], s = v[4];
    const GMLReal wview = v[6], hview = v[7], roomWid = v[8], roomHei = v[9], postX = v[10], postY = v[11];
    const GMLReal appScale = v[12], maxv = v[14], editorV = v[15], vscale = v[16], appX = v[17], appY = v[18];
    const bool editorCam = RValue_toBool(args[13]);
    const GMLReal tileX = v[19], tileY = v[20], drawX = v[21], drawY = v[22], scale = v[25];
    const int32_t sprite = RValue_toInt32(args[23]);
    if (sprite < 0 || (uint32_t) sprite >= ctx->dataWin->sprt.count) return RValue_makeBool(false);
    const Sprite* spr = &ctx->dataWin->sprt.sprites[sprite];
    const GMLReal mul = editorCam ? maxv / editorV : maxv / vscale;
    const GMLReal xs = scale * s;
    // The sprite's full rectangle around its origin, scaled: it contains the drawn quad.
    const GMLReal ax = -(GMLReal) spr->originX * xs, bx = ((GMLReal) spr->width - spr->originX) * xs;
    const GMLReal ay = -(GMLReal) spr->originY * xs, by = ((GMLReal) spr->height - spr->originY) * xs;
    const GMLReal minDX = ax < bx ? ax : bx, maxDX = ax < bx ? bx : ax, minDY = ay < by ? ay : by, maxDY = ay < by ? by : ay;
    RValue callArgs[9] = {args[23], args[24], RValue_makeReal(0), RValue_makeReal(0), RValue_makeReal(xs), RValue_makeReal(xs),
                          RValue_makeInt32(0), args[26], args[5]};
    // The GML passes scale * s as the product it computes; keep its type.
    if (args[25].type == RVALUE_INT32 && args[4].type == RVALUE_INT32) {
        const int64_t p = (int64_t) args[25].int32 * args[4].int32;
        if (p < INT32_MIN || p > INT32_MAX) return RValue_makeBool(false);
        callArgs[4] = callArgs[5] = RValue_makeInt32((int32_t) p);
    }
    ++hldPtCalls;
    #define HLD_PT_DRAW(PX, PY) do { \
        GMLReal hx = (PX) - postX; hx *= appScale; hx *= mul; hx += appX; hx = GMLReal_bankersRound(hx); \
        GMLReal hy = (PY) - postY; hy *= appScale; hy *= mul; hy += appY; hy = GMLReal_bankersRound(hy); \
        float cx[4], cy[4]; const float qx[2] = {(float) (hx + minDX), (float) (hx + maxDX)}, qy[2] = {(float) (hy + minDY), (float) (hy + maxDY)}; \
        for (int k = 0; k < 4; ++k) Matrix4f_transformPoint(wvp, qx[k & 1], qy[k >> 1], &cx[k], &cy[k]); \
        const bool off = (cx[0] < -1.001f && cx[1] < -1.001f && cx[2] < -1.001f && cx[3] < -1.001f) || \
                         (cx[0] > 1.001f && cx[1] > 1.001f && cx[2] > 1.001f && cx[3] > 1.001f) || \
                         (cy[0] < -1.001f && cy[1] < -1.001f && cy[2] < -1.001f && cy[3] < -1.001f) || \
                         (cy[0] > 1.001f && cy[1] > 1.001f && cy[2] > 1.001f && cy[3] > 1.001f); \
        if (off && !noCull) { ++hldPtSkipped; break; } \
        callArgs[2] = RValue_makeReal(hx); callArgs[3] = RValue_makeReal(hy); \
        RValue hr = drawExt(ctx, callArgs, 9); RValue_free(&hr); ++hldPtDrawn; \
    } while (0)
    const bool tx1 = hldPtCmp(tileX, 1, eps) == 0, ty1 = hldPtCmp(tileY, 1, eps) == 0;
    for (GMLReal col = 0; hldPtCmp(w * col, roomWid + w * 2, eps) <= 0; col += 1) {
        for (GMLReal row = 0; hldPtCmp(h * row, roomHei + h * 2, eps) <= 0; row += 1) {
            const GMLReal rightBound = viewX + wview + w + 8, leftBound = viewX - w - 8;
            const GMLReal downBound = viewY + hview + h + 8, upBound = viewY - h - 8;
            const GMLReal rightX = drawX + w * col, leftX = drawX - w * col, upY = drawY - h * row, downY = drawY + h * row;
            if (tx1 || col == 0) {
                if (ty1 || row == 0) {
                    if (hldPtCmp(rightX, rightBound, eps) < 0 && hldPtCmp(downY, downBound, eps) < 0) HLD_PT_DRAW(rightX, downY);
                    if (col > 0 && hldPtCmp(leftX, leftBound, eps) > 0 && hldPtCmp(downY, downBound, eps) < 0) HLD_PT_DRAW(leftX, downY);
                }
                if (ty1 && row > 0) {
                    if (hldPtCmp(rightX, rightBound, eps) < 0 && hldPtCmp(upY, upBound, eps) > 0) HLD_PT_DRAW(rightX, upY);
                    if (col > 0 && tx1 && hldPtCmp(leftX, leftBound, eps) > 0 && hldPtCmp(upY, upBound, eps) > 0) HLD_PT_DRAW(leftX, upY);
                }
            }
        }
    }
    #undef HLD_PT_DRAW
    if (ctx->runner->frameCount % 900 == 0 && hldPtCalls > 0) {
        logInfo("HLD parallax tiles frame=%d calls=%u drawn=%u skipped=%u\n", ctx->runner->frameCount, hldPtCalls, hldPtDrawn, hldPtSkipped);
        hldPtCalls = hldPtDrawn = hldPtSkipped = 0;
    }
    return RValue_makeBool(true);
}
'''


def enabled():
    return os.environ.get("HLDC_PARALLAX_TILES", "1") == "1"


def with_parallax_tiles_builtins(code):
    anchor = "static RValue builtin_place_meeting(VMContext* ctx, RValue* args, int32_t argCount) {"
    code = replace_once(code, anchor, BUILTINS + "\n" + anchor)
    register = '    VM_registerBuiltin(ctx, "place_meeting", builtin_place_meeting);'
    return replace_once(code, register, register + '\n    VM_registerBuiltin(ctx, "hld_parallax_tiles", builtin_hld_parallax_tiles);')


CALL = ("hld_parallax_tiles(_w, _h, _viewX, _viewY, s, _alpha, view_wview, view_hview, global.roomWid, global.roomHei, "
        "view_xview[0] + global.camXRemainder, view_yview[0] + global.camYRemainder, global.appScale, global.editorCam, "
        "global.maxvscale, global.editorVScale, global.vscale, global.appPos[0], global.appPos[1], tileX, tileY, drawX, drawY, "
        "sprite_index, image_index, scale, image_blend)")


def gml_source_rewrite(name, text):
    if name != ENTRY or not enabled():
        return text
    text = replace_once(text, "if (tileX || tileY)\n{\n", "if (tileX || tileY)\n{\n    if (!" + CALL + ")\n    {\n")
    return replace_once(text, "        _row = 0;\n        _col += 1;\n    }\n}\nelse\n", "        _row = 0;\n        _col += 1;\n    }\n    }\n}\nelse\n")
