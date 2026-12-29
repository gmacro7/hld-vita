#!/usr/bin/env python3
"""Write pagez/pNNN.hlz for every data.win texture page: the page decoded to RGBA (8-bit, non-interlaced PNGs only)
and split into whole-row strips, each an LZ4 block (page_strips.h has the layout). The Vita decodes the strips on
several cores at once instead of inflating one PNG stream.

Usage: make-page-strips.py data.win out_dir [--strips 12]"""

import argparse
import io
import mmap
import multiprocessing
import os
import struct
import sys
from pathlib import Path

import lz4.block
import numpy as np
from PIL import Image


def find_pages(data):
    offset = 8
    while offset < len(data):
        name, size = struct.unpack_from("<4sI", data, offset)
        if name == b"TXTR":
            count = struct.unpack_from("<I", data, offset + 8)[0]
            return struct.unpack_from(f"<{count}I", data, offset + 12)
        offset += 8 + size
    raise SystemExit("No TXTR chunk")


def write_page(job):
    """Convert one page in a worker process; returns the size written, or None for a page that is not 8-bit RGBA."""
    page, entry, options = job
    with open(options.data, "rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
        blob = struct.unpack_from("<I", data, entry + 4)[0]
        end = data.find(b"IEND", blob) + 8
        png = data[blob:end]
    width, height, depth, colour, _, _, interlace = struct.unpack_from(">IIBBBBB", png, 16)
    if (depth, colour, interlace) != (8, 6, 0):
        return None
    image = Image.open(io.BytesIO(png))
    assert image.mode == "RGBA" and image.size == (width, height)
    raw = image.tobytes()
    pixels = np.frombuffer(raw, dtype=np.uint8).reshape(height, width * 4)
    filtered = pixels.copy()
    filtered[:, 4:] = pixels[:, 4:] - pixels[:, :-4]  # uint8 arithmetic wraps mod 256
    delta = filtered.tobytes()
    strips = min(options.strips, height)
    rows = -(-height // strips)
    header, blocks = [], []
    for first in range(0, height, rows):
        n = min(rows, height - first)
        span = slice(first * width * 4, (first + n) * width * 4)
        block = lz4.block.compress(raw[span], mode="high_compression", compression=12, store_size=False)
        flag = 0
        if not options.plain:
            other = lz4.block.compress(delta[span], mode="high_compression", compression=12, store_size=False)
            if len(block) - len(other) >= options.min_saving:
                block, flag = other, 0x80000000
        header.append(struct.pack("<III", first, n | flag, len(block)))
        blocks.append(block)
    body = (b"HLZ1" if options.plain else b"HLZ3") + struct.pack("<III", width, height, len(blocks)) + b"".join(header) + b"".join(blocks)
    (Path(options.out) / f"p{page:03d}.hlz").write_bytes(body)
    return len(body)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("data")
    parser.add_argument("out")
    parser.add_argument("--strips", type=int, default=12)
    parser.add_argument("--plain", action="store_true", help="HLZ1: rows stored as is")
    parser.add_argument("--min-saving", type=int, default=40 << 10,
                        help="HLZ3: a strip is stored filtered only when that saves at least this many bytes")
    parser.add_argument("--jobs", type=int, default=min(8, os.cpu_count() or 1), help="pages converted at the same time")
    options = parser.parse_args()

    with open(options.data, "rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
        entries = find_pages(data)
    Path(options.out).mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
    from progress import Bar
    bar = Bar(len(entries), "page strips written")
    total = 0
    with multiprocessing.Pool(options.jobs) as pool:
        for page, size in enumerate(pool.imap(write_page, [(n, entry, options) for n, entry in enumerate(entries)])):
            if size is None:
                print(f"page {page}: not 8-bit RGBA, skipped", file=sys.stderr)
            total += size or 0
            bar.update(page + 1)
    bar.finish(False)
    print(f"wrote {len(entries)} pages, {total / 2**20:.0f} MB")


if __name__ == "__main__":
    main()
