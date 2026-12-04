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

`--card` adds the card side (below): a virtual ISO 7816-3 contact card sits in
the slot and the same unmodified firmware runs its real USART2 smartcard-mode
session against it - ATR and T=1 APDUs through the system pcscd.

NOT covered: T=0, chained/long T=1 blocks, ORE under bursts (card mode), and
interrupt-IN slot-change notifications (both modes). Why opendm40's model:
Renode's stock `USB.DesignWare_USB_OTG` misreports INEPTFSAV (DTXFSTS) and
wedges the synopsys-usb-otg driver's EP0 FIFO write.

## Prerequisites (the rig installs NOTHING — a missing one is exit 2)
- Renode >= 1.17.1 at `$RENODE` or `/root/src/tools/renode`
- `vhci_hcd` loaded, `usbip` client, root (the vhci `attach` sysfs file is root-only)
- the SYSTEM pcscd serving `/run/pcscd/pcscd.comm`; libccid `ifdDriverOptions 0x0001`
- python3 + pyscard; `labgrid-client` with the `stm32-ccid` place free; `git`, `lsusb`, `cargo`
- opendm40 cache at `$OPENDM40_DIR` (default `/root/src/tools/opendm40`): cloned on
  demand, verified against the pinned commit

"`/run/pcscd/pcscd.comm` does not exist" while `pcscd` is still running: the
socket file was removed underneath the daemon and every client gets
`SCARD_E_NO_SERVICE` (seen 2026-12-04). A pcscd that is started WITHOUT
socket activation unlinks that path before it binds (pcsc-lite 2.0.3
`winscard_msg_srv.c` `InitializeSocket`) whenever `/run/pcscd/pcscd.pid` is
missing - and a private/lane instance removes the shared pid file when it
exits. Only the owner restores it (restart of `pcscd.socket` + `pcscd` under
the bench flock); the rig refuses with exit 2 and never touches pcscd.

## Run
```
python3 tests/hardware/renode/run_f469_usbip.py                  # build if missing, then run
python3 tests/hardware/renode/run_f469_usbip.py --build --trace   # + USB register-write hooks
python3 tests/hardware/renode/run_f469_usbip.py --hold 120        # stay attached for probing
python3 tests/hardware/renode/run_f469_usbip.py --card            # card-present mode (below)
RENODE_F469_USBIP=1 python3 -m pytest tests/hardware/renode -q -s # both modes, as tests
```
Work dir (logs, rendered `.repl`/`.resc`, merged model, `result.json`):
`<repo>/.omo/renode-runs/<timestamp>/` (gitignored; `$RENODE_RIG_WORK_ROOT` moves
it). `--render-only` writes the files without touching the bench. Exit codes:
0 all checks pass AND cleanup verified; 1 a check failed / cap tripped / cleanup
unverified; 2 prerequisite missing or run refused; 3 bench busy. CI: the
`renode-usb` workflow (workflow_dispatch only — never PR code on the bench runner).

## Card mode (`--card`): the contact path gets a card

The unmodified firmware's USART2 smartcard-mode session runs against a
host-side card, the same T=1 card role the serial lane uses:

- **Platform** (`stm32f469-card.repl.tmpl`, appended to the card-less `.repl`):
  Renode's built-in `Miscellaneous.DWT @ sysbus 0xE0001000` with
  `frequency: 168000000` (= `smartcard.rs` SYSCLK_HZ) and a GPIO sink
  (`card_pins.cs`) on PWR (PC5, low = VCC on) and RST (PG10, low = asserted).
  The card-less rig maps nothing at 0xE0001000: CYCCNT reads 0 and
  `read_atr`'s 50 ms inter-byte loop (`smartcard.rs:688`) never ends. Bench
  proof of the built-in model (2026-12-04): after boot `DWT_CTRL = 0x1`
  (CYCCNTENA, set by `dwt_watchdog::init`) and CYCCNT advances with virtual
  time (0x097F7520 → 0x0B59F500 → 0x0D54C1A0 over consecutive monitor reads).
  The probe's C# `DWT.cs` adaptation was therefore not needed.
- **Script** (`card-hooks.resc.tmpl`, inserted into the card-less `.resc`):
  PRES (PC2) driven high (`sysbus.gpioPortC OnGPIO 2 true`), a DR-write hook on
  USART2 that logs every firmware→card byte, and `CharacterReceptionDelay 2 ms`
  so injected bytes never burst into ORE. The hook logs TWO different entries
  per byte (`CARDUART TX 0xNN` and a `CARDUART SEP` line): Renode collapses
  consecutive identical log entries (`collapse-repeated-log-entries`, default
  on - the repeat is not written and the earlier line comes back with a
  ` (N)` count). With one line per byte, `A0 00 00 00` reached the card as
  `A0 00 00` and the block was short by one byte (bench 2026-12-04, PR
  #640). The pin sink numbers its lines for the same reason.
- **The card** (`iso7816_card.py`, a second process of the rig): tails
  `renode.out` for the pin levels and the firmware's bytes; ATR
  `3B 85 81 31 FE 45 80 73 C8 21 10 84` 15 ms after "VCC on + RST released"
  (ISO 7816-3 §6; the #551 bench card ATR, T=1, no TA1 so no PPS); PPS echo
  (§9); T=1 through `gempc_t1_sim.T1Endpoint` in the card role; answer table
  SELECT by AID → `9000`, GET DATA CPLC (`80 CA 9F 7F ..`) → a fixed 4-byte
  ramp + `9000`, else `6D00` (no card manager: SC-class commands cannot do
  anything here either). It is never silent while powered: a block with a
  bad LEN/LRC gets the endpoint's own R(EDC-error) answer (below). Started
  BEFORE the attach (it must be tailing when
  pcscd's first power-up arrives), stopped by PID, and it exits by itself
  when Renode's monitor socket goes away - and only then: it idles for as
  long as the reader is unpowered (a 5 s socket timeout leaking into the
  receive loop killed the card 5 s after its last command on the first
  bench attach; locked by a unit test).

**The byte path is slow, and that is the Renode monitor hop.** Renode 1.17.1
has no working host backend for USART2 (a pyserial write to a pty slave never
raised RXNE; `UART.STM32_UART` is not IConnectable, so `connector Connect`
rejects it), so the card bridges both directions through the monitor:
firmware→card bytes leave through the log, card→firmware bytes enter as ONE
`sysbus.usart2 WriteChar 0xNN` command per byte. That costs ~0.1 s per byte:
an ATR ~1.5 s, one APDU round trip ~0.65 s (bench 2026-12-03), and pcscd lists
the reader only after its first power-up read the ATR (pcsc-lite
`RFWaitForReaderInit`), ~4 s after the attach instead of ~0.2 s. The proper
fix is a small C# UART replacement at 0x40004400 driven by a socket — not in
this rig.

**Why the card must answer every block (the one failure this rig cannot
afford).** The firmware waits for the card in *virtual* time
(`smartcard.rs` `receive_byte_timeout`: ≥ 500 ms for the first byte, DWT
cycles) and that polling loop is MMIO-heavy, so virtual time crawls: an
unanswered block leaves the firmware deaf for the rest of the attach (145 s
on the bench, no XfrBlock answer, no GetSlotStatus answer, no reset).
libccid gives up after ~3.3 s per read (`T1_card_timeout` with this ATR and
the Cherry descriptor's 4.8 MHz clock): the client's transmit fails, then
pcscd's presence poll fails — `IFDStatusICC() Card not transacted`,
`EHStatusHandlerThread() Error communicating to: Cherry…` — the reader is
set `SCARD_UNKNOWN`, its event thread exits, and from then on every
`SCardConnect` answers `SCARD_E_READER_UNAVAILABLE` (0x80100017) until the
reader is re-attached (pcsc-lite 2.0.3 `eventhandler.c`, `readerfactory.c`
`RFCheckReaderStatus`). Hence: every byte of every block must reach the
card, and the card answers damaged blocks with R(EDC error) instead of
silence. The same budget bounds the answers: the longest one (10 bytes on
the wire: 4 data + SW + block overhead) costs ~1.1 s.

What the checks prove in card mode (the three card-independent ones plus):
reader listed with `ST2XXX-001`; the rig's own pyscard client connects
shared and gets T=1; the ATR equals the card's; SELECT by AID → `9000`;
GET DATA CPLC → the fixed bytes + `9000`. The gated test adds its own
independent client (pyscard's high-level API, `getATR()`) in the same
attached window and writes its table to `own_client.txt`.

**The host's own card detector.** `scdaemon` (GnuPG's smartcard daemon under
gpg-agent; `disable-ccid` here, so it goes through pcscd) picks up a reader
that gets a card and probes it: the ISD-AID SELECT (`A0 00 00 00 03 10 10`,
then `SCardReconnect(RESET)` when that fails) in the two failing card.log
files of 2026-12-04 is its - named by `ss -xp` as the second pcscd client
and by its own journal (`scdaemon[3831]: detected reader 'Cherry …'`,
`pcsc_connect failed: sharing violation`). The 2026-12-03 probe carried a
different, OpenSC-style `card-belpic` sequence from another pcscd client
that was not identified. Neither shows up in every attach. The rig never
competes with it: share mode `shared`; a connect is retried for up to 90 s
while another client holds the reader (`0x80100017`/`0x8010000C`/
`0x8010000B`/`0x8010000F`, except a steady `0x80100017` for 10 s, which
means pcscd gave the reader up - see above); the ATR and both APDUs run
inside ONE pcsc-lite transaction (`SCardBeginTransaction`, retried while
another client holds it: pcscd answers `SCARD_E_SHARING_VIOLATION` after a
100 ms nap), which also keeps a foreign block or reset out of that window;
and a transmit that fails because the card was reset underneath the handle
is redone after `SCardReconnect(RESET)` (3 attempts). Nothing is ever
stopped on its behalf.

Safety rules unchanged (below); the card process is treated exactly like
Renode: own process group, stopped by its PID, its exit verified, and a
SIGKILLed run's card is reaped by `--recover` (recorded pid + script path).

## Safety rules (shared bench — encoded in the runner, locked by the unit tests)
- Never touches pcscd, kernel modules, system config or packages; the reader
  arrives and leaves by hotplug, the rig only reads.
- At most ONE device, attached at most 10 minutes (wall-clock watchdog: detach +
  fail). The `stm32-ccid` labgrid place AND the cross-project bench flock
  (`/tmp/amperstrand-bench.lock`) are held for the whole attached window.
- Only processes it started are killed, by PID — never a name pattern (Renode,
  and in card mode the card process).
- Cleanup always runs (`finally`, SIGINT, SIGTERM) and is VERIFIED: `lsusb -d
  046a:003e` back to the baseline, no `usbip port` record for our endpoint, place
  free, Renode pid gone, card pid gone (card mode), no new pcscd reader. A
  SIGKILLed run is undone with `run_f469_usbip.py --recover <work dir>`
  (recorded ids only).
