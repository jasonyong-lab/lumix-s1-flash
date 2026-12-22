#!/bin/sh
# Build a private copy of the specified QEMU 8.2.2 release tree.
set -eu
incremental=false
if [ "${1:-}" = --incremental ]; then
    incremental=true
    shift
fi
if [ "$#" != 2 ]; then
    echo "usage: $0 [--incremental] QEMU_8.2.2_SOURCE PRIVATE_BUILD_DIRECTORY" >&2
    exit 2
fi
here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
src=$(CDPATH='' cd -- "$1" && pwd)
[ "$(cat "$src/VERSION")" = 8.2.2 ] || { echo "QEMU 8.2.2 required" >&2; exit 1; }
out=$(realpath -m -- "$2")
case "$out/" in "$src/"*) echo "build directory must be outside the input tree" >&2; exit 2;; esac
mkdir -p -- "$out"
exec 9>"$out/.mc892-build.lock"
flock 9
if [ ! -f "$out/source/.mc892-source" ]; then
    [ ! -e "$out/source" ] || { echo "source directory already in use" >&2; exit 2; }
    stage=$(mktemp -d "$out/source.XXXXXXXX")
    cp -a --reflink=auto "$src/." "$stage/"
    printf '%s\n' "$src" > "$stage/.mc892-source"
    cat >> "$stage/hw/arm/Kconfig" <<'EOF'

config MC892
    bool
    depends on ARM && TCG
    select ARM_GIC
    select ARM_TIMER
    select EXYNOS4 # QEMU 8.2.2 的 exynos4210.i2c 编入此配置
    select PL011
    select PL022
    select PL330
EOF
    printf "%s\n" "arm_ss.add(when: 'CONFIG_MC892', if_true: files('mc892_board.c'))" >> "$stage/hw/arm/meson.build"
    printf '%s\n' 'CONFIG_MC892=y' > "$stage/configs/devices/arm-softmmu/mc892.mak"
    mv -- "$stage" "$out/source"
fi
[ "$(cat "$out/source/.mc892-source")" = "$src" ] || { echo "input source changed" >&2; exit 2; }
(
    stage=$(mktemp -d "$out/pl022.XXXXXXXX")
    trap 'rm -rf -- "$stage"' 0
    for file in hw/ssi/pl022.c include/hw/ssi/pl022.h; do
        mkdir -p -- "$stage/${file%/*}"
        cp -- "$src/$file" "$stage/$file"
    done
    patch --quiet --batch --fuzz=0 -d "$stage" -p1 < "$here/pl022-slave-clock.patch"
    for file in hw/ssi/pl022.c include/hw/ssi/pl022.h; do
        if ! cmp -s "$stage/$file" "$out/source/$file"; then
            cp -- "$stage/$file" "$out/source/$file"
        fi
    done
)
arm="$out/source/hw/arm"
for file in mc892_board.c mc892_apu0.c mc892_apu0.h mc892_osd_gpu.c mc892_osd_gpu.h \
    mc892_sd_input.c mc892_sd_input.h mc892_dwc3.c mc892_dwc3.h \
    mc892_jpeg_cdu.c mc892_jpeg_cdu.h mc892_wifi_sdio.c mc892_wifi_sdio.h \
    mc892_bis.c mc892_bis.h mc892_vin.c mc892_vin.h \
    mc892_usbcharge.c mc892_usbcharge.h; do
    if ! cmp -s "$here/$file" "$arm/$file"; then
        cp -- "$here/$file" "$arm/$file"
    fi
done
for module in mc892_apu0.c mc892_osd_gpu.c mc892_sd_input.c mc892_dwc3.c \
    mc892_wifi_sdio.c mc892_bis.c mc892_vin.c mc892_usbcharge.c; do
    if ! grep -Fq "'$module'" "$arm/meson.build"; then
        printf "%s\n" "arm_ss.add(when: 'CONFIG_MC892', if_true: files('$module'))" >> "$arm/meson.build"
    fi
done
# Replace the old source-only registration when reusing a private build tree.
if grep -Fxq "arm_ss.add(when: 'CONFIG_MC892', if_true: files('mc892_jpeg_cdu.c'))" "$arm/meson.build"; then
    sed -i "/^arm_ss.add(when: 'CONFIG_MC892', if_true: files('mc892_jpeg_cdu.c'))$/d" "$arm/meson.build"
fi
if ! grep -Fq "'mc892_jpeg_cdu.c'" "$arm/meson.build"; then
    printf "%s\n" "arm_ss.add(when: 'CONFIG_MC892', if_true: [files('mc892_jpeg_cdu.c'), dependency('libjpeg', method: 'pkg-config')])" >> "$arm/meson.build"
fi
mkdir -p -- "$out/obj"
cd -- "$out/obj"
if [ ! -f build.ninja ] || ! grep -q '^#define CONFIG_PLUGIN\>' config-host.h ||
   ! grep -q '^#define CONFIG_CAPSTONE\>' config-host.h; then
    py=/home/user/github-project/lumix/s1/.venv/bin/python
    export PYTHONDONTWRITEBYTECODE=1
    export PYTHONPATH="$out/pydeps${PYTHONPATH:+:$PYTHONPATH}"
    if ! "$py" -B -c 'import distlib.scripts, distlib.version' 2>/dev/null &&
       ! "$py" -B -c 'import pip._vendor.distlib.scripts, pip._vendor.distlib.version' 2>/dev/null; then
        printf '%s\n' 'distlib==0.3.9 --hash=sha256:47f8c22fd27c27e25a65601af709b38e4f0a45ea4fc2e710f65755fa8caaaf87' > "$out/distlib.requirements"
        "$py" -B -m pip install --disable-pip-version-check --no-cache-dir --no-deps \
            --no-compile --only-binary :all: --require-hashes --target "$out/pydeps" \
            -r "$out/distlib.requirements"
    fi
    "$out/source/configure" --target-list=arm-softmmu --without-default-features \
        --with-devices-arm=mc892 --disable-werror --disable-docs --enable-tcg --enable-plugins \
        --enable-fdt=system --enable-pixman --enable-capstone --disable-download \
        --python="$py"
fi
ninja -j "${JOBS:-8}" qemu-system-arm
if [ "$incremental" = false ] || [ ! -f mc892-audit.so ] ||
   [ "$arm/mc892_board.c" -nt mc892-audit.so ] || [ "$here/build_qemu_mc892.sh" -nt mc892-audit.so ]; then
    cc -DMC892_AUDIT_PLUGIN -shared -fPIC -O2 -I "$out/source/include/qemu" \
        $(pkg-config --cflags glib-2.0) "$arm/mc892_board.c" $(pkg-config --libs glib-2.0) \
        -o mc892-audit.so
fi
./qemu-system-arm -machine help | grep '^mc892 '
