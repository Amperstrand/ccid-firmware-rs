#!/usr/bin/env bash
# esp32_image.sh - the m5stick serial-CCID firmware as ONE merged flash image
# for Espressif's QEMU (tests/hardware/qemu/qemu_reader.py boots it; README.md).
#
#   tests/hardware/qemu/esp32_image.sh <elf>          convert an existing ELF
#   tests/hardware/qemu/esp32_image.sh --build         build the ELF first
#   options: -o <image.bin>          default: <repo>/.omo/qemu/esp32-m5stick-flash.bin
#            --bootloader <bin> --partition-table <bin>
#                                   default: newest esp-idf-sys build of the target dir
#
# WHAT IT MAKES: the same three pieces build.sh flashes for the `m5stick`
# leg - bootloader @0x1000, partition table @0x8000, app in ota_0 @0x40000
# (partitions-ota.csv) - merged by esptool and padded to the 4 MB flash that
# sdkconfig-xtensa.full declares. QEMU needs the whole flash as one raw file
# (`-drive file=...,if=mtd,format=raw`); a bare app image would boot into
# garbage or nothing. esptool cannot take a cargo ELF directly (AGENTS.md
# "Flash (esptool, elf2image required)").
#
# --build issues the `m5stick` leg of firmware/esp32-ccid/build.sh DIRECTLY:
# same cwd, env and cargo flags, but build + convert only - no flash, and none
# of build.sh's cache surgery. `./build.sh m5stick` is the regular entry again
# since #637 fixed its esp-idf-sys cache guard; use it when you want the full
# flow. A disk check runs first: a cold esp-idf build needs a few GB and the
# bench disk is shared.
#
# Deletes nothing it did not create. Touches no device and no pcscd. Prints
# the image path on its last line.
# Exit: 0 image written; 1 build or esptool failure; 2 usage / prerequisite.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
FW="${REPO}/firmware/esp32-ccid"
TRIPLE="xtensa-esp32-espidf"
PROFILE="release"
CHIP="esp32"
TOOLCHAIN="esp"            # pinned esp fork (espup -v), as build.sh
SDKCONFIG="${FW}/sdkconfig-xtensa.full"
FEATURE_ARGS=(--no-default-features --features backend-mfrc522,board-m5stick)
FLASH_MODE=dio             # sdkconfig-xtensa.full: DIO / 40m / 4MB
FLASH_FREQ=40m
FLASH_SIZE=4MB
BOOTLOADER_OFFSET=0x1000   # classic ESP32 boots its bootloader from 0x1000 (C3/S3: 0x0)
PARTTABLE_OFFSET=0x8000
APP_OFFSET=0x40000         # ota_0 per partitions-ota.csv (build.sh: Codex #79 P1)
MIN_FREE_MB="${ESP32_IMAGE_MIN_FREE_MB:-4096}"

usage() {
    cat <<'USAGE'
usage: tests/hardware/qemu/esp32_image.sh <elf> [--build] [-o image.bin]
                                     [--bootloader bin] [--partition-table bin]
  <elf>                 the esp32-ccid xtensa ELF to convert (default target dir's release ELF with --build)
  --build               build it first: build.sh's m5stick leg, issued directly (build + convert only)
  -o image.bin          output (default: <repo>/.omo/qemu/esp32-m5stick-flash.bin)
  --bootloader, --partition-table
                        default: newest esp-idf-sys build of the target dir
env: CARGO_TARGET_DIR, ESP32_IMAGE_MIN_FREE_MB (default 4096)
USAGE
}
fail() { echo "esp32_image: $*" >&2; exit 2; }
die() { echo "esp32_image: $*" >&2; exit 1; }

BUILD=0
ELF=""
OUT=""
BOOTLOADER=""
PART_TABLE=""
while [ $# -gt 0 ]; do
    case "$1" in
        --build) BUILD=1 ;;
        -o) [ $# -ge 2 ] || fail "-o needs a path"; OUT="$2"; shift ;;
        --bootloader) [ $# -ge 2 ] || fail "--bootloader needs a path"; BOOTLOADER="$2"; shift ;;
        --partition-table) [ $# -ge 2 ] || fail "--partition-table needs a path"; PART_TABLE="$2"; shift ;;
        -h|--help) usage; exit 0 ;;
        -*) fail "unknown option: $1 (try --help)" ;;
        *) [ -z "${ELF}" ] || fail "one ELF only: already have ${ELF}"; ELF="$1" ;;
    esac
    shift
done
[ "${BUILD}" -eq 1 ] || [ -n "${ELF}" ] || { usage >&2; fail "give an ELF path or --build"; }
[ -z "${ELF}" ] || [ -f "${ELF}" ] || fail "no such ELF: ${ELF}"

free_mb() {  # free space of the filesystem holding $1 (nearest existing parent)
    local p="$1"
    while [ ! -e "${p}" ]; do p="$(dirname "${p}")"; done
    df -Pm "${p}" | awk 'NR==2 {print $4}'
}

# Where cargo puts things, resolved the same way for --build and convert:
# cargo's own answer beats guessing (~/.cargo/config.toml may pin target-dir),
# CARGO_TARGET_DIR wins over both.
export PATH="${HOME}/.cargo/bin:${PATH}"
TARGET_DIR="${CARGO_TARGET_DIR:-}"
if [ -z "${TARGET_DIR}" ] && command -v cargo >/dev/null 2>&1; then
    TARGET_DIR="$(cd "${REPO}" && cargo metadata --offline --format-version 1 --no-deps 2>/dev/null \
        | python3 -c 'import json,sys; print(json.load(sys.stdin)["target_directory"])' 2>/dev/null || true)"
fi
TARGET_DIR="${TARGET_DIR:-$HOME/.cargo-target}"
OUT="${OUT:-${REPO}/.omo/qemu/esp32-m5stick-flash.bin}"

# ---------------------------------------------------------------- build
if [ "${BUILD}" -eq 1 ]; then
    command -v cargo >/dev/null 2>&1 || die "cargo not in PATH"
    have="$(free_mb "${TARGET_DIR}")"
    [ -n "${have}" ] || die "cannot determine free space under ${TARGET_DIR}"
    if [ "${have}" -lt "${MIN_FREE_MB}" ]; then
        die "only ${have} MB free under ${TARGET_DIR}; --build wants >= ${MIN_FREE_MB} MB (ESP32_IMAGE_MIN_FREE_MB). Build elsewhere and pass the ELF."
    fi
    echo "esp32_image: target dir ${TARGET_DIR} (${have} MB free), sdkconfig ${SDKCONFIG}" >&2
    [ -f "${HOME}/export-esp.sh" ] || die "${HOME}/export-esp.sh missing - run espup install"
    [ -f "${SDKCONFIG}" ] || die "sdkconfig missing: ${SDKCONFIG}"
    # Canonical, as build.sh does: the esp-idf-sys CMake cache guard compares literally.
    export CARGO_WORKSPACE_DIR="$(cd "${FW}/../.." && pwd)"
    cd "${FW}"
    # shellcheck disable=SC1091
    . "${HOME}/export-esp.sh"
    export ESP_IDF_GLOB_PARTCSV_BASE="${FW}"
    export ESP_IDF_GLOB_PARTCSV_1="/partitions-ota.csv"
    # ESP_IDF_SDKCONFIG must be ABSOLUTE (AGENTS.md #527: a relative one is
    # silently ignored and the build falls back to sdkconfig.defaults).
    env RUSTUP_TOOLCHAIN="${TOOLCHAIN}" ESP_IDF_SDKCONFIG="${SDKCONFIG}" \
        cargo build --target "${TRIPLE}" --ignore-rust-version --release "${FEATURE_ARGS[@]}"
    ELF="${TARGET_DIR}/${TRIPLE}/${PROFILE}/esp32-ccid"
    [ -f "${ELF}" ] || die "cargo succeeded but ${ELF} is missing"
fi
ELF="$(cd "$(dirname "${ELF}")" && pwd)/$(basename "${ELF}")"

# ---------------------------------------------------------------- convert
command -v esptool >/dev/null 2>&1 || die "esptool not in PATH"
echo "esp32_image: $(esptool version 2>/dev/null | head -1 || echo unknown)" >&2
mkdir -p "$(dirname "${OUT}")"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/esp32-image.XXXXXX")"
trap 'rm -rf "${WORK}"' EXIT           # only this script's own scratch dir
APP="${WORK}/app.bin"

esptool --chip "${CHIP}" elf2image --flash-mode "${FLASH_MODE}" --flash-freq "${FLASH_FREQ}" \
    --flash-size "${FLASH_SIZE}" -o "${APP}" "${ELF}"
# --flash-mode dio is load-bearing (issue #309): esptool >= 5 defaults the
# image header to QIO, and a QIO-header app silently boot-loops DIO boards.
img_mode="$(od -An -tx1 -j2 -N1 "${APP}" | tr -d ' \n')"
[ "${img_mode}" = "02" ] || die "app image flash-mode byte is 0x${img_mode}, expected 02/${FLASH_MODE} (issue #309)"

# Newest esp-idf-sys build wins (its hash dir changes with fingerprints), with
# build.sh's legacy flat path as the fallback. Globs the FILE path: a glob on
# the directory would make `ls -t | head -1` return the dir's first entry.
newest() {  # $1 = path suffix under esp-idf-sys*/out/build
    local hit
    hit="$(ls -t "${TARGET_DIR}/${TRIPLE}"/${PROFILE}/build/esp-idf-sys*/out/build/"$1" 2>/dev/null | head -1 || true)"
    echo "${hit}"
}
if [ -z "${BOOTLOADER}" ]; then
    BOOTLOADER="$(newest bootloader/bootloader.bin)"
    BOOTLOADER="${BOOTLOADER:-${TARGET_DIR}/${TRIPLE}/${PROFILE}/build/bootloader.bin}"
fi
if [ -z "${PART_TABLE}" ]; then
    PART_TABLE="$(newest partition_table/partition-table.bin)"
    PART_TABLE="${PART_TABLE:-${TARGET_DIR}/${TRIPLE}/${PROFILE}/build/partition-table.bin}"
fi
for f in "${BOOTLOADER}" "${PART_TABLE}"; do
    [ -f "${f}" ] || die "missing ${f} - build once, or pass --bootloader/--partition-table"
done
# The image is only as good as the partition table it ships: ota_0 must sit
# where the app is merged in.
grep -q "^ota_0, *app, *ota_0, *0x40000," "${FW}/partitions-ota.csv" \
    || die "partitions-ota.csv moved ota_0 off 0x40000 - fix APP_OFFSET here"

esptool --chip "${CHIP}" merge-bin -o "${OUT}" --flash-mode "${FLASH_MODE}" --flash-freq "${FLASH_FREQ}" \
    --flash-size "${FLASH_SIZE}" --pad-to-size "${FLASH_SIZE}" \
    "${BOOTLOADER_OFFSET}" "${BOOTLOADER}" "${PARTTABLE_OFFSET}" "${PART_TABLE}" "${APP_OFFSET}" "${APP}"
[ "$(stat -c %s "${OUT}")" -eq 4194304 ] || die "${OUT} is not 4194304 bytes"
sha256sum "${OUT}" >&2
echo "${OUT}"
