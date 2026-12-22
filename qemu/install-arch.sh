#!/bin/sh
# Extract the pinned ARM emulator only. The host supplies its shared libraries.
set -eu
work=$(CDPATH='' cd -- "$(dirname -- "$0")/../.." && pwd)
cache="$work/.cache/qemu"
prefix="$work/tools/qemu"
pkg=qemu-system-arm-11.1.3-1-x86_64.pkg.tar.zst
digest=ff7561ca24fd670aae0310b2f65246e040cd7cf63d946b31ee77ead3d9bce209
mkdir -p "$cache" "$prefix"
cd "$cache"
if ! printf '%s  %s\n' "$digest" "$pkg" | sha256sum --check --status 2>/dev/null; then
    part=$(mktemp "$pkg.XXXXXX")
    trap 'rm -f "$part"' EXIT
    curl -fLsS --retry 2 -o "$part" "https://mirrors.ustc.edu.cn/archlinux/extra/os/x86_64/$pkg" ||
        curl -fLsS --retry 2 -o "$part" "https://archive.archlinux.org/packages/q/qemu-system-arm/$pkg"
    printf '%s  %s\n' "$digest" "$part" | sha256sum --check --status
    mv "$part" "$pkg"
fi
bsdtar -xf "$pkg" -C "$prefix" usr/bin/qemu-system-arm
"$prefix/usr/bin/qemu-system-arm" --version
