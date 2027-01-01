#!/bin/bash
# Usage: curl -fsSL https://raw.githubusercontent.com/lbnmilkasu/VPS2Windows/v0.2.0/install.sh | sudo bash
set -euo pipefail
umask 077
export LC_ALL=C.UTF-8
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
bootstrap() {
    local archive
    if (( EUID != 0 )); then echo 'Use sudo bash or run as root.' >&2; return 1; fi
    if [[ $(uname -s) != Linux || $(uname -m) != x86_64 ]]; then
        echo 'VPS2Windows requires x86_64 Linux.' >&2; return 1
    fi
    for tool in tar curl python3; do
        command -v "$tool" >/dev/null || { echo "Required: $tool" >&2; return 1; }
    done
    tmp=$(mktemp -d /tmp/vps2windows.XXXXXXXX)
    trap 'if [[ ${tmp:-} == /tmp/vps2windows.???????? ]]; then rm -rf -- "$tmp"; fi' EXIT
    archive="https://codeload.github.com/lbnmilkasu/VPS2Windows/tar.gz/refs/tags/v0.2.0"
    curl -q -fsSL --retry 3 --proto '=https' --proto-redir '=https' "$archive" -o "$tmp/release.tgz"
    tar -xzf "$tmp/release.tgz" --strip-components=1 --no-same-owner -C "$tmp"
    python3 -I -B "$tmp/main.py" "$@"
}
bootstrap "$@"
