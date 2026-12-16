# Mainline Linux on the VMOS Edge L1 (RK3588S)

How I replaced the vendor BSP kernel (Linux 5.10, closed vendor additions) on my
own VMOS Edge L1 box with a self-built mainline kernel and Debian 13, without
external hardware and without modifying the vendor's signed bootloader. The
reason is trust: the vendor kernel cannot be audited, and the box handles my own
data and accounts.

**Result**

- Two self-built kernels boot this way, with Debian 13 on NVMe:
  - mainline Linux 7.3.9 with a device tree derived from the Radxa ROCK 5A;
  - Rockchip's BSP 6.1 (Armbian `rk-6.1-rkr7.2`, built from source) with the
    box's own device tree. This one is in use now: it brings GPU acceleration
    for Android (panthor + Mesa), the NPU and the video codecs. See
    [Rockchip BSP 6.1](#rockchip-bsp-61-current).
- The signed bootloader chain (idbloader, trust, U-Boot) is untouched; only the
  eMMC `boot` partition changed. The vendor kernel never runs.
- Boots on its own after reboots and power loss; no serial console needed.
- Docker, WireGuard, KVM (VHE), zram and an Android container work.

## The box and its boot chain

- RK3588S, 32 GB RAM, 29.1 GiB eMMC, NVMe SSD. The device tree model string is
  "Rockchip RK3588S MARSBOX".
- **Secure boot is fused** (`fuse.programmed=1` on the vendor command line). The
  BootROM only runs a vendor-signed idbloader, and in maskrom mode it only runs
  vendor-signed loaders.
- Rockchip U-Boot 2017.09, signed. `bootcmd=boot_fit` and
  `CONFIG_ENV_IS_NOWHERE`, so the boot command cannot be changed persistently.
- eMMC GPT: `uboot` 4M, `misc` 4M, **`boot` 64M (FIT)**, `recovery` 128M,
  `backup` 32M, `rootfs` 3G, `userdata`.
- The boot FIT contains `fdt`, `kernel`, `ramdisk` and `resource` images. The
  configuration node is RSA-signed.
- **Important detail:** at init, U-Boot reads the `resource` image from the boot
  FIT, checks its hash and loads `rk-kernel.dtb` from it to `0x08300000`. Later
  `boot_fit` uses the FDT that is already at that address
  (`Loading fdt from 0x08300000 to 0x08300000`).

## How it boots

### 1. Getting past the signature: CVE-2021-27138

This U-Boot is affected by FIT unit-address shadowing. If `/images/kernel@1`
comes before `/images/kernel`, U-Boot verifies the signed configuration (which
references `kernel`) but loads the data of `kernel@1`. The same works for
`ramdisk@1`. The original nodes and the signature stay as they are.

### 2. Getting the device tree in

An `fdt@1` shadow does **not** help: U-Boot ignores it and uses the vendor DTB
it placed at `0x08300000` during init.

What works is the ramdisk shadow:

- `ramdisk@1` carries **our DTB** as its data, and its `load` address is set to
  `0x08300000`.
- U-Boot loads ramdisk images before the FDT, so our DTB overwrites the vendor
  DTB at the exact address that `boot_fit` then hands to the kernel.
- The `resource` image must stay byte-for-byte intact. If its hash fails at
  init, U-Boot never marks the kernel DTB as ready. `boot_fit` then copies the
  FIT's own vendor `fdt` to `0x08300000` after the ramdisk and overwrites our
  DTB. This failure is invisible when testing from RAM, because the `resource`
  check is done against the partition, not against the FIT you load by hand.
- There is no initramfs. U-Boot reports the "ramdisk" (our DTB) as the initrd,
  so `retain_initrd` must be on the command line. Without it the kernel frees
  that memory after failing to unpack it, the DTB gets overwritten and the boot
  dies in `of_fdt_raw_init`.
- The kernel mounts `root=/dev/nvme0n1p1` directly. These arguments come from
  `/chosen/bootargs` in our DTB; U-Boot prepends a few of its own.

`tools/make_fit.py` builds such a FIT from the vendor's boot FIT, a kernel
`Image` and a DTB. It keeps every image it does not replace and checks all
hashes in the result.

### 3. Making it persistent

1. Put the new FIT on the `userdata` partition (ext4) and test it from the
   U-Boot prompt with `uboot/test-boot.txt`. This does not touch `boot`.
2. Boot into the mainline kernel this way and write the FIT to the `boot`
   partition from there (the vendor kernel keeps `boot` read-only):
   ```sh
   sudo dd if=edgebox.fit of=/dev/mmcblk0p3 bs=4M conv=fsync
   sync; echo 3 | sudo tee /proc/sys/vm/drop_caches
   sudo sha256sum /dev/mmcblk0p3 edgebox.fit   # must match
   ```
3. Reboot without touching the console, then also try a cold boot (power off
   and on).

## Building

Kernel (v7.3.9 tree + `kernel/rk3588s-rock-5a-edgebox.dts.patch`, config
`kernel/edgebox.config`):

```sh
cp edgebox.config .config
make ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu- olddefconfig
make ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu- -j$(nproc) Image modules dtbs
make ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu- -j1 DPKG_FLAGS=-d bindeb-pkg
```

Always pass `ARCH=arm64`. One build without it silently rewrote `.config` for
x86, and the following arm64 builds lost every Rockchip driver. `-j1` for
`bindeb-pkg` avoids a directory race in `dtbs_install`; `DPKG_FLAGS=-d` skips the
build-dependency check that asks for arm64 libssl in a cross build.

FIT:

```sh
python3 tools/make_fit.py boot_orig.bin arch/arm64/boot/Image dtb/edgebox.dtb edgebox.fit
```

`dtb/edgebox.dtb` is the DTB that runs on the box. Install the
`linux-image-*.deb` on the box for the modules, while running the same kernel
build.

## Root filesystem notes

- Debian 12 was upgraded in place to 13 (back up first; it is a small rootfs).
  In Debian 13 the Docker CLI is a separate package: `apt install docker-cli`.
- **udev hardware driver autoloading is disabled**
  (`rootfs/etc/udev/rules.d/80-drivers.rules`). The device tree is derived from
  the Radxa ROCK 5A, and some of its hardware drivers (HDMI, audio codec) froze
  the SoC when loaded as modules. Everything the box needs (NVMe, Ethernet,
  PCIe, USB, I2C, PWM fan, thermal) is built in. Feature modules such as overlay,
  nftables, bridge, veth, WireGuard and zram still load on demand.
  `rootfs/etc/modules-load.d/docker.conf` loads what Docker expects at start;
  `android.conf` is described below.

## Android containers

The box runs Android 14 in a Docker container (redroid-based) with software
rendering. Moving it from the vendor kernel to mainline needed these kernel and
host changes:

- `CONFIG_PSI=y`: without pressure stall information, `lmkd` crash-loops and
  `system_server` floods its socket. Boot went from 70 s to 9 s and SystemUI
  stopped dying.
- Policy routing (`IP_ADVANCED_ROUTER`, `IP_MULTIPLE_TABLES`,
  `IPV6_MULTIPLE_TABLES`): `netd` puts every network in its own routing table.
  Without it there is no default route inside Android.
- The netfilter matches and targets `netd` uses (owner, bpf, socket,
  mark/connmark, quota, NFLOG, IDLETIMER, ...), the legacy iptables tables,
  `NET_KEY`/`XFRM_USER`, tc `cls_bpf`/`act_bpf`, `INET_DIAG_DESTROY`.
- The container's iptables-legacy runs in its own network namespace, and from
  there the kernel does not autoload table or match modules. They are loaded on
  the host at boot: `rootfs/etc/modules-load.d/android.conf`.
- dma-buf heaps (`system_heap`, `cma_heap`, also in that file): graphics and
  codec buffers are allocated from them. Without them the screen stays black
  and screen mirroring has no video encoder.

Each kernel build gets its own `CONFIG_LOCALVERSION` (for example `-eb15`), so
its modules land in their own `/lib/modules` directory. A previous build stays
bootable, and a kernel never loads modules from a differently configured build.
Module versioning and signing are off, so mixing them would not be caught.

For GPU acceleration in Android see
[GPU in Android](#gpu-in-android-panthor--mesa-242) under the BSP 6.1 kernel.

## Rockchip BSP 6.1 (current)

The boot method above does not care which kernel it carries. The mainline
kernel has no driver for the vendor's Mali GPU userspace, the NPU or the
hardware video codecs, so the box now runs Rockchip's BSP 6.1, built from
source. No vendor (VMOS) code is involved; the source is
[armbian/linux-rockchip](https://github.com/armbian/linux-rockchip), branch
`rk-6.1-rkr7.2` (6.1.172).

**Config** (`kernel/edgebox-6.1.config`): Armbian's
`linux-rk35xx-vendor.config` plus `LOCALVERSION="-eb62"`, `WERROR` off (the
tree builds with GCC 15 otherwise), `INET_DIAG_DESTROY` and `ASHMEM`. That
config already has everything the Android container and Docker need.

**ashmem** (`kernel/ashmem-6.1.patch`): Android 15 creates shared memory with
`memfd_create(..., MFD_NOEXEC_SEAL)`. That flag arrived in Linux 6.3, so on 6.1
it fails with `EINVAL` and Android falls back to `/dev/ashmem`, which this tree
does not have; `system_server` then dies with `Failed to create ashmem`. The
patch adds the ashmem driver from the Android common kernel (android14-6.1),
with one `vm_flags_clear()` call rewritten for 6.1.

Two traps:

- The tree has two kbase copies, `drivers/gpu/arm/bifrost` and
  `drivers/gpu/arm/valhall`. Armbian builds `valhall` (g29p1) into the kernel,
  including the CSF firmware (`MALI_CSF_INCLUDE_FW`). Enabling `bifrost` as well
  makes the link fail with duplicate symbols.
- Do not build `bindeb-pkg` with `-j`; `dtbs_install` races.

**Device tree**: the box's own vendor DT is the best hardware description
(PMIC rails, CPU regulators, GPU supply, fan curve, PCIe power). Dump it from
the running vendor system and convert it with `tools/vendor_dtb_to_61.py`,
which also strips the dumped serial number and MAC address. The changes it makes
come from boot failures on 6.1:

| Symptom on 6.1 | Cause | Fix |
| --- | --- | --- |
| `dw-pcie: Missing *config* reg space`, no NVMe, root never mounts | 6.1 wants the PCIe config space as a third `"config"` reg entry | copy `reg`/`reg-names`/`ranges` from the 6.1 `rk3588s.dtsi` |
| no `/dev/mali0`, GPU device unbound | the 6.1 kbase binds `arm,mali-valhall` | change the GPU `compatible` |
| no thermal zones, fan stuck at full speed, no throttling | 6.1 rejects thermal zones without trips (`Incorrect number of thermal trips`), which fails the whole tsadc driver | add a critical trip to each such zone |
| panic `failed to get ack on domain 'gpu'` when panthor loads late | the GPU supply was switched off as unused and the BSP power domain driver cannot turn it back on | `--panthor`: GPU supply always-on |

**Root filesystem** for 6.1:

- The console is the FIQ debugger, `console=ttyFIQ0`.
- The fan driver (`pwm_fan`) is a module here and hardware autoload is off:
  `rootfs/etc/modules-load.d/marsbox.conf`. With it the fan follows the vendor
  curve (`rockchip,temp-trips`, 38 to 70 °C).
- The BSP Ethernet driver takes its MAC from the device tree or the Rockchip
  vendor storage, so the address (and the DHCP lease) changes between kernels.
  A systemd `.link` file matching `Path=platform-fe1c0000.ethernet` with a fixed
  `MACAddress=` keeps it stable.
- Install each kernel's `linux-image` package; the unique `LOCALVERSION` keeps
  mainline and BSP modules apart, so both kernels stay bootable.

### GPU in Android (panthor + Mesa 24.2)

The vendor kbase driver works on 6.1 (`/dev/mali0`), but Android's Mali EGL
blob also needs Rockchip's matching gralloc, which is not available. The
open-source route works instead:

- Kernel: the `panthor` driver (Armbian backported it to this 6.1). Convert the
  DT with `tools/vendor_dtb_to_61.py ... --panthor`; the GPU node gets the
  panthor binding and the GPU supply becomes always-on. Without that, the BSP
  power-domain driver tries to power the GPU domain after the regulator was
  switched off as unused (about 30 s after boot), gets no ack and panics
  (`failed to get ack on domain 'gpu'`, `panic_on_set_idle`).
  `rootfs/etc/systemd/system/panthor-load.service` loads the module on 6.1
  only. Firmware: `firmware-misc-nonfree` (`arm/mali/arch10.8/mali_csffw.bin`).
- Userspace: Mesa 24.2 built for Android 15 by the
  [rk-docker](https://github.com/rk-docker) project
  (`device_redroid-prebuilts`, branch `redroid-15.0.0`). The redroid images
  ship Mesa 24.0.8, which predates panthor support.
- Container: `redroid/redroid:15.0.0_64only-latest` with these files from
  `prebuilts/aarch64/lib` bind-mounted over `/vendor/lib64`:

  | prebuilt | container path |
  | --- | --- |
  | `libgallium_dri.so` | `libgallium_dri.so` (new; EGL and gbm link it directly) |
  | `dri/libgallium_dri.so` | `dri/libgallium_dri.so` |
  | `egl/libEGL_mesa.so.1.0.0`, `egl/libGLESv2_mesa.so.2.0.0` | `egl/libEGL_mesa.so`, `egl/libGLESv2_mesa.so` |
  | `libglapi.so.0.0.0`, `libgbm.so.1.0.0`, `libdrm.so.2.4.0`, `libc++_shared.so` | `libglapi.so.0`, `libgbm.so.1`, `libdrm.so.2`, `libc++_shared.so` |
  | `hw/gralloc.gbm.so`, `hw/gralloc.cros.so`, `hw/hwcomposer.redroid.so` | same names under `hw/` |
  | `hw/libvulkan_panfrost.so` | `hw/vulkan.panfrost.so` |

  Boot arguments: `androidboot.redroid_gpu_mode=host` and
  `androidboot.redroid_gpu_node=/dev/dri/renderDNNN` (the panthor node). The
  node must be given explicitly because redroid's GPU script does not know the
  `panthor` driver name. Result: `GLES: Mesa, Mali-G610 (Panfrost), OpenGL ES
  3.1 Mesa 24.2.0`.
- Run Android containers in a private cgroup namespace (Docker's default). With
  `--cgroupns=host`, Android's `netd` attaches its BPF programs to the host's
  root cgroup: they then apply to every host process, and any other Android
  container's `netd` fails to attach (`EPERM`) and crash-loops.

## Recovery

### Serial console (preferred)

The box has a console port with an on-board USB-UART, 1500000 8N1. That chip is
powered by the box, so the serial device disappears during a power cycle;
`tools/uboot_console.py` reopens the port for that reason.

```sh
python3 tools/uboot_console.py uboot/rollback.txt COM3
# now power-cycle the box
```

This catches the U-Boot prompt and boots the original vendor FIT kept on
`userdata`.

### Maskrom (when the console is not usable)

- Hold the reset button while powering on, **with the OTG USB port connected to
  the PC**. Without USB, U-Boot boots the vendor recovery partition instead,
  which may wipe data.
- Generic loaders (Radxa, rkbin) fail at the 472 stage because of the
  secure-boot fuse. A vendor-signed loader from an update image of a sibling
  model works; `tools/extract_rkfw_loader.py` reads it from the RKFW header. Its
  DDR blob version matches the one the box reports at boot.
- With RKDevTool and the Rockusb driver:
  1. *Advanced Function* → *Boot* = the loader → *Download*. This loads the
     loader into RAM only.
  2. Select *EMMC* → *Switch Storage* → *ReadFlashInfo* (0x3A40000 sectors).
  3. Verify the address first: *ExportImage* with start `0x8000`, count `0x8`
     must return the start of the FIT currently in `boot`.
  4. *Download Image*: keep the **Loader row unchecked**. Add *EMMC*,
     `0x00008000`, the FIT file, check *Write by Address*, then *Run*.
     Addresses are 512-byte sectors.

## Dead ends and lessons

- `fdt@1`: ignored by this U-Boot (see above).
- I patched the CPU clock driver to tolerate the vendor's
  `assigned-clock-rates`. Those values only existed because the kernel had
  silently been running with the vendor DTB.
- A DTB embedded in the kernel image works in principle, but needs the memory
  layout and the rest of `/chosen` copied in by hand. The ramdisk shadow is
  simpler.
- Test from RAM, but the final test must come from the partition, followed by a
  cold boot.

## Layout

| Path | What |
| --- | --- |
| `tools/make_fit.py` | Builds the boot FIT (kernel@1 + DTB as ramdisk@1) |
| `tools/uboot_console.py` | Catches the U-Boot prompt and runs commands |
| `tools/serial_capture.py` | Passive console logger |
| `tools/extract_rkfw_loader.py` | Extracts the signed loader from an RKFW image |
| `tools/vendor_dtb_to_61.py` | Adapts the vendor device tree to the BSP 6.1 kernel |
| `kernel/` | Kernel configs (mainline, BSP 6.1) and the mainline DT patch |
| `dtb/edgebox.dtb` | DTB for the mainline kernel (the 6.1 one is generated from your own dump) |
| `rootfs/` | Files added to the Debian root filesystem |
| `uboot/` | Command files for `uboot_console.py` |

Vendor firmware (boot FIT, loaders, update images), flashing tools, drivers and
photos are deliberately not part of this repository.
