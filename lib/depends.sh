#!/bin/bash
set -euo pipefail
umask 077
export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l
cd "$WORK"
apt-get -q update
apt-get -q --no-remove -y --no-install-recommends install \
  ca-certificates curl wimtools ntfs-3g dosfstools fdisk util-linux udev \
  qemu-system-x86 seabios genisoimage gcc libc6-dev libssl-dev libzstd-dev zlib1g-dev cpio \
  kmod zstd xz-utils gzip
# Extract only. Installing busybox-static can conflict with distro packages.
apt-get download busybox-static
dpkg-deb -x busybox-static_*.deb busybox-pkg
bash "$WORK/src/lib/build-transfer.sh" "$WORK/transfer"
[[ -c /dev/loop-control ]] || modprobe loop
[[ -c /dev/fuse ]] || modprobe fuse
test -c /dev/loop-control && test -c /dev/fuse
