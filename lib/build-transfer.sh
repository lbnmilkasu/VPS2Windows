#!/bin/bash
set -euo pipefail
src=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
# Newer distro builds of static libcrypto reference Zstandard and zlib.
# Link these archives after libcrypto so that ld resolves its dependencies.
gcc -std=gnu11 -O2 -Wall -Wextra -Werror -static -o "${1:?output path required}" \
  "$src/boot/transfer.c" -lcrypto -lzstd -lz -ldl -pthread
