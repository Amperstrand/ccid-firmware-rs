# Renode + USB/IP rig: the real STM32F469 firmware against the production host driver

The unmodified F469/Cherry ELF (`cargo build --release --target
thumbv7em-none-eabihf -p ccid-firmware-rs`) boots under Renode 1.17.1 with
opendm40's `USB.DWC2_OTG` model (MIT, pinned commit), enumerates on THIS host's
kernel over Renode's USB/IP server (vhci_hcd, full speed), and the RUNNING system
pcscd's libccid picks it up by hotplug as `Cherry GmbH SmartTerminal ST-2xxx
(ST2XXX-001) 00 00`. The rig then proves: card-less status is a clean "no card",
GET_FEATURE_REQUEST equals the bytes derived from the firmware's descriptor
(`device_profile.rs` bPINSupport → FEATURE_CCID_ESC_COMMAND included), and Escape
0xD0 answers the 28-byte diagnostics struct.

NOT covered: the card side (ATR/APDU — Renode's `UART.STM32_UART` does not emulate
USART2 smartcard mode) and interrupt-IN slot-change notifications. Why opendm40's
model: Renode's stock `USB.DesignWare_USB_OTG` misreports INEPTFSAV (DTXFSTS) and
wedges the synopsys-usb-otg driver's EP0 FIFO write.

## Prerequisites (the rig installs NOTHING — a missing one is exit 2)
- Renode >= 1.17.1 at `$RENODE` or `/root/src/tools/renode`
- `vhci_hcd` loaded, `usbip` client, root (the vhci `attach` sysfs file is root-only)
- the SYSTEM pcscd serving `/run/pcscd/pcscd.comm`; libccid `ifdDriverOptions 0x0001`
- python3 + pyscard; `labgrid-client` with the `stm32-ccid` place free; `git`, `lsusb`, `cargo`
- opendm40 cache at `$OPENDM40_DIR` (default `/root/src/tools/opendm40`): cloned on
  demand, verified against the pinned commit

## Run
```
python3 tests/hardware/renode/run_f469_usbip.py                  # build if missing, then run
python3 tests/hardware/renode/run_f469_usbip.py --build --trace   # + USB register-write hooks
python3 tests/hardware/renode/run_f469_usbip.py --hold 120        # stay attached for probing
RENODE_F469_USBIP=1 python3 -m pytest tests/hardware/renode -q -s # the same, as a test
```
Work dir (logs, rendered `.repl`/`.resc`, merged model, `result.json`):
`<repo>/.omo/renode-runs/<timestamp>/` (gitignored; `$RENODE_RIG_WORK_ROOT` moves
it). `--render-only` writes the files without touching the bench. Exit codes:
0 all checks pass AND cleanup verified; 1 a check failed / cap tripped / cleanup
unverified; 2 prerequisite missing or run refused; 3 bench busy. CI: the
`renode-usb` workflow (workflow_dispatch only — never PR code on the bench runner).

## Safety rules (shared bench — encoded in the runner, locked by the unit tests)
- Never touches pcscd, kernel modules, system config or packages; the reader
  arrives and leaves by hotplug, the rig only reads.
- At most ONE device, attached at most 10 minutes (wall-clock watchdog: detach +
  fail). The `stm32-ccid` labgrid place AND the cross-project bench flock
  (`/tmp/amperstrand-bench.lock`) are held for the whole attached window.
- Only processes it started are killed, by PID — never a name pattern.
- Cleanup always runs (`finally`, SIGINT, SIGTERM) and is VERIFIED: `lsusb -d
  046a:003e` back to the baseline, no `usbip port` record for our endpoint, place
  free, Renode pid gone, no new pcscd reader. A SIGKILLed run is undone with
  `run_f469_usbip.py --recover <work dir>` (recorded ids only).
