#!/usr/bin/env python3
"""Adapt the box's vendor device tree (Rockchip BSP 5.10) to a Rockchip BSP 6.1 kernel.

Usage: vendor_dtb_to_61.py VENDOR.dts RK3588S_DTSI OUT.dts [--panthor]

VENDOR.dts is a decompiled dump of the running vendor DT
(dtc -I fs /proc/device-tree, or dtc -I dtb on /sys/firmware/fdt).
RK3588S_DTSI is arch/arm64/boot/dts/rockchip/rk3588s.dtsi of the 6.1 tree.

What it changes:
- drops vendor-only nodes (OTP key reader, vendor OLED driver)
- replaces /chosen bootargs, drops the dumped initrd addresses
- removes the dumped serial number and MAC address
- PCIe: 6.1 wants the config space as a third "config" reg entry instead of a
  ranges entry; reg/reg-names/ranges are copied from the 6.1 dtsi
- GPU: the 6.1 kbase driver binds "arm,mali-valhall", not "arm,mali-bifrost"
- thermal zones without trips get a critical trip; 6.1 rejects trip-less zones
  and that takes down the whole tsadc driver (no temperatures, no throttling)

With --panthor the GPU node is rewritten for the open-source panthor driver
instead of kbase (same clocks, interrupts reordered to job/mmu/gpu, the OPP
table of the 6.1 dtsi), and the GPU supply becomes always-on: the BSP power
domain driver cannot enable it, so powering the GPU domain after the regulator
was switched off as unused fails and the BSP panics (panic_on_set_idle).
"""
import re
import sys

BOOTARGS = ("root=/dev/nvme0n1p1 rootfstype=ext4 rw rootwait "
            "earlycon=uart8250,mmio32,0xfeb50000 console=ttyFIQ0 "
            "irqchip.gicv3_pseudo_nmi=0 coherent_pool=1m net.ifnames=0 retain_initrd")


def block_end(text, open_brace):
    depth, i = 0, open_brace
    while True:
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1


def node_span(text, inside):
    brace = text.rfind("{", 0, inside)
    start = text.rfind("\n", 0, brace) + 1
    end = text.index(";", block_end(text, brace)) + 1
    return start, end + 1


def drop_nodes(src, compatible):
    while True:
        m = re.search(r'compatible = "%s"' % re.escape(compatible), src)
        if not m:
            return src
        s, e = node_span(src, m.start())
        src = src[:s] + src[e:]


def pcie_from_dtsi(src, dtsi):
    for addr in sorted(set(re.findall(r"pcie@(fe1[0-9a-f]0000) \{", src))):
        tm = re.search(r"pcie@%s \{" % addr, dtsi)
        if not tm:
            continue
        tbody = dtsi[tm.start():block_end(dtsi, dtsi.index("{", tm.start()))]
        m = re.search(r"pcie@%s \{" % addr, src)
        s, e = m.start(), block_end(src, src.index("{", m.start()))
        body = src[s:e]
        for name in ("reg", "reg-names", "ranges"):
            tp = re.search(r"\n\s*%s = (.*?);" % re.escape(name), tbody, re.S)
            op = re.search(r"\n\s*%s = (.*?);" % re.escape(name), body, re.S)
            if tp and op:
                body = body[:op.start(1)] + re.sub(r"\s+", " ", tp.group(1)) + body[op.end(1):]
        src = src[:s] + body + src[e:]
    return src


def thermal_trips(src):
    start = src.index("thermal-zones {")
    end = block_end(src, src.index("{", start))
    tz, out, pos = src[start:end], [], 0
    for m in re.finditer(r"\n\t\t(?:[\w-]+: )?([\w-]+-thermal) \{", tz):
        ze = tz.index("\n\t\t};", m.end())
        if "trips {" in tz[m.start():ze]:
            continue
        name = m.group(1)[:-len("-thermal")]
        out.append(tz[pos:ze] + (
            "\n\t\t\ttrips {\n\t\t\t\t%s-crit {\n\t\t\t\t\ttemperature = <115000>;\n"
            "\t\t\t\t\thysteresis = <0>;\n\t\t\t\t\ttype = \"critical\";\n"
            "\t\t\t\t};\n\t\t\t};" % name))
        pos = ze
    out.append(tz[pos:])
    return src[:start] + "".join(out) + src[end:]


CLOCK_NAMES = {"clk_mali": "core", "clk_gpu_coregroup": "coregroup",
               "clk_gpu_stacks": "stacks", "clk_gpu": "bus"}


def cells(value):
    return re.findall(r"0x[0-9a-f]+|\d+", value)


def panthor_gpu(src, dtsi):
    s = src.index("\tgpu: gpu@fb000000 {")
    e = src.index("\n\t};", s)
    node = src[s:e]

    def get(name):
        return re.search(r"\n\t\t%s = (.*?);" % re.escape(name), node, re.S)

    def put(name, value):
        nonlocal node
        m = get(name)
        node = node[:m.start(1)] + value + node[m.end(1):]

    put("compatible", '"rockchip,rk3588-mali", "arm,mali-valhall-csf"')

    irq_names = re.findall(r'"([^"]+)"', get("interrupt-names").group(1))
    irqs = cells(get("interrupts").group(1))
    by_name = {n.lower(): irqs[3 * i:3 * i + 3] for i, n in enumerate(irq_names)}
    put("interrupts", "<%s>" % " ".join(c for n in ("job", "mmu", "gpu") for c in by_name[n]))
    put("interrupt-names", '"job", "mmu", "gpu"')

    clk_names = re.findall(r'"([^"]+)"', get("clock-names").group(1))
    clk = cells(get("clocks").group(1))
    clk_by = {CLOCK_NAMES[n]: clk[2 * i:2 * i + 2] for i, n in enumerate(clk_names)}
    put("clock-names", ", ".join('"%s"' % CLOCK_NAMES[n] for n in clk_names))
    put("assigned-clocks", "<%s>" % " ".join(clk_by["bus"] + clk_by["core"]))
    put("assigned-clock-rates", "<198000000 200000000>")
    put("operating-points-v2", "<&gpu_opp_panthor>")
    supply = cells(get("mali-supply").group(1))[0]
    node = re.sub(r"\n\t\tmem-supply = <[^>]*>;", "", node)

    table = re.search(r"gpu_opp_table_panthor: opp-table \{(.*?)\n\t\t\};", dtsi, re.S).group(1)
    opps = re.findall(r"opp-\d+ \{.*?\};", table, re.S)
    node += ("\n\n\t\tgpu_opp_panthor: opp-table {\n\t\t\tcompatible = \"operating-points-v2\";\n"
             + "\n".join("\t\t\t" + re.sub(r"\n\s*", "\n\t\t\t\t", o).replace("\t\t\t\t};", "\t\t\t};")
                         for o in opps)
             + "\n\t\t};")
    src = src[:s] + node + src[e:]

    # The GPU supply must stay on: the BSP power-domain driver does not enable it.
    m = re.search(r"\n(\t+)phandle = <%s>;" % supply, src)
    start = src.rfind("{", 0, m.start())
    name = re.search(r'regulator-name = "[^"]*";', src[start:m.start()])
    if name and "regulator-always-on" not in src[start:m.start()]:
        at = start + name.end()
        src = src[:at] + "\n%sregulator-always-on;" % m.group(1) + src[at:]
    return src


def main():
    src = open(sys.argv[1]).read()
    dtsi = open(sys.argv[2]).read()
    use_panthor = "--panthor" in sys.argv[4:]

    for comp in ("xiaos,otpkey", "oled-ssd1312"):
        src = drop_nodes(src, comp)

    m = re.search(r"(\tchosen: chosen \{\n)(.*?)(\n\t\};)", src, re.S)
    body = re.sub(r"\t\tlinux,initrd-(start|end) = <[^>]*>;\n?", "", m.group(2))
    body = re.sub(r'bootargs = "[^"]*";', 'bootargs = "%s";' % BOOTARGS, body)
    src = src[:m.start(2)] + body + src[m.end(2):]

    src = re.sub(r'\n\tserial-number = "[^"]*";', "", src)
    src = re.sub(r"\n\s*local-mac-address = \[[^\]]*\];", "", src)

    src = pcie_from_dtsi(src, dtsi)
    src = re.sub(r'(gpu@fb000000 \{.*?compatible = )"arm,mali-bifrost";',
                 r'\1"arm,mali-valhall";', src, count=1, flags=re.S)
    src = thermal_trips(src)
    if use_panthor:
        src = panthor_gpu(src, dtsi)

    open(sys.argv[3], "w").write(src)


if __name__ == "__main__":
    main()
