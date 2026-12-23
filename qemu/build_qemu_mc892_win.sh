#!/bin/sh
set -eu
here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
repo=$(CDPATH='' cd -- "$here/.." && pwd)
if [ "$#" -ne 2 ]; then
    echo "usage: $0 QEMU_8.2.2_SOURCE PRIVATE_BUILD_DIRECTORY" >&2
    echo "set S1_DTC_SRC to a dtc source tree matching subprojects/dtc.wrap" >&2
    exit 2
fi
src=$(CDPATH='' cd -- "$1" && pwd)
[ "$(cat "$src/VERSION")" = 8.2.2 ] || { echo "QEMU 8.2.2 required" >&2; exit 1; }
out=$(realpath -m -- "$2")
case "$out/" in "$src/"*) echo "build directory must be outside the source tree" >&2; exit 2;; esac
mkdir -p -- "$out"
if [ ! -f "$out/source/.mc892-source" ]; then
    [ ! -e "$out/source" ] || { echo "source directory already in use" >&2; exit 2; }
    stage=$(mktemp -d "$out/source.XXXXXXXX")
    cp -a "$src/." "$stage/"
    if [ -n "${S1_DTC_SRC:-}" ]; then
        [ -f "$S1_DTC_SRC/Makefile" ] || { echo "S1_DTC_SRC is not a dtc tree" >&2; exit 2; }
        mkdir -p "$stage/subprojects/dtc"
        cp -a "$S1_DTC_SRC/." "$stage/subprojects/dtc/"
    fi
    printf '%s\n' "$src" > "$stage/.mc892-source"
    cat >> "$stage/hw/arm/Kconfig" <<'EOF'

config MC892
    bool
    depends on ARM && TCG
    select ARM_GIC
    select ARM_TIMER
    select EXYNOS4
    select PL011
    select PL022
    select PL330
EOF
    printf "%s\n" "arm_ss.add(when: 'CONFIG_MC892', if_true: files('mc892_board.c'))" >> "$stage/hw/arm/meson.build"
    printf '%s\n' 'CONFIG_MC892=y' > "$stage/configs/devices/arm-softmmu/mc892.mak"
    sed -i "/add_postconf_script.*symlink-install-tree/d" "$stage/meson.build"
    mv "$stage" "$out/source"
fi
arm="$out/source/hw/arm"
if ! grep -q 'pl022_clock_slave' "$out/source/include/hw/ssi/pl022.h"; then
    patch --quiet --batch --fuzz=0 -d "$out/source" -p1 < "$here/pl022-slave-clock.patch"
fi
for file in mc892_board.c mc892_apu0.c mc892_apu0.h mc892_osd_gpu.c mc892_osd_gpu.h \
    mc892_sd_input.c mc892_sd_input.h mc892_dwc3.c mc892_dwc3.h \
    mc892_jpeg_cdu.c mc892_jpeg_cdu.h mc892_wifi_sdio.c mc892_wifi_sdio.h \
    mc892_bis.c mc892_bis.h mc892_vin.c mc892_vin.h \
    mc892_usbcharge.c mc892_usbcharge.h; do
    if ! cmp -s "$here/$file" "$arm/$file"; then
        cp "$here/$file" "$arm/$file"
    fi
done
for module in mc892_apu0.c mc892_osd_gpu.c mc892_sd_input.c mc892_dwc3.c \
    mc892_wifi_sdio.c mc892_bis.c mc892_vin.c mc892_usbcharge.c; do
    if ! grep -Fq "'$module'" "$arm/meson.build"; then
        printf "%s\n" "arm_ss.add(when: 'CONFIG_MC892', if_true: files('$module'))" >> "$arm/meson.build"
    fi
done
if ! grep -Fq "'mc892_jpeg_cdu.c'" "$arm/meson.build"; then
    printf "%s\n" "arm_ss.add(when: 'CONFIG_MC892', if_true: [files('mc892_jpeg_cdu.c'), dependency('libjpeg', method: 'pkg-config')])" >> "$arm/meson.build"
fi
mkdir -p "$out/obj"
cd "$out/obj"
if [ ! -f build.ninja ]; then
    "$out/source/configure" --target-list=arm-softmmu --without-default-features \
        --without-default-devices --with-devices-arm=mc892 \
        --disable-werror --disable-docs --disable-tools \
        --enable-tcg --enable-pixman --enable-fdt=internal --disable-capstone --disable-download \
        --python="$(command -v python3)"
fi
ninja -j "${JOBS:-8}" qemu-system-arm.exe
./qemu-system-arm.exe -machine help | grep '^mc892 '
