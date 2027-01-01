#!/bin/bash
set -euo pipefail
src=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)
# libmd provides SHA-256 without OpenSSL's distro-specific static dependencies.
gcc -std=gnu11 -O2 -Wall -Wextra -Werror -static -o "${1:?output path required}" \
  "$src/boot/transfer.c" -lmd
