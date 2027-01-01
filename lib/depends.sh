#!/bin/bash
set -euo pipefail
umask 077
export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l
cd "$WORK"
apt-get -q update
apt-get -q --no-remove -y --no-install-recommends install \
  ca-certificates curl wimtools ntfs-3g dosfstools fdisk util-linux udev \
  qemu-system-x86 seabios genisoimage gcc libc6-dev libssl-dev cpio \
  kmod zstd xz-utils gzip
# Extract only. Installing busybox-static can conflict with distro packages.
apt-get download busybox-static
dpkg-deb -x busybox-static_*.deb busybox-pkg
gcc -std=gnu11 -O2 -Wall -Wextra -Werror -static -o transfer \
  "$WORK/src/boot/transfer.c" -lcrypto -ldl -pthread
modprobe loop
modprobe fuse
test -c /dev/loop-control && test -c /dev/fuse
