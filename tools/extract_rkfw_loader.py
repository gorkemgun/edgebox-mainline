#!/usr/bin/env python3
"""Extract the boot loader (MiniLoaderAll) from a Rockchip RKFW update image.

Usage: extract_rkfw_loader.py update.img loader.bin

On secure-boot (fused) RK3588 boards the BootROM in maskrom mode only runs a
loader signed with the vendor key; generic loaders fail at the second (472)
stage. A vendor update image for a sibling model ships a signed loader. This
only reads the RKFW header; nothing is executed.
"""
import hashlib
import re
import struct
import sys

src, dst = sys.argv[1], sys.argv[2]
with open(src, "rb") as f:
    hdr = f.read(0x66)
    assert hdr[:4] == b"RKFW", "not an RKFW image"
    chip = struct.unpack_from("<I", hdr, 0x15)[0]
    off, size = struct.unpack_from("<II", hdr, 0x19)
    f.seek(off)
    loader = f.read(size)

assert loader[:4] == b"LDR ", "loader header not found"
open(dst, "wb").write(loader)
ddr = re.search(rb"DDR [0-9a-f]{10}[ -~]{0,40}", loader)
print("chip %s, loader %d bytes at %#x, sha256 %s" % (
    chip.to_bytes(4, "little")[::-1].decode(errors="replace"), size, off,
    hashlib.sha256(loader).hexdigest()))
print("ddr blob:", ddr.group().decode() if ddr else "?")
