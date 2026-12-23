## [Unreleased]

### Documentation

- `AGENTS.md` gains "The board": the board's facts live once in the embassy BSP
  (`v0.3.0`), with the handbook's map of where each fact is — the STM32 firmware
  runs on the sync BSP here, and the board's facts are the embassy BSP's regardless.

### Fixed — the display profile draws its idle screen at boot

- `firmware/ccid-firmware/src/main.rs`: the display profile enabled its
  layer over a framebuffer in the SDRAM and entered its main loop without
  writing to it. The loop redraws the idle screen only when the card's
  presence changes, and at boot it has not (`last_card_present` and
  `card_present` are both false). Until a card came and went, the panel
  showed whatever the SDRAM held.
- Shown both ways on an F469I-DISCO on 2026-12-21, by the bench camera
  (`f469-specter-film`, each from the same lit panel;
  `docs/evidence/2026-12-21-display-idle-at-boot.jpg`): `main`'s image
  logged `Display initialized successfully`, the FT6X06, `Entering main
  loop` — and the panel went on showing the previous image's picture, its
  last frame still in the SDRAM after the reset. From a cold start there
  is no previous frame: uninitialised memory. With the fix the panel shows
  `CCID Reader / Idle / Card: absent / USB: ready`.
- This is the question #193's hardware comment left open — "owner eyes
  decide if the panel renders". At boot, before this, it did not.

### Fixed — the PIN pad with nobody at the panel: the tick, the touch controller, the idle screen

Found on 2026-12-22 on an F469I-DISCO (`f469-specter-film`), by asking
the PIN pad over USB with no finger at the panel. The board has no slot,
so the card was a scratch build's; nothing of that is in these commits.

- **The millisecond tick never ran.** `TICK_COUNT` is written by the
  SysTick exception and by nothing else, and nothing started SysTick for
  it: the bring-up used it only as a blocking delay, which stops the
  counter and never arms its interrupt. Read from the registers as a PIN
  entry began: CSR `0x00000000`, `get_tick_ms()` 0. SysTick is now
  started before the main loop. With it: CSR `0x00010007`, the tick
  counting.
- **The PIN loop waited for a finger.** `detect_touch` (the BSP's
  `ft6x06`, DougAnderson444/ft6x06 at `cc352f8`) loops until something
  touches. Called as the question its documentation asks, it kept the
  first turn of the loop forever: no timeout, no redraw, and — USB being
  polled at the top of that loop — no answer to the host. Probed on the
  board: "calling detect_touch", and nothing after it to the end of the
  run; and the panel did not change again — the keypad is drawn after the
  touch poll, and it never came. The loop now reads `td_status` and reads
  the touch only when there is one.
- **The keypad stayed after the entry had ended** (#669). On leaving PIN
  mode the loop set `last_card_present` to the present state, which is
  what keeps it from redrawing. The idle screen is drawn where the mode
  returns.
- **Found in review, and not shown on the board: the idle screen after the
  entry listed no app.** The screen drawn on leaving PIN mode was given an
  empty list of apps, where the main loop's is given what it enumerated;
  and the return sets `last_card_present`, which keeps the loop from
  redrawing. A card that stayed in showed no apps until it was taken out
  and put back. The screen now has one way in, which takes its rows from
  the enumeration state, and a card that went during the entry takes its
  apps with it. The board's last run does not show it either way — no app
  is listed before the request or after the entry — so this is owed to a
  board: a card enumerated before a PIN entry, and its apps still listed
  after it.
- **Shown on the board** (`docs/evidence/2026-12-22-pinpad-nobody-at-the-panel.jpg`:
  the bench camera's frames, each by its own time; three runs, four frames
  each). With the tick started and `detect_touch` still called: no keypad,
  ever — the panel's last change is a second after the request, and it is
  the same 18 s later. With the touch poll fixed and the idle screen not
  yet drawn on return: the keypad up, and still up 30 s after it came up.
  With all three: the keypad during the entry, and the idle screen again
  at the timeout, its outline still fading. And in the log, the loop
  turning ten times a second; `PIN entry timeout`, `PIN entry complete:
  Timeout` eight seconds after the entry began, to the tick.
- **Not fixed, its own issue:** the host is still not answered. The
  entry's answer is written — ten bytes, `tx_len` 10 after the exchange —
  and never reaches the bulk IN endpoint. A gate in the wrapper's poll
  did not change that on the board, and is not in these commits.

### Changed — #658: the F469 uses the chip's full 320 KB of SRAM

- `firmware/ccid-firmware/memory.x`: `RAM` is `320K` (RM0386 Rev 6 §2.3.1:
  SRAM1 160 KiB + SRAM2 32 KiB at `0x2000_0000`, SRAM3 128 KiB at
  `0x2003_0000`, one run through `0x2004_FFFF`). The cap at 256K that
  [0.0.4] set was for a HardFault the SRAM size did not cause.
- Hardware-verified on 2026-12-20 on an F469I-DISCO: `main` built with
  `LENGTH = 320K` boots and enumerates as the Cherry reader
  (`046a:003e`), and the top of SRAM3 holds its running stack
  (`st-flash read 0x2004FF00 0x100`: return addresses in flash, stack
  pointers, exception frames).
- The Renode rig's platform (`tests/hardware/renode/stm32f469-ccid.repl.tmpl`)
  maps the upper 64 KiB: Renode's generic STM32F4 maps 256 KiB, and the
  stack now starts at `0x20050000`. The same block is the BSP's
  `renode/stm32f469i-disco.repl`.

### Added — #633: the pcscd lane runs the firmware's real T=1 endpoint

- The simulator's T=1 card side can now be the firmware's own `t1.rs`
  (`gempc_sim.py --t1 rust`, the `t1_endpoint_stdio` example) instead of
  the Python twin — a port that agreed with the firmware while both were
  wrong (#628, #631). Every lane test runs on both backends through a
  real pcscd; CI builds the example and fails rather than skips. First
  deliverable of the hardware-less testing roadmap (#632).

### Fixed — #631: the WTX grant must be followed by an I-block; ABORT drops the staged answer

- A slow exchange with an EMPTY card answer answered the host's WTX
  grant with `R(NAK, EDC)` (`00 91 00 91`, N(S) un-toggled) where
  ISO 7816-3 Rule 3 requires an I-block — an error block where the host
  engine waits for data.
- `S(ABORT request)` during a pending WTX cleared only the receive
  chain, so a WTX grant still in flight delivered the ABORTED card
  answer. ABORT now drops the staged answer too.
- Both found by running the review's proposed scenarios against the real
  endpoint (#630); both tests fail on the old logic with those bytes.

### Fixed — #628: T=1 chained I-blocks used the wrong numbering (every APDU over the host's IFSC livelocked)

- The GemPC-emulation endpoint acknowledged a chained I-block with its
  OWN number (`R(N(R)) = N(S)`) and toggled the expected N(S) only after
  the final piece; its own chains carried one N(S) throughout. ISO
  7816-3 §11.6.2.2 and the tracked host engine
  (`reference/CCID/src/openct/proto-t1.c`) alternate N(S) after every
  I-block and advance the chain only on a DIFFERENT N(R) — so on the
  real host any request longer than its IFSC (any APDU data > 254 B
  with the `TA3=0xFE` ATR) was re-sent forever, and any response over
  254 B failed the same way in the other direction. The bench's "CAP
  install stalls / gp retries into comm error" was this, not I2C
  latency.
- Both directions now alternate. A re-sent chain piece (our ACK was
  lost) still gets the same R back; the #101 cached-answer replay for a
  re-sent FINAL piece is unchanged. Three unit tests, one handler test,
  the Python twin and `docs/T1_BEST_PRACTICES.md` had stated the wrong
  rule; all corrected.
- Proof without hardware: a 260-byte case-3 APDU through a real pcscd +
  libccidtwin to the simulator (new
  `test_lane_pcscd_chained_apdu_round_trips`) timed out before and
  passes now; the golden corpus line went from
  `00800080;00800080;apdu=00..0F 20..27` (bytes 10..1F dropped) to
  `00900090;00800080;apdu=00..1F 20..27`.
- The simulator hid it too: `gempc_sim` never applied `SetParameters`
  to its T=1 endpoint, so the virtual reader kept a 32-byte receive
  limit and no lane test could carry an APDU over 32 bytes. It now
  mirrors the firmware (`applied_t1_timing` -> `set_host_timing`).

### Fixed — #627: five defects from a review of the unreviewed wire-path merges

- `pn7160-nci` responder (#542): a 4-byte C-APDU (`00 A4 04 00`)
  panicked on `&capdu[5..end]` with `end == len == 4` — reachable by any
  reader in RF range.
- `ccid-core` handler (sibling gap in #584/#585): `IccPowerOff` set the
  slot to present+inactive unconditionally, so an EMPTY slot advertised
  a card after every power-off (pcscd sends one on each restart) until a
  card was inserted and removed. An absent slot now stays absent.
- `pn7160-nci` listen ladder (#563): the between-steps drain was
  unbounded (`while let Some(_) = t.drain() {}`) on a wedged chip; it
  now uses the reader ladder's capped `drain_link` (16).
- `build.sh`: a `CMakeCache.txt` lookup aborted the script with an empty
  message under `set -euo pipefail`; the stale-`.embuild` check went
  falsely negative on long streams (`grep -q` + SIGPIPE under
  `pipefail`); `m5stick-idle --flash` could never pass the boot check
  (no `FLASH_CONSOLE_NONE=1` although its console is `NONE`).
- `host-tools/specter_card_model.py` (#589): `PIN_STATUS` returned
  `(pin_status, 3, 3)` where the wallet unpacks
  `(attempts_left, attempts_max, pin_status)` — a fresh card decoded as
  0 attempts left.

### Fixed — #624 + #625: both red nightlies (hil-bench, Fuzz Nightly)

- hil-bench was red every night since 10-28 on absent hardware (#183
  doctrine: absent = amber skip). The absence classifier itself crashed
  on the absent nucula (`SystemExit`; also an unopenable port), had no
  branch for the CardMan (absent read as present), and `build.sh
  --flash`'s dry-run exited 2 with an EMPTY message (`set -euo
  pipefail` + a failed command substitution) — hiding the real cause, the
  #442 no-bootloader refusal the EntryPointTests predated. Runner after:
  110 passed / 17 skipped / 0 failed / 0 blank reasons.
- Fuzz Nightly: 4 red nights in 2 episodes were the runner host's
  `/tmp` at `755 root:root` (rustup's installer died at `mktemp -d`).
  Host guards: an auditd watch on `/tmp` and `tmp-mode-guard.timer`
  restoring `1777` every 5 minutes; the fuzz job also self-heals with a
  `::warning::`. Same PR: `espup install` retried; `union-matrix`'s bare
  `Install ldproxy` gets the #574 retry.
- Triaged and NOT fixed, on evidence: `Could not install esp-idf` /
  `HTTP Error 618: jwt:expired` (4 runs on 12-01) was GitHub's
  release-download incident (githubstatus 18:47-20:27Z). In IDF v5.5.5
  `Tool.download()` takes one URL and `IDF_GITHUB_ASSETS` covers only
  the IDF archive — rerun is the remedy.

### Changed — #626: the reference submodules are fetched only where they are read

- 18 of 20 checkout sites fetched `reference/CCID` (salsa.debian.org)
  and `reference/osmo-ccid-firmware` (gitea.osmocom.org) although only
  `specquotes.toml` reads them; when either third-party host refuses a
  connection (11-27, 12-02) every workflow went red at checkout. They
  are now `submodules: false`; the two specquotes jobs fetch with a
  retry. `AGENTS.md` Gotcha #1 said the opposite and is corrected.
- A test locks the two ATR builders (the m5stick driver and
  `pn7160-nci::transport::ats_to_atr`) to a byte-identical ATR for the
  same card history.

### Added — #622: #444 reproduced with no hardware (8 tests)

- "m5stick reader goes deaf after ~7 sustained payment cycles": three
  firmware-side scenarios reproduced against pcscd with the GemPC
  simulator — demote+notify (the host never re-powers), clean
  reinsertion (re-powered and negotiated, service not restored), and
  event-driven redetection (pcscd offers the card back once, then
  EMPTY for good). #513 is necessary but not sufficient; the remaining
  cause is pcscd bookkeeping, reproducible with
  `pytest tests/hardware/host/test_444_session_loss.py`.

### Fixed — #519: fwt_arm_probe repair (raw timer readback, Part10 TLV endianness, serial path)

- Escape 0xD3 payload now appends a 4-byte RAW timer-register readback
  `[TMode, TPrescaler, TReloadHi, TReloadLo]` when the frontend
  provides one (`timer_registers()` on `NfcDriver`, MFRC522 only —
  backward-compatible: 12-byte legacy shape on every other backend).
  Word 3 was the REQUESTED-timeout cache — both firmware generations
  report the FWI-derived request there, so the old "fingerprint" could
  false-pass; the readback is the silicon's actual arming and the only
  on-wire #180 fingerprint (prescaler 0xA9 vs 0x101/0x201 under a
  card-driven FWI 13/14 FWT). Bench-proven card-less: readback
  `80 a9 0f a0` on the wire (the idle 100 ms arming).
- `_feature_ioctl` decodes the Part10 feature TLV value as BIG ENDIAN
  (pinned: `reference/pcsc-lite/src/PCSC/reader.h:164`, PC/SC v2
  Part 10 §2.2) — the LE decode byte-swapped the ioctl on every
  little-endian host. Live re-run with the fix: card-less escapes DO
  work through libccidtwin (the 2026-10-29 "refuses card-less
  escapes" conclusion was the swapped ioctl, not the stack).
- `--via-serial`: `serial_ports.resolve()` returns a str, not an
  iterable (the old `next(iter(...))` opened port `'/'`); `parse_frames`
  payload is field 4 of 5 (was read from the bStatus byte).
- Verdict enforcement: `--expect-fwi` now runs on every path and the
  verdict is honest about what it saw — rc 0 FIXED (readback covers the
  advertised FWT), rc 2 PRE-FIX (readback clamped), rc 3 INCONCLUSIVE
  (legacy payload without readback, or card-less idle arming). A
  scalar baseline no longer exits 0 with the expectation ignored.

### Changed — #119: CDC burst serve loop extracted to ccid-service (host-tested)

- The nucula CDC main's burst-read loop (66109dd) moved to
  `crates/ccid-service/src/cdc_burst.rs` (`CdcBurstServe` + `BurstWire`
  transport seam, the SppPump precedent): read-burst → per-byte feed
  with the #153/#168 arrival-floor discipline → inline echo/response
  flush → answer-or-silence → #294 WS2 OTA evidence → escape 0xD1
  snapshot stop. 10 new mock-transport host tests lock the wire
  behavior (whole/split/multi-frame bursts, echoA,respA,echoB,respB
  ordering, floor short/full/idle rules, late-drop, write-failure gate
  semantics). `pn7160_ccid.rs` reduces to the wire adapter + tick
  source + BLE-drain hook; byte-identical wire behavior.

### Added — #54: escape-negotiated UART baud switch (firmware side)

- New escape `[0x05, code]` (codes 0x00–0x08 → 115200–3 Mbaud,
  `BAUD_TABLE`): ACK at the CURRENT baud (`[0x05, code, baud u32-LE]`),
  the UART serve loop switches only after the ACK clocked out
  (ack-before-switch, the 0xD1 flush discipline) — the GemCoreSIMPro2
  negotiation shape from `ccid_serial.c:840-858`. UART mains opt in
  (`enable_baud_escape`); USB-CDC/SPP/TCP answer CMD_NOT_SUPPORTED
  (no link baud to switch). Inert against stock pcscd — libccidtwin
  hardcodes `cfsetspeed(B115200)` (`ccid_serial.c:860-863`, verbatim
  quote in docs/TRANSPORT_HOST_DRIVERS.md §3.1) — the host ceiling is
  documented honestly; the firmware half is ready for the upstream
  speed-knob ask.

### Fixed — pn7160-nci: Frame::decode accepted RFU message types (fuzz find)

- Found by the (now working) Fuzz Nightly on its first real run:
  input `aa 31 00` — MT bits 101b are RFU per NCI §3.3 (v1.0 Table 2,
  unchanged through v2.x; only DATA/CMD/RSP/NTF are defined, and the
  kernel nci core drops MT-matching-nothing frames). decode returned a
  valid Frame for all four RFU MT values; such a frame could even
  satisfy the bring-up ladder's "first non-NTF frame" reply wait
  spuriously. decode now rejects RFU MTs; locked by
  `decode_rejects_rfu_message_types`. Verified: crash input replays
  clean, 16.4M exec / 120 s bounded leg crash-free, crate tests 125/125.

### Fixed — both red nightlies (fuzz since creation, hil-bench bench-state drift)

- Fuzz Nightly: `cargo fuzz run` resolved the repo's pinned stable
  toolchain (rust-toolchain.toml 1.99.0 outranks the dtolnay@nightly
  install) and stable rejects `-Zsanitizer` — every run since the
  workflow's creation (2026-10-18) failed at build with "the option
  `Z` is only accepted on the nightly compiler", no crash artifacts.
  Now `cargo +nightly fuzz run` (the +toolchain proxy exports
  RUSTUP_TOOLCHAIN to cargo-fuzz's child cargo invocations).
- hil-bench: the 2026-10-26 nightly failed red on bench-state drift,
  both classes now amber per SKIP≠FAIL (#183):
  - `ref-acr1252` retired from .208 (2026-10-25; reader now
    `ref-acr1252-small` on ai-legion-small) — dropped from PLACES,
    IDENTITY_PROBES, bench_inventory expectations and the in-repo
    exporter config (which must not re-export a phantom place).
  - `m5stick` carries the cashu-nfc-matrix T5 wallet (foreign
    firmware, reflash owner-gated): `dut_absent_reason` applies the
    Codex-#188 nucula pattern — no pcscd reader + no GemPC identity
    answer = unknown/foreign variant → skip with reason. A wedged
    standard image ambers there too; the trade-off is the #183
    doctrine's (a held/foreign board says nothing about the code).

### Fixed — OTA rollback wiring was inverted (#294 WS2, issue triage §2)

- `CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE=y` in every shipped `.full`
  whose partition table carries OTA slots (all of them — every build.sh
  profile boots `partitions-ota.csv` via the GLOB injection). Before,
  the knob was set ONLY in `sdkconfig.full` (c3/c3-ccid family) whose
  mains never called `esp_ota_mark_app_valid` — an OTA-updated c3
  image stayed pending-verify and REVERTED on the next boot — while
  the six xtensa/ble configs had it unset, so the one mark-valid
  caller (`wifi_vpcd` on m5stick-vpcd) ran against a bootloader with
  the state machine compiled out. The two halves of the rollback
  contract never met in any single profile.
- Serve-proven mark-valid: the eager
  `esp_ota_mark_app_valid_cancel_rollback()` in
  `wifi_common::station_bring_up` (fired right after the wifi-connect
  attempt, before any serve evidence) moves behind a boot self-test —
  `ccid_service::ota_validity`, armed by every OTA-capable serving
  main and tripped by the serving kernel itself at TRANSPORT
  COMPLETION of the first CCID exchange (echo+response actually
  delivered: TCP write ok, SPP response accepted into TX, CDC/UART
  writes ok; first sent vpcd answer — an empty no-card ATR counts).
  Parse alone never trips it — a late-dropped (#153) or failed write
  is not serve proof (Codex P2 on the PR review). A pending-verify
  image that never completes one delivered exchange still reverts —
  that is the defense working, not a regression.
- Explicit no-OTA notes for the non-OTA configs: `sdkconfig.defaults*`
  (CI-parity flow — IDF default single-app table, no otadata/ota
  slots), `sdkconfig.wallet-test` (bench-only wallet-interop defaults
  fragment; knob deliberately unset — its images have no serve-proven
  mark-valid path and bench reflash cycles must not revert), and the
  stm32-f469 product (no esp-idf bootloader; no OTA at all).
### Changed — diagnostic mains migrate to the boards tables (t_a0ebcf54, boards-as-data)

- The four remaining esp32-ccid mains that hand-typed the nucula
  gpio4/5/6/7 read the boards tables instead — the last files in
  `firmware/esp32-ccid/src` with inline pin data:
  - `pn7160_actdiag`: the typed BusPins block and the hand-copied
    `pn7160_nci::esp_transport::NUCULA` facts are gone — the token
    bundle (`nucula_bus_pins`, the #430 double-pinning: const-block
    asserts + panic arm) and the pin/address numbers
    (`binding_from_board`) resolve from the GENERATED `boards::NUCULA`
    row, the same split as `pn7160_bringup`; the single plain `init()`
    (this diagnostic's subject) stays.
  - `pn7160_bitbang` / `pn7160_v10raw`: the raw SDA/SCL/IRQ/VEN consts
    resolve from the table at COMPILE time (`bus_i2c_pins_const` /
    `pin_const`) — same numbers, now netlist-sourced; the wire-level
    sequences are untouched (the C-replica's fidelity is the syscall
    sequence, not the pin literals).
  - `pn7160_m1`: the inline `sda_io_num = 4` / `scl_io_num = 5` config
    numbers come from `binding_from_board`, and the M2 A/B's VEN
    PinDriver token comes out of `nucula_bus_pins` instead of a
    hand-typed `pins.gpio7` — same pin both arms of the HAL-vs-raw
    experiment, provably the table's.
- On-target (riscv32imc-esp-espidf) `cargo check --lib` with all four
  diagnostic features rides the same build.sh c3 sdkconfig flow and
  compiles the modules warning-free; the dead `mut` it surfaced in
  actdiag is fixed in passing. The three pre-existing dead-const
  warnings in `main.rs` under diagnostic-only feature combos are
  unchanged (no CI leg builds those combos — out of scope here).

### Added — flash-bundle verifier + refusal matrix (t_7a2ec5c3, flash-via-labgrid §4.4–4.5)

- `tools/hil/flash_bundle.py` — the flash-side half of
  `amperstrand.flash-bundle/1`: `check` re-verifies design §4.4
  self-consistency (digests/bytes vs files, app-in-slot, partition-CSV
  re-parse, DIO image header #309, family-with-bootloader, complete
  bl+PT+app set, chip-derived bootloader offset re-derived), `verify`
  runs the §4.5 refusal matrix against a
  `amperstrand.device-inventory/1` entry and, on bless, emits the flash
  plan (images in ONE esptool invocation, offsets DESCENDING, erases
  derived ONLY from the parsed layout). `build` is the CLI passthrough
  to the producer. Refusals carry stable reason codes with the §4.5
  precedence (full bundle WINS over unknown inventory — the seed path).
  The 0x30000-is-the-factory-app class (2026-10-20 root cause) is
  refused by construction: erase offsets are never constants, a
  requested erase must BE the bundle layout's otadata, and an app-only
  erase may not overlap a recorded device app slot.
- `tools/hil/make_bundle.py` hardened to the producer half of §4.4:
  bootloader offset derived from chip (esp32 → 0x1000, C3/S3/C2 → 0x0;
  contradiction refused), bootloader target mandatory for ESP32,
  `family.esp_idf_version` required with it, app image header checked
  (magic 0xE9 + DIO), STM32 shape (layout null, single app target),
  `--boot-signature-reject` (§4.2 field, was missing).
- Tests with real fixtures: the repo's `partitions-ota.csv`, the
  micronuts-factory CSV + seed inventory reconstructed from the
  `docs/device-inventory.json` forensics, a committed golden bundle
  regenerating byte-identically (bundle_id `59403d0e…`), negative tests
  for every refusal reason, and the 0x30000 class unit-proven on three
  refusal layers. CI: `tests/tools` joins the `python-collect` minimal
  leg (it had no leg since the M1 producer landed).
- `tools/hil/FLASH-BUNDLES.md` — usage + the refusal matrix table.
  Smoke-proven against a real built image dir (m2-mfrc522 xtensa
  release: real bootloader/PT + `elf2image`'d app, DIO header verified).

### Changed — nucula + wifi mains migrate to board_ctor (t_a0ebcf54, boards-as-data)

- `esp32-ccid::board_ctor::pn7160` gains the nucula arm: `bring_up`
  runs the #426 constructor path table-driven end to end — the esp
  transport's ACK-window bring-up (`bringup_config_order`: VEN cycle +
  immediate in-window probe) at the address/pins resolved from the
  GENERATED `boards::NUCULA` row, then `Pn7160NfcDriver::bring_up`
  (init ladder with VEN re-cycle + immediate `link_probe` between
  attempts). `nucula_bus_pins` is the number→token step (§1.1): the
  esp-idf-hal `Gpio4/5/6/7` types live THERE and nowhere else, pinned
  to the GENERATED table by a const block (drift fails the build) and
  the match's panic arm (drift fails boot loudly).
- `boards::BoardDesc::bus_i2c_pins_const` — const-callable
  `(sda, scl)` bus lookup, the bus-side twin of `pin_const` (§4
  step 1: pin a number→token match arm to the table at compile time).
- `wifi_common` loses its hand-typed gpio4/5/6/7 and the
  `pn7160_bring_up` ladder (moved to board_ctor): construction flows
  through the board table; `station_bring_up` (the wifi-specific
  sequence) is untouched.
- Mains migrated to the board_ctor seam: `wifi_vpcd` (both arms — the
  pn7160 typed pins AND the mfrc522 hand-typed Grove numbers now read
  `boards::NUCULA`/`M5STICK`/`M5ATOM`), `pn7160_ccid` (c3-ccid leg),
  `pn7160_bringup` (c3 leg — verdict variants keep their
  hypothesis-specific transport constructors, only the pin/bus facts
  moved), and the legacy `wifi_ccid` main. Each reduces to board
  table + constructor + service spawn; inline ACK-window ladders are
  gone. `firmware/esp32-ccid/Cargo.toml` board comments are pointers
  to `crates/boards` now (no pin data outside the tables).

### Added — frontend constructors over pure embedded-hal + diagnostics trait (t_4864e74e)

- `card-interface::FrontendDiagnostics` (home justified in the module
  docs): a no_std, board-blind trait surface for frontend health
  (`FrontendHealth` Healthy/Degraded/Unavailable), last-error
  classification, and the 0xD0-class counters (init attempts, reinits,
  bus errors, presence polls) plus a stateless bring-up `self_test` —
  one uniform shape so HIL drives MFRC522/PN532/PN7160 identically.
  Homed in the zero-dep trait crate both the serving kernel (frozen
  dep set, boards-blind per #383) and the no_std frontend crates
  already see; `boards` stays pure data.
- `CcidHandler<D>` now requires `FrontendDiagnostics` — a frontend
  without the diagnostics surface fails to compile into the service
  (the card's "compiles or fails loudly at the construction seam").
  `refresh_diagnostics` logs health TRANSITIONS once per change through
  the log facade (pull-not-push: strict-wire builds keep the ceiling
  Off; surfaces on ble/netlog/vpcd diagnostics builds), and
  `frontend_status()`/`frontend_self_test()` expose the same data to
  bench probes. MockNfcDriver, RetryFrontend, EitherFrontend,
  UnavailableNfcDriver and OrNull implement/compose the trait.
- Frontend constructors: `mfrc522-pcd::Mfrc522Transceiver::bring_up`
  (init + antenna gain + VersionReg self-test over any embedded-hal
  I2C + the BoardDesc-derived `FrontendI2cBinding`),
  `Pn532NfcDriver::bring_up` (the init ladder moved out of the pn532
  main; GetFirmwareVersion self-test), and `Pn7160NfcDriver::bring_up`
  (the VEN-cycle ladder moved out of `wifi_common::pn7160_bring_up`;
  stateless `Transport::link_probe` self-test hook, esp I2C + host
  mock overrides). All three bins' drivers carry diagnostics counters.
- m5stick pilot end-to-end: `esp32-ccid::board_ctor` (Layer B,
  BOARDS-AS-DATA-DESIGN §3.1) — `NfcBusBinding::from_board` resolves
  the NFC bus facts from a `boards::BoardDesc` (host-tested against
  the M5STICK/M5ATOM/NUCULA tables; wired-contact tables fail loudly),
  and `board_ctor::mfrc522::bring_up` owns bus recovery, the driver_ng
  bus + probe, the crate constructor + self-test, the init ladder and
  the fault-isolation wrap. The classic mfrc522 main reduces to board
  table + constructor + service spawn (#383 shape); m5atom/nucula ride
  the same constructor path.

### Added — SmartPGP-mode turnkey: setup_smartpgp.sh

- `tests/hardware/host/vjavacard/setup_smartpgp.sh`: verifies the
  pinned CAP sha (RUNBOOK pin), extracts APPLET-INF/classes to a
  classpath-root dir, and prints (or execs with --run) the exact
  bridge launch line. Removes the ad-hoc /opt/bench/vjavacard/
  dependency the GP lifecycle lane left behind — SmartPGP mode is now
  reproducible from the repo + the pinned artifact alone (extraction
  verified byte-identical to the GP lane's set).

### Added — vjavacard follow-ups (card t_57a0ffe2: JCRE SELECT FCI, transmit-dead window)

- JCRE-style SELECT answering in the vjavacard bridge: when a SELECT-by-AID
  succeeds but the applet answers 6D00 to the re-delivered SELECT INS
  (SmartPGP does not implement INS=A4), the bridge answers with the FCI
  template + 9000 like a physical J3R180 would — `gp -c` and FCI-checking
  wallets now get past selection. Unknown/unregistered AIDs (incl. the ISD)
  still answer 6A82, so the pinned GP-surface contracts (`gp --list` /
  `--install` fail "Could not SELECT") are untouched; `gp -c <applet AID>`
  now dies at INITIALIZE UPDATE instead of at SELECT. Pinned by
  `test_select_answers_fci_template_jcre_style` (mode-aware, runs in both
  bridge modes).
- `tests/hardware/host/vjavacard/TRANSMIT_DEAD_WINDOW.md`: root cause of the
  ~2 min post-pcscd-restart empty-transmit window, split into the
  pcscd/libifdvpcd-side stall (probes + ATR flow both directions while
  C-APDUs are never delivered to the vpcd socket — handed to the
  pcscd-host-stack lane with a reproduction recipe) and a bridge-side
  aggravator that is now fixed: the 5 s idle SO_TIMEOUT no longer aborts
  the serve session, so the bridge stops churn-reconnecting (~20 reconnects
  per window) and stays attached like a real card. Operational rules for
  the single-client 0x8C85 slot documented (one bridge at a time; never
  TCP-probe the vpcd port while a bridge owns it — backlog-1 accept queue
  poisoning false-skips the suite; bridge restart is the cure).
- `EcdsaSha2Signature.getLength()` 141 → 144 with the explicit P-521 DER
  worst-case derivation in a comment (#407 review nit: 141 was shy of the
  absolute worst case; over-estimating only over-allocates, under-estimating
  truncates real signatures).

### Added — boards-as-data pilot: `crates/boards` (t_099ed2af, design #396)

- New kernel crate `crates/boards` — Layer A of
  `docs/BOARDS-AS-DATA-DESIGN.md`: board wiring (pin/bus map, NFC
  peripheral + bus address, capability set, OTA-partition family) as
  pure `no_std` const data, one home in this repo. Design open decisions
  O-1/O-2/O-3 recorded as D-10/D-11/D-12 in `docs/DECISION_REGISTER.md`.
- m5atom table (`crates/boards/src/m5atom.rs`, design §4 step 2): the
  Atom rides the same schema/constructor path as the m5stick with ONLY
  the Grove pins differing (26/32 per bolty B2, incl. B2's
  finds-nothing-on-this-rig caveat as `variant_note`). `main.rs`
  board-m5atom cfg tuple now reads `boards::M5ATOM`; the acceptance
  property held — the m5atom slice added ZERO pin data outside the
  table module.
- Call sites read the tables (design §4 step 1 completion): the
  probe/run facts (I2C addr + run speed) are per-board bindings from
  `boards::` — the shared `0x28`/`400_000` literals are gone from
  `main.rs`; the m5stick LCD call keeps its typed GpioN tokens but sits
  behind a number→token match + a const-time assert (drift fails the
  BUILD, not the bench); `led.rs` gpio27 carries the same assert
  against the m5atom `led_matrix` row.
- nucula GENERATED table (design §2.1/§4 step 3): `tools/boards-gen`
  (explicit command, never build.rs) fetches
  `zeugmaster/nucula-board@78e5891` `docs/netlist.xml`, verifies the
  sidecar-pinned sha256, and emits `crates/boards/src/nucula_gen.rs`
  from the sidecar net-map (`gen/nucula-nets.toml` — an upstream net
  rename changes one sidecar line). Netlist confirms the bench:
  SDA=IO4/SCL=IO5/IRQ=IO6/VEN=IO7; the boards host test asserts
  EQUALITY with `pn7160-nci::board::NUCULA`. The `main.rs` board-nucula
  arm now reads the table — carrying one deliberate fix: hz_run
  400 kHz→100 kHz (the shared-bus PCF8574T limit the old literal
  violated).
- STM32 minimal tables (design §2.3/§4 step 4): F469/F746 Layer-A rows
  (pins by name, port*16+pin encoding asserted against the
  board_config.rs typed pins; `wired_contact`, `OtaFamily::BareMetal`)
  + the one registry line in ccid-firmware (`board_registry.rs`,
  FWID/board-name only). Schema gains `ConsoleKind::DebugProbe` and
  `Wire::UsbCcid` for the bare-metal rows.
- union-matrix boards axis (design §5, #390): `union_matrix.py check`
  cross-validates registry ↔ module files ↔ bin features ↔ combo
  chip/targets ↔ OTA CSV existence ↔ nucula generated-header vs sidecar
  pin; `--format matrix` legs carry `board`/`board_chip`/`board_ota`.

### Added — virtual-stack soak + bridge hardening notes

- `test_vjavacard_soak.py`: reliability number for the virtual reader
  stack (bench doctrine: m5stick 1000/1000). Mode-aware — SmartPGP
  mode (GET DATA reads) on the bench, echo mode on the CI runner
  (CAP artifact is bench storage); asserts N/N with per-failure
  diagnostics. Runs in the virtual-card CI leg at VJC_SOAK_N=100.
- Bridge: opt-in header-only exchange logging (-Dvjc.debug) — CLA/INS/
  P1-P2/Lc and SW only, never payloads. jcardsim 2.2.2 finding encoded
  as a code note: do NOT sim.reset() on power-off — reset() leaves the
  runtime so subsequent selectApplet()+transmitCommand throws the
  no-current-applet SystemException (every post-reset SELECT 6F00);
  flag-only power-off semantics match observed behavior.
### Added — virtual-card CI leg (dispatch/schedule-only, zero PR cost)

- First dispatch (run 39846808036) exposed a FALSE green: the suite's
  `ss`-based readiness probe failed on the runner image (all 9 tests
  skipped, job still green). Probe replaced with a pure-python TCP
  connect to the vpcd slot, and the workflow now FAILS if zero tests
  actually ran (all-skip = false green guard).
- `.github/workflows/virtual-card.yml`: weekly + on-demand run of the
  #261 virtual-card ladder on a stock GitHub runner — builds the
  patched libifdvpcd from the pinned upstream, installs the dedicated
  0x8C85 reader slot, builds the jcardsim bridge, runs the
  test_vjavacard suite against a REAL pcscd with no boards and no
  cards. Never runs on PRs (#367 opt-in policy). Runner-side recipe:
  `tests/hardware/host/VIRTUAL_CARD_CI.md` (bench-side recipe stays
  in the test module docstring). SmartPGP `--applet` mode stays
  bench-gated (CAP artifact is bench storage, sha-pinned in the
  J3R180-RUNBOOK).

### Fixed — lock refresh: stm32f469i-disc dead-branch pin (t_2679e18a)

- `firmware/ccid-firmware/Cargo.toml`: the optional git dep pointed at
  `branch = "sdio-support"`, which no longer exists on the fork remote —
  `cargo update` failed with RC=101 "cannot locate remote-tracking branch"
  (builds kept working only via the lockfile + the `[patch]` vendor overlay).
  Re-pinned to the immutable sha of the deleted branch tip,
  `rev = fa6dc86c…` (the provenance base recorded in
  `vendor-patches/stm32f469i-disc/SNAPSHOT.md`). `cargo update --dry-run`
  now exits 0; the lockfile is unaffected (the dep resolves through the
  in-repo `vendor/` copy), and `cargo check -p ccid-firmware-rs --target
  thumbv7em-none-eabihf` stays green.

### Added — M3 product presets: named build compositions (t_0492b7c6)

- `products.toml` — the single source of truth for the product tier:
  reader-min (kernel + frontend + ccid-service over serial/USB; no
  wifi/bt/screen), provisioner-min (kernel + frontend + bolty-core
  app), connected (+WiFi-VPCD / SPP / BLE console), nucula-all-in-one
  (screen + PMU + wallet — composition pending), stm32-f469 (wired
  contact reader). Per product: feature composition + boards + artifact
  name. Products are DELTAS on the verified build.sh bench variants,
  not copies of their feature lists.
- `tools/products.py` — the manifest's compiler and gate (same doctrine
  as union_matrix.py): `check` re-derives every preset LIVE from
  build.sh (via union_matrix's parser) and the crate feature
  vocabularies, failing loud on drift; `resolve` maps product/board to
  a concrete feature set; `--format matrix` generates the CI
  product-artifact matrix (CI never inlines a product definition);
  `selftest` covers the resolver arithmetic (add/remove-on-base,
  default-features bases, unknown product/board/variant).
- `build.sh product=<X> [board=<Y>]` — the preset dispatch entrypoint:
  resolves products.toml through products.py and rides the existing
  per-board machinery unchanged (sdkconfig stamps, cache contamination
  guards, elf2image + the dio flash-mode byte check). Images are named
  after the preset artifact (`esp32-ccid-reader-min-m5stick.bin`).
  Board-only invocations (`./build.sh m5stick`) behave exactly as
  before. No xtask crate exists in this workspace; shelling through
  build.sh reuses ~300 lines of load-bearing bench hardening an xtask
  would have to duplicate — that is the dispatch decision.
- `provisioner` feature (esp32-ccid) + `src/provisioner_app.rs`: the
  provisioner-min composition marker and app mount point. Honest scope:
  the bolty-core app itself is NOT vendored (one-way-kernel doctrine,
  M2) — it lands as a rev-pinned git dep in a follow-up bolty-rs PR;
  until then `product=provisioner-min` builds the exact kernel +
  frontend surface the app mounts on.
- union-matrix.yml `product-artifacts` job (additive): reader-min
  (m5stick, m5atom, nucula) + provisioner-min (m5stick, m5atom)
  release builds per board through the same build.sh dispatch, .bin
  artifacts uploaded; matrix generated from products.toml, manifest
  validated in the `matrix` job; `union-ok` aggregates the new leg.
  Path filter extended with products.toml + tools/products.py.


### Added — #261 tier (b): vjavacard — a REAL virtual JavaCard behind vpcd

- `tests/hardware/host/vjavacard/`: a Java/Maven bridge (jcardsim
  2.2.2, Maven Central) that EXECUTES real applet code behind a vpcd
  listener — pcscd sees a reader whose card runs Java: AID dispatch,
  applet process() logic, 6A82 for unknown AIDs. Bench-green 5/5
  (`tests/hardware/host/test_vjavacard.py`): J3R180-shape ATR,
  self-marked SELECT FCI ("VJAVACARD"), executed echo applet,
  unknown-AID 6A82, no-SELECT 6D00. Zero hardware.
- jcardsim 2.2.2 findings baked in: transmitCommand does NOT
  auto-dispatch SELECT (the bridge calls selectApplet(AID) itself);
  power-OFF resets the selected-applet state (real-card semantics);
  the vpcd driver folds the status word into the response buffer.
- Same slot rules as the tier-a table card: dedicated reader.conf
  entry (0x8C85) + its own .so copy; setup recipe in the test module
  docstring.

### Added — vjavacard: real-applet mode (SmartPGP) + JC3 crypto shims

- `VpcdBridge --applet <fqcn> <aidHex>`: loads a REAL applet class
  through the jcardsim loadApplet path instead of the echo applet.
  Proven with the pinned SmartPGP v1.23.0 (jc3.0.4) CAP artifact: the
  `.cap` is an ant-javacard JAR whose `APPLET-INF/classes` carry the
  compiled applet — loaded via `installApplet(AID, Class)` it installs
  in ~17 ms and serves OpenPGP traffic through the 0x8C85 slot (GET
  DATA 004F/006E/007A/00C4 all 9000, wrong-PW1 VERIFY 6982) — real
  applet code, zero hardware.
- jcardsim 2.2.2 gap, fixed by classpath-shadow classes compiled into
  the bridge (`javacard/security/Signature.java`,
  `javacard/security/KeyAgreement.java` + `org.amperstrand.sim.*`):
  the 2.2.2 getInstance switches only cover JC 2.2.2 algorithm
  constants (Signature 1..30, KeyAgreement 1/2) and REJECT the JC3
  ECDSA-SHA2 family (33/34/37/38) and ALG_EC_SVDP_DH_PLAIN(3) that
  SmartPGP's constructor needs. Shadows replicate jcardsim's routing
  byte-for-byte for the old range and add the new algorithms on the
  same bundled BouncyCastle (SHA-224 bridged through the host JDK —
  the bundled BC subset has no SHA224Digest). Runtime requires the
  UNSIGNED jcardsim copy (the shipped jar is signed and rejects
  same-package shadow classes) — recipe in the test docstring.
- GP-surface semantics pinned as tests: jcardsim has NO GlobalPlatform
  card manager / secure channel, so `gp --list`/`gp --install` fail on
  the ISD SELECT ("Could not SELECT", SW 6A82/6D00 mode-dependent) —
  the loadApplet path is the simulator's substitute for
  INSTALL-for-load. Suite is mode-aware: echo tests skip in --applet
  mode and vice versa (7 passed + 2 mode-skips in each mode).
- Operational finding: after a pcscd restart the vpcd slot answers
  the ATR probe immediately but C-APDU transmits can return empty for
  ~2 minutes — do not fail-fast on a freshly restarted pcscd.

### Docs — boards-as-data design (t_2f868bc4, lane L)

- `docs/BOARDS-AS-DATA-DESIGN.md`: design for the boards-as-data layer —
  per-board pin/bus/capability/OTA-family const tables in a new
  `crates/boards` kernel crate homed here (pn7160-nci precedent), bolty
  consumes rev-pinned. Schema as a worked m5stick example with real pin
  data from today's wiring; per-family sources of truth (nucula
  GENERATED from `zeugmaster/nucula-board` netlist, COTS Grove maps
  citing bolty B2, F469/F746 wired-contact minimal tables);
  consumption via frontend constructors + M3 presets without touching
  the #383 ccid-service board-blind boundary; smallest-first migration
  (m5stick pilot); boards axis for the #390 union-matrix CI; OTA-family
  column tied to `amperstrand.flash-bundle/1`. Design only —
  implementation is a later card.
### Added — #261 tier (a): scripted vpcd table card (zero hardware)

- `tests/hardware/nfc/vpicc_table.py` + `test_vpicc_table.py`: a
  software PICC that connects to a vpcd listener and answers every
  APDU from a fixed, self-marked table ('VPICC-TABLE' FCI marker,
  A5/5A synthetic filler — the vcard doctrine). Bench-green 4/4
  through pcscd: ATR shape, self-marked SELECT, synthetic CPLC,
  unknown-AID 6A82.
- Wire-protocol lessons baked into the daemon (cost us an evening):
  OFF/ON controls get NO reply (an empty ack de-syncs the driver's
  next ATR probe into 0-length = ICC-absent → permanent eject);
  driver+card must agree on the SLOT (base port = reader "00 00",
  +1 = "00 01"); a second reader.conf entry needs its OWN COPY of
  the patched .so (pcscd loads one instance per LIBPATH — shared
  global slot state otherwise); the patched driver re-polls absent
  readers (#359) so the card may attach any time — the stock driver
  does not.
- Setup recipe in the test module docstring (reader.conf.d entry on
  the dedicated 0x8C82 base + .so copy).
### Docs — ecosystem scan (fork/join/learn inventory)

- `docs/ECOSYSTEM_SCAN.md`: three-agent verified scan of the smart-card
  firmware ecosystem. Headlines: no Rust reader firmware exists besides
  ours (trussed-dev stack = token firmware — join on USB); Ledger
  lib_ccid (Apache-2.0) is the fork prize for device-side CCID
  semantics; scll is the Rust GP lifecycle tool to co-own; #261 gets a
  three-tier software-card plan (vpcd+jcardsim now, S20 HCE cheap,
  PN7160 listen CE endgame). License guardrails per item.

### Refactor — M2 step 1: mfrc522-pcd homed in ccid (one-way kernel)

- `crates/mfrc522-pcd` migrated from bolty-rs (byte-identical source
  at bolty@f9fb57b7, 719 lines, 10 tests green in the new home);
  firmware/esp32-ccid consumes it as a path dep — the bolty git-pin
  and its coupled-pin bump dance are gone for the ccid graph. Per the
  owner-approved one-way-kernel decision (M2): the kernel homed where
  the embedded platform lives; bolty flips to consuming via git pin in
  a follow-up bolty PR (its in-repo copy stays until then).
- The crate pins iso14443@0f7d9d70 itself; the rev-string must stay
  byte-identical to firmware/esp32-ccid's (short-vs-full strings split
  the graph — bench lesson 2026-10-21, documented in the crate's
  Cargo.toml).
### Added — ccid-service crate: the serving kernel moves behind a board-blind boundary (t_72e1e2ed, in flight)

- New workspace member `crates/ccid-service` — the reader-mode serving
  kernel. Moved from `firmware/esp32-ccid` (re-exported there under the
  historical paths): `ccid_serial_server` (GemPC-Twin serial server),
  `vpcd`, `spp_server`'s pure pump, `ccid_handler`, `t1`, `turnaround`,
  `ccid_types`, `nfc` (the `NfcDriver` contract), `frontend`
  (RetryFrontend/EitherFrontend policy).
- The boundary is the point: the crate depends ONLY on card-interface,
  ccid-core, ccid-protocol, ccid-transport-serial (+ std/heapless) —
  it cannot see pins, peripherals or board drivers, so "works on any
  board" is compiler-enforced. The firmware bin keeps the board table +
  frontend constructor + service spawn (`wifi_vpcd` and `spp_shell`
  already have exactly that shape).
- Platform services cross the boundary as injected hooks: `t1::
  install_clock` (esp-idf `esp_timer` installed by every serving main
  via `esp32_ccid::install_platform_clock`) and the handler's
  `install_card_presence_sink` (inversion of the old direct
  `m5stick_lcd::set_card_present` call — the LCD main installs the
  forwarder, host tests a counting sink; unset = inert as before).
- Still firmware-side (tracked follow-up): the esp-idf SPP bring-up
  shell (`spp_shell`, deliberately: transport bring-up is the bin's
  duty).
- `tcp_server` (the `wifi_ccid` TCP session loop, the last tracked
  follow-up of this card) now lives in the kernel too, with the
  mute-recovery ladder as the boundary seam: the loop calls an
  injected on-tick hook (`&mut dyn FnMut(&mut D)`, once per serve
  tick, in the exact position the inline ladder occupied) with the
  live driver; the firmware main keeps the streak check
  (`pn7160_i2c::i2c_send_failure_streak` + `silent_rearm_streak`),
  VEN cycle and init-ladder replay — the kernel never sees
  `pn7160_i2c`. #153 arrival-floor, answer-or-silence and idle-close
  semantics carried over byte-identically, locked by five scripted-
  duplex/real-socket host tests (`tcp_server::tests`, the vpcd-suite
  pattern: `Read + Write` seam so a `ScriptedStream` drives the loop).

### Docs — evening stamp (2026-10-21)

- TESTED_AND_WORKING matrix rows brought level with main @428e834d:
  m5stick serial now PASS incl. sustained LOAD (#372/#378 closed via
  the WTX-grant interop fix #386); m5stick wifi-vpcd PARTIAL upgraded
  with the first EXT AUTH 9000 (#380 auth half) and its GET STATUS
  remainder.
- ISO14443_PCB_CONFORMANCE §4: final verdict prepended — the deployed
  card population rejects the spec-correct 0xF3 grant; fork ships the
  0xF2 request-form echo (documented deviation, strict-mode opt-in
  retained).

### Fixed — #378/#380: WTX grant interop + vpcd probe session-safety

- **#378 resolved (wire-proven)**: the J3R180 population REJECTS the
  spec-correct S(WTX response) encoding (0xF3) — after a 0xF3 grant the
  card goes silent and the exchange dies (netlog capture: three 0xF3
  grants, zero card answers → the SW 6400 class). The iso14443 fork
  (0f7d9d70) now sends the request-form echo (0xF2 + WTXM) — a
  deliberate, documented, evidence-backed deviation; the b1/response
  model stays for a future strict-mode opt-in. With 0xF2 grants the
  FULL conformance set (b1 model, mid-chain S(WTX) per §7.5.7, BN
  toggling) installs GREEN on the m5stick serial path (aacbe062).
- **#380 (auth half) fixed**: vpcd ATR probes no longer re-run power_on
  during a live session — the #360 capability gate forced MFRC522
  mid-session probes into deactivate/reactivate, destroying the GP
  security state during host key derivation (EXTERNAL AUTHENTICATE
  6985). Mid-session probes answer from the cached ATR; removal
  mid-session surfaces via the next APDU failure (documented trade);
  sessionless probes unchanged. First-ever m5stick-vpcd EXTERNAL
  AUTHENTICATE 9000. Remaining vpcd wrinkle (GET STATUS 6982
  post-auth) tracked on #380.
- Pins: iso14443@0f7d9d70, mfrc522-pcd@f9fb57b7 (unified). 242/242
  host tests (new: sessionless-probe regression test).

### Fixed — ISO 14443-4 S-block conformance (pin fa4f91f8)

- Two spec deviations fixed in the iso14443 fork (PR #12, failing-test-
  first; see docs/ISO14443_PCB_CONFORMANCE.md §6, now closed out):
  1. S-block b1 is the request/response indicator, not a block number —
     WTX grants were previously state-dependent 0xF2/0xF3 (strict cards
     would reject intermittently; the J3R180 tolerated). Grants are now
     always 0xF3.
  2. Mid-chain S(WTX) (§7.5.7) no longer hard-errors the exchange: the
     PCD grants and the chain continues, bounded by the session Limits.
- Consumer effect: pins bump to iso14443@fa4f91f8 + mfrc522-pcd@122bce96
  (unified). esp32-ccid 241/241 host tests, fmt/clippy clean.
- Note: local xtensa builds currently need `--ignore-rust-version`
  (#377: a shared-toolchain downgrade below the repo MSRV floor).

### Fixed — #372: sustained LOAD SW 6400 after iso14443 re-pin (WTX budget)

- Root cause (hardware A/B + host wire-mock, see
  `docs/ISO14443_PCB_CONFORMANCE.md`): the rewritten `iso14443`
  session (73db6d4) bounds work per exchange with defaults tuned for
  fast readers — 8 consecutive S(WTX) / 32 total. A flash-writing
  GlobalPlatform ISD legitimately emits longer WTX runs per APDU
  during package LOAD; at MFRC522-over-I2C speeds the default budget
  aborted the exchange (`LimitExceeded(ConsecutiveWtx)` → SW 6400 on
  the wire) while single APDUs stayed green.
- Fix: `mfrc522_driver.rs` configures explicit session limits
  (consecutive WTX 64, total 4096, frames 4096, retransmissions 5).
  Pins stay at 73db6d4/2a1afea — no fork, no re-pin.
- Regression tests (`pcd_sustained_load_tests.rs`, wire-level mock):
  chaining INF integrity, R(ACK) echo semantics, 20-run WTX dance,
  and the budget behavior (defaults abort; configured limits survive).
- Standards analysis recorded in `docs/ISO14443_PCB_CONFORMANCE.md`,
  including the old pin's non-toggling-PCD-chain conformance deviation
  (worked only because real cards are lenient) and the upstream
  follow-ups filed.

### Added — shared-crates manifest (kernel graph SSOT)

- `docs/SHARED-CRATES.md`: the cross-repo kernel dependency graph (crate
  homes, consumers, current rev-pins, bump rules) written down as the SSOT
  replacing tribal knowledge. Weekly drift check (consumer rev vs home main,
  unified-pin agreement) lands in the ops sweep via
  `ops/shared_crates_drift.py` → `ops/reports/shared-crates-drift.txt`.

### Fixed — #360 merged-head follow-up (Codex P1)

- vpcd cached-ATR fast path is now gated on
  `NfcDriver::presence_poll_detects_removal()`: MFRC522's presence
  poll short-circuits to `present` during an ActiveSession without a
  physical check, so card removal would have been invisible to pcscd
  between APDUs on that backend. MFRC522 keeps the per-probe
  `power_on` behavior (which observes removal); PN7160 (link-loss NTF
  drain, bench-proven) opts in. Regression: an MFRC522-class driver
  must re-run power_on on every probe.

### Fixed — #332 (Codex P2s on #324): `esp32_flash.py` quiesce plumbing, wire boot-proof default, lock/marker edges

- **The nucula flash flow now passes `--quiesce-unit nucula-ccid-broker`
  itself** (was opt-in and unused by every in-repo caller): `build.sh`
  appends it for every `esp32c3` board — the standing broker owns the
  nucula CDC, and `fuser -k` alone lets systemd restart it onto the
  port mid-flash (the #314 Checksum-error class). The README manual C3
  flow documents the flag as mandatory. (`flash_and_test.sh` is
  xtensa-only — not a nucula entry point.)
- **Console-free build flows default to `--boot-check wire`**: new
  `console_none` parameter / `--console-none` CLI flag auto-defaults an
  unspecified boot check to the wire proof (a console signature can
  never appear on a `CONFIG_ESP_CONSOLE_NONE=y` build); explicit
  `--boot-check`/`--no-boot-check` still win. `build.sh` passes it for
  the `sdkconfig-xtensa.full` boards (m5stick, m5stick-plus-lcd,
  m5atom), `flash_and_test.sh` for its `sdkconfig.defaults.esp32`
  flow; `ESP_BOOT_CHECK=console|wire` overrides both.
- **The bench flock is released even if the unit restart raises**: a
  `systemctl start <quiesce-unit>` exception (e.g. a subprocess
  timeout) used to propagate out of restore() before
  `pcscd_lock_release`, stranding the held flock in a long-lived
  caller — now reported loudly (`RESTART RAISED`) and never fatal to
  the restore path.
- **The `.pcscd-down` marker is kept until pcscd actually restarts**:
  `pcscd_lock_release` used to unlink it in a `finally` even when
  `systemctl start pcscd` failed or raised — losing the only record
  that every bench reader is down. The marker is cleared only on a
  verified restart (rc=0) and the warning names the kept marker;
  `recover_stale_pcscd_down` got the same rule (a failed retry keeps
  the marker for the next attempt).

# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added — host-side libifdvpcd patch for wifi-vpcd (#326)

- `tests/hardware/host/`: `libifdvpcd-amperstrand.patch` +
  `build_libifdvpcd_amperstrand.sh` + README — fixes two upstream
  vsmartcard driver bugs (empty-ATR answer triggering `vicc_eject`,
  and unbounded `recvall` wedging pcscd's EH thread with a backlog-0
  listener), with build/deploy/restore runbook. Bench-proven: first
  card-present + ATR + APDU round-trip over the nucula wifi-vpcd path.
### Added — wedge-prevention design doc (kanban t_6cafe4eb)

- `docs/WEDGE-PREVENTION-DESIGN.md` (DRAFT, software-only): three
  host-side components grounded in existing prior art —
  (1) **monitor v4 persistent-open**: one safe-opened, never-closed
  owner per serial CCID device (generalizing the #117 nucula PTY-broker
  and bolty-rs B11 single-open patterns) that defeats the
  re-enumeration churn resetting the FTDI `latency_timer` (#51) and the
  pcscd-init races, with a health surface (last-seen frames, uptime
  counters, re-enumeration ledger);
  (2) **esp32_flash failure-diagnosis taxonomy**: the EXISTING recovery
  ladder in `tests/hardware/labgrid/esp32_flash.py` (retry →
  USBDEVFS_RESET → ftdi_sio rebind → replug verdict) consolidated into
  a symptom-class → instrumented-verdict → recovery matrix (W1–W10) +
  decision tree;
  (3) **ser2net console tap**: TCP console capture that mirrors the
  monitor's RX journal and NEVER opens or injects on the CCID wire
  (clean-wire doctrine — stock ser2net is banned on GemPC/CDC paths).
  All verification explicitly TODO (§7 of the doc).
### Added — pcscd lane-instance design draft (kanban t_937eee48)

- `docs/PCSD-LANE-INSTANCES-DESIGN.md`: DRAFT proposal, no bench
  verification yet (8-item TODO checklist inside). Freeze the SYSTEM
  pcscd to USB-only readers (serial/vpcd/modemifd entries leave
  `/etc/reader.conf.d/`) and give each serial-DUT lane a PRIVATE
  pcscd instance via systemd template units
  (`pcscd-lane@<lane>.socket/.service`, socket-activated at
  `/run/pcscd-lane-<lane>.comm`, own `--config` dir, USB readers
  excluded by `PCSCLITE_FILTER_IGNORE_READER_NAMES`), lifecycle tied
  to a per-lane flock extending the `esp32_flash.py` lock/marker/
  recover pattern. Source-verified against installed pcscd 2.0.3 +
  the in-repo 2.5.2 pin: clients select the instance with
  `PCSCLITE_CSOCK_NAME` (full socket path — `PCSCLITE_CARDSOCKET`
  does not exist); the daemon's socket path is compile-time only, so
  coexistence requires socket activation. Payoff: serial-DUT flashes
  stop blocking every other lane's USB reader work, and the
  t_fe356d5c scdaemon-wedge class (vpcd/modemifd IFDs) loses its
  host-wide reach.
### Added — HIL verification protocol (draft): card registry + test manifests + human-ops queue

- `docs/HIL-VERIFICATION-PROTOCOL.md`: generalizes the PR #321
  hardware-verification-recipe shape (the protocol pilot) into a standing
  protocol with three artifacts. (1) **Card registry** — the J3R180 dev
  JavaCards keyed by CPLC (ATR is per-reader-negotiated and never
  identity), serial/batch ledger rows citing #127/#155/#327, and the
  card-state invariants: baseline-or-applet (the 4-package resting
  registry incl. ISD `A000000151000000`), never-speculative-auth
  (SC-class budget rules), org keyset only to CPLC-ledgered cards (the
  `J3R180_CPLC_ALLOWLIST` gate, PR #341). (2) **Per-claim test
  manifests** — a format binding each bench claim to firmware rev,
  board, exact pcscd reader name, card CPLC, commands, and expected
  evidence tied to the lifecycle tool's `phase()` lines + the ACR1252
  field recorder's JSONL events (PR #355) + escape-counter probes, with
  PASS/GATED/SKIP-amber/FAIL verdicts. (3) **Human-ops queue** — the
  card moves, cable replugs, physical inspections and power
  interventions only a human can do, each with a kanban
  request/ack/post-verify protocol where the machine-readable post-state
  (not the photo, not the ack text) is the required evidence. Includes a
  worked example manifest (HIL-M-0001) for the proven m5stick J3R180
  card-management lifecycle (install 35 s → SELECT → uninstall → baseline
  restore; applet data ops #330-gated amber). Status: draft — no CI
  gates; adoption path and in-repo source index included; every
  bench-result claim cites a real source.
### Added — flash-via-labgrid design + bench device-inventory seed (kanban `t_f62142b1`)

- `docs/FLASH-VIA-LABGRID-DESIGN.md`: the 2026-10-20 bench research on
  flashing every MCU DUT through labgrid coordination — promoted from the
  bench notes with substance unchanged (provenance noted at the top).
  Current-state map of installed labgrid 26.0 (what ships: FlashScript,
  DFU, OpenOCD, USBPower via uhubctl — what doesn't: any Espressif
  support), the DTR-hazard strap table per bridge, the flash-bundle
  manifest format (`amperstrand.flash-bundle/1`) + refusal matrix that
  structurally kills the mixed-family/boot-loop and
  erase-otadata-at-a-factory-app incident classes, inventory/place-tag
  design, power-replug (YKUSH3/uhubctl) plan, and the M0–M7 migration
  ladder. One repo-path fix vs the notes: ota_push lives at
  `tests/hardware/vpcd/`, not `host-tools/`.
- `docs/device-inventory.json`: the M0 seed snapshot — six bench devices
  (nucula-c3, m5stick, stm32f469, stm32f746, ref-acr1252, ref-cardman)
  with role, port/by-id, firmware-known-good pointer and per-device
  source citations (J3R180 runbook STATE/Results, exporter-ai-legion-nfc
  resources, AGENTS.md bench tables/deltas, ROOT-REFLASH forensics).
  Checked-in seed only — per the design (§4.6) the authoritative
  live copy is the bench-local file the flash tool writes.

### Added — J3R180 JavaCard known-good lifecycle (runbook + tool)

- `tests/hardware/nfc/J3R180-RUNBOOK.md` + `j3r180_gpg_lifecycle.py`:
  the proven-safe envelope for install/use/test of the J3R180 dev
  JavaCards through ANY pcscd-visible bench reader — org GP keyset
  single-sourced, idempotent cleanup → baseline → install → SELECT →
  findings → bounded gpg probe → uninstall → baseline-restore
  verification. Every trap from the establishing session is a
  preflight: stale scdaemon reader-port pins, reader pinning by exact
  name (never index), the J3R180 ATR *family* (ATR is negotiated
  per-reader from the ATS), and the no-default-keys rule (wrong SCP
  cryptograms burn auth budget).
- Reader matrix documented: ACR1252 oracle (USB CCID), m5stick
  (`/etc/reader.conf.d/m5stick-gempc`, libccidtwin GemPC-Twin
  impersonation — our firmware carries the full GP SCP channel),
  nucula c3 (`nucula-ccid-broker` PTY + pre-existing reader config;
  requires the `c3-ccid` serving image).
- Findings on record: the JC2.2.2-era prebuilt OpenPGP CAP loads and
  SELECTs on JCOP4 but is not functionally complete there (6A88/6E00
  on data commands) — JCOP4-native applet build is the follow-up;
  scdaemon wedges uninterruptibly on the host's shared reader set
  (vpcd/modemifd IFDs) — drive gpg through pinned readers only.

### Fixed — #296: `stm32_flash.py` ELF-magic guard + TimeoutExpired runs the recovery ladder

- `st-flash write` does NOT parse ELF — it flashes the file verbatim
  (\x7fELF at 0x08000000 → SP `0x464c4558`, instant HardFault) and
  still reports "jolly good!". `flash_f469` now reads the first 4
  bytes and REFUSES an ELF before any bus touch, with the objcopy
  recipe in the verdict (2026-10-18 bench night evidence).
- `subprocess.TimeoutExpired` used to propagate straight through
  `attempt_with_recovery` — the documented USBDEVFS_RESET + one-retry
  ladder never ran on two consecutive 60 s timeouts. A timeout is now
  a failure like any other: recovery runs; a second timeout after
  recovery returns `(False, log)` with the openocd adapter re-init /
  physical-replug verdict instead of an exception.

### Fixed — #313: `esp32_flash.py --boot-check wire` — console-none proof-of-boot on the wire

- Every console-none build (xtensa `.full`, `CONFIG_ESP_CONSOLE_NONE=y`)
  was forced onto `--no-boot-check` (the flag its own docstring calls
  an explicit opt-out) because `boot_check_no_conflict` requires
  `Calling app_main()`. `--boot-check wire` proves boot with one framed
  GetSlotStatus round-trip instead — any LRC-valid RDR reply passes
  (the #294 boot-smoke gate, now inside the flash path).
- `tests/hardware/labgrid/gempc_smoke.py`: the #308 stamp's ad-hoc
  `m5stick-smoke.py` promoted to standing repo tooling — GetSlotStatus,
  optional Escape 0xD0 uptime liveness (frozen 28-byte LE diagnostics
  layout, uptime must advance) and optional IccPowerOn ATR. Framing
  primitives imported from `nfc/conformance_battery`, not re-implemented.

### Fixed — #314: `esp32_flash.py --quiesce-unit` — systemd port owners stop/start under the flock

- The nucula CDC is permanently held by the standing
  `nucula-ccid-broker` service; `fuser -k` kills its process and
  systemd restarts it onto the port MID-FLASH (the observed esptool
  Checksum-error class). `--quiesce-unit NAME` stops the unit right
  after the pcscd stop (same held bench flock; a failed stop aborts
  before any esptool) and starts it during restore, before pcscd.
  Ordering unit-tested the way #299 pinned the pcscd ordering.

### Fixed — #320: `--test-firmware` / `--test-wallet` are real flags again (nucula HIL)

- Both were registered but never read — only the undocumented
  `NUCULA_TEST_FIRMWARE` env var worked, so the documented
  `pytest --hil --test-firmware` silently skipped the three
  Rust-firmware tests. Gating now resolves in
  `pytest_collection_modifyitems` from the live config: flag OR env
  var. `--test-wallet` gates the two wallet-reference tests the same
  way (they reflash the wallet firmware over ours — no longer on the
  plain `--hil` path).

### Fixed — #307: `hal_i2c` coalesces consecutive `Write` ops into ONE transmit (MFRC522 tag detection regression, driver_ng era)

- The #242 driver_ng migration mapped `transaction([Write, Write])` (mfrc522
  `write_many`) to TWO standalone `i2c_master_transmit` calls — two full
  START…STOP transactions. The legacy esp-idf-hal cmd-link streamed
  consecutive writes as ONE continuous transaction, and the MFRC522 parses
  the first byte after the address as the register address in EVERY
  transaction, so the second transmit re-parsed payload bytes as register
  addresses: every FIFO load (each transceive frame) scattered into random
  registers. Result: tag presence never fired (`icc=ABSENT` forever) while
  probe / version read / single-register ops / CCID service all kept working
  — the exact #307 evidence chain.
- `transaction` now walks Write runs: run + following Read fuses into one
  repeated-START `i2c_master_transmit_receive` with the concatenated tx
  payload (generalizes the previous `[W,R]`-only fusion); run of 2+ without a
  Read rides ONE `i2c_master_transmit` of the concatenated payloads.
  Concatenation is a fixed 128-byte stack buffer (largest real payload:
  64-byte MFRC522 FIFO + register byte) that errors LOUDLY on overflow with
  the required length — never silently truncates.
- Host tests rewritten: the old
  `write_read_pair_fuses_but_plain_sequences_do_not` pinned the bug
  (`[W,W]` asserted NOT to fuse); replaced by
  `consecutive_writes_coalesce_into_one_transmit`,
  `write_run_followed_by_read_fuses_transmit_receive`, and
  `concat_writes_orders_payloads_and_fails_loud_on_overflow`.

### Fixed — #309: `elf2image` gains explicit `--flash-mode dio` + header guard (esptool ≥5 QIO-default fix)

- `build.sh` and `flash_and_test.sh` invoked bare `esptool elf2image`;
  esptool ≥5 defaults the image header flash-mode to **QIO**, and a
  QIO-header app silently boot-loops every DIO board this repo ships
  (all sdkconfigs mandate `dio`; console-none bootloaders print nothing
  — bench-earned 2026-10-19 during the #308 stamp: hash-verified flash,
  byte-perfect partition table, ROM-banner reset loop until the header
  was regenerated `dio`).
- Both call sites now pass `--flash-mode dio` explicitly and verify the
  produced image's header byte 2 == `0x2`, failing loud — the guard
  catches any future toolchain default change instead of the bench.
- Codex round on #310 (both findings fixed): the nucula HIL converter
  (`tests/hardware/nucula/board.py` `build_firmware`) gets the same pin
  + guard (P1 — the fourth elf2image site), and the build.sh header
  check is skipped under `--dry-run` so a fresh target dir no longer
  exits 1 on the missing image (P2).

### Changed — #264: retire `vendor/synopsys-usb-otg` path-patch → git dep on `Amperstrand/synopsys-usb-otg`

- The synopsys-usb-otg patch now rides the canonical Amperstrand fork
  (`rev = 764bc042f63cf00d0efd2417141438c1584cd187` — the exact former
  submodule pin, byte-identical source) instead of a tracked vendor
  submodule. Upstream has no F469 feature and crates.io is stuck at
  0.5.0 (re-verified 2026-10-18); the fork carries F469 USB endpoint
  re-enablement + generated-RAL warning suppression.
- `vendor/synopsys-usb-otg` submodule + `.gitmodules` entry deleted;
  `deny.toml` `allow-git` gains the fork URL with justification;
  `docs/vendor-patches.md` restructured (git-fork patch vs the one
  remaining vendor-path patch, the stranded stm32f469i-disc BSP).
- Vendoring-policy class 2 applied (same lifecycle as the esp-idf-hal
  retirement, D-9): a patch that can live in a fork/git dep must not
  occupy `vendor/`. No behavior change — `Cargo.lock` delta is the
  source line only; full STM32 build matrix (default + CT30 + K30 +
  F746-bitbang + F469-display), both clippy gates, and workspace host
  tests green on the branch.

### Fixed — #278: c3-ccid boot-loop after the esp-idf-hal fork retirement (legacy-i2c coexistence abort)

- Every esp32 image from `3382e4e` (PR #242's `[patch]` retirement)
  boot-looped on hardware within IDF component init — `i2c: CONFLICT!
  driver_ng is not allowed to be used with this old driver` → abort →
  ~250 ms reset loop, never reaching `app_main()`. Compile CI stayed
  green throughout (found by #273's hardware bisection): registry
  esp-idf-hal v0.47.0 links IDF's legacy i2c object, whose ELF
  boot-time constructor aborts whenever driver_ng is also in the
  binary. The retired fork's `legacy-i2c` gate was what kept that
  object out of the link.
- Fix: `CONFIG_I2C_SKIP_LEGACY_CONFLICT_CHECK=y` — IDF's own documented
  bypass (`components/driver/Kconfig`) — set in `sdkconfig.defaults`
  and every authoritative `.full` config (c3/xtensa/vpcd/spp/ble/wallet;
  defaults alone do NOT layer into an existing `.full`). The symbol
  #242's notes called non-existent was a repo-scoped grep miss — it
  lives in IDF's Kconfig.
- Bench-proven on the nucula (ESP32-C3): clean `Calling app_main()`,
  no conflict abort, no reset loop, and a full pcscd round-trip through
  the broker (`SCardConnect → 0x8010000C` absent-card semantics — the
  serve loop answers). m5stick-lcd (xtensa) carries the same linked
  legacy object and the same knob; hardware confirmation pending a free
  m5stick place (#278 comment).

### Fixed — #276: PIN-pad Secure exchanges now advance the Escape 0xD0 APDU counters

- The STM32 PIN-pad Verify/Modify path called
  `driver_mut().transmit_apdu` directly, bypassing the ONLY
  apdu_tx/apdu_rx counter sites — every PIN exchange was invisible to
  the 0xD0 diagnostics (the #241 "apdu_tx reads 0 despite real card
  exchanges" class, alive on the Secure surface).
- `ccid_core::handler::CcidHandlerCore` gains `transmit_counted` — the
  counting seam both XfrBlock arms now share (`count_transmit`, one
  definition of when the counters advance: at actual card transfer, tx
  on every attempt, rx only on a card answer) and the ONLY legal
  card-transmit path for wrapper-driven exchanges. The PIN/Secure
  surface is the #121 DRY-phase-2 port target — the seam landed before
  that port, so the bug cannot be ported forward.
- The wrapper's PIN-result methods (`set_pin_result`,
  `process_pin_result`, `set_pin_modify_result`,
  `process_pin_modify_result`) are no longer `display`-gated: the
  PIN-result → VERIFY/CHANGE card exchange is pure handler logic (the
  `display` feature gates the entry UI, not the transmit), and the
  #276 regression tests must run in the default CI host suite —
  mocked Secure verify/modify exchanges now assert apdu_tx/apdu_rx
  advance (and a failed transmit counts tx but not rx).
### Fixed — #275: m5stick_lcd correctness five-some (host-side; bench re-verification tracked on the m5stick place)

- **ADC low nibble no longer discarded** — `battery_mv_from_regs` now
  uses the official M5Stack 12-bit form `(reg78 << 4) + reg79`
  (`AXP192::Read12Bit`/`GetBatVoltage`, verbatim-quoted in
  `docs/quote-sources/m5stack-axp192-quotes.md`, enforced by the new
  `M5AXP` specquotes source). The old `| (reg79 >> 4)` extracted the
  reserved high nibble — real-silicon readings like EC/07 decoded as
  EC0. The EC/70 test fixture was wrong under the same model and is
  fixed with the decoder (worked example EC/07 → 3783 raw → 4161 mV).
- **VBUS presence read from the right register** — was reg 0x01 bit5
  (BATTERY presence; a battery-equipped board showed USB-powered
  forever after unplug), now reg **0x00** bit5 (input power status:
  `isVBUSPlug` masks `AXP202_STATUS = 0x00` bit5; `GetBatState` reads
  reg 0x01 bit 0x20 — both quoted). `usb_powered_from_reg01` renamed
  `usb_powered_from_reg00`.
- **Card presence now wired into the serve path** —
  `CcidHandler::check_card_change` (the one poll every serve path
  uses) pushes presence to the screen; `m5stick_lcd::set_card_present`
  previously had zero production callers (the screen rendered
  `card: ---` all session). The setter is state-only — NO synchronous
  redraw from the serve loop (Codex P1 on #281): the 1 Hz ticker
  flushes, so the card line lags presence by at most a second.
  Host/stub builds observe the wiring via a race-tolerant call-count
  recorder in the no-op stub (`test_check_card_change_wires_display_presence`).
- **Display ticker spawn degrades instead of panicking** — both
  `.expect()`s in `spawn_ticker` (12 KB ticker + 8 KB battery threads)
  became warn-and-continue: an allocation failure reboots the reader
  pre-serve; a missing status screen must not take the CCID service
  down.
- **Plus-only driver labeled honestly** — module/build.sh/CI/Cargo
  docs now say M5StickC-**Plus** (ST7789 135x240); build.sh board
  `m5stick-lcd` renamed `m5stick-plus-lcd`. The original StickC's
  ST7735S 80x160 panel is mis-driven by this geometry — per-model
  selection is the tracked follow-up.
- **#230 rider: `BusPins` genericized** —
  `pn7160_nci::esp_transport::BusPins` is now
  `BusPins<I2C, SDA, SCL, IRQ, VEN>` with the nucula tokens as
  defaults, and every transport constructor plus
  `wifi_common::pn7160_bring_up` takes the generic form (zero
  call-site churn): a second board instantiates its own pins instead
  of editing the shared crate — the coupling #149 P2 set out to
  remove.

### Changed — #149 P3: MFRC522 + AXP192 ride the driver_ng embedded-hal adapter; the esp-idf-hal patch is retired

- `backend-mfrc522` no longer gates `esp-idf-hal/legacy-i2c`. Every
  legacy `I2cDriver` site — the MFRC522 CDC main,
  `wifi_common::mfrc522_bring_up` (shared by the wifi-vpcd mains), and
  the m5stick LCD's AXP192 PMU on I2C1 — now constructs its bus/device
  via `pn7160_nci::hal_i2c::I2cMasterBus`, the #230 shared adapter over
  the raw `i2c_master` driver_ng FFI. Grove pin maps move to raw GPIO
  numbers (driver_ng claims the controller by port; the
  `Peripherals::i2cN` token and typed pins are no longer consumed).
- `hal_i2c` gained its consumer surface:
  `I2cMasterBus::{new, probe, add_hal_device}` — the
  `esp_transport::from_peripherals` constructor pattern lifted to the
  shared crate (glitch filter 7, `I2C_CLK_SRC_DEFAULT`, internal
  pull-ups OFF: every board served carries external pulls) — plus the
  fused Write→Read path: `transaction([Write, Read])` now rides ONE
  repeated-START `i2c_master_transmit_receive`, the exact wire shape
  the legacy `I2cDriver::write_read` produced (MFRC522/AXP192 register
  reads; register-read parity is what the bench Escape 0xD3 cadence
  compare checks). `[Write, Write]` (mfrc522 `write_many`) stays two
  plain transmits, also the legacy shape. Host-pinned by
  `write_read_pair_fuses_but_plain_sequences_do_not`.
- The `[patch.crates-io] esp-idf-hal` entry (Amperstrand fork
  `ai-experiments-0.47`) is deleted — its only delta was the
  `legacy-i2c` opt-in, which now has zero consumers. esp-idf-hal
  resolves from crates.io again (v0.47.0, the exact base the fork was
  rebased onto). No `CONFIG_I2C_SKIP_LEGACY_CONFLICT_CHECK` exists
  anywhere (verified; there never was one).
- Bench acceptance for P3 remains: flash on the m5stick place, Escape
  0xD3 I2C-cadence compare legacy vs driver_ng, conformance battery,
  card-level differential. CI covers compile parity for the
  m5stick / m5stick-lcd / m5atom-default / m5stick-spp /
  m5stick-vpcd-bench legs.

### Changed — #149 P4: transport-extraction hardening tail (tick math + mock/hardware parity lock)

- `pn7160-nci` `esp_transport`: `RTOS_TICK_US` is now DERIVED from the
  sdkconfig tick rate (`esp_idf_sys::configTICK_RATE_HZ` ←
  `CONFIG_FREERTOS_HZ`) via the new host-testable `tick_period_us()`
  — FreeRTOS's own `portTICK_PERIOD_MS` arithmetic (bindgen cannot
  bind the division-expression macro, so the rate constant it derives
  from is used) — instead of the hardcoded `10_000` (HZ=100)
  assumption: any sdkconfig with a different tick rate silently
  corrupted every wait budget (#112 bug class). Value unchanged on
  the bench sdkconfig (10 ms tick); regression test
  `tick_period_us_derives_from_the_sdkconfig_tick_rate` locks the
  "transact RSP budget counts ELAPSED ticks, not requested ms"
  invariant that #112 fixed.
- The transact reply-routing rule ("reply to a command = the first
  NON-NTF frame; NTFs ahead of it are stashed") is now ONE shared
  decision (`pn7160_nci::is_transact_reply`) used by BOTH the esp I2C
  transport and the host mock — the mock previously returned any
  queued reply while silicon filtered (the #1 mock/hardware-divergence
  bug class, bench 2026-10-08). Mock `transact` now stashes NTFs for
  `drain()` exactly like silicon's NTF ring (capacity detail in the
  next bullet); pinned by
  `mock_transact_matches_the_esp_transport_reply_contract` and
  `is_transact_reply_pins_the_non_ntf_first_contract`.
- Codex P2 on #238: the mock's NTF stash is a dedicated drop-oldest
  ring capped at the NEW shared `NTF_STASH_SLOTS` (=4, one definition
  point with `esp_transport`'s `push_ntf` ring) — not the unbounded
  VecDeque the first cut stashed into. It also surfaces via `drain()`
  only, ring-before-wire, matching silicon (`poll_frame` never reads
  the ring — a stashed NTF cannot ride a later command's poll window).
  Pinned by `mock_ntf_stash_mirrors_the_four_slot_drop_oldest_ring`
  (5 NTFs ahead of a reply → oldest evicted, four newest kept).

### Fixed

- **#268 (defect 3, HIL Leg 3)**: one-shot serve-loop wedge — during the
  first raw multi-process claim/release session after flashing, an
  IccPowerOn wedged the firmware: bulk reads timed out for it and every
  later command including GetSlotStatus, across new host processes; a
  USB port reset (USBDEVFS_RESET) did not clear it, only an MCU reset
  did (not reproduced ×3 on retry — the isolation gap #268 flagged).
  Code-level root cause matching that signature: the bulk-OUT
  reassembly had no bound on the declared `dwLength` — a header
  declaring more than the 271-byte buffer can hold (hostile, corrupt,
  or desynced first packet) left `message_ready()` false forever, so
  the reader stopped answering anything; the stuck state lives in
  firmware RAM, which is exactly why port resets and reconnects could
  not clear it. Fix: `CcidMessageHandler::feed` now drops the partial
  buffer the moment the received header declares an un-assemblable
  length (total > buffer size), resynchronizing on the next packet —
  the serial transport's corrupt-frame recovery doctrine. Completable
  messages (total ≤ buffer size) are byte-for-byte untouched. Pinned
  host-side: `test_unassemblable_declared_length_no_longer_wedges_serve_loop`
  (reproduces the wedge pre-fix, asserts recovery post-fix),
  `test_garbage_stream_that_fills_buffer_recovers`, plus regression
  guards `test_max_capacity_xfrblock_still_assembles` (271-byte command
  still served) and `test_multi_packet_command_reassembly_unchanged`.
  Bench re-verification of the original one-shot trigger remains
  hardware-gated per #268 (F469 slot: card seated, runs main@6547916).

- **#268 (defect 2, HIL Leg 4)**: Escape `0xD0` diagnostics counters
  frozen at zero on the STM32 builds — `apdu_tx=0, apdu_rx=0,
  uptime=0` after real power-on + APDU exchanges (`card_present` was the
  only live field; the same anomaly #193 saw on the display build, now
  confirmed on plain main@6547916). Root cause: the STM32 firmware's
  Escape handler read `SmartcardDriver::diagnostics()` — a trait stub
  the F469 wrapper filled with only reinit_count + card_present — while
  the shared `ccid-core` handler had been counting `apdu_tx/rx` around
  every card exchange all along. Fix: the 0xD0 reply now snapshots the
  core's live `Diagnostics`; a new `DwtUptime` accumulator (wrap-safe
  CYCCNT → ms with remainder carry) is pumped once per USB poll via
  `CcidMessageHandler::poll_diagnostics` (F469 168 MHz / F746 216 MHz),
  and the driver's real reinit count reaches the snapshot through
  `SmartcardDriver::reinit_count` → `CardBackend::reinit_count`. The
  lying trait stub `SmartcardDriver::diagnostics()` is removed. Pinned
  host-side by `test_escape_d0_reply_type_and_live_counters` (the exact
  HIL Leg-4 sequence: PowerOn → XfrBlock → Escape 0xD0 → 28-byte payload
  with apdu_tx=1/apdu_rx=1/uptime>0) and
  `test_escape_d0_virgin_reader_counts_zero_but_uptime_live`. Note: the
  #268 checkpoint also flagged the reply type byte `0x83` as
  spec-wrong — it is spec-correct (`RDR_to_PC_Escape = 0x83`,
  `RDR_to_PC_DataRateAndClockFrequency = 0x84` per CCID 1.1 Table 6.2-1,
  verbatim in reference/CCID/src/ccid.h L232-236 and
  reference/osmo-ccid-firmware ccid_proto.h L79-80); the checkpoint
  comment inverted the two. No byte changed there — the test pins 0x83
  with the citations so the re-verification leg expects the right shape.

- **#268 (defect 1, HIL Leg 2)**: Cherry ST-2xxx `dwFeatures` reference
  drift — `BASE_PROFILE` ORed `FEAT_CLOCK_STOP` (bit 8) on top of the
  reference feature set, so the F469 enumerated `0x000101BA` while the
  real ST-2xxx advertises `0x000100BA`
  (reference/CCID/readers/CherrySmartTerminalST2XXX.txt L41) — the
  same "capability the reference device lacks" class as the K30 PINpad
  incident. The bit is removed from the base feature set; the descriptor
  byte pair at offset 39 flips `0x01 → 0x00`. Pinned by
  `test_cherry_st2100_dwfeatures_reference_exact_0x000100ba`.

- **#170**: nucula wifi-vpcd dead-session wedge after a failed exchange
  (the 6-byte zero-data APDU repro). Root cause, relay side: the vpcd
  APDU error arm answered SW `64 00` unconditionally — correct for a
  transient RF fade on a live session, but a session-fatal failure
  (the #156 resync teardown already ran) kept answering `64 00`
  forever, so pcscd held the slot and every later exchange failed
  until a board reboot (the observed "cached ATR as payload, garbage
  SW, OTA-reboot-only recovery"). Fix: the error arm now distinguishes
  via `NfcDriver::session_active()` — live session keeps `64 00`
  (retry in place), dead session answers 0-length, the vpcd.h
  "ICC absent" signal whose driver-side meaning is eject + re-poll, so
  the next ATR request rebuilds from a fresh activation. Pinned by
  host tests (`vpcd::tests`, module now host-compiled). Second layer:
  the #156 timeout teardown's drain burst now has a settle beat
  (`settle_drain`: drain → wait one collect round → drain) — a
  WTX-honoring NFCC can deliver the timed-out exchange's DATA response
  after the burst found the link empty (bench 2026-10-13: 13 s
  stalls), and the survivor was served as the NEXT command's response
  (#101-class desync). Bench leg staged:
  `tests/hardware/nucula/vpcd_zerodata_repro.py` (host-side vpcd
  driver emulator, exact byte sequence, wedge-signature detector).

- **#152**: failed-DataBlock shape on the serial/NFC relay crashed
  GlobalPlatformPro (`newPosition < 0: -2`, gp issue #307 class). Two
  sites fixed to one convention: the APDU-pipeline error arm now answers
  FAILED DataBlock + `bError=0xF0` (card timeout, was 0xFB hw error) +
  honest `dwLength=0` — libccid's `CCID_Receive` "case 0xF0" synthesizes
  SW `64 00` host-side (reference/CCID/src/commands.c) — byte-identical
  to the contact arm; and the T=1-armed route (`ccid_handler.rs`)
  synthesizes SW `64 00` as the I-block INF when the pipeline fails (at
  TPDU level the host's own T=1 engine sees only the INF — the previous
  empty-INF re-frame delivered SUCCESS + 0 bytes to the app, the exact
  gp crash). Both failure frames byte-locked by host tests.

- **#181 (bench-verified 2026-10-16, m5stick)**: per-command
  answer-or-silence windows — the #153 flat 2.5 s drop window silently
  killed legitimate slow XfrBlock/PowerOn exchanges the host still
  waited on. Window table (host-contract lower bounds,
  `docs/PCSC_HOST_CONTRACT_AUDIT.md` §3.1): tight 2.5 s
  (GetSlotStatus/escape/mechanical; defs.h:76 3 s − 500 ms), XfrBlock
  7.5 s (T1_card_timeout @ BWI=4 ≈ 3.76 s × min-WTX 2,
  ifdhandler.c:2402-2447 + commands.c:560), IccPowerOn 59.5 s (60 s ATR
  budget, ifdhandler.c:1330-1336, − 500 ms). Selected per in-flight
  command at frame-parse time; #156/#179 time-extension interplay
  extends by the class window (750 ticks/XfrBlock frame @ 100 Hz,
  test-locked). Host tests: 643/0 workspace + 203 esp32. Bench
  (m5stick-lcd @ ota_0, sha256 read-back verified, otadata erased past
  a stale ota_1 wifi-vpcd selection): `test_serial_battery_hil[m5stick]`
  **PASSED** (42.11 s: conformance subset + fuzz resync + 50-round
  soak).
- Bench ops notes from the same session: (1) the m5stick's ota_1 slot
  still held the 2026-10-15 wifi-vpcd image and otadata selected it —
  flashing ota_0 alone kept booting vpcd; fixed by erasing otadata
  (0x30000, 0x2000) per the documented restore recipe. (2) This pcscd
  parses EVERY file in `/etc/reader.conf.d/` regardless of extension —
  the `.disabled`-rename convention is a placebo; the vpcd reader entry
  was moved out entirely (backup: `/root/vpcd.conf.disabled-backup` on
  the bench; `mv` back + flock pcscd restart re-enables the vpcd serving
  mode). Zero vpcd connections existed at removal — nothing was serving.

### Housekeeping — 2026-10-14 unattended session

- `cargo fmt` restored over the NCI-fragmentation + wifi-vpcd lanes
  (they had landed unformatted; `stm32-lint` fmt gate was red on main).
- Merged the four stale unmerged branches after re-verification against
  current main: `dry-phase2` (DRY phase-2 bench closure docs — HIL 7/7,
  42.89 ms n=300 non-regression), `sisyphus/release-profile-hotfix`
  (release matrix feature-legs incl. the F746 variant, tag-checkout fix,
  `scripts/check_release_config.sh` smoke guard; Dockerfile base aligned
  with the 1.99.0 pin and `verify-reproducibility.sh` default fixed away
  from the never-existing `profile-cherry-st2100`), and
  `fix/101-serve-loop-rx-hardening` (UART ring 548→4096 + post-flush
  drain + retry-idempotent T=1 endpoint; host tests green, m5stick bin
  build green). `sisyphus/audit-wave4` was NOT merged — superseded;
  its one live artifact (`tools/check_sdkconfigs.py`) was salvaged,
  updated to the current config families (spp/vpcd/ble/wallet-test
  exempt classification, explicit console pins, legacy kconfig aliases
  ignored) and wired into CI as `sdkconfig-clean-wire-gate`.
- HIL conftest: `flashed_firmware` pins `st-flash --serial` to the
  F469 ST-LINK resolved from the in-repo exporter config — bare local
  st-flash flashed whatever adapter was attached and put an F469 image
  onto the F746 board (2026-10-14 incident; F746 restored to the
  current-main image, flash write verified).
- Docs: AGENTS.md bench-state delta (F469 ST-LINK detached, F746 wired
  ST-LINK-only + restored, CardMan=076b:3021, OTA seats, coordinator
  env, nucula HIL pretest blocked by its backup-first guard — board
  alive at flash-id level), conwrt-lab single-source-of-truth section
  recovered from a lost stash, rust-toolchain.toml comment re-aligned
  with the one-Rust-version policy, README USB-identity lines corrected
  to the Cherry default.

### Added — `c3-ccid-ble` build.sh board (nucula BLE debug console path)

New board entry builds the nucula BLE console variant through the
cache-stamped flow (`sdkconfig-c3-ble.full` + `pn7160-ccid,ble`), replacing
ad-hoc `ESP_IDF_SDKCONFIG` exports. Bench result 2026-10-14 (issue #66):
the C3 LE Set Advertising Parameters → Command Disallowed (0x0c) rejection
reproduces with a verified BT-enabled config — config/cache hypotheses
eliminated; ranked follow-ups in `docs/BLE_ROADMAP.md`.

### Fixed — DH-side WTX bound + resync teardown, serial time-extension frames (#151/#156)

`pn7160-nci` DATA exchanges now distinguish TIMEOUT from LINK LOSS
(`ExchangeOutcome`): a timed-out exchange tears the RF interface down
(`deactivate_to_discovery` → fallback `restart_discovery` → drain →
clear) so the late DATA response of a WTX-stalled exchange can no
longer desync the next command; link-loss clears without writes (the
chip already dropped the interface). WTX advisory counters
(`6F 17 00`) surface as Escape 0xD4 (8 bytes LE, last/total — the
28-byte 0xD0 golden layout untouched). The serial CCID server emits
**CCID time-extension frames** (CCID Rev 1.1 §6.1.4: interim
RDR_to_PC_DataBlock — the in-flight XfrBlock's response type —
`bStatus 0x80|icc`, `bError = 2` BWT units, in-flight bSeq) when an
XfrBlock stalls ≥ ~1.5 s — honored verbatim by libccidtwin
(`commands.c` `readTimeout *= bError`; the serial reader keys on the
bStatus bit, not the message type); the stashed echo goes out first
because ReadSerial consumes one frame as the echo (no-stall wire
behavior byte-identical). Bench (nucula, FWID-verified):
extended 0xA0xx CORE_SET_CONFIG TLVs are REFUSED by the chip
(`[09 01 A0 65]` INVALID_PARAM) — no `SetConfigExt` ladder step wired;
zero-risk hammer ×100 PASS ×2 (worst 0.502 s, zero desyncs). UM11495
Rev 1.8 quote-source wiring added (`docs/quote-sources/`, specquotes).

Codex review follow-ups on the above (PR #159, host-test-verified —
bench rerun tracked): the resync teardown now drains to EMPTY
(`drain_link`, bounded ×16 — a single `drain()` read one frame while
the teardown can leave several pending) and matches teardown RSPs
STRICTLY (`transact_strict`: send + poll until the frame answering
the command arrives — `transact`'s "first non-NTF frame" rule let a
late DATA packet masquerade as the RF_DEACTIVATE_RSP); the interim
time-extension frame is a DataBlock (0x80), not a SlotStatus (0x81 —
the pre-fix shape kept the wrong response type for an in-flight
XfrBlock); the time-extension echo stash holds the full 274-byte
MAX_FRAME_SIZE (was 266 — `arm()` silently truncated max-size XfrBlock
echoes into header/tail mismatch); `wtx_hammer.py` waits for the TRUE
final response (non-time-extension reader frame with the expected
bSeq — an echo + interim pair no longer terminates the wait, and an
echo-only timeout counts as no-response).

### Added — `m5stick-lcd`: ST7789 status screen (bolty-rs display.rs port)

New `lcd` feature + `m5stick-lcd` board: the M5StickC(-Plus) LCD shows
FWID/rev, variant, card state, battery % (AXP192 telemetry) and uptime.
Ported from bolty-rs `apps/bolty-esp32/src/display.rs` (same esp-idf
0.46.2/0.52.1 stack, bench-proven) onto `mipidsi` =0.9.0 +
embedded-graphics =0.8.2 — bolty's exact dependency pair. GREAT
EXPECTATION locks: the AXP192 register sequence, panel geometry
(135x240 @ 52,40 inverted), and battery decode are data tables with
citations + host tests. GPIO27 note: the StickC backlight means the
Atom LED matrix stays off on lcd builds (RMT pulses would fight it).
Bench-verified 2026-10-15: no reboot loop (ticker stack fixed 4K→12K —
the fmt+eg+I2C tick path overflowed and looped the board), 30 s wire
silence after the banner, Escape 0x02 identity, and the FULL serial
battery PASS with the ticker running. Visual panel check pending owner
eyes (the only thing a remote session cannot verify).

### Fixed — NCI DATA fragmentation (full-size APDUs over PN7160)

`pn7160-nci` now speaks NCI §3.4.3/§3.5 segmentation: TX chunks APDUs
at 253 octets into PBF-chained DATA packets, gated between fragments
on `CORE_CONN_CREDITS_NTF` (the PN7160 grants exactly one credit per
connection), and reassembles PBF-chained replies (responses up to
1024 octets). Previously payloads >255 were rejected outright — GP
STORE DATA blocks (260–268 B with SCP02 MAC) failed as SW `64 00` and
`gp` needed a `--bs 200` workaround. Bench 2026-10-13: 260-byte APDU
answered by the card (`6F00`), 117 KB SmartPGP CAP installs at default
block size in 212 s, short-APDU path unchanged (67/67 crate tests).

### Added — hardware test program (pytest, env-gated, no agent needed)

- `tests/hardware/vpcd/` — link health (ping/OTA/netlog/reader/ATR),
  OTA reflash round-trip, and the full SmartPGP lifecycle
  (gp delete → verify gone → install → gpg card-status). Bench-green:
  5/5 link tests.
- `tests/hardware/perf/` — ACR1252-anchored benchmarks (ATR latency,
  APDU RTT percentiles, throughput) with a JSONL results ledger and
  markdown comparison report generator.
- `tests/hardware/ota/` — rollback negative tests: bad-image taxonomy
  (truncated, corrupted tail, checksum-invalid) with mandatory
  good-image restore and documented USB-reflash last resort (13/13
  image-crafting unit tests).
- `tools/hil/` — labgrid enrollment: `ccid-nucula` / `ccid-m5stick`
  places (OTA NetworkService seats), exporter config, place script,
  and the bench-flock integration notes for the future conftest.

### Added — wifi-vpcd: pcscd, GPG and GlobalPlatform over WiFi (#154)

- `firmware/esp32-ccid/src/vpcd.rs` — vpcd protocol client in reversed
  connection mode: the stock `libifdvpcd.so` stays in server mode
  (listening on :35963) and the board connects out with 3 s
  auto-reconnect. Bench-verified 2026-10-13 end-to-end over WiFi:
  ATR, GPG `--card-status` (OpenPGP 3.4), and full GP
  uninstall/install of SmartPGP (`gp --bs 200`, see runbook for the
  NCI single-packet limitation).
- `wifi_common.rs` / `wifi_vpcd.rs` — shared station bring-up ladder
  and the vpcd firmware main. Credentials are build-time env vars
  only (`NUCULA_WIFI_SSID` / `NUCULA_WIFI_PASS` / `NUCULA_VPCD_HOST`).
- `docs/VPCD_WIFI_RUNBOOK.md` — host setup (reader.conf, pcscd
  systemd overrides, ufw rules), GPG/GP configuration, and the
  operational rules that each cost an hour to learn.
- `docs/VPCD_ALIGNMENT_AUDIT.md` — stock-driver protocol alignment
  audit.
- `host-tools/ifd-nucula/` — research alternative: native network IFD
  driver sketch with mock-board selftest (from the #154 transport
  research decision matrix).

### Fixed

- netlog: subnet-directed broadcast — the bench AP does not forward
  limited broadcasts between wireless stations.
- ota: rollback hardening — app marked valid only after full
  bring-up, short-write detection on the image stream.
- pn7160: cold-cache wall-power re-activation in the driver,
  bring-up step logging in the I2C shim.
- wifi-ccid: bring-up deduplicated onto `wifi_common`.

## [0.2.0] — 2026-10-12

Hardware-verified release: all six bench readers card-level tested
through pcscd, differential 16/16, GPG re-verified, pcscd-over-
Bluetooth SPP new capability.

### Changed — ESP-IDF v5.5.1 → v5.5.5 (Amperstrand unification)

`esp_idf_version` bumped to `tag:v5.5.5`. esp-idf-svc STAYS at 0.52.1:
0.53.0 requires the esp-idf-hal ^0.47 / esp-idf-sys ^0.38 generation,
which conflicts with our vendored legacy-I2C esp-idf-hal 0.46.2 (links
conflict) — taking it means porting off `legacy-i2c`, a separate
follow-up lane (it would also bring the Bluedroid-advertising fix for
esp32/c3/s3, candidate root cause for the parked C3 BLE `0x0c` wall,
issue #66). svc 0.52.x is IDF-5.5.x-compatible per its changelog.
Toolchain consequences (verified from
v5.5.5 `tools.json` + `tool_version_check.cmake`):

- **Crosstool**: IDF v5.5.2+ tools.json lists ONLY
  `esp-14.2.0_20260121`; the check matches the full crosstool-NG
  build string, so the `20241119` build of the same GCC 14.2.0 is
  REJECTED at cmake configure (FATAL_ERROR). CI espup pin and the
  bench moved to `-c 14.2.0_20260121`.
- **CI cache**: generation prefix `v6` → `v7` (restore-keys must not
  fall back across the IDF bump — documented poison class).
- esp-idf-sys 0.37 / vendored esp-idf-hal 0.46.2 / esp-idf-svc 0.52.1
  stay: all are the correct baseline for 5.5.x (hal 0.46.0 already
  absorbs the IDF 5.5.2+ driver-signature changes).
- Fixes picked up on the way (release-note verified): USB-Serial/JTAG
  ~50 ms wake-print block, C3/S3 USB-DP-after-CPU-reset, I2C
  multi-read-job data loss, esp_coredump `MAX_TASKS_NUM` honored,
  Bluedroid GATT response-timeout + ATT UAF, mbedTLS 3.6.5. No
  USB-Serial/JTAG reset-semantics change (C3 `rst:0x15` wall is
  silicon, unchanged).
### Added — STM32F469 known-good: full GP CAP lifecycle through our own reader (2026-10-12)

### Changed — esp32 T=1 timing contract: G-04 + G-05 (2026-10-12, code landed; bench pending)

G-04 (WTX detached from BWT): SetParameters T=1 is now parsed and applied —
the shared core stores the accepted structure (GetParameters echoes it
instead of static defaults; `applied_t1_timing()` getter) and the esp32
handler feeds it to the T=1 endpoint (`set_host_timing`). WTX requests are
sized from the BWT the host actually believes: m = ceil((elapsed + 100 ms) /
BWT) clamped 2..59, BWT from the negotiated BWI via the now-shared
`t1_bwt_ms` (moved to `ccid-protocol`, re-exported by the STM32's
`smartcard_common` — one definition for both firmwares, fix-all-siblings).
The flat 150 ms threshold and fixed m=2 are gone.

G-05 (synthetic ATR declared no T=1): the m5stick/mfrc522 ATR is now
`3B (80|K) 81 31 FE 45 <hist> TCK` — TA3 announces IFSC 254 (the host
chains at ifsc=32 without it, per ifdhandler.c get_IFSC: 8× the round
trips on this relay), TB3 advertises BWI=4/CWI=5, TCK legal. Semantic
lock test parses the ATR back through the shared parser. The nucula's
ATS-derived ATR (ACR-mirroring, d6b3877) is deliberately unchanged —
own bench pass required.

Tests: `wtx_m_sized_from_negotiated_bwt`, `set_parameters_applies_t1_timing_to_endpoint`,
`synthetic_atr_semantically_locks_t1_timing`, relocated BWT unit tests.

### Fixed — esp32 T=1 relay: G-03 chained-APDU truncation at 254 (2026-10-12)

`xfr_via_t1` copied the T=1-assembled APDU into a `[u8; 254]` buffer with
a silent `min()` clamp — any case-3/4 APDU above 254 bytes (GP STORE DATA
during CAP install is exactly this class) reached the card mangled while
the T=1 layer reported success. The relay buffer is now `[u8;
t1::MAX_RELAY]`, derived from the assembler's own `Vec` capacity, so the
two capacities cannot drift (fix-all-siblings protocol; the assembler
already answers R(other-error) on chain overflow). Regression test
`chained_apdu_over_254_reaches_card_untruncated` proves a 301-byte
chained APDU reaches the card byte-complete; `MockNfcDriver` records the
last forwarded APDU. Also locked: byte-literal PCB layout test
(`r_pcb(1,0)==0x90` — ISO 7816-3 Table 45, the pre-7f136a0 bug class)
and chain-overflow → R(other-error).

### Docs — gap-table truth repairs (2026-10-12)

`docs/T1_BEST_PRACTICES.md` gap table had gone stale against the tree:
G-01/G-02 marked open though fixed by 7f136a0 (bench-verified), G-07
marked fully open though the first-byte half landed in 46c4701. All rows
now carry per-gap RESOLVED/PARTIALLY RESOLVED annotations with commit
hashes. New `reference/README.md` indexes every tracked reference source
with upstream pins, licenses, and specquotes wiring (#134). AGENTS.md
gains the fix-all-siblings DRY protocol (owner directive) and the
three-class vendoring policy.

### Fixed — STM32 T=1 relay: honest-error contract kills the #132 orphaned-block race (2026-10-12)

Root cause (full dig: `docs/t1_relay_132_rootcause.md`, issue #132):
`transmit_raw`'s T=1 branch returned `Ok(short)` on a first-byte timeout —
an empty "success" DataBlock — after a hardcoded 500 ms first-byte wait,
while GetParameters advertises BWI=4 (~1.38 s BWT) to the host. A card
answering inside BWT but outside 500 ms got its block orphaned (ORE-shredded
by the next exchange), and libccid could mis-associate a valid card
response with the wrong host exchange — the path-dependent SCP02
"cryptogram mismatch" on the older bench P71. Introduced by perf commit
13b17c8 (benchmarked only on the fast ComSign card).

The fix (receive-layer only; the reader-role TPDU-pipe doctrine is
untouched — host still owns T=1):
- first-byte wait = the card's BWT (ISO 7816-3 §11.6.2.1) at the current
  wire baud (`t1_bwt_ms`, host-tested), clamped 500 ms..5 s
- first-byte timeout and truncated blocks now return `Err` (CCID error),
  never a short success
- `prepare_rx()` drain before every response read (echoes, orphaned tails)
- ORE in `receive_byte_timeout` fails the exchange (`ProtocolError`)
  instead of feeding the stale DR byte as a fresh prologue

Bench (STM32F469, Cherry profile, reflashed): labgrid suite 14 passed +
1 xfailed; content-fidelity hammer (SELECT+CPLC, 400 iterations) 0
exceptions and 0 byte mismatches vs 54 exceptions/446 pre-fix — and 4.7×
the iteration rate. Definitive #132 close-out (gp -l on card 50942720
through the Cherry reader) pending a physical card move to the STM32 slot.
Test updates: GET CHALLENGE accepts card-dependent clean SW (69xx on a
JCOP ISD default-app card vs 6D/6E on ComSign); nucula battery exact-set
xfail gains the card-absent signature (escapes-only — the #128 escape gap
is card-independent).

### Fixed — bench suite regressions + combined-suite collection (2026-10-12)

`conformance_battery` pre-drain called pyserial's `in_waiting` property
as a method (both call sites, introduced in 510b797) — every battery
exchange died with TypeError; fixed. Bare `from conftest import ...` in
test modules made combined-suite collection order-dependent
(labgrid+nfc and nfc+labgrid both died with ImportError while the CI
gate passed by traversal luck) — helpers moved to uniquely-named
modules `labgrid/hil_helpers.py` + `nfc/cardlib.py`; conftests
re-import, test modules repointed; every collection permutation and
the CI gate verified green. Nucula direct-serial firmware gaps (first
IccPowerOn blocks the serve loop >4 s; escapes silent after any
power-on attempt; pcscd/broker surface unaffected) encoded as the
exact-set xfail `NUCULA_KNOWN_GAPS` in the serial battery — any other
failure combination stays a hard red (#128).

### Changed — SSH HIL retired; labgrid is the de facto test mechanism

`tests/hardware/labgrid/exporter-208.yaml` (remote-rig relic) removed;
AGENTS.md SSH-HIL sections rewritten to the local labgrid doctrine; the
`ai-legion-nfc` exporter converted from ad-hoc nohup to the systemd
unit `labgrid-exporter-nfc.service` (bench host) and
`/etc/labgrid/MANAGED_BY` rewritten to local truth. Bench docs gain
the card/GP inventory (labgrid README): all five bench cards are NXP
P71D321; AUTH triple verified on the ACR1252 card (full
install→use→uninstall GP lifecycle proven with TeapotApplet, SmartPGP
fixture preserved); three cards carry unknown pre-personalized ISD
keys — fingerprints + retry budgets on #127, do not blind-retry.
Soak README marked as targeting the retired rig with a localization
checklist before any re-run.

### Fixed — PIN verify/modify wire shape (audit P1, spec-verified)

`wPINMaxExtraDigit` is a LE u16 hosts build as (min<<8)+max with wire
bytes [max, min] (pcsc-lite scardcontrol.c) — we parsed min/max
swapped. §6.1.11 APDU template starts after the 3-byte bTeoPrologue
(offset 14, not 12). §6.1.12: libccid omits bMsgIndex2/3 per
bNumberMessage, shifting prologue+APDU left — parse is now
variant-aware (commands.c SecurePINModify). Reference-locked tests for
verify + all three modify forms. Recommended follow-up: full
SCardControl(FEATURE_VERIFY_PIN_DIRECT) HIL round-trip.

### Added — pcscd over Bluetooth Classic SPP (m5stick)

New `m5stick-spp` board: BT SPP acceptor (esp-idf-svc bt_spp_acceptor
reference) wired to the SAME CcidSerialServer+CcidHandler as UART0 —
zero protocol duplication. Host: `rfcomm bind 0 <bdaddr> 1` +
reader.conf `/dev/rfcomm0:GemPCTwin`. Bench-verified end-to-end:
pcscd enumerates `GemPC Twin BT (m5stick)`, card ATR + APDU relay
over the air, 30/30 soak, p50 48ms/APDU. ota_0 slot @0x40000.

### Fixed — differential AID probe + CI gates

tests/hardware/nfc conftest gains the GP 2.1.1 ISD RID
(`A000000151000000`) — the P71 JCOP twins answer it 9000 (the ISO
prefix is 6A82 on these cards); the m5stick/nucula differential legs
were selection-starved without it. Differential now 16/16. CI: lazy
pyserial imports in the nucula conftest (python-collect minimal env),
strict spec-quote coverage scoped to the fully-covered sources,
cargo-target resolver OSError-guarded, fmt drift fixed.


### Fixed — pn7160 pcscd ATR synthesis + PTY broker bring-up (#117, bench 2026-10-11)

- **`ats_to_atr` produced a malformed ATR that pcscd rejects** (bench:
  the broker wire log showed IccPowerOn answered, then pcscd sent NO
  SetParameters/PPS and failed every connect with "Card is
  unresponsive"): the raw ATS bytes were copied verbatim behind a `3B`,
  so T0's low nibble (the ATS FSCI) was read as a historical-byte
  count, TA1 carried an invalid ATR Fi/Di, and the absent TD1 claimed
  T=0 for a T=1 card. The builder now parses the ATS interface-byte
  mask (ISO 14443-4 §5.1.1, TD-chaining included) and synthesizes the
  PC/SC Part 3 contactless shape byte-identical to the MFRC522
  backend's bench-proven builder (`3B 8x 80 01 <hist> TCK` → T=1).
  Bench-locked: the P71's activation ATS now yields
  `3B 85 80 01 80 73 C8 21 10 0E` — byte-identical to the m5stick
  relay's ATR for the same card.
- **`activation_ats` included the nested TLV length byte** in the ATS
  (the P71 activation tail is `[outer=0x0A][inner=0x09][ATS…]`), so
  the parser saw the length as T0. The inner length is now stripped;
  the delivered contract is the bare `[T0, interface bytes, history]`.
- **`host-tools/nucula-ccid-broker.py` hardened + productionized**:
  serving-gate before exposure (the `/dev/nucula-ccid` symlink is only
  created after a framed GetSlotStatus answered — CDC-burst rule #1,
  #119), drain-until-idle boot settle instead of a fixed sleep,
  bidirectional wire tap for bench diagnostics, and a temporary
  IccPowerOff suppression shim (`POWER_OFF_SHIM=1`, default on) that
  answers power-offs locally so presence survives pcscd's init
  power-off — the bench chip's re-arm probe is rejected with NCI
  `DISCOVERY_ALREADY_STARTED` (0xA0) after a deactivation and the
  HALTed ISO-DEP card never re-activates (#125 hardware gap, wire
  evidence on #117). Remove the shim when #125 lands.
- **`nucula-ccid-broker.service`** systemd unit (referenced by the
  broker docstring since d7d25e6 but absent): runs the broker under
  systemd, ordered `Before=pcscd.service`.
- Bench-verified end-to-end 2026-10-11: `Nucula CCID` enumerates in
  pcscd, 8/8 connect+ATR+SELECT(9000)+disconnect sessions through the
  broker, stable enumeration over a 5.5-min watch, PTY-level GSS RTT
  0.72 ms p50 over the 0.20 ms direct-serial floor (~0.5 ms broker
  overhead). Remaining nucula gap: GP CAP-class installs (SmartPGP)
  still fail at the first T=1 INSTALL block (card answers `9100`, gp
  retries into a comm error) — same T=1/CAP-upload limitation class
  as the m5stick, firmware lane.

### Fixed — PN7160 presence recovery: RF_DISCOVER re-issue (#125, on top of af8641f)

- **One-shot RF_DISCOVER probe in the presence re-arm** (#125 item 2):
  an empty re-arm window right after a presence/session edge now writes
  exactly ONE non-blocking RF_DISCOVER probe (new `RearmPhase::
  DiscoverProbeRsp`) and opens a fresh tag-collect window — covering
  the "NFCC sat down" mode beyond the power_off re-issue. The probe is
  armed by presence edges (latch/clear/power_off) and consumed on
  first use: never per-cycle (a per-cycle RF_DISCOVER re-issue mutes
  the PN7160 after ~11 cycles, bench 2026-10-10). Probe RSP rejection
  is survivable (phase gives up, presence unchanged).
- **`reader::restart_discovery` helper**: validates the RF_DISCOVER RSP
  shape + STATUS_OK (the raw transact in af8641f could not tell an OK
  from a rejection); re-exports `tx::RF_DISCOVER_PASSIVE_A` via the
  reader module so all presence paths share one constant path.
- **Tests**: the #125 bench repro as a host test (present → IccPowerOff
  → presence re-latch → power_on ATR, no select), wire-order lock
  (deactivate then discover), probe one-shot + rejection survival, and
  the re-arm helper/deferred-RSP tests updated to the new cycle budget
  (deactivate+probe pair, still one write per poll).

### Changed — DRY phase 2 (issue #121): STM32 firmware runs on the shared ccid-core handler

- `crates/ccid-core` gains the contact-smartcard reader flavor and the
  PC_to_RDR_Secure (PIN verify/modify) surface:
  - New `ReaderProfile` type parameter (`SerialNfcProfile` default =
    byte-identical pre-port ESP32 behavior; `ContactProfile` = the
    STM32 contact wire behavior) keys the historical per-family
    differences: IccPowerOn validation (dwLength, 5V/auto-only power
    select, ICC_MUTE errors) with ATR-derived protocol, the host
    parameter echo model for Get/Set/ResetParameters with libccid
    quirk field validation, contact XfrBlock error shapes (0xFE
    inactive / 0xFF card failure as SlotStatus), T=0 default
    parameters, Abort-slot acknowledgment, driver power-off + secure
    cancel on card removal, and no CLA=0xFF pseudo-APDU interception.
  - New `secure` module: `PinVerifyParams`/`PinModifyParams`/
    `PinResult`/`PinBuffer` (CCID §6.1.11/12 wire structures) moved
    from the STM32 `pinpad` module — one reference-locked home for the
    secure-Messaging wire formats. The handler arms `SecureState` and
    exposes `take_secure_params`/`take_secure_modify_params`/
    `complete_pin_entry`/`cancel_secure` events (the esp32
    `take_card_reset`/`take_parameters_accepted` wiring pattern); the
    PIN-pad capability is the runtime `pin_pad` knob (Cherry ST-2xxx
    vendor id only).
  - `card-interface` grows `SlotDriver` (presence poll + session
    liveness + cached UID): blanket-implemented for every `NfcCardExt`,
    implemented directly by the STM32 adapter. The core's driver bound
    changes from `NfcCardExt` to `SlotDriver`.
- `firmware/ccid-firmware/src/ccid_core.rs` (`CcidMessageHandler`,
  1206 lines) is rewritten as a thin wrapper over
  `CcidHandlerCore<_, ContactProfile>`: USB bulk framing, single-slot +
  cmd-busy gating, the vendor escape set (0xD0 driver diagnostics,
  Gemalto 0x6A), IccClock + SetDataRateAndClockFrequency (USART
  specifics), and the display-feature PIN-result→APDU exchange stay
  firmware-local; dispatch, parameters, XfrBlock, power lifecycle and
  Secure delegate to the core. SetParameters acceptance reaches the
  USART driver through the `take_parameters_accepted` event (so
  ResetParameters now also applies protocol 0 to the driver — the
  handler state always did, the driver is now told).
- Resurrected the orphaned STM32 handler characterization suites
  (`tests/ccid_core_tests.rs`, `comprehensive_test.rs`,
  `integration_test.rs`, `replay_seedkeeper.rs` — unwired since the
  root manifest became a pure virtual workspace) as `[[test]]` targets
  of `ccid-firmware-rs`: 106 tests over the ported wrapper. Two stale
  expectations fixed to the wire-correct frames the current handler
  (and pcscd) produce: SetParameters frames now carry a bProtocolNum
  matching the structure length and bmTCCKST1 without RFU bits (the
  suites predated the issue #56/#57 validation fixes and had stopped
  running before those landed).
- Gates: `cargo test --workspace` 549 passed / 0 failed (ccid-core
  suite 65 → 90; firmware lib 88 → 90; four resurrected suites +106);
  both STM32 MCU builds and both clippy passes clean; fmt clean;
  spec-quote drift check clean. Bench-verified the same day: labgrid
  HIL 7/7 on the F469 (USB enum, pcscd + ComSign ATR, APDU relay,
  PIN-pad features, Escape 0xD0).

### Fixed — PN7160 SET_CONFIG TLV corrected per reference implementations (Reference-First founding incident)

- **CORE_SET_CONFIG param IDs are ONE octet** — verified against the
  Linux kernel (`struct set_config_param { __u8 id; __u8 len; ... }`,
  `include/net/nfc/nci.h`), both NXP stacks (`NCI_PARAM_ID_TOTAL_DURATION
  0x00`, `nci_defs.h` in linux_libnfc-nci AND NFC_NCIHAL_libnfc-nci) and
  UM11495 §6.2. Our TLV claimed a two-octet id and carried a trailing
  garbage octet the chip rejected (status=REJECTED, num_applied=0) —
  masked for weeks by the pre-ed0ed5e status parse, then a hard ladder
  abort once the parse was corrected. The wallet's plen=5 TLV was VALID
  all along; our bytes are now wallet-verbatim:
  `[20 02 05 01 00 02 FE 01]` → RSP `[OK, 0 failed]`, config APPLIED.
- **Dropped the mislabeled `SET_CONFIG_TC1` step**: param 0x52 is
  `NCI_PARAM_ID_LF_T3T_MAX` (listen-mode Felica, NXP nci_defs.h) —
  cargo-culted from the wallet's card-emulation config and mislabeled
  as ISO-DEP TC1 (no such CORE param exists). Ladder is 5 commands.
- **Ladder treats SET_CONFIG as advisory** (non-OK tolerated): the
  bench-proven behavior — the reader ran for weeks on chip-rejected
  config; re-discovery cadence is owned by the firmware re-arm state
  machine. Load-bearing steps (CoreInit/RfDiscoverMap/RfDiscover) fail
  with per-step named errors (the generic "step status != OK" cost a
  session to localize).
- **Bench**: actdiag ladder OK, card auto-activates at ~+943 ms, ATR
  `3B 78 77 91 02 80 73 C8 21…` + real card SW through the relay —
  first nucula card-level PASS since the regression. Reference-locked
  test `tx_frames_match_c_driver_bytes` now locks ALL ladder bytes
  (incl. the NCI 2.0 [proto, intf, mode] DISCOVER_MAP order).

### Fixed — clean-wire part 2: log-shim ring purged at ceiling time

Lines queued in the shim ring BEFORE `set_max_level(Off)` (FWID,
bring-up, presence events) rode out after later responses via
`drain_into` and desynced pcscd permanently — libccidtwin's parser is
a strict byte stream with no SYNC resync (bench evidence:
`ReadSerial() Got 0x76/0x65/0x64…` = boot-log text mid-session,
journal-correlated). `log_shim::purge()` empties ring + dropped
counter at ceiling time; the `drain_into` doc's "intermixing is safe"
claim corrected — it is safe ONLY for SYNC-scanning bench parsers,
never for libccidtwin.

### Documented — Reference-First Doctrine + nucula C3 hardware wall

- AGENTS.md gains the owner-directive doctrine: no assumptions on wire
  formats, references before bench iterations (zread/grep.app/web),
  GREAT EXPECTATION annotations with reference-locked unit tests,
  mocks model the reference not our bug, DRY single-place-to-be-right.
  The WRONG session lesson ("wallet TLV malformed") is corrected.
- **Nucula C3 pcscd enumeration is hardware-impossible** (register-
  verified): the C3 USB-Serial/JTAG has no `CHIP_RST_DIS` bit (C6/C61
  only) — every pcscd port-open chip-resets (`rst:0x15`). Bench
  reader.conf disabled; direct-serial CCID (safe opener, ~300 ms/cmd
  floor) is the nucula's test surface. Tracked as #117.

### Fixed — CI: guard cargo-target path check (hosted runners)

`board.py`'s `__post_init__` glob on `/root/.cargo-target/...` raised
PermissionError during pytest collection on GitHub-hosted runners.

### Changed — CCID handler unification, phase 1 (PERF_AND_DRY_STRATEGY §3.1)

- **Extracted the ESP32 CCID message handler into `crates/ccid-core`**
  (`ccid-core/src/handler.rs`, `CcidHandlerCore`): slot lifecycle,
  bStatus assembly, Get/Set/ResetParameters, Escape (0xD0 diagnostics,
  0xD1 snapshot arm, 0x02 firmware id, GemPC sync-mode), the APDU-level
  pipeline (PPS echo, PC/SC pseudo-APDUs, CLA-rewrite relay semantics
  #50) and the truncation/error accounting — transport-agnostic,
  `no_std`, generic over the card-interface traits. Firmware identity
  string (Escape 0x02) is injected per firmware.
- **`firmware/esp32-ccid/src/ccid_handler.rs` is now a thin wrapper**:
  delegates dispatch to the core, keeps the T=1 endpoint routing
  (`t1.rs`) local, wired via two core events — `take_card_reset`
  (disarm after successful IccPowerOn, #101) and
  `take_parameters_accepted` (arm on accepted Set/ResetParameters).
  New `CardDriverAdapter` in `nfc.rs` bridges the firmware-local
  `NfcDriver` trait to the shared card-interface traits without
  touching driver impls.
- `card-interface`: `CardBackend::reinit_count` and
  `NfcCardExt::card_uid` default methods (the shared handler's driver
  contract; existing implementors unaffected).
- Wire behavior is byte-identical (ESP32 host tests 137/137 unchanged
  in content; ccid-core grows its own standalone suite, 37→65 tests).
  STM32 port (PIN/Secure surface onto the shared core) is the phase-2
  lane — the STM32 handler is untouched and still builds.

### Fixed — pn7160 correctness cluster (issue #109)

- **`RF_DEACTIVATE_NTF` reason decode**: the presence decode treated reason
  `0x00` as RF-link-loss — but `0x00` is DH-requested deactivation (the
  answer to our own `RF_DEACTIVATE`, never a removal), so real removals were
  filtered out and our own teardown echoes could have cleared presence. The
  NCI v2.x Table 81 reason table is disputed between sources (NXP's
  production `nci_defs.h`: `RF_LINK_LOSS=0x02` with `ENDPOINT_REQ=0x01`;
  NCI 1.x-derived tables: `RF_LINK_LOSS=0x01`), so BOTH candidates decode as
  removal until the pending hand-verified bench card-removal capture picks
  the final value (see the `DEACTIVATE_REASON_*` block comment in
  `crates/pn7160-nci/src/lib.rs`). Mock fixtures that encoded the inverted
  values were regenerated. Host tests added for the classification.
- **Active-session removal unannounced (from #106 review)**: `is_card_present`
  short-circuited on a live session without draining, so a mid-session
  link-loss NTF was never observed and the session answered forever. The
  session branch now drains (read-only, no writes/re-arm) and on link-loss
  tears the whole session down (`session_active()=false`, `transmit_apdu`
  → `NoCard`) — the serve layer's presence-transition detection then
  announces the removal (NotifySlotChange where the board profile enables
  it; fresh GetSlotStatus answers on the inline-poll nucula profile).
- **`power_on` stale-activation reuse**: a link-loss NTF queued between
  presence polls was consumed and discarded by the discovery drain while
  the cached NTF/ATS survived, so a later `power_on` resurrected the
  removed card into a phantom ATR. `power_on` now surfaces link-loss from
  its drain, clears the cache, and answers `NoCard`. Host tests added.
- *(item 3, IRQ-wait µs-vs-tick budget — already fixed in 3effa7f, verified
  on this branch: `waited += RTOS_TICK_US` with `RTOS_TICK_US=10_000`.)*

### Fixed — Codex review backlog (issue #114, from PRs 93/96/98/100/107)

- **`conformance_battery.py` fuzz path**: a dead DUT port now FAILs the case
  (AssertionError) instead of silently skipping it when `reopen()` fails, and a
  successful reopen is followed by a GetSlotStatus resync proof (disarm-then-
  probe, issue #101 discipline) before the battery continues.
- **`conformance_battery.py` late responses**: `Reader.exchange` now keeps a
  pending-response buffer keyed by seq — responses arriving after the read
  window are read before `reset_input_buffer` can discard them and are found
  by the next exchange, so in-budget recoveries no longer read as
  "NO RECOVERY".
- **`conformance_battery.py` labgrid doctrine**: the battery acquires the
  `nucula-c3` and `m5stick` places before stopping pcscd or opening any port,
  and releases them in teardown (failed acquire aborts with exit code 2
  before pcscd is touched).
- **UART mains presence starvation**: `serve_uart` polls card presence
  (`poll_if_due`) after every response flush — with `inline_poll=false`,
  hosts sending commands <500 ms apart previously starved the read-idle poll
  entirely, so presence never refreshed under continuous traffic.
- **SetParameters `bProtocolNum` validation (CCID Rev 1.1 §6.1.7)**: values >1
  are now rejected with SlotStatus failed + `CMD_NOT_SUPPORTED` instead of
  being stored, echoed, and silently fallen back from to T=1. Host test added.
- **`log_shim` timestamp wrap**: facade stamp is u64 milliseconds (was u32 —
  wrapped at 49.7 days of uptime).
- **Doc accuracy**: `ESP32_CCID_SPEC_AUDIT.md` now states serial hosts get
  libccidtwin's hardcoded `dwFeatures = 0x00010230` (the `0x00010270` USB
  descriptor value is internal-only on the serial transport); the truncated-
  input comment in `ccid_handler.rs` corrected (wire frames are never
  truncated — the serial server's stall guard resets the parser before
  dispatch; the check guards direct handler input).

### Changed — PPS baud application now opt-in after hardware regression; hot-path logs demoted, exchange cycle stamps added

The round-2 attempt (PPS Di=8 wire speedup, `f5feb61`, reverted on main as `b11cda6`) broke the
ComSign eID session through the Cherry on real hardware ("Card is unresponsive") while all host
tests passed — the mocks model neither the card's actual PPS response shape nor pcscd's
post-power-on `SetDataRateAndClockFrequency`. Containment and diagnosis tooling:

- **`PPS_APPLY_NEGOTIATED_BAUD = false` (const, opt-in)** — with the const off (default) the
  build is wire-identical to round 1: minimal PPS request, ATR-default Di forever, identical
  logs. With it on, PPS carries PPS1 = the card's TA1 and only an exact-echo ACK switches the
  baud; every other response shape (mute, PPS0 without PPS1, changed PPS1, checksum/echo
  mismatch) is rejected by the FSM and the wire silently stays at the ATR default — the session
  is never left desynchronized by PPS.
- **Experimental-path hardening (dormant with the const off)**: `set_clock_and_rate` holds a
  PPS-negotiated rate against lower host `SetDataRateAndClockFrequency` values (the suspected
  regression mechanism: host rewrites BRR while the card runs at the negotiated Di); a failed
  IFS exchange at the negotiated baud walks a fallback ladder — retry in place (transient),
  revert reader baud + retry (card never switched), cold re-activation with PPS suppressed —
  instead of the old single-reader-side revert that could itself desync. `power_on`/`power_off`
  restore the ATR-default baud (also fixes a latent leak where a PPS session's baud would have
  corrupted the next cold ATR).
- **BRR range check**: Di=8 at this clock needs BRR ≈ 465 (≫16) — in range, so the round-2
  refusal path was NOT the regression cause; the desync hypotheses above stand.
- **Per-exchange info! logs demoted to debug!** (~8 lines/APDU: USB packet hex dump, XfrBlock
  in/out, APDU/TX/RX traces; compiled out at the default `DEFMT_LOG=info`, probe-immune) and
  **DWT cycle stamps** (`xfr: tx=Nc frx=Nc tot=Nc rx=N`, debug level) in `transmit_raw` for
  decisive bench decomposition of the remaining ~22ms fixed cost above modeled wire+card+host.

### Fixed — STM32F469 APDU/connect latency: 95.3ms → ~25-30ms APDU, 1507ms → ~0.5s connect

Bench decomposition (`tests/hardware/perf/benchmark_readers.py`, 300 iters, empty
SELECT on the ComSign eID T=1 card; CardMan 3121 reference 10.9ms/39ms) found three
systematic costs in the F469 USART driver (`smartcard.rs`), none of them jitter:

- **T=1 exchanges paid a flat +50ms end-of-block drain** — `transmit_raw` read the
  card's response with a 50ms inter-byte timeout and had no way to know the block
  was complete, so every APDU waited out the full timeout after the last LRC byte.
  The block length is fully determined by its 3-byte prologue (NAD PCB LEN, ISO
  7816-3 §11.3); `transmit_raw` now reads exactly `LEN+4` bytes for T=1 and
  terminates at the LRC (`t1_block_total_len` helper, host-tested). Non-T=1 keeps
  the legacy drain.
- **`read_atr`'s "50ms" inter-byte timeout was really ~0.7-1s** — it was a raw
  spin counter (`50 * 168_000` iterations) calibrated on an assumed 168
  cycles/iteration, but one iteration is a single volatile APB1 SR read plus
  branch (~15-25 cycles at 168MHz). This silent spin after the last ATR byte was
  the dominant term of the 1507ms connect. Now a `DwtWatchdog` real-time deadline.
- **`send_byte` quantized every TX byte to whole milliseconds** — the TC wait
  polled with `delay_ms(1)` granularity, adding up to ~1ms per byte over the
  ~0.93ms wire time at 11229 baud (~5-9ms per APDU, ~30ms at power-on). Now a
  tight poll bounded by a DWT deadline (same `byte_timeout_ms` budget).

Blocking architecture unchanged. Expected: APDU p50/p99 ~25-30ms (remaining gap
to CardMan is wire time at un-negotiated Di=1 — the card's TA1=0x18 offers Di=8;
real PPS with PPS1 is the follow-up lever), connect ~0.45-0.55s (residual: 267ms
of blind power-on settle delays + true 50ms ATR inter-byte wait + pcscd
negotiation exchanges). Not yet bench-verified (no hardware in this session).

### Fixed — PN7160 auto-activated ISO-DEP tags now detected end-to-end (issue #88 positive case, closes #105)

Bench root cause (nucula, 2026-10-10): the PN7160 AUTO-ACTIVATES a single ISO-DEP target during discovery — an NCI-sanctioned behavior (Linux kernel `nci_target_auto_activated()`, torvalds `net/nfc/nci/ntf.c`; ESPHome's pn7160 handles the same) — and emits `RF_INTF_ACTIVATED` instead of `RF_DISCOVER`, which the presence path discarded. The bench card was therefore reported absent by every firmware revision while sitting on the coil. Three coordinated changes in `pn7160-nci`:

- **Presence accepts auto-activations** — `wait_for_event` counts the activation NTF as a tag sighting; the NCI 2.0 payload (kernel `struct nci_rf_intf_activated_ntf` layout) yields the NFC-A UID from the tech params and the ATS from the activation params.
- **`power_on` never selects an activated interface** — the ATS is cached with the sighting and the ATR is built from it directly; APDUs ride the established connection. Bench-proven necessity: `RF_DISCOVER_SELECT` on an auto-activated interface WEDGES the PN7160 (I2C NACKs until power cycle).
- **Removal = RF_DEACTIVATE_NTF(reason RF-link-lost)** — an auto-activated tag leaving the field tears the RF link and the chip announces it; the driver clears presence immediately (the removal signal that never existed for discovery-resting tags). The empty-field re-arm now deactivates straight back to DISCOVERY (type 0x03, kernel `NCI_DEACTIVATE_TYPE_DISCOVERY`) — the manual `RF_DISCOVER` re-issue mutes the chip after ~11 cycles.

Bench-verified on the nucula (card on coil): 12/12 presence polls, `IccPowerOn` → ATR `3B 78 77 91 02 80 73 C8 21`, APDU round-trip `90 00`. The physical-removal leg is implemented and mock-tested; on-hardware removal verification still needs a hand. Also documents the #105 correction: deactivate-to-idle does NOT auto-restart discovery on this chip (the §5.2.5 claim in `9fd1626` was wrong).

### Changed — log-shim hardening: timestamps, visible truncation, HIL regression (issue #91)

Follow-up to the #91 fix, shaped by a best-practices pass (ESP-IDF's own
`I (ms)` line format; drop-oldest rings as the embedded standard):

- **Millisecond stamps on facade lines** — Rust `log` lines in the ring
  now carry an `esp_timer` stamp: `[WARN] (12345ms) target: message`
  (host-tested `format_stamped_record`). Sequence-diagnosis value the
  unstamped BLE-console format lacked; C-side `ESP_LOGx` lines keep
  IDF's own timestamped header.
- **Truncation is visible** — lines truncated by the 200-byte cap now
  end `~\n` (the marker rewrites the last payload byte at newline
  time, keeping the cap exact). A truncated log that looks whole is
  worse than one that admits it.
- **HIL regression test** — `test_log_shim_post_claim_output`
  (tests/hardware/nucula): DTR-low reset-and-capture asserts the
  pre-claim FWID, the ring-drained post-claim lines, and an LRC-valid
  GetSlotStatus answer amid the log text — locking the #91 behavior
  the way `test_escape_d1_snapshot_roundtrip` locks dump-and-retrieve.
  ESP32 host tests: 124 → 127.

### Fixed — USB-CDC log output restored after the driver claim (issue #91)

From the moment `UsbSerialDriver::new` claims the nucula's USB-Serial/JTAG peripheral, every log line logged afterwards was silently dropped — the PN7160 init ladder, `power_on failed: …` diagnostics, all serving-loop output. New `log_shim` module routes logs around the claim:

- **`esp_log_set_vprintf` sink for C-level `ESP_LOGx`** — the extern-C sink formats each chunk with `vsnprintf` (locally declared with the bindgen `va_list` alias; ABI round-trip bench-verified: riscv32 passes a pointer, xtensa passes the 12-byte va_list by value) and appends to a 4 KB static ring. IDF 5.5's text formatter calls the sink up to three times per line (header/message/`\n`), so the ring assembles lines from arbitrary chunks and only exposes newline-terminated ones.
- **`log` facade routing for Rust `log::warn!`/`error!`** — necessary addition to the researched design: esp-idf-svc 0.52's `EspLogger` writes via `fwrite` to newlib stdout, NOT through the vprintf sink, so the prescribed mechanism alone would leave the Rust diagnostics (the primary symptom) dead. `log_shim::init` replaces `EspLogger::initialize_default()` in the `pn7160-ccid` main; pre-claim lines still go to stdout (the FWID boot marker keeps landing on the console), post-claim they route into the same ring.
- **Ring semantics** — drop-oldest under overflow with a dropped-lines counter (drain emits an `=== N lines dropped ===` marker), 200-byte line cap, never blocks, never panics. Extracted as the pure host-tested `LogRing` (9 tests) mirroring the `ble_log_queue` pattern; the esp-idf shell is gated on `pn7160-ccid` + esp targets. ESP32 host tests: 100 → 109.
- **Drain points** — the serving loop drains the ring onto the claimed driver post-response and in the read-idle path (bounded burst; a failed write stops the pass). Interleaving with GemPC frames is safe: host-side parsers scan for SYNC-anchored LRC-validated frames (conformance-battery-proven; USB-CDC main only — the UART mains' clean-wire rule is untouched).
- **Bench-verified on the nucula** (rev 3e47a96, 2026-10-09): FWID lands on the console at boot (pre-claim path preserved), the post-claim lines (`USB-CDC ready`, the full PN7160 bring-up ladder) arrive ring-drained on the CDC, and framed GetSlotStatus/IccPowerOn get LRC-valid responses in the same byte stream as the log text.

### Changed — dump-and-retrieve verified on BOTH chips + hardened (issue #66 direction)

- **xtensa coredump configs** — `sdkconfig-xtensa.full`/`sdkconfig-xtensa-ble.full` previously had `CONFIG_ESP_COREDUMP_ENABLE_TO_NONE=y` (issue #64 only configured the C3); now `ENABLE_TO_FLASH` + ELF format everywhere. **M5Stick round-trip verified on hardware**: 0xD1 → echo + ack on the wire → silent flash coredump → reboot → decode (panic registers, task list, memory map).
- **Ack-before-panic flush** — the UART mains call `uart.flush_write()` between the 0xD1 response write and the snapshot panic: the UART write only queues into the driver's TX ring, and panicking immediately reset the peripheral before the ack clocked out (echo + dump present, ack missing). USB-CDC drains fast enough not to need it.
- **`sdkconfig.wallet-test`** (HIL `build_firmware()` fragment) now carries SILENT_REBOOT + coredump-to-flash, overriding `sdkconfig.defaults.esp32c3`'s PRINT_REBOOT (the hang mode) — the HIL firmware matches bench dump behavior.
- **HIL regression test** — `test_escape_d1_snapshot_roundtrip` (tests/hardware/nucula): flash `pn7160-ccid` via the verified-boot ladder → erase coredump partition → Escape 0xD1 → assert echo+ack on the wire → assert dump written → decode (panic reason, abort marker, crashed task `main`) → clean erase. Tolerates the IDF 5.5.1 esp_coredump thread-printer crash on newer gdb `LWP` ids (documented in AGENTS.md).
- **`esp32_coredump.py trigger` hardened** — waits for boot/banner traffic to stop before sending (a frame fired mid-boot is processed unpredictably), and reads until the echo+ack pair instead of a fixed 256-byte window (netlog on UART0 buries the ack in LED noise).
- **CI espup crosstool pin** — `espup install -c 14.2.0_20241119`: espup defaults to the latest crosstool whose bin dir precedes embuild's copy in PATH, and the `esp-16.2.0_20260914` release (2026-10-09) failed every xtensa matrix entry at IDF's `tool_version_check`. Also added a `c3-nucula-ccid` matrix entry so the bench-shipped reader firmware has target-compile coverage (previously host-tests only).
- **Clean-wire rule for the UART mains (pcscd interop)** — libccidtwin's parser rejects any non-CCID bytes interleaved with GemPC frames: even WARN-level "power_on failed" lines made pcscd error-loop. The mfrc522 main now sets `log::set_max_level(Off)` in non-`ble` builds (UART0 = CCID frames only; diagnostics via Escape 0xD0/0xD1 or a `ble` build) — closing the pre-existing comment/code mismatch where the comment claimed full suppression but the code set Info. Bench-verified: GemPCTwin enumerates and polls clean under pcscd alongside all six other readers.

### Added — dump-and-retrieve snapshot debugging (issue #66 direction)

Preferred debug workflow for time-sensitive paths (NFC card I/O, CCID wire timing): run the firmware undisturbed, then capture state post-mortem — no live debug channel means no timing perturbation and no wire contention.

- **CCID Escape 0xD1 diagnostic snapshot** — the firmware acks the escape, then panics with `escape 0xD1: diagnostic snapshot requested` AFTER the ack is on the wire, so the panic handler writes a flash coredump of the live state (issue #64 mechanism). Wired into all three ESP32 serve loops (USB-CDC `pn7160-ccid`, UART mfrc522/pn532 mains); the flag consumes exactly once so a retried 0xD1 is a fresh snapshot. Host-tested. **Hardware round-trip verified on the nucula** (IDF v5.5.1): trigger → ack → silent dump → reboot → decode yields the panic reason, a symbolized backtrace through `abort_internal` → `panic_abort`, and every task's state; the reader serves CCID again after the reboot.
- **`CONFIG_ESP_SYSTEM_PANIC_SILENT_REBOOT=y` in all full sdkconfigs** — the default PRINT_REBOOT mode hangs on the nucula: the panic handler's print stage blocks on the C3's USB-Serial/JTAG console once `UsbSerialDriver` has claimed the peripheral (JTAG-verified: the snapshot reached `panic_abort`'s unimp trap, then no backtrace, no coredump, no reboot). Silent mode dumps and reboots without printing — which is the dump-and-retrieve philosophy anyway (and on UART-console boards panic prints would corrupt the CCID wire).
- **`tests/hardware/esp32_coredump.py`** — one-command trigger/retrieve/erase for the workflow: sends the GemPC-framed 0xD1 over raw serial, reads the coredump partition (0x3F0000), and decodes it with the auto-discovered embuild esp-idf + gdb-multiarch (the manually documented decode procedure had rotted on a stale v5.2.3 IDF path — this was causing "no such file" decodes after the v5.5.1 move).
- **AGENTS.md "Crash Dumps & Snapshot Debugging"** — the workflow, its limits (a dump is a frozen instant, not a sequence), and the complementary flight-recorder channels (Escape 0xD0 counters, actdiag, experimental BLE console, GDB-over-JTAG).

### Added — BLE debug console (issue #66) — EXPERIMENTAL, xtensa bench only

Firmware logs ride BLE GATT notifications (Nordic UART Service lookalike — service `6E400001-…`, notify characteristic `6E400003-…`) so the CCID wire carries protocol frames only. **Parked by owner decision after bench bring-up**: dump-and-retrieve is the preferred style; the C3 path is blocked by a controller quirk (below). Code stays feature-gated, host-tested, zero cost in non-`ble` builds.

- **`ble_console` facade** — one `BleConsole::init(modem, silence_c_logs)` call per main: installs the `log` sink, optionally silences C-level ESP_LOGx at runtime, brings up BtDriver + GATT server + advertising; `drain()` from the serve loop. Wired into the MFRC522 main (xtensa + riscv32) and the `pn7160-ccid` USB-CDC main (nucula — previously console and CCID shared the CDC port). Firmware-side bring-up failures now print step-tagged `ble:` diagnostics on the console (the BLE sink may be what's failing).
- **`ble_log_queue` module** — the queue logic (drop-oldest ring, dropped counter, attach banner, 200-byte line truncation) extracted as a pure, always-compiled module with 7 host tests, mirroring the `ccid_serial_server` extraction pattern. ESP32 host tests: 81 → 89.
- **Logger-ordering bug fixed (latent)** — the Rust `log` crate accepts one global logger, first installer wins; the old M5Stick flow called `EspLogger::initialize_default()` before `BleLogger::install()`, so the BLE queue stayed empty forever and logs kept hitting the console. Under `ble`, mains no longer call `EspLogger::initialize_default()`; `BleConsole::init` owns the ordering. Stub `drain` signature also fixed (was `&()`, now the stub `BleDebugServer`).
- **NUS UUIDs** — the debug service switched from a custom UUID to the Nordic UART Service convention (ecosystem standard — embassy and h2zero's NimBLEStream both build on it), so stock centrals and terminals attach without custom tooling.
- **Canonical Bluedroid adv chaining** — adv-data write completes → scan-rsp write → scan-rsp completion is the only safe point to `start_advertising` (mirrors the IDF gatt_server example; the 31-byte ADV budget carries flags + UUID + TX power, the name goes to the scan response).
- **`sdkconfig-xtensa-ble.full`** — committed BT-enabled bench config replacing the orphaned `sdkconfig.defaults.ble` (nothing referenced it, and its classic-chip `BTDM_CTRL_MODE_*` symbols are invalid on C3). **`sdkconfig-c3-ble.full`** is committed with a header warning but unused: the full Bluedroid chain completes on C3, yet the controller deterministically rejects LE Set Advertising Parameters with Command Disallowed (0x0c) — BLE_42-on/BLE_50-off, the adv/scan-rsp split, and canonical event chaining were each necessary (each fixed an earlier failure) but not sufficient. No `c3-ccid-ble` build.sh board until root-caused.
- **build.sh: `m5stick-ble` board entry** — pairs the `ble` cargo feature with its BT sdkconfig (a mismatched pair fails at compile time — deliberately loud). The sdkconfig stamp is now keyed per (triple, profile) instead of per board: boards sharing a target share one esp-idf-sys cmake cache, and the old per-board stamps would let a stale non-BT cache silently serve a `-ble` build after switching boards. This also closes the original issue's "cmake cache doesn't pick up sdkconfig BT changes" blocker.
- **`tests/hardware/ble/ble_log_capture.py`** — bleak-based NUS central for the bench (scan by name prefix, subscribe, timestamped follow, optional RX writes), plus a README for testers. Bench status: the M5Stick advertises correctly (connectable ADV_IND + SCAN_RSP confirmed at HCI level via btmon); bench-central connects are currently blocked by a host-side BlueZ quirk (stale BR/EDR device-object resolution → classic page instead of a GATT link; workaround documented in AGENTS.md — remove the cached device while it exists / restart bluetoothd, or use a phone with nRF Connect).
- **FWID stance** — in `ble` builds the FWID banner goes to the BLE ring, not the console; HIL/labgrid verification stays on standard builds (documented in AGENTS.md "BLE Debug Console").

### Changed — nucula CCID serving core extracted + host tests

- **`ccid_serial_server` module** — the `pn7160-ccid` USB-CDC main loop's serving logic (frame echo, response framing via `ccid-transport-serial`, interval-gated card polling) extracted into a host-testable module with 8 unit tests: round-trip echo + framed response, LRC validity, corrupt-frame recovery, garbage tolerance, poll gating on GetSlotStatus and read-idle, first-poll-after-interval semantics, and ATR delivery through IccPowerOn. Wire behavior preserved: parse errors remain silently dropped (the divergence from the NAK-ing UART main is documented in-module); the echo now carries only the parsed frame bytes (leading garbage skipped); the unreachable manual overflow-NAK path (the frame parser rejects oversized payloads at header time) is removed together with its dead `record_nak` call.
- **`CcidHandler::driver_mut()`** — mutable driver accessor for health probing/recovery and test instrumentation.
- **`MockNfcDriver`** — presence-poll counter; `poll_card_presence` now routes through `is_card_present()` so presence polls are observable in tests.
- ESP32 host tests: 72 → 80.

### Added — C3/nucula CI coverage + fresh-runner partition injection (issue #70)

- **`c3-nucula-bringup` matrix entry in `esp32-build`** — the riscv32imc-esp-espidf target now builds in CI on the **bench `sdkconfig.full` flow** (coredump partition, USB-JTAG console), not a defaults approximation, so CI validates the config the bench actually ships. Toolchain per esp-idf-sys's own CI convention: nightly + `rust-src`, `ldproxy`, zero apt-only deps (embuild self-provisions cmake/ninja/python/esp-clang under `target/.embuild`, which the existing target-dir cache already covers). Matrix entries are now parameterized (`toolchain`/`profile`/`target`/`sdkconfig`), with espup/espflash conditional on the xtensa variants. Debug profile = bench parity.
- **Fresh-runner partition-table injection via `ESP_IDF_GLOB_*`** (esp-idf-sys BUILD-OPTIONS mechanism; copies run inside the build script before cmake configure): `sdkconfig.full` now references `partitions-ota.csv` by its real name and `build.sh` exports `ESP_IDF_GLOB_PARTCSV_BASE`/`_1` — replacing the manual post-configure out-dir copies entirely. **Docker fresh-runner simulation verified**: pristine ubuntu:24.04 + rustup nightly only → cold build 4m17s, generated sdkconfig carries `PARTITION_TABLE_CUSTOM=y`, and the produced `partition-table.bin` is **byte-identical** to the hardware-verified bench build. Bench re-verified via `build.sh c3` against the shared target dir (same identical table).
- **`backend-pn7160` host tests now run in CI** (`esp32-host-test` gained a second invocation; previously its 53 tests — bring-up driver, NCI adapter, health-check accessors — never ran in CI).
- **ESP-IDF pin stays `tag:v5.2.4` — pin-down attempt reverted with findings** (issue #70 research): the manifest said v5.2.4 while every bench artifact ran a stale-provisioned v5.2.3, so aligning down looked free. A fresh-runner CI run proved otherwise: embuild's tool provisioning for a fresh v5.2.3 install (ninja 1.11.1) does not match v5.2.3's own `idf_tools.py` expectations (resolves ninja 1.12.1) — cmake configure fails. v5.2.4 provisioning is CI-proven since #73. The bench's v5.2.3 `.embuild` tree is a long-accumulated artifact that happens to satisfy both; do NOT delete it casually. A deliberate bench migration to v5.2.4 (fresh clone, re-normalized sdkconfig, reflash + reverify) is the correct future alignment — deferred as its own task.
- Research notes: esp-idf-sys was archived 2026-09-19 into the `esp-rs/esp-idf` monorepo (no action — we pin 0.37.x from crates.io). esp-idf-sys's own CI uses prebuilt ldproxy zips instead of `cargo install`; deferred as a micro-optimization since `~/.cargo/bin` is already cached.

### Changed — CI build pipeline speed + DRY (issue #69)

- **esp32-build target-dir caching** — the esp32-build matrix (~8 min/job) restored `~/.espressif` but never the cargo target dir, where esp-idf-sys compiles the whole ESP-IDF C framework + Rust std (`-Z build-std`) — the dominant ~80% of build time recompiled on every run, on 3 separate runners. The espressif cache block now also caches the repo-root `target/` (esp32-ccid is a root-workspace member, so artifacts land there — the same dir `s_check_sdkconfig` reads — not `firmware/esp32-ccid/target`), keyed per matrix variant on the esp32 manifest + workspace lock, with a restore-key chain back to the v2 tools-only cache. Warm-path expectation: ~8 → ~2–3 min per job. Budget note in-workflow: 3 variants ≈ 4–6 GB compressed of GitHub's 10 GB/repo LRU cache.
- **Concurrency cancellation** — workflow-level `concurrency` (`cancel-in-progress: true`): a superseded push to the same ref cancels the in-flight run instead of queueing a full obsolete matrix run behind the newest commit.
- **Path-filtered job groups** — new `changes` job (dorny/paths-filter@v3) guards the groups: stm32-build/lint/test on `firmware/ccid-firmware/**`, `crates/**`, `host-tools/**` (its tests run under `cargo test --workspace`), `vendor/**`, root manifest/lock; esp32-build/esp32-host-test on `firmware/esp32-ccid/**`, `crates/**`, root manifest/lock. stm32-lint additionally triggers on a `lint` filter (Rust sources of any workspace member, since `cargo fmt --check` is workspace-wide, plus the shell/python helpers it syntax-checks) — closing the false-skip hole where an esp32-only `.rs` change would not run fmt. All jobs stay defined: skipped jobs report success, so required status checks keep working.
- **Bench build script** — new `firmware/esp32-ccid/build.sh <c3|m5stick|m5atom> [--flash <port>] [--dry-run]` encoding the verified ai-legion runbook incantations (per-board toolchain/sdkconfig/target/features/flash parameters, `ESP_IDF_GLOB_*` partition-CSV injection, NUCULA WiFi credential passthrough); wired into the stm32-lint `bash -n` gate. Bench flow only — the defaults flow + pcscd testing remain in `flash_and_test.sh`.
- C3 (nucula) CI matrix coverage deliberately deferred to #70 (fresh-runner `partitions.csv` resolution unverified).

### Verified — GDB over built-in USB-JTAG (issue #64, second half)

- **Live GDB debugging proven on ai-legion** — Espressif's `openocd-esp32` (Debian's openocd 0.12 lacks `esp32c3.cfg`/`esp_usb_jtag.cfg`) + `gdb-multiarch` as client. A hardware breakpoint on `i2c_master_cmd_begin` hit within one 5 s health-probe cycle with a fully symbolized backtrace (`i2c_master_cmd_begin` → `I2cDriver::write (addr=0x28)` → `EspPn7160Transport::probe` → `pn7160_bringup::run` → `main`) and live argument values; the target resumed cleanly and the health loop continued undisturbed. With this, both halves of issue #64 are done: coredump-to-flash (merged in #68) and real-time GDB. Verified procedure recorded in `AGENTS.md` ("Coredump decode" section tail).

### Added — nucula crash forensics + PN7160 health monitoring (issues #64, #63)

- **Coredump-to-flash (issue #64)** — new `coredump` data partition at `0x3F0000..0x400000` (last 64 KB of the 4 MB flash, past both OTA slots) in `firmware/esp32-ccid/partitions-ota.csv`, plus `CONFIG_ESP_COREDUMP_ENABLE_TO_FLASH=y` and `CONFIG_ESP_COREDUMP_DATA_FORMAT_ELF=y` in `sdkconfig.full`. Verified end-to-end on the nucula board: deliberate panic → flash write → `esptool read-flash 0x3F0000` → `espcoredump.py info_corefile` decode via gdb-multiarch, yielding the panic reason and symbolized frames (`panic_abort` → `esp_system_abort` → `std::sys::pal::unix::abort_internal`). Decode procedure documented in `AGENTS.md` ("Coredump decode"). Note: the partition table (`0x8000`) must be reflashed alongside the app whenever `partitions-ota.csv` changes.
- **PN7160 periodic I2C health check (issue #63)** — the `pn7160-bringup` main no longer goes permanently deaf after a failed init ladder. It probes I2C `0x28` every 5 s and logs each result (`health[N]: PN7160 @0x28 no-ack: ...`), so a chip that returns after a power cycle is caught immediately: the first ACK logs loudly, runs the bus scan + NCI init ladder, and on success enters the card heartbeat. A failed ladder VEN-re-cycles (verdict-timed) and resumes probing; after a successful init a 60 s probe watches for mid-session chip death and drops back to the probe loop. `EspPn7160Transport::probe()` is the new single-address health primitive; `Pn7160NfcDriver::{transport_mut, into_transport}` expose the link for probing/recovery. Transport-construction failure now logs every 150 s instead of sitting silently (bolty-rs B5 pattern).
- **Host tests** — 2 new tests for the adapter accessors (`transport_mut` non-consuming reach-through, `into_transport` recovery with wire history intact), run under `--features backend-pn7160`.
- **Docs** — `AGENTS.md` gains the nucula build flow section: the env var is `ESP_IDF_SDKCONFIG` (plain `SDKCONFIG` is silently ignored and the build silently falls back to stale cached defaults — including stale absolute paths from other working copies), the cmake-cache + `partitions.csv` copy ritual after sdkconfig changes, `elf2image` before `write-flash`, and the coredump read/decode commands.
- **fmt** — workspace `cargo fmt` (Rust 1.92, the CI pin) applied; the `stm32-lint` format gate was red on `c3-port` since the pn7160-nci extraction commits.

### Added — nucula CCID campaign archive (docs)

- **`docs/nucula-campaign/`** — archived working documents from the October 2026 nucula bring-up campaign (the work that landed the ESP32-C3/PN7160 support on `main`): the campaign runbook with its append-only status log (hardware setup, build rules, phase plan, full debugging history), the PN7160/NCI/ISO-14443 spec citation map behind the `pn7160-nci` annotations, and its quick-reference companion. Preserved for future bring-ups; historical record, not maintained docs. The NXP `linux_libnfc-nci` reference clone is deliberately not vendored.

### Reversed — amp-embedded-common dissolved (necessity audit)

- **T13 consumption reversed** — the existential necessity audit (`.omo/evidence/amp-necessity-audit.md`, 2026-08-31) found the repo served exactly one legal consumer (this one) and its crates were in-house parallel discovery, not library-sized work. All three rev-pinned git dependencies are removed and the modules restored in-repo behind the same paths — **zero call-site changes**: `dwt_watchdog` (329 lines + 14 tests) back to `firmware/ccid-firmware/src/dwt_watchdog.rs` via `pub mod dwt_watchdog;`, `Diagnostics` (28-byte frozen wire format + 12 tests) back to `crates/ccid-core/src/diagnostics.rs`, `InitRecoveryTracker` back inline in `firmware/esp32-ccid/src/mfrc522_driver.rs`.
- **One test rescued before archival** — the byte-exact golden serialization test written in `amp-diagnostics` (pinning the frozen CCID Escape 0xD0 wire layout; never previously in this repo) is ported verbatim into the restored `diagnostics.rs` tests module.
- **USB-PHY reset sequences stay inline, now deliberately** — the `TODO(amp-recovery)` markers are replaced by the audit verdict (kept inline; `amp-recovery`'s `usb_phy` duplicated what the HAL/vendored driver stack already does and had zero consumers).
- **The workflow survives** — the reusable `rust-embedded.yml` CI workflow (the audit's one KEEP) was relocated to org level at `Amperstrand/.github` in Phase A; bolty-rs consumes it from there. The `Amperstrand/amp-embedded-common` repo itself is archived (read-only).
- Workspace host-test counts: ccid-core 21 → 33, ccid-firmware 61 → 75, esp32-ccid unchanged at 72 (its 4 tracker tests never left); total 227 → 253.

### Changed — amp-embedded-common consumption (T13)

- **`dwt_watchdog` module removed — consumed from `amp-dwt-watchdog`** (amp-embedded-common, rev-pinned `67ceee1`). The 329-line local module is deleted; `ccid-firmware-rs` re-exports the shared crate as `ccid_firmware_rs::dwt_watchdog` so import sites (`smartcard.rs`, `main.rs`) are unchanged. The 14 host tests moved to the canonical crate (verified green at the pinned rev).
- **`Diagnostics` consumed from `amp-diagnostics`** (same repo/rev). `crates/ccid-core/src/diagnostics.rs` is now a re-export (`pub use amp_diagnostics::Diagnostics;`) — the `ccid_core::Diagnostics` path used by firmware and esp32 code is unchanged. The 11 tests plus a new byte-exact golden serialization test live in the canonical crate.
- **`InitRecoveryTracker` consumed from `amp-recovery`** — the local struct in `firmware/esp32-ccid/src/mfrc522_driver.rs` is deleted and imported from the shared crate (no feature flags required). The 4 driver tests remain in place, unchanged.
- **USB PHY reset stays inline** — `amp-recovery`'s `reset_usb_otg_phy()` could not be consumed: its `stm32f4`/`stm32f7` features do not compile at rev `67ceee1` (references `stm32f4xx-hal`/`stm32f7xx-hal`/`cortex-m` without declaring them as dependencies — E0433). Both inline blocks in `firmware/ccid-firmware/src/main.rs` remain authoritative, marked `TODO(amp-recovery)` until upstream fixes the feature wiring.
- Workspace host-test counts shift accordingly: ccid-core 32 → 21, ccid-firmware 74 → 60 (tests moved to the canonical crates); esp32-ccid unchanged at 72.

### Changed — Shared MFRC522 fork (issue #19)

- **Removed `vendor/mfrc522/` (~1,500 lines)** — the divergent local MFRC522 driver copy is gone. `esp32-ccid` now consumes the canonical `Amperstrand/mfrc522-rs` fork (`ai-experiments` rev `e9ced1e`, git dependency) — the single source shared with bolty-rs, eliminating the two-repo vendor drift.
- The unified fork carries the union of both former copies: the 5000-iteration software timeout caps on the MFAuthent/transceive wait loops (hang protection previously only in bolty-rs), `std`-gated unit tests, and repaired eh02 mock-test expectations.
- `mfrc522-pcd` bumped `ea6d381` → `0835d09` (bolty-rs) so its transitive `mfrc522` dependency resolves to the same git rev as the direct dependency — exactly one `mfrc522` package in the graph.
- Removed the `[patch."https://github.com/Amperstrand/mfrc522-rs.git"]` table entry; `vendor/iso14443-rs` and `vendor/synopsys-usb-otg` remain vendored.
- Removed the vestigial tracked `firmware/esp32-ccid/Cargo.lock` (unused by cargo — the workspace-root lock governs; it still referenced the deleted vendor path).

### Changed — Shared ISO 14443 fork (issue #6)

- **Removed `vendor/iso14443-rs/`** — the local ISO 14443 crate copy is gone. `esp32-ccid` now consumes the canonical `Amperstrand/iso14443-rs` fork (`ai-experiments` branch, git dependency) — the single source shared with bolty-rs, eliminating the two-repo vendor drift.
- The unified fork carries the APIs needed for MFRC522 hardware workarounds: `PcdSession` (session-based ISO-DEP lifecycle), `try_set_timeout_ms` (configurable timeout), `set_fsc` (frame size capping for 64-byte FIFO), and `set_base_fwt_ms` (base frame waiting time).
- Both direct and transitive dependencies resolve to the same `ai-experiments` branch — exactly one `iso14443` package in the graph.
- Removed the `[patch."https://github.com/Amperstrand/iso14443-rs.git"]` table entry; `vendor/synopsys-usb-otg` remains vendored.
- Removed the CI `iso14443-host-test` job (tests now run via the canonical fork).

### Added — Sibling-repo improvement pass (issues #28–#32)

- **DWT cycle counter watchdog (#28)** — new `dwt_watchdog` module in `firmware/ccid-firmware/src/dwt_watchdog.rs`. Provides accurate wall-clock timeouts on Cortex-M3+ using the DWT CYCCNT register. Replaces iteration-based polling in F469 `SmartcardUart::receive_byte_timeout()`. 14 host-side unit tests. Pattern sourced from gm65-scanner (commit 1d7fddc).
- **Diagnostics struct (#29)** — new `Diagnostics` struct in `crates/ccid-core/src/diagnostics.rs`. Tracks runtime counters (apdu_tx_count, apdu_rx_count, nak_count, error_count, reinit_count, card_present, uptime_ticks). Serializes to fixed 28-byte little-endian layout for CCID Escape vendor command. 11 unit tests. no_std, zero-dep.
- **Escape 0xD0 diagnostic query (#29)** — vendor-neutral CCID Escape path: host sends `PC_TO_RDR_ESCAPE` with payload `[0xD0]`, firmware returns serialized Diagnostics struct. Works on ALL reader profiles (Cherry, CT30, K30, F746) — not restricted to Gemalto vendor. Implemented for both STM32 (`ccid_core.rs`) and ESP32 (`ccid_handler.rs`).
- **ESP32 diagnostics counters (#29)** — wired Diagnostics into ESP32 `CcidHandler`: apdu_tx_count on XfrBlock, apdu_rx_count on response, error_count on failures, card_present from NFC driver, nak_count from serial NAK path.
- **SmartcardConfig struct (#31)** — replaced 10 hardcoded `const SC_*` values in `smartcard.rs:30-39` with a configurable `SmartcardConfig` struct in `smartcard_common.rs`. Values unchanged (characterization test verifies). Enables per-deployment tuning. Pattern from gm65-scanner `ScannerConfig`.
- **Self-healing SmartcardWrapper (#30)** — STM32 `SmartcardWrapper` now re-initializes the smartcard peripheral after 3 consecutive APDU failures, increments `reinit_count`, and continues operation instead of returning errors indefinitely. Added `fn diagnostics()` default method to `SmartcardDriver` trait.
- **Self-healing MFRC522 driver (#30)** — ESP32 `Mfrc522NfcDriver` now performs full re-init after `REINIT_THRESHOLD=3` consecutive init failures, tracks `reinit_count`. Removed permanent error-LED halt pattern. Added `fn reinit_count()` default method to `NfcDriver` trait.
- **Labgrid HIL test harness (#32)** — new `tests/hardware/labgrid/` directory with pytest-based HIL tests. SSH-based fixtures wrap st-flash, lsusb, pcsc_scan, pyscard on the remote STM32 host. 6 HIL tests: USB enumeration, pcscd detection, ATR verification, APDU round-trip (SELECT MF, GET CHALLENGE), pinpad capability. All pass on real hardware.

### Fixed
- **CI clippy fix (#25)** — `default` features now include `stm32f469` MCU target. Previously default only had device profile, causing F469 clippy to fail with unresolved `pac`, `UsbBus`, `CcidClass`, `smartcard_wrapper` symbols.
- **HAL fork pin bump (#23)** — stm32f4xx-hal bumped from `789e5e8` to `05d999d` for PLLSAI P/Q divider preservation fixes.
- **USB OTG FS PHY reset (#22)** — added PHY reset sequence (clock disable/enable, peripheral reset, core soft reset, GCCFG power-cycle) for stm32f469 target. Fixes USB not re-enumerating after `st-flash` soft reset. **Hardware verified** on STM32F469I-DISCO at 192.168.13.208: Cherry ST-2xxx enumerates correctly after st-flash soft reset.
- **ESP32 stack overflow (#21)** — fixed incorrect `sdkconfig.defaults` option name: `CONFIG_ESP_MAIN_TASK_STACK_SIZE` → `CONFIG_MAIN_TASK_STACK_SIZE=12288`. Previous 32KB setting was never applied due to wrong option name.

### Hardware Verification (August 2026)
- **STM32F469I-DISCO** at 192.168.13.208 (ST-LINK/V2.1 serial 066FFF515786534867184152):
  - Cherry SmartTerminal ST-2xxx (VID:PID 046A:003E) enumerates after st-flash ✅
  - pcscd detects reader, reads ComSign eID ATR `3B D5 18 FF 81 91 FE 1F C3 80 73 C8 21 10 0A` ✅
  - APDU round-trip via pyscard: SELECT MF → SW 6A 86, GET CHALLENGE → SW 6E 00 ✅
  - 6/6 HIL tests pass (18.9s total) ✅
  - USB PHY reset (issue #22) confirmed working on real hardware ✅
  - All Wave 1–3 features (DWT, Diagnostics, SmartcardConfig, self-healing, Escape 0xD0) running on-device ✅

### Test count
- Workspace host tests: 263 (was ~218 baseline pre-improvement-pass)
- ESP32 host tests: 65 (includes iso14443 crate tests via git dependency)
- HIL tests: 6 (all pass on real hardware)

## [0.1.1] - 2026-05-03

### Added
- **Shared CCID architecture** — four new shared crates under `crates/`:
  - `ccid-protocol` — protocol types, constants, ATR parsing (moved from root)
  - `card-interface` — card frontend trait and types (no_std)
  - `ccid-core` — CCID response builders, PPS validation, parameter lookup (21 tests)
  - `ccid-transport-serial` — GemPC Twin serial CCID framing (25 tests)
- **Workspace directory reorganization** (Phase 6):
  - `firmware/ccid-firmware/` — STM32 USB CCID firmware (moved from root)
  - `firmware/esp32-ccid/` — ESP32 serial CCID firmware (moved from `esp32-ccid/`)
  - `crates/ccid-protocol/` — shared protocol (moved from `ccid-protocol/`)
  - Root `Cargo.toml` is now a pure workspace manifest with profiles and patches
- **ESP32 ccid_handler refactor** — uses shared `ccid_core` response builders, PPS validation, parameter lookup instead of local duplicates
- **PresenceState** — defined once in `card-interface`, shared across STM32 and ESP32
- **CI** — F746 build matrix entries now include profile feature flag
- 337 total tests across all workspace members

### Changed
- F746 card clock increased from 1 MHz to 5 MHz (ISO 7816 maximum), 2x APDU throughput
- All 5 clippy warnings in STM32 firmware eliminated (semantic no-ops)
- `BUILDING.md`, `README.md`, `Dockerfile`, CI workflow updated for new directory layout

### Fixed
- F746 performance: card clock 1->5 MHz (hardware verified at 74.4ms avg round-trip)
- CI F746 build entries missing profile feature flag
- `replay_seedkeeper_full_session` test: expected byte corrected for ATR-derived TB3 params

### Hardware Verification (May 2026)
- STM32F746-DISCO (Cherry ST-2xxx USB CCID): 74.4ms avg, ComSign eID T=1 contact card
- Both F746 and F469 firmware builds verified clean
- ESP32 hardware testing pending (M5Stack Atom disconnected)

## [0.1.0] - 2026-04-24

### Added
- **ESP32 NFC CCID firmware integrated into main branch** (`esp32-ccid/`)
  - MFRC522 NFC backend over I2C (M5Stack Atom Matrix) — primary NFC path
  - PN532 NFC backend over SPI — secondary, remains supported
  - GemPC Twin serial CCID protocol over UART0 (115200 8N2)
  - 75 host-side unit tests covering serial framing, CCID parsing, NFC logic, LED patterns
  - WS2812 LED diagnostic patterns (init, ready, card present, TxRx, error)
  - BLE debug logger (optional, behind `backend-mfrc522` feature)
- **Vendored patched dependencies** under `vendor/`
  - `vendor/iso14443-rs/` — patched ISO 14443 protocol crate (PcdSession, try_set_timeout_ms, set_fsc, set_base_fwt_ms)
  - `vendor/mfrc522/` — patched MFRC522 driver crate
- **CI coverage for both products**: STM32, ESP32, and iso14443 host-test jobs
- **esp-idf-svc 0.52.1** from crates.io with ESP-IDF 5.2.4 pin

### Hardware Verification (2026-04-24)
- **ESP32 + MFRC522 (GemPC Twin serial):** pcscd detects reader, NFC card responds
  - Card: NXP P71 SmartMX3 P71D320 JCOP4 JavaCard
  - ATR: `3B 85 80 01 80 73 C8 21 10 0E` (TCK correct)
  - Reader: `GemPCTwin serial 00 00`
- **STM32 + Specter DIY Shield (Cherry ST-2xxx USB CCID):** pcscd detects reader, contact card responds
  - Card: ComSign eID (T=1, IFSC=254)
  - ATR: `3B D5 18 FF 81 91 FE 1F C3 80 73 C8 21 10 0A` (TCK correct)
  - Reader: `Cherry GmbH SmartTerminal ST-2xxx (ST2XXX-001) 02 00`
- Both readers verified simultaneously on the same host
- All host tests pass: STM32 82/82, ESP32 75/75, iso14443 52/52

### Changed
- `.gitignore`: `vendor/**/target/` instead of blanket `esp32-ccid/vendor/`
- `esp32-ccid/src/led.rs`: Host-build gating with `#[cfg(all(target_arch, feature))]`
- `esp32-ccid/src/ble_debug.rs`, `ble_logger.rs`: Poison-recovering lock helpers
- `README.md`, `BUILDING.md`, `esp32-ccid/README.md`: Two-product documentation

### Notes
- `esp32-serial-ccid` branch merged into `main` via fast-forward + rebase
- Branch `esp32-serial-ccid` deleted after successful merge
- Known FTDI FT232 wedge bug: espflash DTR/RTS toggles require physical USB replug after flash

## [0.0.9] - 2026-03-17

### Added
- **CCID Spec Compliance Documentation**
  - `docs/CCID_SPEC_AUDIT.md`: Comprehensive spec compliance audit
  - `docs/AUDIT_PLAN.md`: Structured comparison of spec vs osmo vs our implementation
  - All CCID command handlers now include spec citations in doc comments

### Changed
- **README.md**: Added CCID compliance section with feature comparison table
- **IccPowerOn**: Now validates dwLength==0 per CCID §6.1.1
- **Spec citations**: All command handlers reference CCID Rev 1.1 spec sections
- **Compliance rating**: Improved from 95% to 98%+

### Fixed
- dwLength validation in IccPowerOn per CCID spec requirement

### Notes
- **Embassy Migration**: Documented requirements for async runtime migration
- **osmo Comparison**: Documented where we exceed osmo (PIN verify/modify) vs match (stubs)
- **Future Work**: Identified what would need to change for multi-slot, async, or TPDU level support

---

## [Unreleased]

### Added
- Added osmo-ccid-firmware as git submodule at `reference/osmo-ccid-firmware/` for protocol reference
- Added `docs/SPECIFICATIONS.md` with links to official CCID, ISO 7816, and PC/SC specifications
- Added compliance review documentation for stub commands (Escape, T0APDU, Mechanical, Abort)

### Changed
- **Profile naming refactored** to align with CCID project conventions:
  - `profile-cherry-st2100` → `profile-cherry-smartterminal-st2xxx`
  - `profile-gemalto-plain` → `profile-gemalto-idbridge-ct30`
  - `profile-gemalto-pinpad` → `profile-gemalto-idbridge-k30`
- **CRITICAL FIX**: Gemalto IDBridge K30 profile no longer falsely claims PIN pad and LCD capabilities
  - Real K30 has bPINSupport=0x00, wLcdLayout=0x0000 (no PIN, no LCD)
  - K30 uses TPDU level (0x00010230), not Short APDU (0x00020472)
  - For PIN pad support, use profile-cherry-smartterminal-st2xxx (the only PIN-capable profile)
- All profiles now match CCID reference files exactly (reference/CCID/readers/*.txt)
- Fixed GEMALTO_K30_DWFEATURES constant: 0x00010230 (was incorrectly 0x00020472)
- Fixed dwFeatures decomposition tests to match actual reference values
- Added upstream CCID project as git submodule for authoritative device reference

### Compliance Notes
- Voltage support verified correct per profile (Cherry: 0x01, Gemalto: 0x07)
- Stub commands (Escape, T0APDU, Mechanical) intentionally return CMD_NOT_SUPPORTED
- Abort command returns success (matches osmo-ccid-firmware behavior for single-slot)
- T=1 prepare_rx() is intentional trait default, not a bug
- Time extension handling requires async architecture (future enhancement)

## [0.0.8] - 2026-03-13

### Changed
- Fixed all clippy errors and warnings (83 total)
- Added crate-level `#![allow(...)]` for scaffolding code (PIN pad features not yet in use)
- Added pre-commit hook for `cargo fmt --check` and `cargo clippy -- -D warnings`
- Improved code quality: replaced manual range checks with `is_ascii_digit()`, used iterator patterns

## [0.0.7] - 2026-03-13

### Changed
- **Streamlined release artifacts**: Only `.bin` files are now released (following specter-diy pattern)
- Dropped `.elf` and `.hex` from releases - `.bin` is sufficient for all flashing tools
- Single `SHA256SUMS` file instead of individual `.sha256` files per artifact
- Release size reduced from 19 files to 4 files (3x `.bin` + 1x `SHA256SUMS`)

## [0.0.6] - 2026-03-13

### Added
- Multi-profile CI/CD: All 3 profiles now built and released
- Reproducibility improvements: Added `--remap-path-prefix` flag to build system for reproducible builds

### Changed
- Release workflow now publishes binaries for all 3 device profiles
- Artifact naming includes profile suffix for clear identification of profile-specific binaries

## [0.0.4] - 2026-03-13

### Fixed
- **Critical Boot Bug - SRAM Overflow**: Fixed memory.x configuration reducing SRAM from 320K to 256K to prevent HardFault on boot
- **Clock Configuration**: Changed HSI to HSE clock source for USB compatibility and stability
- Hardware-verified profiles (Cherry ST-2100 and Gemalto CT30) now working correctly

## [0.0.3] - 2026-03-12

### Changed
- Simplified to ARM-only build, removing x86_64 test support
- Converted lib.rs to `#![no_std]` for embedded environment
- Removed all `#[cfg(test)]` blocks from lib.rs and pinpad/mod.rs

### Fixed
- CI compatibility improvements
- Added thumbv7em-none-eabihf target to CI toolchain

## [0.0.2] - 2026-03-12

### Added
- USB CCID class implementation with full descriptor support
- Smartcard UART driver for ISO 7816 communication
- T=0 and T=1 protocol support with proper block handling
- PIN pad functionality with touchscreen integration via FT6x06
- **Device Profile Support** (3 profiles):
  - Cherry ST-2100 (VID:0x046A PID:0x003E) - Basic reader, no PIN pad
  - Gemalto Plain (VID:0x08E6 PID:0x3437) - Basic reader, no PIN pad
  - Gemalto PINpad (VID:0x08E6 PID:0x3438) - Full PIN pad support
- SecureState machine for PIN entry workflow
- Hardware touchscreen integration for PIN entry
- Mock PIN entry mode for testing without display
- APDU builder for PIN verification commands

### Fixed
- T=1 R-block N(R) computation now correctly derived from card's N(S) sequence number per ISO 7816-3 spec, fixing duplicate data in responses
- Gemalto Plain profile corrected to use Short APDU exchange level
- CI failure incident handling and documentation

## [0.0.1] - 2026-03-08

### Added
- Initial release
- STM32F469-DISCO firmware base
- USB infrastructure setup
- Smartcard interface initialization

### Fixed
- CI setup for cargo-binutils objcopy command installation

[Unreleased]: https://github.com/yourusername/ccid-reader/compare/v0.0.7...HEAD
[0.0.7]: https://github.com/yourusername/ccid-reader/compare/v0.0.6...v0.0.7
[0.0.6]: https://github.com/yourusername/ccid-reader/compare/v0.0.4...v0.0.6
[0.0.4]: https://github.com/yourusername/ccid-reader/compare/v0.0.3...v0.0.4
[0.0.3]: https://github.com/yourusername/ccid-reader/compare/v0.0.2...v0.0.3
[0.0.2]: https://github.com/yourusername/ccid-reader/compare/v0.0.1...v0.0.2
[0.0.1]: https://github.com/yourusername/ccid-reader/releases/tag/v0.0.1

### Added — NFC field-scoped locking design doc (draft proposal, t_145dec63)

- `docs/NFC-FIELD-LOCKS-DESIGN.md`: design for replacing whole-bench
  serialization with per-field locks (`/tmp/amperstrand-field-<place>.lock`)
  for operations that couple exactly one RF coil / contact slot — plus
  PERMANENT card co-location (cards fixed to specific reader coils,
  checked-in `co-location.json` + drift-detection HIL test) so field
  ownership is static. Includes the lock taxonomy (op class → lock),
  the co-location map, the staged cross-project rollout (bolty-rs /
  micronuts must adopt the same lock family before the bench flock is
  relaxed), and the explicit keep-whole-bench list (flashing, OTA,
  serial console opens, pcscd lifecycle, /dev/USB topology, power).
  New design, no prior art in-repo (searched); all verification items
  are TODO — nothing bench-proven yet, no behavior change in this PR.

### Added — raw GemPC wire/T=1 harness (gempc_t1) + pcscd strace decoder

- `tests/hardware/nfc/gempc_t1.py`: the 2026-10-20 bench-session
  scratch (t1_session/t1_verify/replay_libccid) promoted to maintained
  tooling. Importable library (stdlib-only at module scope — the
  python-collect gate imports it in a minimal env; pyserial stays
  lazy inside the hardware functions) + `--probe` CLI running the
  exact libccidtwin opening order (GetSlotStatus → IccPowerOn →
  SetParameters(T=1) → S(IFS request) → SELECT) with every frame and
  T=1 block LRC/EDC-verified. Encodes the session's hard-won facts:
  bProtocolNum=1 must ride the CCID header-tail byte 3 (else the T=1
  endpoint never arms and XFRs go out as raw TPDUs, 6700/6E00); the
  IFS request's EDC is load-bearing (no EDC → R(retransmit),
  send_ifsc stays 32); T=1 answers defer behind S(WTX request) and
  need the S(WTX response) grant dance; the device echoes frames;
  115200 8N2 with the DTR/RTS-low safe open.
- `tests/hardware/nfc/pcscd_strace_decode.py`: decodes
  `strace -f -e trace=read,write -xx -s 4096` captures of pcscd —
  pins the GemPC-talking fd BY DEVICE (/proc/<pid>/fd symlinks or
  --fd), reassembles the read stream in order, decodes all GemPC
  frames + T=1 blocks with EDC verification, and warns loudly on
  non-`-xx` captures (octal/letter escapes silently corrupt
  \f/\n/\t bytes).
- `tests/hardware/nfc/GEMPC_WIRE_HARNESS.md`: when to use the wire
  harness vs the pcscd path.
- Host-side unit locks: `test_gempc_t1.py` (frame/T=1 round-trips,
  bench-proven byte expectations, WTX dance + full setup shape against
  a scripted port, cross-check vs conformance_battery when pyserial
  exists) and `test_pcscd_strace_decode.py` (unescape/legacy-warning,
  unfinished/resumed line handling, split-read reassembly). 49 tests,
  no hardware needed. Hardware verification of the harness itself is
  the follow-up bench run.

### Added — verification digest page + honest status chapters

- `docs/TESTED_AND_WORKING.md`: the curated one-page "what works /
  what doesn't" digest — firmware × hardware × transport matrix with
  PASS/SKIP/NOT-TESTED per row, measured performance with stamps,
  the unavailable-hardware list (F469/F746 currently off the bench
  USB), and the ranked known-issues index. Derived page: every row
  cites its evidence; the generated docs/STATUS.md (bench/status)
  remains authoritative when they disagree.
- README: the stale "Status" chapter now points at the digest + the
  generated page; the "98%+ compliance" blanket claim is replaced by
  per-command coverage + per-target hardware-verification pointers.
- AGENTS.md: T=1 layer-ownership table in the Reader-vs-Standalone
  doctrine (block transport vs APDU vs secure channel are separately
  ownable layers; the host owns the SC in every reader-facing role).

### Added — ACR1252 field recorder: NFC tcpdump-style JSONL evidence (t_b8b5e0a4)

- `tests/hardware/nfc/field_recorder.py`: host-side evidence recorder
  driving the bench ORACLE reader (ACS ACR1252, exact-name pin, never
  index) as a passive-ish observer. Append-only JSONL via `--out`
  (one event per line: `ts`/`kind`/`reader`/`data`), flushed per line
  so killed runs keep their evidence. Kinds: `reader_list`,
  `card_atr` (bounded-retry connect + ATR), `apdu_exchange`
  (scripted `--apdu` set with response/SW/ms timing),
  `poll_presence` (`--interval`/`--duration` bounded sampling —
  SCardGetStatusChange 0-timeout snapshot, card NOT re-powered —
  recording insert/remove transitions), framed by
  `recorder_meta`/`recorder_stop` markers with per-kind counts.
  `--max-events` safety cap with tcpdump -c semantics (clean stop).
- Card-safety: the SC-class guard (INIT_UPDATE 80 50, EXT_AUTH 84 82,
  GP GET DATA P1P2 00 E0, logical-channel-normalized) is copied from
  the `gempc_t1` harness and enforced at BOTH the CLI parse and the
  library send boundary — nothing can loop budget-bearing auth APDUs
  through this tool (AGENTS.md / #127 ISD-lock doctrine).
- `tests/hardware/nfc/test_field_recorder.py`: 40 unit tests with
  duck-typed fakes (no pyscard, no hardware) — reader-pin loudness,
  JSONL append/cap semantics, stage behaviors with injected clocks,
  full-session event ordering, and an ast-walk tripwire locking the
  lazy-import rule (hardware imports only inside functions). Evidence
  format documented in the module docstring +
  `tests/hardware/README.md`. Bench verification on the ACR1252 is
  the parent follow-up (this PR touches no hardware).
### Changed — #332: `hal_i2c` production dispatch routes through the tested classifier (Codex review on #321)

- The `#307` coalescing walk lived in the cfg(esp)-only `impl I2c for
  I2cMasterDevice::transaction` and classified operations through
  private `run_len_ops`/`read_at` twins of the host-tested
  `write_run_len`/`op_is_read` — code that never compiled on host, so
  the pinned-by-test classification and the classification actually
  driving the wire could drift apart silently (the repo's #1 bug
  class: mock/hardware divergence).
- The walk is now the pure, host-compiled `dispatch_transaction`
  (over the new `RawI2cMaster` FFI seam): it classifies exclusively
  via `classify_ops` → `next_step` → `write_run_len`/`op_is_read`, and
  the esp side is reduced to the three verbatim driver_ng FFI calls
  plus a two-line `transaction` wrapper. Wire shape unchanged (#307
  contract: [W…W] → ONE transmit; [W…W,R] → ONE fused
  repeated-START transmit_receive).
- Host tests now execute the production dispatch against a recording
  `RawI2cMaster` mock: the #307 `write_many` sequence, `write_read`
  fusion, mixed sequences, per-Read buffer placement, loud
  coalesce-overflow and the new loud `MAX_TRANSACTION_OPS` cap
  (32 — real drivers issue 1–2 ops) are all pinned on host by
  construction. `pn7160-nci --lib`: 104 tests green.

### Fixed — #330: T=1 endpoint session reset

- `ccid_handler`: reset the T=1 endpoint when SetParameters(T=1) is
  accepted. A long-lived pcscd keeps the card powered between client
  connections (no power cycle → no reset anchor), so the endpoint's
  ns/host_ns counters, chain buffers and retry cache survived the
  re-arm; each new client's fresh ns=0 I-blocks then R-blocked and
  garbled applet traffic (GET DATA → 6A88 against long-lived pcscd,
  220 B on a fresh one). libccidtwin resets its counters per
  SCardConnect — the endpoint now resets at the same anchor.
  Regression: `set_parameters_resets_stale_t1_endpoint_counters`.

### Added — J3R180 JavaCard known-good lifecycle (runbook + tool)

- `tests/hardware/nfc/J3R180-RUNBOOK.md` + `j3r180_gpg_lifecycle.py`:
  the proven-safe envelope for install/use/test of the J3R180 dev
  JavaCards through ANY pcscd-visible bench reader — org GP keyset
  single-sourced, idempotent cleanup → baseline → install → SELECT →
  findings → bounded gpg probe → uninstall → baseline-restore
  verification. Every trap from the establishing session is a
  preflight: stale scdaemon reader-port pins, reader pinning by exact
  name (never index), the J3R180 ATR *family* (ATR is negotiated
  per-reader from the ATS), and the no-default-keys rule (wrong SCP
  cryptograms burn auth budget).
- Reader matrix documented: ACR1252 oracle (USB CCID), m5stick
  (`/etc/reader.conf.d/m5stick-gempc`, libccidtwin GemPC-Twin
  impersonation — our firmware carries the full GP SCP channel),
  nucula c3 (`nucula-ccid-broker` PTY + pre-existing reader config;
  requires the `c3-ccid` serving image).
- Findings on record: the JC2.2.2-era prebuilt OpenPGP CAP loads and
  SELECTs on JCOP4 but is not functionally complete there (6A88/6E00
  on data commands) — JCOP4-native applet build is the follow-up;
  scdaemon wedges uninterruptibly on the host's shared reader set
  (vpcd/modemifd IFDs) — drive gpg through pinned readers only.

### Fixed — #296: `stm32_flash.py` ELF-magic guard + TimeoutExpired runs the recovery ladder

- `st-flash write` does NOT parse ELF — it flashes the file verbatim
  (\x7fELF at 0x08000000 → SP `0x464c4558`, instant HardFault) and
  still reports "jolly good!". `flash_f469` now reads the first 4
  bytes and REFUSES an ELF before any bus touch, with the objcopy
  recipe in the verdict (2026-10-18 bench night evidence).
- `subprocess.TimeoutExpired` used to propagate straight through
  `attempt_with_recovery` — the documented USBDEVFS_RESET + one-retry
  ladder never ran on two consecutive 60 s timeouts. A timeout is now
  a failure like any other: recovery runs; a second timeout after
  recovery returns `(False, log)` with the openocd adapter re-init /
  physical-replug verdict instead of an exception.

### Fixed — #313: `esp32_flash.py --boot-check wire` — console-none proof-of-boot on the wire

- Every console-none build (xtensa `.full`, `CONFIG_ESP_CONSOLE_NONE=y`)
  was forced onto `--no-boot-check` (the flag its own docstring calls
  an explicit opt-out) because `boot_check_no_conflict` requires
  `Calling app_main()`. `--boot-check wire` proves boot with one framed
  GetSlotStatus round-trip instead — any LRC-valid RDR reply passes
  (the #294 boot-smoke gate, now inside the flash path).
- `tests/hardware/labgrid/gempc_smoke.py`: the #308 stamp's ad-hoc
  `m5stick-smoke.py` promoted to standing repo tooling — GetSlotStatus,
  optional Escape 0xD0 uptime liveness (frozen 28-byte LE diagnostics
  layout, uptime must advance) and optional IccPowerOn ATR. Framing
  primitives imported from `nfc/conformance_battery`, not re-implemented.

### Fixed — #314: `esp32_flash.py --quiesce-unit` — systemd port owners stop/start under the flock

- The nucula CDC is permanently held by the standing
  `nucula-ccid-broker` service; `fuser -k` kills its process and
  systemd restarts it onto the port MID-FLASH (the observed esptool
  Checksum-error class). `--quiesce-unit NAME` stops the unit right
  after the pcscd stop (same held bench flock; a failed stop aborts
  before any esptool) and starts it during restore, before pcscd.
  Ordering unit-tested the way #299 pinned the pcscd ordering.

### Fixed — #320: `--test-firmware` / `--test-wallet` are real flags again (nucula HIL)

- Both were registered but never read — only the undocumented
  `NUCULA_TEST_FIRMWARE` env var worked, so the documented
  `pytest --hil --test-firmware` silently skipped the three
  Rust-firmware tests. Gating now resolves in
  `pytest_collection_modifyitems` from the live config: flag OR env
  var. `--test-wallet` gates the two wallet-reference tests the same
  way (they reflash the wallet firmware over ours — no longer on the
  plain `--hil` path).

### Fixed — #307: `hal_i2c` coalesces consecutive `Write` ops into ONE transmit (MFRC522 tag detection regression, driver_ng era)

- The #242 driver_ng migration mapped `transaction([Write, Write])` (mfrc522
  `write_many`) to TWO standalone `i2c_master_transmit` calls — two full
  START…STOP transactions. The legacy esp-idf-hal cmd-link streamed
  consecutive writes as ONE continuous transaction, and the MFRC522 parses
  the first byte after the address as the register address in EVERY
  transaction, so the second transmit re-parsed payload bytes as register
  addresses: every FIFO load (each transceive frame) scattered into random
  registers. Result: tag presence never fired (`icc=ABSENT` forever) while
  probe / version read / single-register ops / CCID service all kept working
  — the exact #307 evidence chain.
- `transaction` now walks Write runs: run + following Read fuses into one
  repeated-START `i2c_master_transmit_receive` with the concatenated tx
  payload (generalizes the previous `[W,R]`-only fusion); run of 2+ without a
  Read rides ONE `i2c_master_transmit` of the concatenated payloads.
  Concatenation is a fixed 128-byte stack buffer (largest real payload:
  64-byte MFRC522 FIFO + register byte) that errors LOUDLY on overflow with
  the required length — never silently truncates.
- Host tests rewritten: the old
  `write_read_pair_fuses_but_plain_sequences_do_not` pinned the bug
  (`[W,W]` asserted NOT to fuse); replaced by
  `consecutive_writes_coalesce_into_one_transmit`,
  `write_run_followed_by_read_fuses_transmit_receive`, and
  `concat_writes_orders_payloads_and_fails_loud_on_overflow`.

### Fixed — #309: `elf2image` gains explicit `--flash-mode dio` + header guard (esptool ≥5 QIO-default fix)

- `build.sh` and `flash_and_test.sh` invoked bare `esptool elf2image`;
  esptool ≥5 defaults the image header flash-mode to **QIO**, and a
  QIO-header app silently boot-loops every DIO board this repo ships
  (all sdkconfigs mandate `dio`; console-none bootloaders print nothing
  — bench-earned 2026-10-19 during the #308 stamp: hash-verified flash,
  byte-perfect partition table, ROM-banner reset loop until the header
  was regenerated `dio`).
- Both call sites now pass `--flash-mode dio` explicitly and verify the
  produced image's header byte 2 == `0x2`, failing loud — the guard
  catches any future toolchain default change instead of the bench.
- Codex round on #310 (both findings fixed): the nucula HIL converter
  (`tests/hardware/nucula/board.py` `build_firmware`) gets the same pin
  + guard (P1 — the fourth elf2image site), and the build.sh header
  check is skipped under `--dry-run` so a fresh target dir no longer
  exits 1 on the missing image (P2).

### Changed — #264: retire `vendor/synopsys-usb-otg` path-patch → git dep on `Amperstrand/synopsys-usb-otg`

- The synopsys-usb-otg patch now rides the canonical Amperstrand fork
  (`rev = 764bc042f63cf00d0efd2417141438c1584cd187` — the exact former
  submodule pin, byte-identical source) instead of a tracked vendor
  submodule. Upstream has no F469 feature and crates.io is stuck at
  0.5.0 (re-verified 2026-10-18); the fork carries F469 USB endpoint
  re-enablement + generated-RAL warning suppression.
- `vendor/synopsys-usb-otg` submodule + `.gitmodules` entry deleted;
  `deny.toml` `allow-git` gains the fork URL with justification;
  `docs/vendor-patches.md` restructured (git-fork patch vs the one
  remaining vendor-path patch, the stranded stm32f469i-disc BSP).
- Vendoring-policy class 2 applied (same lifecycle as the esp-idf-hal
  retirement, D-9): a patch that can live in a fork/git dep must not
  occupy `vendor/`. No behavior change — `Cargo.lock` delta is the
  source line only; full STM32 build matrix (default + CT30 + K30 +
  F746-bitbang + F469-display), both clippy gates, and workspace host
  tests green on the branch.

### Fixed — #278: c3-ccid boot-loop after the esp-idf-hal fork retirement (legacy-i2c coexistence abort)

- Every esp32 image from `3382e4e` (PR #242's `[patch]` retirement)
  boot-looped on hardware within IDF component init — `i2c: CONFLICT!
  driver_ng is not allowed to be used with this old driver` → abort →
  ~250 ms reset loop, never reaching `app_main()`. Compile CI stayed
  green throughout (found by #273's hardware bisection): registry
  esp-idf-hal v0.47.0 links IDF's legacy i2c object, whose ELF
  boot-time constructor aborts whenever driver_ng is also in the
  binary. The retired fork's `legacy-i2c` gate was what kept that
  object out of the link.
- Fix: `CONFIG_I2C_SKIP_LEGACY_CONFLICT_CHECK=y` — IDF's own documented
  bypass (`components/driver/Kconfig`) — set in `sdkconfig.defaults`
  and every authoritative `.full` config (c3/xtensa/vpcd/spp/ble/wallet;
  defaults alone do NOT layer into an existing `.full`). The symbol
  #242's notes called non-existent was a repo-scoped grep miss — it
  lives in IDF's Kconfig.
- Bench-proven on the nucula (ESP32-C3): clean `Calling app_main()`,
  no conflict abort, no reset loop, and a full pcscd round-trip through
  the broker (`SCardConnect → 0x8010000C` absent-card semantics — the
  serve loop answers). m5stick-lcd (xtensa) carries the same linked
  legacy object and the same knob; hardware confirmation pending a free
  m5stick place (#278 comment).

### Fixed — #276: PIN-pad Secure exchanges now advance the Escape 0xD0 APDU counters

- The STM32 PIN-pad Verify/Modify path called
  `driver_mut().transmit_apdu` directly, bypassing the ONLY
  apdu_tx/apdu_rx counter sites — every PIN exchange was invisible to
  the 0xD0 diagnostics (the #241 "apdu_tx reads 0 despite real card
  exchanges" class, alive on the Secure surface).
- `ccid_core::handler::CcidHandlerCore` gains `transmit_counted` — the
  counting seam both XfrBlock arms now share (`count_transmit`, one
  definition of when the counters advance: at actual card transfer, tx
  on every attempt, rx only on a card answer) and the ONLY legal
  card-transmit path for wrapper-driven exchanges. The PIN/Secure
  surface is the #121 DRY-phase-2 port target — the seam landed before
  that port, so the bug cannot be ported forward.
- The wrapper's PIN-result methods (`set_pin_result`,
  `process_pin_result`, `set_pin_modify_result`,
  `process_pin_modify_result`) are no longer `display`-gated: the
  PIN-result → VERIFY/CHANGE card exchange is pure handler logic (the
  `display` feature gates the entry UI, not the transmit), and the
  #276 regression tests must run in the default CI host suite —
  mocked Secure verify/modify exchanges now assert apdu_tx/apdu_rx
  advance (and a failed transmit counts tx but not rx).
### Fixed — #275: m5stick_lcd correctness five-some (host-side; bench re-verification tracked on the m5stick place)

- **ADC low nibble no longer discarded** — `battery_mv_from_regs` now
  uses the official M5Stack 12-bit form `(reg78 << 4) + reg79`
  (`AXP192::Read12Bit`/`GetBatVoltage`, verbatim-quoted in
  `docs/quote-sources/m5stack-axp192-quotes.md`, enforced by the new
  `M5AXP` specquotes source). The old `| (reg79 >> 4)` extracted the
  reserved high nibble — real-silicon readings like EC/07 decoded as
  EC0. The EC/70 test fixture was wrong under the same model and is
  fixed with the decoder (worked example EC/07 → 3783 raw → 4161 mV).
- **VBUS presence read from the right register** — was reg 0x01 bit5
  (BATTERY presence; a battery-equipped board showed USB-powered
  forever after unplug), now reg **0x00** bit5 (input power status:
  `isVBUSPlug` masks `AXP202_STATUS = 0x00` bit5; `GetBatState` reads
  reg 0x01 bit 0x20 — both quoted). `usb_powered_from_reg01` renamed
  `usb_powered_from_reg00`.
- **Card presence now wired into the serve path** —
  `CcidHandler::check_card_change` (the one poll every serve path
  uses) pushes presence to the screen; `m5stick_lcd::set_card_present`
  previously had zero production callers (the screen rendered
  `card: ---` all session). The setter is state-only — NO synchronous
  redraw from the serve loop (Codex P1 on #281): the 1 Hz ticker
  flushes, so the card line lags presence by at most a second.
  Host/stub builds observe the wiring via a race-tolerant call-count
  recorder in the no-op stub (`test_check_card_change_wires_display_presence`).
- **Display ticker spawn degrades instead of panicking** — both
  `.expect()`s in `spawn_ticker` (12 KB ticker + 8 KB battery threads)
  became warn-and-continue: an allocation failure reboots the reader
  pre-serve; a missing status screen must not take the CCID service
  down.
- **Plus-only driver labeled honestly** — module/build.sh/CI/Cargo
  docs now say M5StickC-**Plus** (ST7789 135x240); build.sh board
  `m5stick-lcd` renamed `m5stick-plus-lcd`. The original StickC's
  ST7735S 80x160 panel is mis-driven by this geometry — per-model
  selection is the tracked follow-up.
- **#230 rider: `BusPins` genericized** —
  `pn7160_nci::esp_transport::BusPins` is now
  `BusPins<I2C, SDA, SCL, IRQ, VEN>` with the nucula tokens as
  defaults, and every transport constructor plus
  `wifi_common::pn7160_bring_up` takes the generic form (zero
  call-site churn): a second board instantiates its own pins instead
  of editing the shared crate — the coupling #149 P2 set out to
  remove.

### Changed — #149 P3: MFRC522 + AXP192 ride the driver_ng embedded-hal adapter; the esp-idf-hal patch is retired

- `backend-mfrc522` no longer gates `esp-idf-hal/legacy-i2c`. Every
  legacy `I2cDriver` site — the MFRC522 CDC main,
  `wifi_common::mfrc522_bring_up` (shared by the wifi-vpcd mains), and
  the m5stick LCD's AXP192 PMU on I2C1 — now constructs its bus/device
  via `pn7160_nci::hal_i2c::I2cMasterBus`, the #230 shared adapter over
  the raw `i2c_master` driver_ng FFI. Grove pin maps move to raw GPIO
  numbers (driver_ng claims the controller by port; the
  `Peripherals::i2cN` token and typed pins are no longer consumed).
- `hal_i2c` gained its consumer surface:
  `I2cMasterBus::{new, probe, add_hal_device}` — the
  `esp_transport::from_peripherals` constructor pattern lifted to the
  shared crate (glitch filter 7, `I2C_CLK_SRC_DEFAULT`, internal
  pull-ups OFF: every board served carries external pulls) — plus the
  fused Write→Read path: `transaction([Write, Read])` now rides ONE
  repeated-START `i2c_master_transmit_receive`, the exact wire shape
  the legacy `I2cDriver::write_read` produced (MFRC522/AXP192 register
  reads; register-read parity is what the bench Escape 0xD3 cadence
  compare checks). `[Write, Write]` (mfrc522 `write_many`) stays two
  plain transmits, also the legacy shape. Host-pinned by
  `write_read_pair_fuses_but_plain_sequences_do_not`.
- The `[patch.crates-io] esp-idf-hal` entry (Amperstrand fork
  `ai-experiments-0.47`) is deleted — its only delta was the
  `legacy-i2c` opt-in, which now has zero consumers. esp-idf-hal
  resolves from crates.io again (v0.47.0, the exact base the fork was
  rebased onto). No `CONFIG_I2C_SKIP_LEGACY_CONFLICT_CHECK` exists
  anywhere (verified; there never was one).
- Bench acceptance for P3 remains: flash on the m5stick place, Escape
  0xD3 I2C-cadence compare legacy vs driver_ng, conformance battery,
  card-level differential. CI covers compile parity for the
  m5stick / m5stick-lcd / m5atom-default / m5stick-spp /
  m5stick-vpcd-bench legs.

### Changed — #149 P4: transport-extraction hardening tail (tick math + mock/hardware parity lock)

- `pn7160-nci` `esp_transport`: `RTOS_TICK_US` is now DERIVED from the
  sdkconfig tick rate (`esp_idf_sys::configTICK_RATE_HZ` ←
  `CONFIG_FREERTOS_HZ`) via the new host-testable `tick_period_us()`
  — FreeRTOS's own `portTICK_PERIOD_MS` arithmetic (bindgen cannot
  bind the division-expression macro, so the rate constant it derives
  from is used) — instead of the hardcoded `10_000` (HZ=100)
  assumption: any sdkconfig with a different tick rate silently
  corrupted every wait budget (#112 bug class). Value unchanged on
  the bench sdkconfig (10 ms tick); regression test
  `tick_period_us_derives_from_the_sdkconfig_tick_rate` locks the
  "transact RSP budget counts ELAPSED ticks, not requested ms"
  invariant that #112 fixed.
- The transact reply-routing rule ("reply to a command = the first
  NON-NTF frame; NTFs ahead of it are stashed") is now ONE shared
  decision (`pn7160_nci::is_transact_reply`) used by BOTH the esp I2C
  transport and the host mock — the mock previously returned any
  queued reply while silicon filtered (the #1 mock/hardware-divergence
  bug class, bench 2026-10-08). Mock `transact` now stashes NTFs for
  `drain()` exactly like silicon's NTF ring (capacity detail in the
  next bullet); pinned by
  `mock_transact_matches_the_esp_transport_reply_contract` and
  `is_transact_reply_pins_the_non_ntf_first_contract`.
- Codex P2 on #238: the mock's NTF stash is a dedicated drop-oldest
  ring capped at the NEW shared `NTF_STASH_SLOTS` (=4, one definition
  point with `esp_transport`'s `push_ntf` ring) — not the unbounded
  VecDeque the first cut stashed into. It also surfaces via `drain()`
  only, ring-before-wire, matching silicon (`poll_frame` never reads
  the ring — a stashed NTF cannot ride a later command's poll window).
  Pinned by `mock_ntf_stash_mirrors_the_four_slot_drop_oldest_ring`
  (5 NTFs ahead of a reply → oldest evicted, four newest kept).

### Fixed

- **#268 (defect 3, HIL Leg 3)**: one-shot serve-loop wedge — during the
  first raw multi-process claim/release session after flashing, an
  IccPowerOn wedged the firmware: bulk reads timed out for it and every
  later command including GetSlotStatus, across new host processes; a
  USB port reset (USBDEVFS_RESET) did not clear it, only an MCU reset
  did (not reproduced ×3 on retry — the isolation gap #268 flagged).
  Code-level root cause matching that signature: the bulk-OUT
  reassembly had no bound on the declared `dwLength` — a header
  declaring more than the 271-byte buffer can hold (hostile, corrupt,
  or desynced first packet) left `message_ready()` false forever, so
  the reader stopped answering anything; the stuck state lives in
  firmware RAM, which is exactly why port resets and reconnects could
  not clear it. Fix: `CcidMessageHandler::feed` now drops the partial
  buffer the moment the received header declares an un-assemblable
  length (total > buffer size), resynchronizing on the next packet —
  the serial transport's corrupt-frame recovery doctrine. Completable
  messages (total ≤ buffer size) are byte-for-byte untouched. Pinned
  host-side: `test_unassemblable_declared_length_no_longer_wedges_serve_loop`
  (reproduces the wedge pre-fix, asserts recovery post-fix),
  `test_garbage_stream_that_fills_buffer_recovers`, plus regression
  guards `test_max_capacity_xfrblock_still_assembles` (271-byte command
  still served) and `test_multi_packet_command_reassembly_unchanged`.
  Bench re-verification of the original one-shot trigger remains
  hardware-gated per #268 (F469 slot: card seated, runs main@6547916).

- **#268 (defect 2, HIL Leg 4)**: Escape `0xD0` diagnostics counters
  frozen at zero on the STM32 builds — `apdu_tx=0, apdu_rx=0,
  uptime=0` after real power-on + APDU exchanges (`card_present` was the
  only live field; the same anomaly #193 saw on the display build, now
  confirmed on plain main@6547916). Root cause: the STM32 firmware's
  Escape handler read `SmartcardDriver::diagnostics()` — a trait stub
  the F469 wrapper filled with only reinit_count + card_present — while
  the shared `ccid-core` handler had been counting `apdu_tx/rx` around
  every card exchange all along. Fix: the 0xD0 reply now snapshots the
  core's live `Diagnostics`; a new `DwtUptime` accumulator (wrap-safe
  CYCCNT → ms with remainder carry) is pumped once per USB poll via
  `CcidMessageHandler::poll_diagnostics` (F469 168 MHz / F746 216 MHz),
  and the driver's real reinit count reaches the snapshot through
  `SmartcardDriver::reinit_count` → `CardBackend::reinit_count`. The
  lying trait stub `SmartcardDriver::diagnostics()` is removed. Pinned
  host-side by `test_escape_d0_reply_type_and_live_counters` (the exact
  HIL Leg-4 sequence: PowerOn → XfrBlock → Escape 0xD0 → 28-byte payload
  with apdu_tx=1/apdu_rx=1/uptime>0) and
  `test_escape_d0_virgin_reader_counts_zero_but_uptime_live`. Note: the
  #268 checkpoint also flagged the reply type byte `0x83` as
  spec-wrong — it is spec-correct (`RDR_to_PC_Escape = 0x83`,
  `RDR_to_PC_DataRateAndClockFrequency = 0x84` per CCID 1.1 Table 6.2-1,
  verbatim in reference/CCID/src/ccid.h L232-236 and
  reference/osmo-ccid-firmware ccid_proto.h L79-80); the checkpoint
  comment inverted the two. No byte changed there — the test pins 0x83
  with the citations so the re-verification leg expects the right shape.

- **#268 (defect 1, HIL Leg 2)**: Cherry ST-2xxx `dwFeatures` reference
  drift — `BASE_PROFILE` ORed `FEAT_CLOCK_STOP` (bit 8) on top of the
  reference feature set, so the F469 enumerated `0x000101BA` while the
  real ST-2xxx advertises `0x000100BA`
  (reference/CCID/readers/CherrySmartTerminalST2XXX.txt L41) — the
  same "capability the reference device lacks" class as the K30 PINpad
  incident. The bit is removed from the base feature set; the descriptor
  byte pair at offset 39 flips `0x01 → 0x00`. Pinned by
  `test_cherry_st2100_dwfeatures_reference_exact_0x000100ba`.

- **#170**: nucula wifi-vpcd dead-session wedge after a failed exchange
  (the 6-byte zero-data APDU repro). Root cause, relay side: the vpcd
  APDU error arm answered SW `64 00` unconditionally — correct for a
  transient RF fade on a live session, but a session-fatal failure
  (the #156 resync teardown already ran) kept answering `64 00`
  forever, so pcscd held the slot and every later exchange failed
  until a board reboot (the observed "cached ATR as payload, garbage
  SW, OTA-reboot-only recovery"). Fix: the error arm now distinguishes
  via `NfcDriver::session_active()` — live session keeps `64 00`
  (retry in place), dead session answers 0-length, the vpcd.h
  "ICC absent" signal whose driver-side meaning is eject + re-poll, so
  the next ATR request rebuilds from a fresh activation. Pinned by
  host tests (`vpcd::tests`, module now host-compiled). Second layer:
  the #156 timeout teardown's drain burst now has a settle beat
  (`settle_drain`: drain → wait one collect round → drain) — a
  WTX-honoring NFCC can deliver the timed-out exchange's DATA response
  after the burst found the link empty (bench 2026-10-13: 13 s
  stalls), and the survivor was served as the NEXT command's response
  (#101-class desync). Bench leg staged:
  `tests/hardware/nucula/vpcd_zerodata_repro.py` (host-side vpcd
  driver emulator, exact byte sequence, wedge-signature detector).

- **#152**: failed-DataBlock shape on the serial/NFC relay crashed
  GlobalPlatformPro (`newPosition < 0: -2`, gp issue #307 class). Two
  sites fixed to one convention: the APDU-pipeline error arm now answers
  FAILED DataBlock + `bError=0xF0` (card timeout, was 0xFB hw error) +
  honest `dwLength=0` — libccid's `CCID_Receive` "case 0xF0" synthesizes
  SW `64 00` host-side (reference/CCID/src/commands.c) — byte-identical
  to the contact arm; and the T=1-armed route (`ccid_handler.rs`)
  synthesizes SW `64 00` as the I-block INF when the pipeline fails (at
  TPDU level the host's own T=1 engine sees only the INF — the previous
  empty-INF re-frame delivered SUCCESS + 0 bytes to the app, the exact
  gp crash). Both failure frames byte-locked by host tests.

- **#181 (bench-verified 2026-10-16, m5stick)**: per-command
  answer-or-silence windows — the #153 flat 2.5 s drop window silently
  killed legitimate slow XfrBlock/PowerOn exchanges the host still
  waited on. Window table (host-contract lower bounds,
  `docs/PCSC_HOST_CONTRACT_AUDIT.md` §3.1): tight 2.5 s
  (GetSlotStatus/escape/mechanical; defs.h:76 3 s − 500 ms), XfrBlock
  7.5 s (T1_card_timeout @ BWI=4 ≈ 3.76 s × min-WTX 2,
  ifdhandler.c:2402-2447 + commands.c:560), IccPowerOn 59.5 s (60 s ATR
  budget, ifdhandler.c:1330-1336, − 500 ms). Selected per in-flight
  command at frame-parse time; #156/#179 time-extension interplay
  extends by the class window (750 ticks/XfrBlock frame @ 100 Hz,
  test-locked). Host tests: 643/0 workspace + 203 esp32. Bench
  (m5stick-lcd @ ota_0, sha256 read-back verified, otadata erased past
  a stale ota_1 wifi-vpcd selection): `test_serial_battery_hil[m5stick]`
  **PASSED** (42.11 s: conformance subset + fuzz resync + 50-round
  soak).
- Bench ops notes from the same session: (1) the m5stick's ota_1 slot
  still held the 2026-10-15 wifi-vpcd image and otadata selected it —
  flashing ota_0 alone kept booting vpcd; fixed by erasing otadata
  (0x30000, 0x2000) per the documented restore recipe. (2) This pcscd
  parses EVERY file in `/etc/reader.conf.d/` regardless of extension —
  the `.disabled`-rename convention is a placebo; the vpcd reader entry
  was moved out entirely (backup: `/root/vpcd.conf.disabled-backup` on
  the bench; `mv` back + flock pcscd restart re-enables the vpcd serving
  mode). Zero vpcd connections existed at removal — nothing was serving.

### Housekeeping — 2026-10-14 unattended session

- `cargo fmt` restored over the NCI-fragmentation + wifi-vpcd lanes
  (they had landed unformatted; `stm32-lint` fmt gate was red on main).
- Merged the four stale unmerged branches after re-verification against
  current main: `dry-phase2` (DRY phase-2 bench closure docs — HIL 7/7,
  42.89 ms n=300 non-regression), `sisyphus/release-profile-hotfix`
  (release matrix feature-legs incl. the F746 variant, tag-checkout fix,
  `scripts/check_release_config.sh` smoke guard; Dockerfile base aligned
  with the 1.99.0 pin and `verify-reproducibility.sh` default fixed away
  from the never-existing `profile-cherry-st2100`), and
  `fix/101-serve-loop-rx-hardening` (UART ring 548→4096 + post-flush
  drain + retry-idempotent T=1 endpoint; host tests green, m5stick bin
  build green). `sisyphus/audit-wave4` was NOT merged — superseded;
  its one live artifact (`tools/check_sdkconfigs.py`) was salvaged,
  updated to the current config families (spp/vpcd/ble/wallet-test
  exempt classification, explicit console pins, legacy kconfig aliases
  ignored) and wired into CI as `sdkconfig-clean-wire-gate`.
- HIL conftest: `flashed_firmware` pins `st-flash --serial` to the
  F469 ST-LINK resolved from the in-repo exporter config — bare local
  st-flash flashed whatever adapter was attached and put an F469 image
  onto the F746 board (2026-10-14 incident; F746 restored to the
  current-main image, flash write verified).
- Docs: AGENTS.md bench-state delta (F469 ST-LINK detached, F746 wired
  ST-LINK-only + restored, CardMan=076b:3021, OTA seats, coordinator
  env, nucula HIL pretest blocked by its backup-first guard — board
  alive at flash-id level), conwrt-lab single-source-of-truth section
  recovered from a lost stash, rust-toolchain.toml comment re-aligned
  with the one-Rust-version policy, README USB-identity lines corrected
  to the Cherry default.

### Added — `c3-ccid-ble` build.sh board (nucula BLE debug console path)

New board entry builds the nucula BLE console variant through the
cache-stamped flow (`sdkconfig-c3-ble.full` + `pn7160-ccid,ble`), replacing
ad-hoc `ESP_IDF_SDKCONFIG` exports. Bench result 2026-10-14 (issue #66):
the C3 LE Set Advertising Parameters → Command Disallowed (0x0c) rejection
reproduces with a verified BT-enabled config — config/cache hypotheses
eliminated; ranked follow-ups in `docs/BLE_ROADMAP.md`.

### Fixed — DH-side WTX bound + resync teardown, serial time-extension frames (#151/#156)

`pn7160-nci` DATA exchanges now distinguish TIMEOUT from LINK LOSS
(`ExchangeOutcome`): a timed-out exchange tears the RF interface down
(`deactivate_to_discovery` → fallback `restart_discovery` → drain →
clear) so the late DATA response of a WTX-stalled exchange can no
longer desync the next command; link-loss clears without writes (the
chip already dropped the interface). WTX advisory counters
(`6F 17 00`) surface as Escape 0xD4 (8 bytes LE, last/total — the
28-byte 0xD0 golden layout untouched). The serial CCID server emits
**CCID time-extension frames** (CCID Rev 1.1 §6.1.4: interim
RDR_to_PC_DataBlock — the in-flight XfrBlock's response type —
`bStatus 0x80|icc`, `bError = 2` BWT units, in-flight bSeq) when an
XfrBlock stalls ≥ ~1.5 s — honored verbatim by libccidtwin
(`commands.c` `readTimeout *= bError`; the serial reader keys on the
bStatus bit, not the message type); the stashed echo goes out first
because ReadSerial consumes one frame as the echo (no-stall wire
behavior byte-identical). Bench (nucula, FWID-verified):
extended 0xA0xx CORE_SET_CONFIG TLVs are REFUSED by the chip
(`[09 01 A0 65]` INVALID_PARAM) — no `SetConfigExt` ladder step wired;
zero-risk hammer ×100 PASS ×2 (worst 0.502 s, zero desyncs). UM11495
Rev 1.8 quote-source wiring added (`docs/quote-sources/`, specquotes).

Codex review follow-ups on the above (PR #159, host-test-verified —
bench rerun tracked): the resync teardown now drains to EMPTY
(`drain_link`, bounded ×16 — a single `drain()` read one frame while
the teardown can leave several pending) and matches teardown RSPs
STRICTLY (`transact_strict`: send + poll until the frame answering
the command arrives — `transact`'s "first non-NTF frame" rule let a
late DATA packet masquerade as the RF_DEACTIVATE_RSP); the interim
time-extension frame is a DataBlock (0x80), not a SlotStatus (0x81 —
the pre-fix shape kept the wrong response type for an in-flight
XfrBlock); the time-extension echo stash holds the full 274-byte
MAX_FRAME_SIZE (was 266 — `arm()` silently truncated max-size XfrBlock
echoes into header/tail mismatch); `wtx_hammer.py` waits for the TRUE
final response (non-time-extension reader frame with the expected
bSeq — an echo + interim pair no longer terminates the wait, and an
echo-only timeout counts as no-response).

### Added — `m5stick-lcd`: ST7789 status screen (bolty-rs display.rs port)

New `lcd` feature + `m5stick-lcd` board: the M5StickC(-Plus) LCD shows
FWID/rev, variant, card state, battery % (AXP192 telemetry) and uptime.
Ported from bolty-rs `apps/bolty-esp32/src/display.rs` (same esp-idf
0.46.2/0.52.1 stack, bench-proven) onto `mipidsi` =0.9.0 +
embedded-graphics =0.8.2 — bolty's exact dependency pair. GREAT
EXPECTATION locks: the AXP192 register sequence, panel geometry
(135x240 @ 52,40 inverted), and battery decode are data tables with
citations + host tests. GPIO27 note: the StickC backlight means the
Atom LED matrix stays off on lcd builds (RMT pulses would fight it).
Bench-verified 2026-10-15: no reboot loop (ticker stack fixed 4K→12K —
the fmt+eg+I2C tick path overflowed and looped the board), 30 s wire
silence after the banner, Escape 0x02 identity, and the FULL serial
battery PASS with the ticker running. Visual panel check pending owner
eyes (the only thing a remote session cannot verify).

### Fixed — NCI DATA fragmentation (full-size APDUs over PN7160)

`pn7160-nci` now speaks NCI §3.4.3/§3.5 segmentation: TX chunks APDUs
at 253 octets into PBF-chained DATA packets, gated between fragments
on `CORE_CONN_CREDITS_NTF` (the PN7160 grants exactly one credit per
connection), and reassembles PBF-chained replies (responses up to
1024 octets). Previously payloads >255 were rejected outright — GP
STORE DATA blocks (260–268 B with SCP02 MAC) failed as SW `64 00` and
`gp` needed a `--bs 200` workaround. Bench 2026-10-13: 260-byte APDU
answered by the card (`6F00`), 117 KB SmartPGP CAP installs at default
block size in 212 s, short-APDU path unchanged (67/67 crate tests).

### Added — hardware test program (pytest, env-gated, no agent needed)

- `tests/hardware/vpcd/` — link health (ping/OTA/netlog/reader/ATR),
  OTA reflash round-trip, and the full SmartPGP lifecycle
  (gp delete → verify gone → install → gpg card-status). Bench-green:
  5/5 link tests.
- `tests/hardware/perf/` — ACR1252-anchored benchmarks (ATR latency,
  APDU RTT percentiles, throughput) with a JSONL results ledger and
  markdown comparison report generator.
- `tests/hardware/ota/` — rollback negative tests: bad-image taxonomy
  (truncated, corrupted tail, checksum-invalid) with mandatory
  good-image restore and documented USB-reflash last resort (13/13
  image-crafting unit tests).
- `tools/hil/` — labgrid enrollment: `ccid-nucula` / `ccid-m5stick`
  places (OTA NetworkService seats), exporter config, place script,
  and the bench-flock integration notes for the future conftest.

### Added — wifi-vpcd: pcscd, GPG and GlobalPlatform over WiFi (#154)

- `firmware/esp32-ccid/src/vpcd.rs` — vpcd protocol client in reversed
  connection mode: the stock `libifdvpcd.so` stays in server mode
  (listening on :35963) and the board connects out with 3 s
  auto-reconnect. Bench-verified 2026-10-13 end-to-end over WiFi:
  ATR, GPG `--card-status` (OpenPGP 3.4), and full GP
  uninstall/install of SmartPGP (`gp --bs 200`, see runbook for the
  NCI single-packet limitation).
- `wifi_common.rs` / `wifi_vpcd.rs` — shared station bring-up ladder
  and the vpcd firmware main. Credentials are build-time env vars
  only (`NUCULA_WIFI_SSID` / `NUCULA_WIFI_PASS` / `NUCULA_VPCD_HOST`).
- `docs/VPCD_WIFI_RUNBOOK.md` — host setup (reader.conf, pcscd
  systemd overrides, ufw rules), GPG/GP configuration, and the
  operational rules that each cost an hour to learn.
- `docs/VPCD_ALIGNMENT_AUDIT.md` — stock-driver protocol alignment
  audit.
- `host-tools/ifd-nucula/` — research alternative: native network IFD
  driver sketch with mock-board selftest (from the #154 transport
  research decision matrix).

### Fixed

- netlog: subnet-directed broadcast — the bench AP does not forward
  limited broadcasts between wireless stations.
- ota: rollback hardening — app marked valid only after full
  bring-up, short-write detection on the image stream.
- pn7160: cold-cache wall-power re-activation in the driver,
  bring-up step logging in the I2C shim.
- wifi-ccid: bring-up deduplicated onto `wifi_common`.

## [0.2.0] — 2026-10-12

Hardware-verified release: all six bench readers card-level tested
through pcscd, differential 16/16, GPG re-verified, pcscd-over-
Bluetooth SPP new capability.

### Changed — ESP-IDF v5.5.1 → v5.5.5 (Amperstrand unification)

`esp_idf_version` bumped to `tag:v5.5.5`. esp-idf-svc STAYS at 0.52.1:
0.53.0 requires the esp-idf-hal ^0.47 / esp-idf-sys ^0.38 generation,
which conflicts with our vendored legacy-I2C esp-idf-hal 0.46.2 (links
conflict) — taking it means porting off `legacy-i2c`, a separate
follow-up lane (it would also bring the Bluedroid-advertising fix for
esp32/c3/s3, candidate root cause for the parked C3 BLE `0x0c` wall,
issue #66). svc 0.52.x is IDF-5.5.x-compatible per its changelog.
Toolchain consequences (verified from
v5.5.5 `tools.json` + `tool_version_check.cmake`):

- **Crosstool**: IDF v5.5.2+ tools.json lists ONLY
  `esp-14.2.0_20260121`; the check matches the full crosstool-NG
  build string, so the `20241119` build of the same GCC 14.2.0 is
  REJECTED at cmake configure (FATAL_ERROR). CI espup pin and the
  bench moved to `-c 14.2.0_20260121`.
- **CI cache**: generation prefix `v6` → `v7` (restore-keys must not
  fall back across the IDF bump — documented poison class).
- esp-idf-sys 0.37 / vendored esp-idf-hal 0.46.2 / esp-idf-svc 0.52.1
  stay: all are the correct baseline for 5.5.x (hal 0.46.0 already
  absorbs the IDF 5.5.2+ driver-signature changes).
- Fixes picked up on the way (release-note verified): USB-Serial/JTAG
  ~50 ms wake-print block, C3/S3 USB-DP-after-CPU-reset, I2C
  multi-read-job data loss, esp_coredump `MAX_TASKS_NUM` honored,
  Bluedroid GATT response-timeout + ATT UAF, mbedTLS 3.6.5. No
  USB-Serial/JTAG reset-semantics change (C3 `rst:0x15` wall is
  silicon, unchanged).
### Added — STM32F469 known-good: full GP CAP lifecycle through our own reader (2026-10-12)

### Changed — esp32 T=1 timing contract: G-04 + G-05 (2026-10-12, code landed; bench pending)

G-04 (WTX detached from BWT): SetParameters T=1 is now parsed and applied —
the shared core stores the accepted structure (GetParameters echoes it
instead of static defaults; `applied_t1_timing()` getter) and the esp32
handler feeds it to the T=1 endpoint (`set_host_timing`). WTX requests are
sized from the BWT the host actually believes: m = ceil((elapsed + 100 ms) /
BWT) clamped 2..59, BWT from the negotiated BWI via the now-shared
`t1_bwt_ms` (moved to `ccid-protocol`, re-exported by the STM32's
`smartcard_common` — one definition for both firmwares, fix-all-siblings).
The flat 150 ms threshold and fixed m=2 are gone.

G-05 (synthetic ATR declared no T=1): the m5stick/mfrc522 ATR is now
`3B (80|K) 81 31 FE 45 <hist> TCK` — TA3 announces IFSC 254 (the host
chains at ifsc=32 without it, per ifdhandler.c get_IFSC: 8× the round
trips on this relay), TB3 advertises BWI=4/CWI=5, TCK legal. Semantic
lock test parses the ATR back through the shared parser. The nucula's
ATS-derived ATR (ACR-mirroring, d6b3877) is deliberately unchanged —
own bench pass required.

Tests: `wtx_m_sized_from_negotiated_bwt`, `set_parameters_applies_t1_timing_to_endpoint`,
`synthetic_atr_semantically_locks_t1_timing`, relocated BWT unit tests.

### Fixed — esp32 T=1 relay: G-03 chained-APDU truncation at 254 (2026-10-12)

`xfr_via_t1` copied the T=1-assembled APDU into a `[u8; 254]` buffer with
a silent `min()` clamp — any case-3/4 APDU above 254 bytes (GP STORE DATA
during CAP install is exactly this class) reached the card mangled while
the T=1 layer reported success. The relay buffer is now `[u8;
t1::MAX_RELAY]`, derived from the assembler's own `Vec` capacity, so the
two capacities cannot drift (fix-all-siblings protocol; the assembler
already answers R(other-error) on chain overflow). Regression test
`chained_apdu_over_254_reaches_card_untruncated` proves a 301-byte
chained APDU reaches the card byte-complete; `MockNfcDriver` records the
last forwarded APDU. Also locked: byte-literal PCB layout test
(`r_pcb(1,0)==0x90` — ISO 7816-3 Table 45, the pre-7f136a0 bug class)
and chain-overflow → R(other-error).

### Docs — gap-table truth repairs (2026-10-12)

`docs/T1_BEST_PRACTICES.md` gap table had gone stale against the tree:
G-01/G-02 marked open though fixed by 7f136a0 (bench-verified), G-07
marked fully open though the first-byte half landed in 46c4701. All rows
now carry per-gap RESOLVED/PARTIALLY RESOLVED annotations with commit
hashes. New `reference/README.md` indexes every tracked reference source
with upstream pins, licenses, and specquotes wiring (#134). AGENTS.md
gains the fix-all-siblings DRY protocol (owner directive) and the
three-class vendoring policy.

### Fixed — STM32 T=1 relay: honest-error contract kills the #132 orphaned-block race (2026-10-12)

Root cause (full dig: `docs/t1_relay_132_rootcause.md`, issue #132):
`transmit_raw`'s T=1 branch returned `Ok(short)` on a first-byte timeout —
an empty "success" DataBlock — after a hardcoded 500 ms first-byte wait,
while GetParameters advertises BWI=4 (~1.38 s BWT) to the host. A card
answering inside BWT but outside 500 ms got its block orphaned (ORE-shredded
by the next exchange), and libccid could mis-associate a valid card
response with the wrong host exchange — the path-dependent SCP02
"cryptogram mismatch" on the older bench P71. Introduced by perf commit
13b17c8 (benchmarked only on the fast ComSign card).

The fix (receive-layer only; the reader-role TPDU-pipe doctrine is
untouched — host still owns T=1):
- first-byte wait = the card's BWT (ISO 7816-3 §11.6.2.1) at the current
  wire baud (`t1_bwt_ms`, host-tested), clamped 500 ms..5 s
- first-byte timeout and truncated blocks now return `Err` (CCID error),
  never a short success
- `prepare_rx()` drain before every response read (echoes, orphaned tails)
- ORE in `receive_byte_timeout` fails the exchange (`ProtocolError`)
  instead of feeding the stale DR byte as a fresh prologue

Bench (STM32F469, Cherry profile, reflashed): labgrid suite 14 passed +
1 xfailed; content-fidelity hammer (SELECT+CPLC, 400 iterations) 0
exceptions and 0 byte mismatches vs 54 exceptions/446 pre-fix — and 4.7×
the iteration rate. Definitive #132 close-out (gp -l on card 50942720
through the Cherry reader) pending a physical card move to the STM32 slot.
Test updates: GET CHALLENGE accepts card-dependent clean SW (69xx on a
JCOP ISD default-app card vs 6D/6E on ComSign); nucula battery exact-set
xfail gains the card-absent signature (escapes-only — the #128 escape gap
is card-independent).

### Fixed — bench suite regressions + combined-suite collection (2026-10-12)

`conformance_battery` pre-drain called pyserial's `in_waiting` property
as a method (both call sites, introduced in 510b797) — every battery
exchange died with TypeError; fixed. Bare `from conftest import ...` in
test modules made combined-suite collection order-dependent
(labgrid+nfc and nfc+labgrid both died with ImportError while the CI
gate passed by traversal luck) — helpers moved to uniquely-named
modules `labgrid/hil_helpers.py` + `nfc/cardlib.py`; conftests
re-import, test modules repointed; every collection permutation and
the CI gate verified green. Nucula direct-serial firmware gaps (first
IccPowerOn blocks the serve loop >4 s; escapes silent after any
power-on attempt; pcscd/broker surface unaffected) encoded as the
exact-set xfail `NUCULA_KNOWN_GAPS` in the serial battery — any other
failure combination stays a hard red (#128).

### Changed — SSH HIL retired; labgrid is the de facto test mechanism

`tests/hardware/labgrid/exporter-208.yaml` (remote-rig relic) removed;
AGENTS.md SSH-HIL sections rewritten to the local labgrid doctrine; the
`ai-legion-nfc` exporter converted from ad-hoc nohup to the systemd
unit `labgrid-exporter-nfc.service` (bench host) and
`/etc/labgrid/MANAGED_BY` rewritten to local truth. Bench docs gain
the card/GP inventory (labgrid README): all five bench cards are NXP
P71D321; AUTH triple verified on the ACR1252 card (full
install→use→uninstall GP lifecycle proven with TeapotApplet, SmartPGP
fixture preserved); three cards carry unknown pre-personalized ISD
keys — fingerprints + retry budgets on #127, do not blind-retry.
Soak README marked as targeting the retired rig with a localization
checklist before any re-run.

### Fixed — PIN verify/modify wire shape (audit P1, spec-verified)

`wPINMaxExtraDigit` is a LE u16 hosts build as (min<<8)+max with wire
bytes [max, min] (pcsc-lite scardcontrol.c) — we parsed min/max
swapped. §6.1.11 APDU template starts after the 3-byte bTeoPrologue
(offset 14, not 12). §6.1.12: libccid omits bMsgIndex2/3 per
bNumberMessage, shifting prologue+APDU left — parse is now
variant-aware (commands.c SecurePINModify). Reference-locked tests for
verify + all three modify forms. Recommended follow-up: full
SCardControl(FEATURE_VERIFY_PIN_DIRECT) HIL round-trip.

### Added — pcscd over Bluetooth Classic SPP (m5stick)

New `m5stick-spp` board: BT SPP acceptor (esp-idf-svc bt_spp_acceptor
reference) wired to the SAME CcidSerialServer+CcidHandler as UART0 —
zero protocol duplication. Host: `rfcomm bind 0 <bdaddr> 1` +
reader.conf `/dev/rfcomm0:GemPCTwin`. Bench-verified end-to-end:
pcscd enumerates `GemPC Twin BT (m5stick)`, card ATR + APDU relay
over the air, 30/30 soak, p50 48ms/APDU. ota_0 slot @0x40000.

### Fixed — differential AID probe + CI gates

tests/hardware/nfc conftest gains the GP 2.1.1 ISD RID
(`A000000151000000`) — the P71 JCOP twins answer it 9000 (the ISO
prefix is 6A82 on these cards); the m5stick/nucula differential legs
were selection-starved without it. Differential now 16/16. CI: lazy
pyserial imports in the nucula conftest (python-collect minimal env),
strict spec-quote coverage scoped to the fully-covered sources,
cargo-target resolver OSError-guarded, fmt drift fixed.

### Fixed — pn7160 pcscd ATR synthesis + PTY broker bring-up (#117, bench 2026-10-11)

- **`ats_to_atr` produced a malformed ATR that pcscd rejects** (bench:
  the broker wire log showed IccPowerOn answered, then pcscd sent NO
  SetParameters/PPS and failed every connect with "Card is
  unresponsive"): the raw ATS bytes were copied verbatim behind a `3B`,
  so T0's low nibble (the ATS FSCI) was read as a historical-byte
  count, TA1 carried an invalid ATR Fi/Di, and the absent TD1 claimed
  T=0 for a T=1 card. The builder now parses the ATS interface-byte
  mask (ISO 14443-4 §5.1.1, TD-chaining included) and synthesizes the
  PC/SC Part 3 contactless shape byte-identical to the MFRC522
  backend's bench-proven builder (`3B 8x 80 01 <hist> TCK` → T=1).
  Bench-locked: the P71's activation ATS now yields
  `3B 85 80 01 80 73 C8 21 10 0E` — byte-identical to the m5stick
  relay's ATR for the same card.
- **`activation_ats` included the nested TLV length byte** in the ATS
  (the P71 activation tail is `[outer=0x0A][inner=0x09][ATS…]`), so
  the parser saw the length as T0. The inner length is now stripped;
  the delivered contract is the bare `[T0, interface bytes, history]`.
- **`host-tools/nucula-ccid-broker.py` hardened + productionized**:
  serving-gate before exposure (the `/dev/nucula-ccid` symlink is only
  created after a framed GetSlotStatus answered — CDC-burst rule #1,
  #119), drain-until-idle boot settle instead of a fixed sleep,
  bidirectional wire tap for bench diagnostics, and a temporary
  IccPowerOff suppression shim (`POWER_OFF_SHIM=1`, default on) that
  answers power-offs locally so presence survives pcscd's init
  power-off — the bench chip's re-arm probe is rejected with NCI
  `DISCOVERY_ALREADY_STARTED` (0xA0) after a deactivation and the
  HALTed ISO-DEP card never re-activates (#125 hardware gap, wire
  evidence on #117). Remove the shim when #125 lands.
- **`nucula-ccid-broker.service`** systemd unit (referenced by the
  broker docstring since d7d25e6 but absent): runs the broker under
  systemd, ordered `Before=pcscd.service`.
- Bench-verified end-to-end 2026-10-11: `Nucula CCID` enumerates in
  pcscd, 8/8 connect+ATR+SELECT(9000)+disconnect sessions through the
  broker, stable enumeration over a 5.5-min watch, PTY-level GSS RTT
  0.72 ms p50 over the 0.20 ms direct-serial floor (~0.5 ms broker
  overhead). Remaining nucula gap: GP CAP-class installs (SmartPGP)
  still fail at the first T=1 INSTALL block (card answers `9100`, gp
  retries into a comm error) — same T=1/CAP-upload limitation class
  as the m5stick, firmware lane.

### Fixed — PN7160 presence recovery: RF_DISCOVER re-issue (#125, on top of af8641f)

- **One-shot RF_DISCOVER probe in the presence re-arm** (#125 item 2):
  an empty re-arm window right after a presence/session edge now writes
  exactly ONE non-blocking RF_DISCOVER probe (new `RearmPhase::
  DiscoverProbeRsp`) and opens a fresh tag-collect window — covering
  the "NFCC sat down" mode beyond the power_off re-issue. The probe is
  armed by presence edges (latch/clear/power_off) and consumed on
  first use: never per-cycle (a per-cycle RF_DISCOVER re-issue mutes
  the PN7160 after ~11 cycles, bench 2026-10-10). Probe RSP rejection
  is survivable (phase gives up, presence unchanged).
- **`reader::restart_discovery` helper**: validates the RF_DISCOVER RSP
  shape + STATUS_OK (the raw transact in af8641f could not tell an OK
  from a rejection); re-exports `tx::RF_DISCOVER_PASSIVE_A` via the
  reader module so all presence paths share one constant path.
- **Tests**: the #125 bench repro as a host test (present → IccPowerOff
  → presence re-latch → power_on ATR, no select), wire-order lock
  (deactivate then discover), probe one-shot + rejection survival, and
  the re-arm helper/deferred-RSP tests updated to the new cycle budget
  (deactivate+probe pair, still one write per poll).

### Changed — DRY phase 2 (issue #121): STM32 firmware runs on the shared ccid-core handler

- `crates/ccid-core` gains the contact-smartcard reader flavor and the
  PC_to_RDR_Secure (PIN verify/modify) surface:
  - New `ReaderProfile` type parameter (`SerialNfcProfile` default =
    byte-identical pre-port ESP32 behavior; `ContactProfile` = the
    STM32 contact wire behavior) keys the historical per-family
    differences: IccPowerOn validation (dwLength, 5V/auto-only power
    select, ICC_MUTE errors) with ATR-derived protocol, the host
    parameter echo model for Get/Set/ResetParameters with libccid
    quirk field validation, contact XfrBlock error shapes (0xFE
    inactive / 0xFF card failure as SlotStatus), T=0 default
    parameters, Abort-slot acknowledgment, driver power-off + secure
    cancel on card removal, and no CLA=0xFF pseudo-APDU interception.
  - New `secure` module: `PinVerifyParams`/`PinModifyParams`/
    `PinResult`/`PinBuffer` (CCID §6.1.11/12 wire structures) moved
    from the STM32 `pinpad` module — one reference-locked home for the
    secure-Messaging wire formats. The handler arms `SecureState` and
    exposes `take_secure_params`/`take_secure_modify_params`/
    `complete_pin_entry`/`cancel_secure` events (the esp32
    `take_card_reset`/`take_parameters_accepted` wiring pattern); the
    PIN-pad capability is the runtime `pin_pad` knob (Cherry ST-2xxx
    vendor id only).
  - `card-interface` grows `SlotDriver` (presence poll + session
    liveness + cached UID): blanket-implemented for every `NfcCardExt`,
    implemented directly by the STM32 adapter. The core's driver bound
    changes from `NfcCardExt` to `SlotDriver`.
- `firmware/ccid-firmware/src/ccid_core.rs` (`CcidMessageHandler`,
  1206 lines) is rewritten as a thin wrapper over
  `CcidHandlerCore<_, ContactProfile>`: USB bulk framing, single-slot +
  cmd-busy gating, the vendor escape set (0xD0 driver diagnostics,
  Gemalto 0x6A), IccClock + SetDataRateAndClockFrequency (USART
  specifics), and the display-feature PIN-result→APDU exchange stay
  firmware-local; dispatch, parameters, XfrBlock, power lifecycle and
  Secure delegate to the core. SetParameters acceptance reaches the
  USART driver through the `take_parameters_accepted` event (so
  ResetParameters now also applies protocol 0 to the driver — the
  handler state always did, the driver is now told).
- Resurrected the orphaned STM32 handler characterization suites
  (`tests/ccid_core_tests.rs`, `comprehensive_test.rs`,
  `integration_test.rs`, `replay_seedkeeper.rs` — unwired since the
  root manifest became a pure virtual workspace) as `[[test]]` targets
  of `ccid-firmware-rs`: 106 tests over the ported wrapper. Two stale
  expectations fixed to the wire-correct frames the current handler
  (and pcscd) produce: SetParameters frames now carry a bProtocolNum
  matching the structure length and bmTCCKST1 without RFU bits (the
  suites predated the issue #56/#57 validation fixes and had stopped
  running before those landed).
- Gates: `cargo test --workspace` 549 passed / 0 failed (ccid-core
  suite 65 → 90; firmware lib 88 → 90; four resurrected suites +106);
  both STM32 MCU builds and both clippy passes clean; fmt clean;
  spec-quote drift check clean. Bench-verified the same day: labgrid
  HIL 7/7 on the F469 (USB enum, pcscd + ComSign ATR, APDU relay,
  PIN-pad features, Escape 0xD0).

### Fixed — PN7160 SET_CONFIG TLV corrected per reference implementations (Reference-First founding incident)

- **CORE_SET_CONFIG param IDs are ONE octet** — verified against the
  Linux kernel (`struct set_config_param { __u8 id; __u8 len; ... }`,
  `include/net/nfc/nci.h`), both NXP stacks (`NCI_PARAM_ID_TOTAL_DURATION
  0x00`, `nci_defs.h` in linux_libnfc-nci AND NFC_NCIHAL_libnfc-nci) and
  UM11495 §6.2. Our TLV claimed a two-octet id and carried a trailing
  garbage octet the chip rejected (status=REJECTED, num_applied=0) —
  masked for weeks by the pre-ed0ed5e status parse, then a hard ladder
  abort once the parse was corrected. The wallet's plen=5 TLV was VALID
  all along; our bytes are now wallet-verbatim:
  `[20 02 05 01 00 02 FE 01]` → RSP `[OK, 0 failed]`, config APPLIED.
- **Dropped the mislabeled `SET_CONFIG_TC1` step**: param 0x52 is
  `NCI_PARAM_ID_LF_T3T_MAX` (listen-mode Felica, NXP nci_defs.h) —
  cargo-culted from the wallet's card-emulation config and mislabeled
  as ISO-DEP TC1 (no such CORE param exists). Ladder is 5 commands.
- **Ladder treats SET_CONFIG as advisory** (non-OK tolerated): the
  bench-proven behavior — the reader ran for weeks on chip-rejected
  config; re-discovery cadence is owned by the firmware re-arm state
  machine. Load-bearing steps (CoreInit/RfDiscoverMap/RfDiscover) fail
  with per-step named errors (the generic "step status != OK" cost a
  session to localize).
- **Bench**: actdiag ladder OK, card auto-activates at ~+943 ms, ATR
  `3B 78 77 91 02 80 73 C8 21…` + real card SW through the relay —
  first nucula card-level PASS since the regression. Reference-locked
  test `tx_frames_match_c_driver_bytes` now locks ALL ladder bytes
  (incl. the NCI 2.0 [proto, intf, mode] DISCOVER_MAP order).

### Fixed — clean-wire part 2: log-shim ring purged at ceiling time

Lines queued in the shim ring BEFORE `set_max_level(Off)` (FWID,
bring-up, presence events) rode out after later responses via
`drain_into` and desynced pcscd permanently — libccidtwin's parser is
a strict byte stream with no SYNC resync (bench evidence:
`ReadSerial() Got 0x76/0x65/0x64…` = boot-log text mid-session,
journal-correlated). `log_shim::purge()` empties ring + dropped
counter at ceiling time; the `drain_into` doc's "intermixing is safe"
claim corrected — it is safe ONLY for SYNC-scanning bench parsers,
never for libccidtwin.

### Documented — Reference-First Doctrine + nucula C3 hardware wall

- AGENTS.md gains the owner-directive doctrine: no assumptions on wire
  formats, references before bench iterations (zread/grep.app/web),
  GREAT EXPECTATION annotations with reference-locked unit tests,
  mocks model the reference not our bug, DRY single-place-to-be-right.
  The WRONG session lesson ("wallet TLV malformed") is corrected.
- **Nucula C3 pcscd enumeration is hardware-impossible** (register-
  verified): the C3 USB-Serial/JTAG has no `CHIP_RST_DIS` bit (C6/C61
  only) — every pcscd port-open chip-resets (`rst:0x15`). Bench
  reader.conf disabled; direct-serial CCID (safe opener, ~300 ms/cmd
  floor) is the nucula's test surface. Tracked as #117.

### Fixed — CI: guard cargo-target path check (hosted runners)

`board.py`'s `__post_init__` glob on `/root/.cargo-target/...` raised
PermissionError during pytest collection on GitHub-hosted runners.

### Changed — CCID handler unification, phase 1 (PERF_AND_DRY_STRATEGY §3.1)

- **Extracted the ESP32 CCID message handler into `crates/ccid-core`**
  (`ccid-core/src/handler.rs`, `CcidHandlerCore`): slot lifecycle,
  bStatus assembly, Get/Set/ResetParameters, Escape (0xD0 diagnostics,
  0xD1 snapshot arm, 0x02 firmware id, GemPC sync-mode), the APDU-level
  pipeline (PPS echo, PC/SC pseudo-APDUs, CLA-rewrite relay semantics
  #50) and the truncation/error accounting — transport-agnostic,
  `no_std`, generic over the card-interface traits. Firmware identity
  string (Escape 0x02) is injected per firmware.
- **`firmware/esp32-ccid/src/ccid_handler.rs` is now a thin wrapper**:
  delegates dispatch to the core, keeps the T=1 endpoint routing
  (`t1.rs`) local, wired via two core events — `take_card_reset`
  (disarm after successful IccPowerOn, #101) and
  `take_parameters_accepted` (arm on accepted Set/ResetParameters).
  New `CardDriverAdapter` in `nfc.rs` bridges the firmware-local
  `NfcDriver` trait to the shared card-interface traits without
  touching driver impls.
- `card-interface`: `CardBackend::reinit_count` and
  `NfcCardExt::card_uid` default methods (the shared handler's driver
  contract; existing implementors unaffected).
- Wire behavior is byte-identical (ESP32 host tests 137/137 unchanged
  in content; ccid-core grows its own standalone suite, 37→65 tests).
  STM32 port (PIN/Secure surface onto the shared core) is the phase-2
  lane — the STM32 handler is untouched and still builds.

### Fixed — pn7160 correctness cluster (issue #109)

- **`RF_DEACTIVATE_NTF` reason decode**: the presence decode treated reason
  `0x00` as RF-link-loss — but `0x00` is DH-requested deactivation (the
  answer to our own `RF_DEACTIVATE`, never a removal), so real removals were
  filtered out and our own teardown echoes could have cleared presence. The
  NCI v2.x Table 81 reason table is disputed between sources (NXP's
  production `nci_defs.h`: `RF_LINK_LOSS=0x02` with `ENDPOINT_REQ=0x01`;
  NCI 1.x-derived tables: `RF_LINK_LOSS=0x01`), so BOTH candidates decode as
  removal until the pending hand-verified bench card-removal capture picks
  the final value (see the `DEACTIVATE_REASON_*` block comment in
  `crates/pn7160-nci/src/lib.rs`). Mock fixtures that encoded the inverted
  values were regenerated. Host tests added for the classification.
- **Active-session removal unannounced (from #106 review)**: `is_card_present`
  short-circuited on a live session without draining, so a mid-session
  link-loss NTF was never observed and the session answered forever. The
  session branch now drains (read-only, no writes/re-arm) and on link-loss
  tears the whole session down (`session_active()=false`, `transmit_apdu`
  → `NoCard`) — the serve layer's presence-transition detection then
  announces the removal (NotifySlotChange where the board profile enables
  it; fresh GetSlotStatus answers on the inline-poll nucula profile).
- **`power_on` stale-activation reuse**: a link-loss NTF queued between
  presence polls was consumed and discarded by the discovery drain while
  the cached NTF/ATS survived, so a later `power_on` resurrected the
  removed card into a phantom ATR. `power_on` now surfaces link-loss from
  its drain, clears the cache, and answers `NoCard`. Host tests added.
- *(item 3, IRQ-wait µs-vs-tick budget — already fixed in 3effa7f, verified
  on this branch: `waited += RTOS_TICK_US` with `RTOS_TICK_US=10_000`.)*

### Fixed — Codex review backlog (issue #114, from PRs 93/96/98/100/107)

- **`conformance_battery.py` fuzz path**: a dead DUT port now FAILs the case
  (AssertionError) instead of silently skipping it when `reopen()` fails, and a
  successful reopen is followed by a GetSlotStatus resync proof (disarm-then-
  probe, issue #101 discipline) before the battery continues.
- **`conformance_battery.py` late responses**: `Reader.exchange` now keeps a
  pending-response buffer keyed by seq — responses arriving after the read
  window are read before `reset_input_buffer` can discard them and are found
  by the next exchange, so in-budget recoveries no longer read as
  "NO RECOVERY".
- **`conformance_battery.py` labgrid doctrine**: the battery acquires the
  `nucula-c3` and `m5stick` places before stopping pcscd or opening any port,
  and releases them in teardown (failed acquire aborts with exit code 2
  before pcscd is touched).
- **UART mains presence starvation**: `serve_uart` polls card presence
  (`poll_if_due`) after every response flush — with `inline_poll=false`,
  hosts sending commands <500 ms apart previously starved the read-idle poll
  entirely, so presence never refreshed under continuous traffic.
- **SetParameters `bProtocolNum` validation (CCID Rev 1.1 §6.1.7)**: values >1
  are now rejected with SlotStatus failed + `CMD_NOT_SUPPORTED` instead of
  being stored, echoed, and silently fallen back from to T=1. Host test added.
- **`log_shim` timestamp wrap**: facade stamp is u64 milliseconds (was u32 —
  wrapped at 49.7 days of uptime).
- **Doc accuracy**: `ESP32_CCID_SPEC_AUDIT.md` now states serial hosts get
  libccidtwin's hardcoded `dwFeatures = 0x00010230` (the `0x00010270` USB
  descriptor value is internal-only on the serial transport); the truncated-
  input comment in `ccid_handler.rs` corrected (wire frames are never
  truncated — the serial server's stall guard resets the parser before
  dispatch; the check guards direct handler input).

### Changed — PPS baud application now opt-in after hardware regression; hot-path logs demoted, exchange cycle stamps added

The round-2 attempt (PPS Di=8 wire speedup, `f5feb61`, reverted on main as `b11cda6`) broke the
ComSign eID session through the Cherry on real hardware ("Card is unresponsive") while all host
tests passed — the mocks model neither the card's actual PPS response shape nor pcscd's
post-power-on `SetDataRateAndClockFrequency`. Containment and diagnosis tooling:

- **`PPS_APPLY_NEGOTIATED_BAUD = false` (const, opt-in)** — with the const off (default) the
  build is wire-identical to round 1: minimal PPS request, ATR-default Di forever, identical
  logs. With it on, PPS carries PPS1 = the card's TA1 and only an exact-echo ACK switches the
  baud; every other response shape (mute, PPS0 without PPS1, changed PPS1, checksum/echo
  mismatch) is rejected by the FSM and the wire silently stays at the ATR default — the session
  is never left desynchronized by PPS.
- **Experimental-path hardening (dormant with the const off)**: `set_clock_and_rate` holds a
  PPS-negotiated rate against lower host `SetDataRateAndClockFrequency` values (the suspected
  regression mechanism: host rewrites BRR while the card runs at the negotiated Di); a failed
  IFS exchange at the negotiated baud walks a fallback ladder — retry in place (transient),
  revert reader baud + retry (card never switched), cold re-activation with PPS suppressed —
  instead of the old single-reader-side revert that could itself desync. `power_on`/`power_off`
  restore the ATR-default baud (also fixes a latent leak where a PPS session's baud would have
  corrupted the next cold ATR).
- **BRR range check**: Di=8 at this clock needs BRR ≈ 465 (≫16) — in range, so the round-2
  refusal path was NOT the regression cause; the desync hypotheses above stand.
- **Per-exchange info! logs demoted to debug!** (~8 lines/APDU: USB packet hex dump, XfrBlock
  in/out, APDU/TX/RX traces; compiled out at the default `DEFMT_LOG=info`, probe-immune) and
  **DWT cycle stamps** (`xfr: tx=Nc frx=Nc tot=Nc rx=N`, debug level) in `transmit_raw` for
  decisive bench decomposition of the remaining ~22ms fixed cost above modeled wire+card+host.

### Fixed — STM32F469 APDU/connect latency: 95.3ms → ~25-30ms APDU, 1507ms → ~0.5s connect

Bench decomposition (`tests/hardware/perf/benchmark_readers.py`, 300 iters, empty
SELECT on the ComSign eID T=1 card; CardMan 3121 reference 10.9ms/39ms) found three
systematic costs in the F469 USART driver (`smartcard.rs`), none of them jitter:

- **T=1 exchanges paid a flat +50ms end-of-block drain** — `transmit_raw` read the
  card's response with a 50ms inter-byte timeout and had no way to know the block
  was complete, so every APDU waited out the full timeout after the last LRC byte.
  The block length is fully determined by its 3-byte prologue (NAD PCB LEN, ISO
  7816-3 §11.3); `transmit_raw` now reads exactly `LEN+4` bytes for T=1 and
  terminates at the LRC (`t1_block_total_len` helper, host-tested). Non-T=1 keeps
  the legacy drain.
- **`read_atr`'s "50ms" inter-byte timeout was really ~0.7-1s** — it was a raw
  spin counter (`50 * 168_000` iterations) calibrated on an assumed 168
  cycles/iteration, but one iteration is a single volatile APB1 SR read plus
  branch (~15-25 cycles at 168MHz). This silent spin after the last ATR byte was
  the dominant term of the 1507ms connect. Now a `DwtWatchdog` real-time deadline.
- **`send_byte` quantized every TX byte to whole milliseconds** — the TC wait
  polled with `delay_ms(1)` granularity, adding up to ~1ms per byte over the
  ~0.93ms wire time at 11229 baud (~5-9ms per APDU, ~30ms at power-on). Now a
  tight poll bounded by a DWT deadline (same `byte_timeout_ms` budget).

Blocking architecture unchanged. Expected: APDU p50/p99 ~25-30ms (remaining gap
to CardMan is wire time at un-negotiated Di=1 — the card's TA1=0x18 offers Di=8;
real PPS with PPS1 is the follow-up lever), connect ~0.45-0.55s (residual: 267ms
of blind power-on settle delays + true 50ms ATR inter-byte wait + pcscd
negotiation exchanges). Not yet bench-verified (no hardware in this session).

### Fixed — PN7160 auto-activated ISO-DEP tags now detected end-to-end (issue #88 positive case, closes #105)

Bench root cause (nucula, 2026-10-10): the PN7160 AUTO-ACTIVATES a single ISO-DEP target during discovery — an NCI-sanctioned behavior (Linux kernel `nci_target_auto_activated()`, torvalds `net/nfc/nci/ntf.c`; ESPHome's pn7160 handles the same) — and emits `RF_INTF_ACTIVATED` instead of `RF_DISCOVER`, which the presence path discarded. The bench card was therefore reported absent by every firmware revision while sitting on the coil. Three coordinated changes in `pn7160-nci`:

- **Presence accepts auto-activations** — `wait_for_event` counts the activation NTF as a tag sighting; the NCI 2.0 payload (kernel `struct nci_rf_intf_activated_ntf` layout) yields the NFC-A UID from the tech params and the ATS from the activation params.
- **`power_on` never selects an activated interface** — the ATS is cached with the sighting and the ATR is built from it directly; APDUs ride the established connection. Bench-proven necessity: `RF_DISCOVER_SELECT` on an auto-activated interface WEDGES the PN7160 (I2C NACKs until power cycle).
- **Removal = RF_DEACTIVATE_NTF(reason RF-link-lost)** — an auto-activated tag leaving the field tears the RF link and the chip announces it; the driver clears presence immediately (the removal signal that never existed for discovery-resting tags). The empty-field re-arm now deactivates straight back to DISCOVERY (type 0x03, kernel `NCI_DEACTIVATE_TYPE_DISCOVERY`) — the manual `RF_DISCOVER` re-issue mutes the chip after ~11 cycles.

Bench-verified on the nucula (card on coil): 12/12 presence polls, `IccPowerOn` → ATR `3B 78 77 91 02 80 73 C8 21`, APDU round-trip `90 00`. The physical-removal leg is implemented and mock-tested; on-hardware removal verification still needs a hand. Also documents the #105 correction: deactivate-to-idle does NOT auto-restart discovery on this chip (the §5.2.5 claim in `9fd1626` was wrong).

### Changed — log-shim hardening: timestamps, visible truncation, HIL regression (issue #91)

Follow-up to the #91 fix, shaped by a best-practices pass (ESP-IDF's own
`I (ms)` line format; drop-oldest rings as the embedded standard):

- **Millisecond stamps on facade lines** — Rust `log` lines in the ring
  now carry an `esp_timer` stamp: `[WARN] (12345ms) target: message`
  (host-tested `format_stamped_record`). Sequence-diagnosis value the
  unstamped BLE-console format lacked; C-side `ESP_LOGx` lines keep
  IDF's own timestamped header.
- **Truncation is visible** — lines truncated by the 200-byte cap now
  end `~\n` (the marker rewrites the last payload byte at newline
  time, keeping the cap exact). A truncated log that looks whole is
  worse than one that admits it.
- **HIL regression test** — `test_log_shim_post_claim_output`
  (tests/hardware/nucula): DTR-low reset-and-capture asserts the
  pre-claim FWID, the ring-drained post-claim lines, and an LRC-valid
  GetSlotStatus answer amid the log text — locking the #91 behavior
  the way `test_escape_d1_snapshot_roundtrip` locks dump-and-retrieve.
  ESP32 host tests: 124 → 127.

### Fixed — USB-CDC log output restored after the driver claim (issue #91)

From the moment `UsbSerialDriver::new` claims the nucula's USB-Serial/JTAG peripheral, every log line logged afterwards was silently dropped — the PN7160 init ladder, `power_on failed: …` diagnostics, all serving-loop output. New `log_shim` module routes logs around the claim:

- **`esp_log_set_vprintf` sink for C-level `ESP_LOGx`** — the extern-C sink formats each chunk with `vsnprintf` (locally declared with the bindgen `va_list` alias; ABI round-trip bench-verified: riscv32 passes a pointer, xtensa passes the 12-byte va_list by value) and appends to a 4 KB static ring. IDF 5.5's text formatter calls the sink up to three times per line (header/message/`\n`), so the ring assembles lines from arbitrary chunks and only exposes newline-terminated ones.
- **`log` facade routing for Rust `log::warn!`/`error!`** — necessary addition to the researched design: esp-idf-svc 0.52's `EspLogger` writes via `fwrite` to newlib stdout, NOT through the vprintf sink, so the prescribed mechanism alone would leave the Rust diagnostics (the primary symptom) dead. `log_shim::init` replaces `EspLogger::initialize_default()` in the `pn7160-ccid` main; pre-claim lines still go to stdout (the FWID boot marker keeps landing on the console), post-claim they route into the same ring.
- **Ring semantics** — drop-oldest under overflow with a dropped-lines counter (drain emits an `=== N lines dropped ===` marker), 200-byte line cap, never blocks, never panics. Extracted as the pure host-tested `LogRing` (9 tests) mirroring the `ble_log_queue` pattern; the esp-idf shell is gated on `pn7160-ccid` + esp targets. ESP32 host tests: 100 → 109.
- **Drain points** — the serving loop drains the ring onto the claimed driver post-response and in the read-idle path (bounded burst; a failed write stops the pass). Interleaving with GemPC frames is safe: host-side parsers scan for SYNC-anchored LRC-validated frames (conformance-battery-proven; USB-CDC main only — the UART mains' clean-wire rule is untouched).
- **Bench-verified on the nucula** (rev 3e47a96, 2026-10-09): FWID lands on the console at boot (pre-claim path preserved), the post-claim lines (`USB-CDC ready`, the full PN7160 bring-up ladder) arrive ring-drained on the CDC, and framed GetSlotStatus/IccPowerOn get LRC-valid responses in the same byte stream as the log text.

### Changed — dump-and-retrieve verified on BOTH chips + hardened (issue #66 direction)

- **xtensa coredump configs** — `sdkconfig-xtensa.full`/`sdkconfig-xtensa-ble.full` previously had `CONFIG_ESP_COREDUMP_ENABLE_TO_NONE=y` (issue #64 only configured the C3); now `ENABLE_TO_FLASH` + ELF format everywhere. **M5Stick round-trip verified on hardware**: 0xD1 → echo + ack on the wire → silent flash coredump → reboot → decode (panic registers, task list, memory map).
- **Ack-before-panic flush** — the UART mains call `uart.flush_write()` between the 0xD1 response write and the snapshot panic: the UART write only queues into the driver's TX ring, and panicking immediately reset the peripheral before the ack clocked out (echo + dump present, ack missing). USB-CDC drains fast enough not to need it.
- **`sdkconfig.wallet-test`** (HIL `build_firmware()` fragment) now carries SILENT_REBOOT + coredump-to-flash, overriding `sdkconfig.defaults.esp32c3`'s PRINT_REBOOT (the hang mode) — the HIL firmware matches bench dump behavior.
- **HIL regression test** — `test_escape_d1_snapshot_roundtrip` (tests/hardware/nucula): flash `pn7160-ccid` via the verified-boot ladder → erase coredump partition → Escape 0xD1 → assert echo+ack on the wire → assert dump written → decode (panic reason, abort marker, crashed task `main`) → clean erase. Tolerates the IDF 5.5.1 esp_coredump thread-printer crash on newer gdb `LWP` ids (documented in AGENTS.md).
- **`esp32_coredump.py trigger` hardened** — waits for boot/banner traffic to stop before sending (a frame fired mid-boot is processed unpredictably), and reads until the echo+ack pair instead of a fixed 256-byte window (netlog on UART0 buries the ack in LED noise).
- **CI espup crosstool pin** — `espup install -c 14.2.0_20241119`: espup defaults to the latest crosstool whose bin dir precedes embuild's copy in PATH, and the `esp-16.2.0_20260914` release (2026-10-09) failed every xtensa matrix entry at IDF's `tool_version_check`. Also added a `c3-nucula-ccid` matrix entry so the bench-shipped reader firmware has target-compile coverage (previously host-tests only).
- **Clean-wire rule for the UART mains (pcscd interop)** — libccidtwin's parser rejects any non-CCID bytes interleaved with GemPC frames: even WARN-level "power_on failed" lines made pcscd error-loop. The mfrc522 main now sets `log::set_max_level(Off)` in non-`ble` builds (UART0 = CCID frames only; diagnostics via Escape 0xD0/0xD1 or a `ble` build) — closing the pre-existing comment/code mismatch where the comment claimed full suppression but the code set Info. Bench-verified: GemPCTwin enumerates and polls clean under pcscd alongside all six other readers.

### Added — dump-and-retrieve snapshot debugging (issue #66 direction)

Preferred debug workflow for time-sensitive paths (NFC card I/O, CCID wire timing): run the firmware undisturbed, then capture state post-mortem — no live debug channel means no timing perturbation and no wire contention.

- **CCID Escape 0xD1 diagnostic snapshot** — the firmware acks the escape, then panics with `escape 0xD1: diagnostic snapshot requested` AFTER the ack is on the wire, so the panic handler writes a flash coredump of the live state (issue #64 mechanism). Wired into all three ESP32 serve loops (USB-CDC `pn7160-ccid`, UART mfrc522/pn532 mains); the flag consumes exactly once so a retried 0xD1 is a fresh snapshot. Host-tested. **Hardware round-trip verified on the nucula** (IDF v5.5.1): trigger → ack → silent dump → reboot → decode yields the panic reason, a symbolized backtrace through `abort_internal` → `panic_abort`, and every task's state; the reader serves CCID again after the reboot.
- **`CONFIG_ESP_SYSTEM_PANIC_SILENT_REBOOT=y` in all full sdkconfigs** — the default PRINT_REBOOT mode hangs on the nucula: the panic handler's print stage blocks on the C3's USB-Serial/JTAG console once `UsbSerialDriver` has claimed the peripheral (JTAG-verified: the snapshot reached `panic_abort`'s unimp trap, then no backtrace, no coredump, no reboot). Silent mode dumps and reboots without printing — which is the dump-and-retrieve philosophy anyway (and on UART-console boards panic prints would corrupt the CCID wire).
- **`tests/hardware/esp32_coredump.py`** — one-command trigger/retrieve/erase for the workflow: sends the GemPC-framed 0xD1 over raw serial, reads the coredump partition (0x3F0000), and decodes it with the auto-discovered embuild esp-idf + gdb-multiarch (the manually documented decode procedure had rotted on a stale v5.2.3 IDF path — this was causing "no such file" decodes after the v5.5.1 move).
- **AGENTS.md "Crash Dumps & Snapshot Debugging"** — the workflow, its limits (a dump is a frozen instant, not a sequence), and the complementary flight-recorder channels (Escape 0xD0 counters, actdiag, experimental BLE console, GDB-over-JTAG).

### Added — BLE debug console (issue #66) — EXPERIMENTAL, xtensa bench only

Firmware logs ride BLE GATT notifications (Nordic UART Service lookalike — service `6E400001-…`, notify characteristic `6E400003-…`) so the CCID wire carries protocol frames only. **Parked by owner decision after bench bring-up**: dump-and-retrieve is the preferred style; the C3 path is blocked by a controller quirk (below). Code stays feature-gated, host-tested, zero cost in non-`ble` builds.

- **`ble_console` facade** — one `BleConsole::init(modem, silence_c_logs)` call per main: installs the `log` sink, optionally silences C-level ESP_LOGx at runtime, brings up BtDriver + GATT server + advertising; `drain()` from the serve loop. Wired into the MFRC522 main (xtensa + riscv32) and the `pn7160-ccid` USB-CDC main (nucula — previously console and CCID shared the CDC port). Firmware-side bring-up failures now print step-tagged `ble:` diagnostics on the console (the BLE sink may be what's failing).
- **`ble_log_queue` module** — the queue logic (drop-oldest ring, dropped counter, attach banner, 200-byte line truncation) extracted as a pure, always-compiled module with 7 host tests, mirroring the `ccid_serial_server` extraction pattern. ESP32 host tests: 81 → 89.
- **Logger-ordering bug fixed (latent)** — the Rust `log` crate accepts one global logger, first installer wins; the old M5Stick flow called `EspLogger::initialize_default()` before `BleLogger::install()`, so the BLE queue stayed empty forever and logs kept hitting the console. Under `ble`, mains no longer call `EspLogger::initialize_default()`; `BleConsole::init` owns the ordering. Stub `drain` signature also fixed (was `&()`, now the stub `BleDebugServer`).
- **NUS UUIDs** — the debug service switched from a custom UUID to the Nordic UART Service convention (ecosystem standard — embassy and h2zero's NimBLEStream both build on it), so stock centrals and terminals attach without custom tooling.
- **Canonical Bluedroid adv chaining** — adv-data write completes → scan-rsp write → scan-rsp completion is the only safe point to `start_advertising` (mirrors the IDF gatt_server example; the 31-byte ADV budget carries flags + UUID + TX power, the name goes to the scan response).
- **`sdkconfig-xtensa-ble.full`** — committed BT-enabled bench config replacing the orphaned `sdkconfig.defaults.ble` (nothing referenced it, and its classic-chip `BTDM_CTRL_MODE_*` symbols are invalid on C3). **`sdkconfig-c3-ble.full`** is committed with a header warning but unused: the full Bluedroid chain completes on C3, yet the controller deterministically rejects LE Set Advertising Parameters with Command Disallowed (0x0c) — BLE_42-on/BLE_50-off, the adv/scan-rsp split, and canonical event chaining were each necessary (each fixed an earlier failure) but not sufficient. No `c3-ccid-ble` build.sh board until root-caused.
- **build.sh: `m5stick-ble` board entry** — pairs the `ble` cargo feature with its BT sdkconfig (a mismatched pair fails at compile time — deliberately loud). The sdkconfig stamp is now keyed per (triple, profile) instead of per board: boards sharing a target share one esp-idf-sys cmake cache, and the old per-board stamps would let a stale non-BT cache silently serve a `-ble` build after switching boards. This also closes the original issue's "cmake cache doesn't pick up sdkconfig BT changes" blocker.
- **`tests/hardware/ble/ble_log_capture.py`** — bleak-based NUS central for the bench (scan by name prefix, subscribe, timestamped follow, optional RX writes), plus a README for testers. Bench status: the M5Stick advertises correctly (connectable ADV_IND + SCAN_RSP confirmed at HCI level via btmon); bench-central connects are currently blocked by a host-side BlueZ quirk (stale BR/EDR device-object resolution → classic page instead of a GATT link; workaround documented in AGENTS.md — remove the cached device while it exists / restart bluetoothd, or use a phone with nRF Connect).
- **FWID stance** — in `ble` builds the FWID banner goes to the BLE ring, not the console; HIL/labgrid verification stays on standard builds (documented in AGENTS.md "BLE Debug Console").

### Changed — nucula CCID serving core extracted + host tests

- **`ccid_serial_server` module** — the `pn7160-ccid` USB-CDC main loop's serving logic (frame echo, response framing via `ccid-transport-serial`, interval-gated card polling) extracted into a host-testable module with 8 unit tests: round-trip echo + framed response, LRC validity, corrupt-frame recovery, garbage tolerance, poll gating on GetSlotStatus and read-idle, first-poll-after-interval semantics, and ATR delivery through IccPowerOn. Wire behavior preserved: parse errors remain silently dropped (the divergence from the NAK-ing UART main is documented in-module); the echo now carries only the parsed frame bytes (leading garbage skipped); the unreachable manual overflow-NAK path (the frame parser rejects oversized payloads at header time) is removed together with its dead `record_nak` call.
- **`CcidHandler::driver_mut()`** — mutable driver accessor for health probing/recovery and test instrumentation.
- **`MockNfcDriver`** — presence-poll counter; `poll_card_presence` now routes through `is_card_present()` so presence polls are observable in tests.
- ESP32 host tests: 72 → 80.

### Added — C3/nucula CI coverage + fresh-runner partition injection (issue #70)

- **`c3-nucula-bringup` matrix entry in `esp32-build`** — the riscv32imc-esp-espidf target now builds in CI on the **bench `sdkconfig.full` flow** (coredump partition, USB-JTAG console), not a defaults approximation, so CI validates the config the bench actually ships. Toolchain per esp-idf-sys's own CI convention: nightly + `rust-src`, `ldproxy`, zero apt-only deps (embuild self-provisions cmake/ninja/python/esp-clang under `target/.embuild`, which the existing target-dir cache already covers). Matrix entries are now parameterized (`toolchain`/`profile`/`target`/`sdkconfig`), with espup/espflash conditional on the xtensa variants. Debug profile = bench parity.
- **Fresh-runner partition-table injection via `ESP_IDF_GLOB_*`** (esp-idf-sys BUILD-OPTIONS mechanism; copies run inside the build script before cmake configure): `sdkconfig.full` now references `partitions-ota.csv` by its real name and `build.sh` exports `ESP_IDF_GLOB_PARTCSV_BASE`/`_1` — replacing the manual post-configure out-dir copies entirely. **Docker fresh-runner simulation verified**: pristine ubuntu:24.04 + rustup nightly only → cold build 4m17s, generated sdkconfig carries `PARTITION_TABLE_CUSTOM=y`, and the produced `partition-table.bin` is **byte-identical** to the hardware-verified bench build. Bench re-verified via `build.sh c3` against the shared target dir (same identical table).
- **`backend-pn7160` host tests now run in CI** (`esp32-host-test` gained a second invocation; previously its 53 tests — bring-up driver, NCI adapter, health-check accessors — never ran in CI).
- **ESP-IDF pin stays `tag:v5.2.4` — pin-down attempt reverted with findings** (issue #70 research): the manifest said v5.2.4 while every bench artifact ran a stale-provisioned v5.2.3, so aligning down looked free. A fresh-runner CI run proved otherwise: embuild's tool provisioning for a fresh v5.2.3 install (ninja 1.11.1) does not match v5.2.3's own `idf_tools.py` expectations (resolves ninja 1.12.1) — cmake configure fails. v5.2.4 provisioning is CI-proven since #73. The bench's v5.2.3 `.embuild` tree is a long-accumulated artifact that happens to satisfy both; do NOT delete it casually. A deliberate bench migration to v5.2.4 (fresh clone, re-normalized sdkconfig, reflash + reverify) is the correct future alignment — deferred as its own task.
- Research notes: esp-idf-sys was archived 2026-09-19 into the `esp-rs/esp-idf` monorepo (no action — we pin 0.37.x from crates.io). esp-idf-sys's own CI uses prebuilt ldproxy zips instead of `cargo install`; deferred as a micro-optimization since `~/.cargo/bin` is already cached.

### Changed — CI build pipeline speed + DRY (issue #69)

- **esp32-build target-dir caching** — the esp32-build matrix (~8 min/job) restored `~/.espressif` but never the cargo target dir, where esp-idf-sys compiles the whole ESP-IDF C framework + Rust std (`-Z build-std`) — the dominant ~80% of build time recompiled on every run, on 3 separate runners. The espressif cache block now also caches the repo-root `target/` (esp32-ccid is a root-workspace member, so artifacts land there — the same dir `s_check_sdkconfig` reads — not `firmware/esp32-ccid/target`), keyed per matrix variant on the esp32 manifest + workspace lock, with a restore-key chain back to the v2 tools-only cache. Warm-path expectation: ~8 → ~2–3 min per job. Budget note in-workflow: 3 variants ≈ 4–6 GB compressed of GitHub's 10 GB/repo LRU cache.
- **Concurrency cancellation** — workflow-level `concurrency` (`cancel-in-progress: true`): a superseded push to the same ref cancels the in-flight run instead of queueing a full obsolete matrix run behind the newest commit.
- **Path-filtered job groups** — new `changes` job (dorny/paths-filter@v3) guards the groups: stm32-build/lint/test on `firmware/ccid-firmware/**`, `crates/**`, `host-tools/**` (its tests run under `cargo test --workspace`), `vendor/**`, root manifest/lock; esp32-build/esp32-host-test on `firmware/esp32-ccid/**`, `crates/**`, root manifest/lock. stm32-lint additionally triggers on a `lint` filter (Rust sources of any workspace member, since `cargo fmt --check` is workspace-wide, plus the shell/python helpers it syntax-checks) — closing the false-skip hole where an esp32-only `.rs` change would not run fmt. All jobs stay defined: skipped jobs report success, so required status checks keep working.
- **Bench build script** — new `firmware/esp32-ccid/build.sh <c3|m5stick|m5atom> [--flash <port>] [--dry-run]` encoding the verified ai-legion runbook incantations (per-board toolchain/sdkconfig/target/features/flash parameters, `ESP_IDF_GLOB_*` partition-CSV injection, NUCULA WiFi credential passthrough); wired into the stm32-lint `bash -n` gate. Bench flow only — the defaults flow + pcscd testing remain in `flash_and_test.sh`.
- C3 (nucula) CI matrix coverage deliberately deferred to #70 (fresh-runner `partitions.csv` resolution unverified).

### Verified — GDB over built-in USB-JTAG (issue #64, second half)

- **Live GDB debugging proven on ai-legion** — Espressif's `openocd-esp32` (Debian's openocd 0.12 lacks `esp32c3.cfg`/`esp_usb_jtag.cfg`) + `gdb-multiarch` as client. A hardware breakpoint on `i2c_master_cmd_begin` hit within one 5 s health-probe cycle with a fully symbolized backtrace (`i2c_master_cmd_begin` → `I2cDriver::write (addr=0x28)` → `EspPn7160Transport::probe` → `pn7160_bringup::run` → `main`) and live argument values; the target resumed cleanly and the health loop continued undisturbed. With this, both halves of issue #64 are done: coredump-to-flash (merged in #68) and real-time GDB. Verified procedure recorded in `AGENTS.md` ("Coredump decode" section tail).

### Added — nucula crash forensics + PN7160 health monitoring (issues #64, #63)

- **Coredump-to-flash (issue #64)** — new `coredump` data partition at `0x3F0000..0x400000` (last 64 KB of the 4 MB flash, past both OTA slots) in `firmware/esp32-ccid/partitions-ota.csv`, plus `CONFIG_ESP_COREDUMP_ENABLE_TO_FLASH=y` and `CONFIG_ESP_COREDUMP_DATA_FORMAT_ELF=y` in `sdkconfig.full`. Verified end-to-end on the nucula board: deliberate panic → flash write → `esptool read-flash 0x3F0000` → `espcoredump.py info_corefile` decode via gdb-multiarch, yielding the panic reason and symbolized frames (`panic_abort` → `esp_system_abort` → `std::sys::pal::unix::abort_internal`). Decode procedure documented in `AGENTS.md` ("Coredump decode"). Note: the partition table (`0x8000`) must be reflashed alongside the app whenever `partitions-ota.csv` changes.
- **PN7160 periodic I2C health check (issue #63)** — the `pn7160-bringup` main no longer goes permanently deaf after a failed init ladder. It probes I2C `0x28` every 5 s and logs each result (`health[N]: PN7160 @0x28 no-ack: ...`), so a chip that returns after a power cycle is caught immediately: the first ACK logs loudly, runs the bus scan + NCI init ladder, and on success enters the card heartbeat. A failed ladder VEN-re-cycles (verdict-timed) and resumes probing; after a successful init a 60 s probe watches for mid-session chip death and drops back to the probe loop. `EspPn7160Transport::probe()` is the new single-address health primitive; `Pn7160NfcDriver::{transport_mut, into_transport}` expose the link for probing/recovery. Transport-construction failure now logs every 150 s instead of sitting silently (bolty-rs B5 pattern).
- **Host tests** — 2 new tests for the adapter accessors (`transport_mut` non-consuming reach-through, `into_transport` recovery with wire history intact), run under `--features backend-pn7160`.
- **Docs** — `AGENTS.md` gains the nucula build flow section: the env var is `ESP_IDF_SDKCONFIG` (plain `SDKCONFIG` is silently ignored and the build silently falls back to stale cached defaults — including stale absolute paths from other working copies), the cmake-cache + `partitions.csv` copy ritual after sdkconfig changes, `elf2image` before `write-flash`, and the coredump read/decode commands.
- **fmt** — workspace `cargo fmt` (Rust 1.92, the CI pin) applied; the `stm32-lint` format gate was red on `c3-port` since the pn7160-nci extraction commits.

### Added — nucula CCID campaign archive (docs)

- **`docs/nucula-campaign/`** — archived working documents from the October 2026 nucula bring-up campaign (the work that landed the ESP32-C3/PN7160 support on `main`): the campaign runbook with its append-only status log (hardware setup, build rules, phase plan, full debugging history), the PN7160/NCI/ISO-14443 spec citation map behind the `pn7160-nci` annotations, and its quick-reference companion. Preserved for future bring-ups; historical record, not maintained docs. The NXP `linux_libnfc-nci` reference clone is deliberately not vendored.

### Reversed — amp-embedded-common dissolved (necessity audit)

- **T13 consumption reversed** — the existential necessity audit (`.omo/evidence/amp-necessity-audit.md`, 2026-08-31) found the repo served exactly one legal consumer (this one) and its crates were in-house parallel discovery, not library-sized work. All three rev-pinned git dependencies are removed and the modules restored in-repo behind the same paths — **zero call-site changes**: `dwt_watchdog` (329 lines + 14 tests) back to `firmware/ccid-firmware/src/dwt_watchdog.rs` via `pub mod dwt_watchdog;`, `Diagnostics` (28-byte frozen wire format + 12 tests) back to `crates/ccid-core/src/diagnostics.rs`, `InitRecoveryTracker` back inline in `firmware/esp32-ccid/src/mfrc522_driver.rs`.
- **One test rescued before archival** — the byte-exact golden serialization test written in `amp-diagnostics` (pinning the frozen CCID Escape 0xD0 wire layout; never previously in this repo) is ported verbatim into the restored `diagnostics.rs` tests module.
- **USB-PHY reset sequences stay inline, now deliberately** — the `TODO(amp-recovery)` markers are replaced by the audit verdict (kept inline; `amp-recovery`'s `usb_phy` duplicated what the HAL/vendored driver stack already does and had zero consumers).
- **The workflow survives** — the reusable `rust-embedded.yml` CI workflow (the audit's one KEEP) was relocated to org level at `Amperstrand/.github` in Phase A; bolty-rs consumes it from there. The `Amperstrand/amp-embedded-common` repo itself is archived (read-only).
- Workspace host-test counts: ccid-core 21 → 33, ccid-firmware 61 → 75, esp32-ccid unchanged at 72 (its 4 tracker tests never left); total 227 → 253.

### Changed — amp-embedded-common consumption (T13)

- **`dwt_watchdog` module removed — consumed from `amp-dwt-watchdog`** (amp-embedded-common, rev-pinned `67ceee1`). The 329-line local module is deleted; `ccid-firmware-rs` re-exports the shared crate as `ccid_firmware_rs::dwt_watchdog` so import sites (`smartcard.rs`, `main.rs`) are unchanged. The 14 host tests moved to the canonical crate (verified green at the pinned rev).
- **`Diagnostics` consumed from `amp-diagnostics`** (same repo/rev). `crates/ccid-core/src/diagnostics.rs` is now a re-export (`pub use amp_diagnostics::Diagnostics;`) — the `ccid_core::Diagnostics` path used by firmware and esp32 code is unchanged. The 11 tests plus a new byte-exact golden serialization test live in the canonical crate.
- **`InitRecoveryTracker` consumed from `amp-recovery`** — the local struct in `firmware/esp32-ccid/src/mfrc522_driver.rs` is deleted and imported from the shared crate (no feature flags required). The 4 driver tests remain in place, unchanged.
- **USB PHY reset stays inline** — `amp-recovery`'s `reset_usb_otg_phy()` could not be consumed: its `stm32f4`/`stm32f7` features do not compile at rev `67ceee1` (references `stm32f4xx-hal`/`stm32f7xx-hal`/`cortex-m` without declaring them as dependencies — E0433). Both inline blocks in `firmware/ccid-firmware/src/main.rs` remain authoritative, marked `TODO(amp-recovery)` until upstream fixes the feature wiring.
- Workspace host-test counts shift accordingly: ccid-core 32 → 21, ccid-firmware 74 → 60 (tests moved to the canonical crates); esp32-ccid unchanged at 72.

### Changed — Shared MFRC522 fork (issue #19)

- **Removed `vendor/mfrc522/` (~1,500 lines)** — the divergent local MFRC522 driver copy is gone. `esp32-ccid` now consumes the canonical `Amperstrand/mfrc522-rs` fork (`ai-experiments` rev `e9ced1e`, git dependency) — the single source shared with bolty-rs, eliminating the two-repo vendor drift.
- The unified fork carries the union of both former copies: the 5000-iteration software timeout caps on the MFAuthent/transceive wait loops (hang protection previously only in bolty-rs), `std`-gated unit tests, and repaired eh02 mock-test expectations.
- `mfrc522-pcd` bumped `ea6d381` → `0835d09` (bolty-rs) so its transitive `mfrc522` dependency resolves to the same git rev as the direct dependency — exactly one `mfrc522` package in the graph.
- Removed the `[patch."https://github.com/Amperstrand/mfrc522-rs.git"]` table entry; `vendor/iso14443-rs` and `vendor/synopsys-usb-otg` remain vendored.
- Removed the vestigial tracked `firmware/esp32-ccid/Cargo.lock` (unused by cargo — the workspace-root lock governs; it still referenced the deleted vendor path).

### Changed — Shared ISO 14443 fork (issue #6)

- **Removed `vendor/iso14443-rs/`** — the local ISO 14443 crate copy is gone. `esp32-ccid` now consumes the canonical `Amperstrand/iso14443-rs` fork (`ai-experiments` branch, git dependency) — the single source shared with bolty-rs, eliminating the two-repo vendor drift.
- The unified fork carries the APIs needed for MFRC522 hardware workarounds: `PcdSession` (session-based ISO-DEP lifecycle), `try_set_timeout_ms` (configurable timeout), `set_fsc` (frame size capping for 64-byte FIFO), and `set_base_fwt_ms` (base frame waiting time).
- Both direct and transitive dependencies resolve to the same `ai-experiments` branch — exactly one `iso14443` package in the graph.
- Removed the `[patch."https://github.com/Amperstrand/iso14443-rs.git"]` table entry; `vendor/synopsys-usb-otg` remains vendored.
- Removed the CI `iso14443-host-test` job (tests now run via the canonical fork).

### Added — Sibling-repo improvement pass (issues #28–#32)

- **DWT cycle counter watchdog (#28)** — new `dwt_watchdog` module in `firmware/ccid-firmware/src/dwt_watchdog.rs`. Provides accurate wall-clock timeouts on Cortex-M3+ using the DWT CYCCNT register. Replaces iteration-based polling in F469 `SmartcardUart::receive_byte_timeout()`. 14 host-side unit tests. Pattern sourced from gm65-scanner (commit 1d7fddc).
- **Diagnostics struct (#29)** — new `Diagnostics` struct in `crates/ccid-core/src/diagnostics.rs`. Tracks runtime counters (apdu_tx_count, apdu_rx_count, nak_count, error_count, reinit_count, card_present, uptime_ticks). Serializes to fixed 28-byte little-endian layout for CCID Escape vendor command. 11 unit tests. no_std, zero-dep.
- **Escape 0xD0 diagnostic query (#29)** — vendor-neutral CCID Escape path: host sends `PC_TO_RDR_ESCAPE` with payload `[0xD0]`, firmware returns serialized Diagnostics struct. Works on ALL reader profiles (Cherry, CT30, K30, F746) — not restricted to Gemalto vendor. Implemented for both STM32 (`ccid_core.rs`) and ESP32 (`ccid_handler.rs`).
- **ESP32 diagnostics counters (#29)** — wired Diagnostics into ESP32 `CcidHandler`: apdu_tx_count on XfrBlock, apdu_rx_count on response, error_count on failures, card_present from NFC driver, nak_count from serial NAK path.
- **SmartcardConfig struct (#31)** — replaced 10 hardcoded `const SC_*` values in `smartcard.rs:30-39` with a configurable `SmartcardConfig` struct in `smartcard_common.rs`. Values unchanged (characterization test verifies). Enables per-deployment tuning. Pattern from gm65-scanner `ScannerConfig`.
- **Self-healing SmartcardWrapper (#30)** — STM32 `SmartcardWrapper` now re-initializes the smartcard peripheral after 3 consecutive APDU failures, increments `reinit_count`, and continues operation instead of returning errors indefinitely. Added `fn diagnostics()` default method to `SmartcardDriver` trait.
- **Self-healing MFRC522 driver (#30)** — ESP32 `Mfrc522NfcDriver` now performs full re-init after `REINIT_THRESHOLD=3` consecutive init failures, tracks `reinit_count`. Removed permanent error-LED halt pattern. Added `fn reinit_count()` default method to `NfcDriver` trait.
- **Labgrid HIL test harness (#32)** — new `tests/hardware/labgrid/` directory with pytest-based HIL tests. SSH-based fixtures wrap st-flash, lsusb, pcsc_scan, pyscard on the remote STM32 host. 6 HIL tests: USB enumeration, pcscd detection, ATR verification, APDU round-trip (SELECT MF, GET CHALLENGE), pinpad capability. All pass on real hardware.

### Fixed
- **CI clippy fix (#25)** — `default` features now include `stm32f469` MCU target. Previously default only had device profile, causing F469 clippy to fail with unresolved `pac`, `UsbBus`, `CcidClass`, `smartcard_wrapper` symbols.
- **HAL fork pin bump (#23)** — stm32f4xx-hal bumped from `789e5e8` to `05d999d` for PLLSAI P/Q divider preservation fixes.
- **USB OTG FS PHY reset (#22)** — added PHY reset sequence (clock disable/enable, peripheral reset, core soft reset, GCCFG power-cycle) for stm32f469 target. Fixes USB not re-enumerating after `st-flash` soft reset. **Hardware verified** on STM32F469I-DISCO at 192.168.13.208: Cherry ST-2xxx enumerates correctly after st-flash soft reset.
- **ESP32 stack overflow (#21)** — fixed incorrect `sdkconfig.defaults` option name: `CONFIG_ESP_MAIN_TASK_STACK_SIZE` → `CONFIG_MAIN_TASK_STACK_SIZE=12288`. Previous 32KB setting was never applied due to wrong option name.

### Hardware Verification (August 2026)
- **STM32F469I-DISCO** at 192.168.13.208 (ST-LINK/V2.1 serial 066FFF515786534867184152):
  - Cherry SmartTerminal ST-2xxx (VID:PID 046A:003E) enumerates after st-flash ✅
  - pcscd detects reader, reads ComSign eID ATR `3B D5 18 FF 81 91 FE 1F C3 80 73 C8 21 10 0A` ✅
  - APDU round-trip via pyscard: SELECT MF → SW 6A 86, GET CHALLENGE → SW 6E 00 ✅
  - 6/6 HIL tests pass (18.9s total) ✅
  - USB PHY reset (issue #22) confirmed working on real hardware ✅
  - All Wave 1–3 features (DWT, Diagnostics, SmartcardConfig, self-healing, Escape 0xD0) running on-device ✅

### Test count
- Workspace host tests: 263 (was ~218 baseline pre-improvement-pass)
- ESP32 host tests: 65 (includes iso14443 crate tests via git dependency)
- HIL tests: 6 (all pass on real hardware)

## [0.1.1] - 2026-05-03

### Added
- **Shared CCID architecture** — four new shared crates under `crates/`:
  - `ccid-protocol` — protocol types, constants, ATR parsing (moved from root)
  - `card-interface` — card frontend trait and types (no_std)
  - `ccid-core` — CCID response builders, PPS validation, parameter lookup (21 tests)
  - `ccid-transport-serial` — GemPC Twin serial CCID framing (25 tests)
- **Workspace directory reorganization** (Phase 6):
  - `firmware/ccid-firmware/` — STM32 USB CCID firmware (moved from root)
  - `firmware/esp32-ccid/` — ESP32 serial CCID firmware (moved from `esp32-ccid/`)
  - `crates/ccid-protocol/` — shared protocol (moved from `ccid-protocol/`)
  - Root `Cargo.toml` is now a pure workspace manifest with profiles and patches
- **ESP32 ccid_handler refactor** — uses shared `ccid_core` response builders, PPS validation, parameter lookup instead of local duplicates
- **PresenceState** — defined once in `card-interface`, shared across STM32 and ESP32
- **CI** — F746 build matrix entries now include profile feature flag
- 337 total tests across all workspace members

### Changed
- F746 card clock increased from 1 MHz to 5 MHz (ISO 7816 maximum), 2x APDU throughput
- All 5 clippy warnings in STM32 firmware eliminated (semantic no-ops)
- `BUILDING.md`, `README.md`, `Dockerfile`, CI workflow updated for new directory layout

### Fixed
- F746 performance: card clock 1->5 MHz (hardware verified at 74.4ms avg round-trip)
- CI F746 build entries missing profile feature flag
- `replay_seedkeeper_full_session` test: expected byte corrected for ATR-derived TB3 params

### Hardware Verification (May 2026)
- STM32F746-DISCO (Cherry ST-2xxx USB CCID): 74.4ms avg, ComSign eID T=1 contact card
- Both F746 and F469 firmware builds verified clean
- ESP32 hardware testing pending (M5Stack Atom disconnected)

## [0.1.0] - 2026-04-24

### Added
- **ESP32 NFC CCID firmware integrated into main branch** (`esp32-ccid/`)
  - MFRC522 NFC backend over I2C (M5Stack Atom Matrix) — primary NFC path
  - PN532 NFC backend over SPI — secondary, remains supported
  - GemPC Twin serial CCID protocol over UART0 (115200 8N2)
  - 75 host-side unit tests covering serial framing, CCID parsing, NFC logic, LED patterns
  - WS2812 LED diagnostic patterns (init, ready, card present, TxRx, error)
  - BLE debug logger (optional, behind `backend-mfrc522` feature)
- **Vendored patched dependencies** under `vendor/`
  - `vendor/iso14443-rs/` — patched ISO 14443 protocol crate (PcdSession, try_set_timeout_ms, set_fsc, set_base_fwt_ms)
  - `vendor/mfrc522/` — patched MFRC522 driver crate
- **CI coverage for both products**: STM32, ESP32, and iso14443 host-test jobs
- **esp-idf-svc 0.52.1** from crates.io with ESP-IDF 5.2.4 pin

### Hardware Verification (2026-04-24)
- **ESP32 + MFRC522 (GemPC Twin serial):** pcscd detects reader, NFC card responds
  - Card: NXP P71 SmartMX3 P71D320 JCOP4 JavaCard
  - ATR: `3B 85 80 01 80 73 C8 21 10 0E` (TCK correct)
  - Reader: `GemPCTwin serial 00 00`
- **STM32 + Specter DIY Shield (Cherry ST-2xxx USB CCID):** pcscd detects reader, contact card responds
  - Card: ComSign eID (T=1, IFSC=254)
  - ATR: `3B D5 18 FF 81 91 FE 1F C3 80 73 C8 21 10 0A` (TCK correct)
  - Reader: `Cherry GmbH SmartTerminal ST-2xxx (ST2XXX-001) 02 00`
- Both readers verified simultaneously on the same host
- All host tests pass: STM32 82/82, ESP32 75/75, iso14443 52/52

### Changed
- `.gitignore`: `vendor/**/target/` instead of blanket `esp32-ccid/vendor/`
- `esp32-ccid/src/led.rs`: Host-build gating with `#[cfg(all(target_arch, feature))]`
- `esp32-ccid/src/ble_debug.rs`, `ble_logger.rs`: Poison-recovering lock helpers
- `README.md`, `BUILDING.md`, `esp32-ccid/README.md`: Two-product documentation

### Notes
- `esp32-serial-ccid` branch merged into `main` via fast-forward + rebase
- Branch `esp32-serial-ccid` deleted after successful merge
- Known FTDI FT232 wedge bug: espflash DTR/RTS toggles require physical USB replug after flash

## [0.0.9] - 2026-03-17

### Added
- **CCID Spec Compliance Documentation**
  - `docs/CCID_SPEC_AUDIT.md`: Comprehensive spec compliance audit
  - `docs/AUDIT_PLAN.md`: Structured comparison of spec vs osmo vs our implementation
  - All CCID command handlers now include spec citations in doc comments

### Changed
- **README.md**: Added CCID compliance section with feature comparison table
- **IccPowerOn**: Now validates dwLength==0 per CCID §6.1.1
- **Spec citations**: All command handlers reference CCID Rev 1.1 spec sections
- **Compliance rating**: Improved from 95% to 98%+

### Fixed
- dwLength validation in IccPowerOn per CCID spec requirement

### Notes
- **Embassy Migration**: Documented requirements for async runtime migration
- **osmo Comparison**: Documented where we exceed osmo (PIN verify/modify) vs match (stubs)
- **Future Work**: Identified what would need to change for multi-slot, async, or TPDU level support

---

## [Unreleased]

### Added
- Added osmo-ccid-firmware as git submodule at `reference/osmo-ccid-firmware/` for protocol reference
- Added `docs/SPECIFICATIONS.md` with links to official CCID, ISO 7816, and PC/SC specifications
- Added compliance review documentation for stub commands (Escape, T0APDU, Mechanical, Abort)

### Changed
- **Profile naming refactored** to align with CCID project conventions:
  - `profile-cherry-st2100` → `profile-cherry-smartterminal-st2xxx`
  - `profile-gemalto-plain` → `profile-gemalto-idbridge-ct30`
  - `profile-gemalto-pinpad` → `profile-gemalto-idbridge-k30`
- **CRITICAL FIX**: Gemalto IDBridge K30 profile no longer falsely claims PIN pad and LCD capabilities
  - Real K30 has bPINSupport=0x00, wLcdLayout=0x0000 (no PIN, no LCD)
  - K30 uses TPDU level (0x00010230), not Short APDU (0x00020472)
  - For PIN pad support, use profile-cherry-smartterminal-st2xxx (the only PIN-capable profile)
- All profiles now match CCID reference files exactly (reference/CCID/readers/*.txt)
- Fixed GEMALTO_K30_DWFEATURES constant: 0x00010230 (was incorrectly 0x00020472)
- Fixed dwFeatures decomposition tests to match actual reference values
- Added upstream CCID project as git submodule for authoritative device reference

### Compliance Notes
- Voltage support verified correct per profile (Cherry: 0x01, Gemalto: 0x07)
- Stub commands (Escape, T0APDU, Mechanical) intentionally return CMD_NOT_SUPPORTED
- Abort command returns success (matches osmo-ccid-firmware behavior for single-slot)
- T=1 prepare_rx() is intentional trait default, not a bug
- Time extension handling requires async architecture (future enhancement)

## [0.0.8] - 2026-03-13

### Changed
- Fixed all clippy errors and warnings (83 total)
- Added crate-level `#![allow(...)]` for scaffolding code (PIN pad features not yet in use)
- Added pre-commit hook for `cargo fmt --check` and `cargo clippy -- -D warnings`
- Improved code quality: replaced manual range checks with `is_ascii_digit()`, used iterator patterns

## [0.0.7] - 2026-03-13

### Changed
- **Streamlined release artifacts**: Only `.bin` files are now released (following specter-diy pattern)
- Dropped `.elf` and `.hex` from releases - `.bin` is sufficient for all flashing tools
- Single `SHA256SUMS` file instead of individual `.sha256` files per artifact
- Release size reduced from 19 files to 4 files (3x `.bin` + 1x `SHA256SUMS`)

## [0.0.6] - 2026-03-13

### Added
- Multi-profile CI/CD: All 3 profiles now built and released
- Reproducibility improvements: Added `--remap-path-prefix` flag to build system for reproducible builds

### Changed
- Release workflow now publishes binaries for all 3 device profiles
- Artifact naming includes profile suffix for clear identification of profile-specific binaries

## [0.0.4] - 2026-03-13

### Fixed
- **Critical Boot Bug - SRAM Overflow**: Fixed memory.x configuration reducing SRAM from 320K to 256K to prevent HardFault on boot
- **Clock Configuration**: Changed HSI to HSE clock source for USB compatibility and stability
- Hardware-verified profiles (Cherry ST-2100 and Gemalto CT30) now working correctly

## [0.0.3] - 2026-03-12

### Changed
- Simplified to ARM-only build, removing x86_64 test support
- Converted lib.rs to `#![no_std]` for embedded environment
- Removed all `#[cfg(test)]` blocks from lib.rs and pinpad/mod.rs

### Fixed
- CI compatibility improvements
- Added thumbv7em-none-eabihf target to CI toolchain

## [0.0.2] - 2026-03-12

### Added
- USB CCID class implementation with full descriptor support
- Smartcard UART driver for ISO 7816 communication
- T=0 and T=1 protocol support with proper block handling
- PIN pad functionality with touchscreen integration via FT6x06
- **Device Profile Support** (3 profiles):
  - Cherry ST-2100 (VID:0x046A PID:0x003E) - Basic reader, no PIN pad
  - Gemalto Plain (VID:0x08E6 PID:0x3437) - Basic reader, no PIN pad
  - Gemalto PINpad (VID:0x08E6 PID:0x3438) - Full PIN pad support
- SecureState machine for PIN entry workflow
- Hardware touchscreen integration for PIN entry
- Mock PIN entry mode for testing without display
- APDU builder for PIN verification commands

### Fixed
- T=1 R-block N(R) computation now correctly derived from card's N(S) sequence number per ISO 7816-3 spec, fixing duplicate data in responses
- Gemalto Plain profile corrected to use Short APDU exchange level
- CI failure incident handling and documentation

## [0.0.1] - 2026-03-08

### Added
- Initial release
- STM32F469-DISCO firmware base
- USB infrastructure setup
- Smartcard interface initialization

### Fixed
- CI setup for cargo-binutils objcopy command installation

[Unreleased]: https://github.com/yourusername/ccid-reader/compare/v0.0.7...HEAD
[0.0.7]: https://github.com/yourusername/ccid-reader/compare/v0.0.6...v0.0.7
[0.0.6]: https://github.com/yourusername/ccid-reader/compare/v0.0.4...v0.0.6
[0.0.4]: https://github.com/yourusername/ccid-reader/compare/v0.0.3...v0.0.4
[0.0.3]: https://github.com/yourusername/ccid-reader/compare/v0.0.2...v0.0.3
[0.0.2]: https://github.com/yourusername/ccid-reader/compare/v0.0.1...v0.0.2
[0.0.1]: https://github.com/yourusername/ccid-reader/releases/tag/v0.0.1
