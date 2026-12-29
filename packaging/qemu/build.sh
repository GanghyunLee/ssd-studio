#!/bin/bash
set -euo pipefail

# Keep the system QEMU and Studio's standard VM path intact.
here=$(cd -- "$(dirname -- "$0")" && pwd)
dest=${1:?usage: bash build.sh NEW_DIRECTORY [qemu-10.2.1.tar.xz]}
mkdir -- "$dest"
dest=$(cd -- "$dest" && pwd)
archive=${2:-"$dest/qemu-10.2.1.tar.xz"}
if [[ $# -lt 2 ]]; then
    curl -fSL --retry 3 https://download.qemu.org/qemu-10.2.1.tar.xz -o "$archive"
fi
sha=a3717477d8e2c84d630bfffbc20f6cd3293eb45aa1e6dac6d0cc27689991c9e1
printf '%s  %s\n' "$sha" "$archive" | sha256sum -c -
tar -C "$dest" -xf "$archive"
cd "$dest/qemu-10.2.1"
patch --batch --fuzz=0 -p1 < "$here/nvme.patch"
cp "$here/ssd-profile.c.inc" "$here/ssd-format.c.inc" hw/nvme/

mkdir "$dest/build" "$dest/bin"
cd "$dest/build"
../qemu-10.2.1/configure --target-list=x86_64-softmmu --without-default-features \
    --enable-tcg --enable-kvm --enable-vnc --enable-pixman --disable-download \
    --disable-docs --disable-debug-info --disable-werror
ninja -j "${JOBS:-4}" qemu-system-x86_64
python3 "$here/verify.py" "$dest/build/qemu-system-x86_64"
python3 "$here/verify_vendor.py" "$dest/build/qemu-system-x86_64"
ln -s ../build/qemu-system-x86_64 "$dest/bin/qemu-system-x86_64-ssd"
printf 'Add the following directory to the VM host PATH: %s/bin\n' "$dest"
