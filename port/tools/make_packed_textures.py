#!/usr/bin/env python3
"""Pack textures.bin into texturez.bin: every page as LZ4 strips (page_strips.h), so the Vita reads far less from the
memory card and unpacks each page on several cores.

  "HLZB" u32 pages, then pages x { u32 offset u32 bytes }, then the records.
  A BC3 page is an "HLB2" record: the HLZ1 layout with one "row" of width*4 bytes per row of 4x4 blocks, its blocks
  already in the GPU's (Morton) order, so the Vita unpacks straight into the texture.
  A page kept lossless is its pagez/pNNN.hlz file (HLZ3) unchanged.

Usage: make_packed_textures.py textures.bin pagez/ texturez.bin"""
import multiprocessing
import os
import struct
import sys
from pathlib import Path

import lz4.block
import numpy as np

PVR_V3, PVR_HEADER, BC3, STRIPS = 0x03525650, 52, 11, 12



def spread(values):
    """Bits 0, 1, 2... of each value moved to bits 0, 2, 4..."""
    result = np.zeros_like(values)
    for bit in range(12):
        result |= ((values >> bit) & 1) << (2 * bit)
    return result


def swizzled(blocks, across, down):
    """16-byte blocks in row order -> the order of a swizzled GXM texture: Morton inside squares of the shorter side,
    the squares one after another. Column bits are the odd ones."""
    side = min(across, down)
    bits = side.bit_length() - 1
    y, x = np.mgrid[0:down, 0:across]
    order = (spread(x & (side - 1)) << 1 | spread(y & (side - 1))) + (((x >> bits) + (y >> bits)) << (2 * bits))
    source = np.frombuffer(blocks, dtype=np.uint8).reshape(-1, 16)
    result = np.empty_like(source)
    result[order.ravel()] = source
    return result.tobytes()


def pack(job):
    source, pages, page, offset, size = job
    with open(source, "rb") as stream:
        stream.seek(offset)
        data = stream.read(size)
    lossless = Path(pages) / f"p{page:03d}.hlz"
    if struct.unpack_from("<I", data)[0] != PVR_V3:
        return lossless.read_bytes() if lossless.is_file() else b""
    form, = struct.unpack_from("<Q", data, 8)
    height, width = struct.unpack_from("<II", data, 24)
    metadata, = struct.unpack_from("<I", data, 48)
    blocks = data[PVR_HEADER:]
    if form != BC3 or metadata != 0 or min(width, height) < 32 or \
            width & (width - 1) or height & (height - 1) or len(blocks) != width * height:
        return b""  # the Vita keeps reading this page from textures.bin
    blocks = swizzled(blocks, width // 4, height // 4)
    rows, row_bytes = height // 4, width * 4
    per = -(-rows // min(STRIPS, rows))
    header, strips = [], []
    for first in range(0, rows, per):
        count = min(per, rows - first)
        raw = blocks[first * row_bytes:(first + count) * row_bytes]
        strip = lz4.block.compress(raw, mode="high_compression", compression=12, store_size=False)
        if lz4.block.decompress(strip, uncompressed_size=len(raw)) != raw:
            raise RuntimeError(f"page {page}: strip does not unpack to its source")
        header.append(struct.pack("<III", first, count, len(strip)))
        strips.append(strip)
    return b"HLB2" + struct.pack("<III", width, rows, len(strips)) + b"".join(header) + b"".join(strips)


def main():
    source, pages, output = map(Path, sys.argv[1:])
    jobs = []
    with source.open("rb") as stream:
        count, = struct.unpack("<I", stream.read(4))
        for page in range(count):
            size, = struct.unpack("<I", stream.read(4))
            jobs.append((source, pages, page, stream.tell(), size))
            stream.seek(size, 1)
    with multiprocessing.Pool(min(8, os.cpu_count() or 1)) as pool:
        records = pool.map(pack, jobs, chunksize=2)
    at, table = 8 + 8 * count, []
    for record in records:
        table.append(struct.pack("<II", at if record else 0, len(record)))
        at += len(record)
    staged = output.with_suffix(".part")
    with staged.open("wb") as stream:
        stream.write(b"HLZB" + struct.pack("<I", count) + b"".join(table) + b"".join(records))
    staged.replace(output)
    print(f"packed {sum(map(bool, records))} of {count} pages, {at / 1e6:.0f} MB (from {source.stat().st_size / 1e6:.0f} MB)")


if __name__ == "__main__":
    main()
