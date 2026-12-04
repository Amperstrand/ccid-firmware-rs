# QEMU lane: the real esp32-ccid m5stick firmware against a real pcscd lane

The unmodified m5stick serial-CCID image (`backend-mfrc522,board-m5stick`,
release) boots unaided in Espressif's QEMU 9.2.2 (`esp32` machine), UART0 on a
pty. A PRIVATE pcscd lane instance (`lane_pcscd.LanePcscd`, real `libccidtwin`)
opens that pty and lists it as `GemPC Twin QEMU (esp32 m5stick) 00 00`. The
test then proves: the driver's identity escape (0x02) is answered - the lane
pcscd logs `Firmware: GemPC Twin ESP32 1.0` (derived from
`crates/ccid-service/src/ccid_handler.rs`); reader status is stable and
card-less; `SCardConnect` returns `SCARD_E_NO_SMARTCARD` promptly; the system
pcscd's socket is left as found; cleanup is verified by process identity. NOT
covered: the card side (no I2C/MFRC522 model: every connect is a clean "no
card") and CI (no QEMU or image on the runners).

## Run
```
tests/hardware/qemu/esp32_image.sh --build            # ELF -> 4 MB merged flash image (prints its path)
tests/hardware/qemu/esp32_image.sh <elf>              # ... or convert an ELF you already have
QEMU_ESP32_IMAGE=<image> python3 -m pytest tests/hardware/host/test_qemu_esp32_lane.py -q -rs -s
```
Without `QEMU_ESP32_IMAGE` or the QEMU binary the lane test SKIPS; the stdlib-only
tests still run (lane seam, wrapper pure parts, the wrapper's contract vs a fake QEMU).

## Prerequisites (the rig installs NOTHING - a missing one is exit 2 / a skip)
- Espressif QEMU at `$QEMU_XTENSA` (default
  `~/.espressif/tools/qemu-xtensa/esp_develop_9.2.2_20260417/qemu/bin/qemu-system-xtensa`)
- an image from `esp32_image.sh`: bootloader 0x1000 + partition table 0x8000 + app
  0x40000 (`partitions-ota.csv` ota_0), padded to 4 MB. `esptool` always; the esp
  toolchain only for `--build` (build.sh's m5stick leg issued directly after a disk
  check; `./build.sh m5stick` is the regular entry since #637)
- pcscd, `libccidtwin`, pyscard, `systemd-socket-activate` (the lane test only)

## Safety rules (shared bench - encoded in the code, locked by the unit tests)
- Never touches the system pcscd, a service, a kernel module, a package or a
  real reader port: the lane is a private pcscd on its own socket, torn down
  by the test; the test CHECKS that `/run/pcscd/pcscd.comm` is as it found it.
- pcscd is exec'd directly by `systemd-socket-activate`, never behind a wrapper
  (strace, a shell): pcscd would miss its socket and delete the SYSTEM's
  `/run/pcscd/pcscd.comm` (pcsc-lite 2.0.3 non-activated path; bench 2026-12-03).
- QEMU runs headless, `-snapshot` (the image file is never written) and
  `-monitor none`. Only the QEMU the wrapper started is signalled, through its
  Popen handle - never a name pattern (`qemu-system-x86_64`/`-sh4` of other
  lanes live on the same host). The wrapper stops QEMU when its launcher dies.
- The port is announced only after the firmware ANSWERS a GetSlotStatus: boot
  time follows host load (~1.5 s quiet), so a fixed delay would let pcscd open
  a still-booting firmware.
- Cleanup is VERIFIED: our QEMU pid gone and no new xtensa-QEMU pid (by
  `/proc/<pid>/exe` identity), no process carrying our reader.conf dir, lane
  socket gone. Work files: pytest's tmp dir (logs, QEMU pid file) and
  `<repo>/.omo/qemu/` for the image. Issue #632 is the lane's roadmap.
