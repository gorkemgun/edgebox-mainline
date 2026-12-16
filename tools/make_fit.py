#!/usr/bin/env python3
"""Build a bootable FIT for the VMOS Edge L1 from the vendor's signed boot FIT.

The vendor U-Boot is affected by CVE-2021-27138 (FIT unit-address shadowing):
it verifies the RSA-signed configuration against /images/kernel but loads the
data of a sibling node named /images/kernel@1 if that node comes first. This
tool inserts two shadow nodes in front of the originals:

  kernel@1   -> our Image
  ramdisk@1  -> our DTB, with its load address set to the FDT address

U-Boot loads ramdisk images before the FDT and then uses the FDT that is already
at the FDT address (it put the vendor DTB from the `resource` image there at
init). Loading our DTB as the "ramdisk" to that address is what makes the kernel
see our device tree. Everything else (including `resource`) is kept byte-for-byte,
because U-Boot hash-checks `resource` at init and falls back to the vendor FDT
if it is damaged.

Usage: make_fit.py VENDOR_FIT IMAGE DTB OUT [--fdt-addr 0x08300000]
"""
import argparse
import hashlib
import struct

PART_SIZE = 64 * 1024 * 1024   # eMMC "boot" partition (p3)
DATA_START = 0x1200            # first data byte in the vendor FIT
FDT_BEGIN_NODE, FDT_END_NODE, FDT_PROP, FDT_NOP = 1, 2, 3, 4


def align(n, a):
    return (n + a - 1) & ~(a - 1)


def r32(d, o):
    return struct.unpack(">I", d[o:o + 4])[0]


def walk(sd):
    off, path, nodes = 0, [], {}
    while off < len(sd):
        t = r32(sd, off)
        if t == FDT_BEGIN_NODE:
            ne = sd.index(b"\x00", off + 4)
            path.append(sd[off + 4:ne].decode())
            fp = "/" + "/".join(p for p in path if p)
            after = off + 4 + align(ne - off - 4 + 1, 4)
            nodes[fp] = {"begin": off, "after_name": after}
            off = after
        elif t == FDT_END_NODE:
            nodes["/" + "/".join(p for p in path if p)]["end"] = off
            path.pop()
            off += 4
        elif t == FDT_PROP:
            off += 12 + align(r32(sd, off + 4), 4)
        elif t == FDT_NOP:
            off += 4
        else:
            break
    return nodes


def props(sd, strings, start, stop):
    off, out = start, {}
    while off < stop and r32(sd, off) in (FDT_PROP, FDT_NOP):
        if r32(sd, off) == FDT_NOP:
            off += 4
            continue
        vl, no = r32(sd, off + 4), r32(sd, off + 8)
        out[strings[no:strings.index(b"\x00", no)].decode()] = (off + 12, vl)
        off += 12 + align(vl, 4)
    return out


def split(fit):
    so, st = r32(fit, 8), r32(fit, 12)
    return so, fit[so:so + r32(fit, 36)], fit[st:st + r32(fit, 32)]


def image_table(fit):
    """name -> (data-position, data-size, sha256 from the hash node)"""
    _, sd, strings = split(fit)
    nodes = walk(sd)
    table = {}
    for path, n in nodes.items():
        parts = path.split("/")
        if len(parts) != 3 or parts[1] != "images":
            continue
        p = props(sd, strings, n["after_name"], n["end"])
        if "data-position" not in p:
            continue
        digest = None
        h = nodes.get(path + "/hash")
        if h:
            hp = props(sd, strings, h["after_name"], h["end"])
            if "value" in hp:
                digest = sd[hp["value"][0]:hp["value"][0] + hp["value"][1]]
        table[parts[2]] = (r32(sd, p["data-position"][0]), r32(sd, p["data-size"][0]), digest)
    return table


def add_shadow(sd, strings, name, data_pos, data_size, digest, load=None):
    """Insert a copy of /images/<name> as /images/<name>@1 right before it."""
    nodes = walk(sd)
    n, h = nodes["/images/" + name], nodes["/images/%s/hash" % name]
    base = n["after_name"]
    body = bytearray(sd[base:n["end"] + 4])
    p = props(sd, strings, base, n["end"])
    hp = props(sd, strings, h["after_name"], h["end"])

    def put(off, data):
        body[off - base:off - base + len(data)] = data

    put(p["data-position"][0], struct.pack(">I", data_pos))
    put(p["data-size"][0], struct.pack(">I", data_size))
    put(hp["value"][0], digest)
    if load is not None:
        lo, ll = p["load"]
        put(lo, load.to_bytes(ll, "big"))

    nm = (name + "@1").encode() + b"\x00"
    node = struct.pack(">I", FDT_BEGIN_NODE) + nm.ljust(align(len(nm), 4), b"\x00") + bytes(body)
    return sd[:n["begin"]] + node + sd[n["begin"]:]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("vendor_fit")
    ap.add_argument("image")
    ap.add_argument("dtb")
    ap.add_argument("out")
    ap.add_argument("--fdt-addr", type=lambda s: int(s, 16), default=0x08300000)
    a = ap.parse_args()

    fit = open(a.vendor_fit, "rb").read()
    kernel = open(a.image, "rb").read()
    dtb = open(a.dtb, "rb").read()
    assert r32(fit, 0) == 0xD00DFEED, "not a FIT"
    assert r32(dtb, 0) == 0xD00DFEED, "not a DTB"

    so, sd, strings = split(fit)
    orig = image_table(fit)
    kern_pos = orig["kernel"][0]
    dtb_pos = align(kern_pos + len(kernel), 0x1000)
    end = dtb_pos + len(dtb)
    assert end <= PART_SIZE, "does not fit in the boot partition"

    new_ranges = [(kern_pos, kern_pos + len(kernel)), (dtb_pos, end)]
    for name, (pos, size, _) in orig.items():
        if name in ("kernel", "ramdisk"):
            continue
        for lo, hi in new_ranges:
            assert hi <= pos or lo >= pos + size, "new data would overwrite '%s'" % name

    k_hash, d_hash = hashlib.sha256(kernel).digest(), hashlib.sha256(dtb).digest()
    sd = add_shadow(sd, strings, "kernel", kern_pos, len(kernel), k_hash)
    sd = add_shadow(sd, strings, "ramdisk", dtb_pos, len(dtb), d_hash, load=a.fdt_addr)
    total = so + len(sd) + len(strings)
    assert total <= DATA_START, "FIT structure grew past the first data byte"

    head = bytearray(DATA_START)
    head[:so] = fit[:so]
    head[so:so + len(sd)] = sd
    head[so + len(sd):total] = strings
    head[4:8] = struct.pack(">I", total)
    head[12:16] = struct.pack(">I", so + len(sd))
    head[36:40] = struct.pack(">I", len(sd))

    out = bytearray(fit[:PART_SIZE].ljust(PART_SIZE, b"\x00"))
    out[:DATA_START] = head
    out[kern_pos:kern_pos + len(kernel)] = kernel
    out[dtb_pos:end] = dtb

    nodes = walk(sd)
    for name in ("kernel", "ramdisk"):
        assert nodes["/images/%s@1" % name]["begin"] < nodes["/images/" + name]["begin"]
    for name, (pos, size, digest) in image_table(bytes(out)).items():
        if name in ("kernel", "ramdisk"):
            continue
        ok = digest is not None and hashlib.sha256(bytes(out[pos:pos + size])).digest() == digest
        print("%-10s pos=%#9x size=%#9x hash=%s" % (name, pos, size, "ok" if ok else "BAD"))
        assert ok, "hash mismatch in " + name

    open(a.out, "wb").write(out)
    print("written %s (%d bytes), sha256 %s" % (a.out, len(out), hashlib.sha256(out).hexdigest()))


if __name__ == "__main__":
    main()
