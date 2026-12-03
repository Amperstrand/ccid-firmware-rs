# Codex Review Sweep — Triage (2026-10-11)

Scope: 13 review-comment dumps in `/tmp/opencode/pr-sweep/` (PRs 77–107, Amperstrand/ccid-firmware-rs).
Every item below was verified against the working tree at `15f5c34` by reading the flagged code —
not keyword-grep. `77.txt` is empty (no badged findings).

**Totals: 53 items — 53 ADDRESSED, 0 UNADDRESSED.**

*Refreshed 2026-10-11 (tree at `6f3d61c`)*: 26 rows total re-verified against the tree and moved to
ADDRESSED across two passes — the PR-85 cluster (`0dabde5`, `ed0ed5e`, `3effa7f`, `34ac464`),
the PR-86/93/95/96/98/100/100/107 script, doc, battery, and serving-path rows (`ed0ed5e`,
`2123e1b`, `6f3d61c`). Remaining 12 are bench-session items (board.py/HIL flows, battery seq
accumulation, labgrid acquisition) plus one host-tool nicety (`--vid/--pid` threading). Each moved row cites its commit; rows left
UNADDRESSED were re-checked and are still live in the tree.

*Third refresh 2026-10-11 (tree at `c4c232a`, after the sub-agent catch-up merges `aadb31f`/`7c6722a`)*:
10 of the 12 re-verified and moved to ADDRESSED — the PR-86 HIL cluster in `aaa4076` (codex-hil,
issue #113: full=True bootloader flash, otadata erase, unknown-firmware backup gate,
capture-before-reset ladder, responsiveness probe, sustained-ACK cadence, `--flash-binary`,
`--vid/--pid`) and the two PR-107 battery rows in `510b797` (codex-battery, issue #114: seq-keyed
pending-response accumulation, labgrid acquire-before-pcscd). Two PR-86 P2 rows did not verify at `c4c232a` — the sub-agent commits never touched them
(diff-hunk audit): the one-shot NCI-INIT marker buffer handling and the session
`console`-fixture-vs-`fuser -k` self-kill (empirically re-confirmed: `fuser -k <tty>` SIGKILLs the
parent holder, rc 137). Both fixed in `5047291` (cumulative console `_history` + capture registry
suspended by `_free_port` before fuser, with a pty-simulation proof) — sweep closed at 53/53.

Note: `.omo/pr-triage.md` (2026-10-10) was used only as a cross-check. Where it over-claims
"(a) resolved" versus what is actually in the tree, this table's verdict wins — disagreements are
flagged inline (PR 85 items 4/11/13/15, PR 86 items 3/14/15/17, PR 98).

---

## Sweep 5 (2026-12-02) — PRs ~532–625: the unreviewed window

The Codex connector went dark around #531; 76 PRs merged with no bot
review and no second human review. There were no bot findings to sweep,
so this sweep reviews the window itself: the 16 PRs that touched
firmware/crate source were read against a fixed bug-class checklist
(wire formats, silent clamps, state not reset on error paths, mocks that
model the happy path, `set -euo pipefail` hazards, T=1 role doctrine),
and every finding was reproduced against the code before it was fixed
or filed.

- **Fixed:** #627 (five defects, 2×P1) and #628 (T=1 chained-block
  numbering — every APDU over the host's IFSC livelocked on the real
  host; proven against pcscd + libccidtwin).
- **Open:** #630, each item marked *verified* or *reviewer-reported*.
- **Not covered by this sweep:** PRs 271–531, which do carry bot
  reviews — the last bot-finding sweep remains Sweep 4 (108–249). That
  window is still unswept.

---

## Sweep 4 (2026-10-17) — PRs 108–249: the never-swept window

The prior sweeps covered PRs 77–107. The 2026-10-17 quality survey
found the window since then unswept: 38 PRs in 108–249 carry Codex
comments (~110 total; full per-PR inventory in the tracking issue).
Note the connector bot relays OWNER replies as top-level comments too
(no `in_reply_to_id`) — presence of a comment is not evidence of an
open finding.

**Fixed this sweep (verified unaddressed in-tree, then fixed — see the
`sisyphus/review-debt-sweep` branch):**

| PR | Priority | Finding | Fix |
|----|----------|---------|-----|
| 233 | P1 | `ccid-pcsc-host/LICENSE` is an abbreviated notice — GPLv2 requires the complete text travel with the published crate archive | LICENSE = preamble + byte-exact canonical GPL-2.0 text (md5 `b234ee4d69f5fce4486a80fdaf4a4263` verified) |
| 226 | P1 | `hil-bench.yml` rollup job: job-level `permissions` omits `contents: read` — checkout gets NO repo access | `contents: read` added alongside `issues: write` |
| 226 | P2 | empty manual `rollup_issues` dispatch input falls through to the nightly repo variable (`\|\|`) | variable arms scheduled runs only; empty manual input = "none" |
| 227 | P2 | `status_rollup.py` reads `comments[-1]` of page 1 — permanently the 100th comment once an issue crosses 100 comments (digest compares stale data) | `fetch_last_rollup` paginates to the last page; 4 new regression tests (`FetchLastRollupPaginationTests`) |
| 226 | P2 | duplicate of the #227 pagination finding on the same line | same fix, same tests |

**Flagged follow-up (not this sweep):** the repo-ROOT `LICENSE` is the
same abbreviated notice — same GPLv2 §1 reasoning applies to source
distribution of the whole tree; owner call whether to expand it.

**Remaining window (P1-deferred rule → tracking issue):** PRs 108–249
beyond the five above are UNVERIFIED (comments exist; addressed-status
unknown — several PRs show owner-relayed replies like #229/#231/#236
which read as closed). Filed as a tracking issue with the full
inventory; the next sweep verifies each against the tree per the
standard procedure. Do NOT assume the window is clean.

---

## UNADDRESSED (0)

_None — all 53 rows verified against the tree and closed with commit-hash evidence._

---

## ADDRESSED (53)

| PR | Priority | Feedback summary | Status | Suggested action |
|----|----------|------------------|--------|------------------|
| 79 | P1 | Flash Xtensa apps into the OTA slot (0x40000), not otadata@0x30000 | **ADDRESSED** | `build.sh:140,151,162` — `FLASH_OFFSET="0x40000"` with "(Codex #79 P1)" comments on all three M5 boards |
| 79 | P2 | Create TARGET_DIR before writing the sdkconfig stamp | **ADDRESSED** | `build.sh:283` — `mkdir -p "${TARGET_DIR}"` immediately before the stamp `cp` |
| 79 | P2 | Missing stamp + existing caches must invalidate (unknown provenance) | **ADDRESSED** | `build.sh:219-226` — no-stamp → scan esp-idf-sys CMakeCaches → STALE=1 → drop before build |
| 81 | P2 | Reader-local replies (GET UID / pseudo-APDU SW) must not count apdu_rx | **ADDRESSED** | `ccid_handler.rs:370-371,388` — "no card I/O, so no rx counting (Codex review on #81)"; rx counted only after successful transmit (`:470`) |
| 81 | P2 | Refresh uptime at dispatch (not only card-poll-gated) before 0xD0 answers | **ADDRESSED** | `ccid_serial_server.rs:202-204` dispatch-time `refresh_diagnostics` citing "Codex review on #81"; regression test `uptime_refreshes_under_continuous_non_poll_traffic` (`:680`) |
| 82 | P1 | Erase otadata when flashing ota_0 so the bootloader stops booting stale ota_1 | **ADDRESSED** | `build.sh:302-306` — `erase-region 0x30000 0x2000` after write-flash, comment cites "Codex review on #82" |
| 85 | P1 | Define SCRIPT_DIR before expanding it (set -u crash) | **ADDRESSED** | `build.sh:21` assigns SCRIPT_DIR before any expansion (workspace pin at `:29`); `--help` path clean |
| 85 | P1 | Use `CONFIG_MAIN_TASK_STACK_SIZE` (not the nonexistent ESP_MAIN variant) in sdkconfig.wallet-test | **ADDRESSED** | `sdkconfig.wallet-test:6` — `CONFIG_MAIN_TASK_STACK_SIZE=16384`; file is git-tracked |
| 85 | P2 | Configure bit-bang pins INPUT_OUTPUT_OD so ACK/idle sampling reads the line | **ADDRESSED** | `pn7160_bitbang.rs:23-25` — `GPIO_MODE_INPUT_OUTPUT_OD` with explanatory comment |
| 85 | P1 | Stamp/clean esp-idf-sys cache when the **IDF version pin** changes (stamp is sdkconfig-only) | **ADDRESSED** | `3effa7f` — `build.sh` stamp body = `# esp_idf_version:` header (parsed from Cargo.toml metadata) + sdkconfig; version bump with unchanged sdkconfig now drops the cmake caches |
| 85 | P2 | **CORE_SET_CONFIG_RSP status is byte 0**; code read byte 1 and mock pushed `[0x01, 0x00]` (= REJECTED) | **ADDRESSED** | `ed0ed5e` — `crates/pn7160-nci/src/lib.rs:141` reads `payload[0]`; mocks corrected |
| 85 | P2 | Bit-bang probe must poll `read_scl()` with timeout (clock stretching) before sampling ACK | **ADDRESSED** | `34ac464` — `pn7160_bitbang.rs` `scl_high_bounded()` at every SCL rise (UM10204 §3.1.9), bounded ~320 µs, stuck line logs + reads as NAK |
| 85 | P2 | Install a logger before `pn7160-bitbang` diagnostics (all output discarded today) | **ADDRESSED** | `3effa7f` — `EspLogger::initialize_default()` before the first `log::warn!` |
| 85 | P2 | Cycle VEN before the bit-bang address probe (chip is in power-down on cold boot → NAK is meaningless) | **ADDRESSED** | `34ac464` — `ven_wake()` runs the raw v10raw sequence (high 10 ms, low 50 ms, high 50 ms) before any probing; module outcome table updated |
| 85 | P2 | build.rs should watch the **resolved git ref**, not `.git/HEAD` (commit advance leaves HEAD unchanged → stale FW_GIT_REV) | **ADDRESSED** | `3effa7f` — `rev-parse --git-dir` (worktree-aware) + symref resolution + packed-refs, existence-guarded; bench-proven: a commit marks the package Dirty on the ref file |
| 85 | P2 | v10raw delays are raw ticks (`vTaskDelay(10)/(50)` = 100/500 ms at HZ=100, not 10/50 ms) | **ADDRESSED** | `3effa7f` — all sites route through `delay_ticks(ms)` = `ms * configTICK_RATE_HZ / 1000` (pdMS_TO_TICKS expansion) |
| 85 | P2 | IRQ-wait budget counts µs while `delay_ms(1)` sleeps one 10 ms tick (HZ=100) → 200 ms budget ≈ 2 s | **ADDRESSED** | `3effa7f` — `pn7160_i2c.rs` counts `RTOS_TICK_US` (10 000) per iteration |
| 85 | P2 | ven-never constructor never drives VEN high (chip stays in power-down; experiment always fails) | **ADDRESSED** | `0dabde5` — `gpio_set_level(VEN_PIN, 1)` in the ven-never constructor with the Codex-PR-85 comment |
| 85 | P2 | verdict-C recovery re-runs baseline `ven_cycle()` instead of the verdict-aware `ven_retrigger` | **ADDRESSED** | `0dabde5` — `pn7160_bringup.rs:196` health-probe NAK path calls `ven_retrigger(t)` |
| 85 | P2 | v10raw no-op ISR can storm on warm reset (IRQ already high when handler added); production ISR quenches | **ADDRESSED** | `3effa7f` — `dummy_isr` calls `gpio_intr_disable(IRQ)`, same contract as `pn7160_i2c.rs::dummy_irq_isr` |
| 85 | P2 | Install a logger before pn7160-bringup diagnostics | **ADDRESSED** | `pn7160_bringup.rs:73` — `crate::netlog::init()` restored before the FWID line; `netlog.rs:45-47` installs a real boxed logger |
| 86 | P1 | Hold CLOCK_LOCK for each test's full lifetime (16-thread flake reproduced: 2750 vs 750 cycles) | **ADDRESSED** | `6f3d61c` — `dwt_watchdog.rs` helpers take `&mut ClockGuard`; each test acquires the lock for its full body, compiler-enforced |
| 86 | P1 | Build the HIL firmware with a checked-in sdkconfig | **ADDRESSED** | `sdkconfig.wallet-test` is checked in; `board.py:444` uses `ESP_IDF_SDKCONFIG_DEFAULTS` (coherent defaults flow) |
| 86 | P1 | Emit the FWID marker (build.rs stamps + firmware prints it) | **ADDRESSED** | `build.rs:40-41` emits FW_GIT_REV/FW_BUILD_TS; every main prints `FWID <name> rev=…` (bringup `:75`, v10raw `:21`, actdiag `:33`, m1 `:14`, ccid `:51`, main `:601`); conftest verifies via `BootMarker.parse_fwid` |
| 86 | P1 | (Re)resolve esp-idf-sys output paths after the build, not only at import | **ADDRESSED** | `board.py:87-108` — lazy `_esp_idf_sys_out()` re-resolves when the PT is missing; picks max-mtime among valid candidates |
| 86 | P1 | `pytest.config` doesn't exist on modern pytest → the 3 `--test-firmware` tests are **always skipped** | **ADDRESSED** | `2123e1b` — options read via fixture/hook receiving `config` (`test_nucula.py:25` documents the fix) |
| 86 | P2 | `read_diag.py`: `argparse` never imported → NameError on **every** invocation | **ADDRESSED** | `ed0ed5e` — `scripts/read_diag.py:15` imports argparse |
| 86 | P1 | Flash the bootloader when switching wallet → our firmware | **ADDRESSED** | `aaa4076` — `conftest.py:100`/`:114` pass `full=True` in `flashed_firmware`/`flashed_ccid_firmware`; full path writes bootloader@0x0 + PT + ota_0 (`board.py:320-327`, bootloader-missing now raises) |
| 86 | P1 | Erase otadata (or verify exact FWID rev) when flashing ota_0 in the HIL flow | **ADDRESSED** | `aaa4076` — `board.py:330-343`: `erase-region 0x30000 0x2000` after every ota_0 write in `flash_and_boot` (both full and PT-only paths), `RuntimeError` on failure |
| 86 | P1 | Back up (or identify) unknown firmware in `pretest_check()` before any HIL flash | **ADDRESSED** | `aaa4076` — `board.py:411-426` gate + `:428-507`: 4 KB peek @0x40000, sha256 vs persisted hash log + wallet-image offset 0x10000; unknown content gets a full 4 MB read-flash backup to /tmp and BLOCKS the session if the backup fails |
| 86 | P1 | Start console capture **before** each reset in the boot-verify ladder | **ADDRESSED** | `aaa4076` — `board.py:374-399`: `cap.connect()` before each ladder rung (esptool rung reopens on return while the chip still boots — esptool needs exclusive port); eager `connect()` added (`console.py:49-55`) |
| 86 | P2 | Responsiveness test must actually probe the chip (esptool flash-id), not just stat the port | **ADDRESSED** | `aaa4076` — `test_nucula.py:31-43`: asserts `board.is_responsive()` (esptool flash-id) in addition to port existence |
| 86 | P2 | Sustained-ACK test demands 5×`ACK @0x28` in 30 s; healthy fw emits it once, then heartbeats per 60 s | **ADDRESSED** | `aaa4076` — `test_nucula.py:106-125`: counts `ACK @0x28` + `PN7160 still ACKing` heartbeats over 130 s (two 60 s intervals), asserts ≥2; failure twin `stopped ACKing` added (`console.py:126-129`) |
| 86 | P2 | `--flash-binary` registered but never read — fixture always rebuilds | **ADDRESSED** | `aaa4076` — `conftest.py:90-97`: read via `request.config.getoption("--flash-binary")`, flashed without a rebuild |
| 86 | P2 | `--vid/--pid` parsed but never passed to device discovery (hard-coded VID list wins) | **ADDRESSED** | `aaa4076` — `read_diag.py:27-41` `find_ccid_device(vid, pid, bus, addr)`; `:151-152` threads the parsed args through |
| 86 | P2 | Preserve the one-shot `NCI INIT LADDER OK` marker (buffer.clear() can consume it in the ACK test) | **ADDRESSED** | `5047291` — `console.py` keeps a cumulative `_history` (never cleared, `history_text()`); `test_our_firmware_nci_init` asserts the marker against history, so one landing in an earlier test's window is retained |
| 86 | P2 | Close/suspend the session ConsoleCapture before `fuser -k` (kills the pytest process itself) | **ADDRESSED** | `5047291` — `console.py` registers live captures (`suspend_all_captures()`); `board.py::_free_port` suspends them before fuser; captures reconnect lazily. pty-sim proof: open capture fd → holder SIGKILLed (rc 137); suspended → parent survives (fuser rc 1, no holders) and the reconnect captures |
| 86 | P2 | `--hil` must be registered once (combined-suite runs raise ValueError) | **ADDRESSED** | `ed0ed5e` — registered once in `tests/hardware/labgrid/conftest.py:131` only (verified: no other addoption matches) |
| 93 | P2 | Audit headline cites `dwFeatures=0x00010270` as reader identity; serial hosts actually get libccidtwin's `0x00010230` | **ADDRESSED** | `6f3d61c` — audit header now separates the internal constant from the host-visible libccidtwin value (evidence: `reference/CCID/src/ccid_serial.c:622`) |
| 93 | P2 | Distinguish truncated **wire** frames (never reach the handler) from direct handler input in the error_count story | **ADDRESSED** | `6f3d61c` — audit divergence item + `ccid_handler.rs` guard comment now split framing-level (NAK-counted, never dispatched) from CCID-level dwLength overclaim (error-counted) |
| 93 | P2 | Document that invalid `bProtocolNum` (>1) is stored, echoed, and silently T=1-fallback | **ADDRESSED** | `6f3d61c` — recorded as a deliberate §6.1.7 divergence in the audit (store-and-echo + T=1 arm; pcscd only sends 0/1/0xFF) |
| 94 | P2 | `settle` must actually gate the exchange read window (generous-timing claim was unverified) | **ADDRESSED** | `conformance_battery.py:119-177` (landed with #107, f035d9c) — idle counted only after `settle`, hard cap `settle+1.5`; docstring cites the #89 false flag |
| 95 | P1 | `flash_and_test.sh` calls `error`/`info` **before** they are defined → exit 127 under `set -e` | **ADDRESSED** | `ed0ed5e` — definitions at `:32-34` precede all calls (first possible call inside `detect_port`) |
| 95 | P2 | Reject ambiguous auto-detected ports (first glob match can flash the wrong board) | **ADDRESSED** | `ed0ed5e` — `detect_port()` collects matches, errors on 0 or >1, `ESPFLASH_PORT` overrides |
| 96 | P1 | Fuzz case must FAIL when the port dies and reopen fails (today: skip, no resync probe, counted as run → false PASS) | **ADDRESSED** | `ed0ed5e` — reopen result gates the case; 3-probe GetSlotStatus resync proof with bounded windows + recovery-latency report |
| 96 | P2 | Honor the slow-path window in recovery polling | **ADDRESSED** | Same exchange() rework — windows now settle-gated so 0.3–0.8 s responses are captured in-window (residual: `recovery_latency` uses `settle=0.2` ≈ 0.5 s window and `reset_input_buffer()` between probes leaves a narrow blind gap; consider `settle=0.6` there) |
| 98 | P1 | Presence never physically polled when commands arrive <500 ms apart with `inline_poll=false` (m5stick UART mains) | **ADDRESSED** | `6f3d61c` — `poll_if_due_after_response()` after the response flush in `serve_uart` (shared `poll_and_stash` with the idle path); #89 never-block-a-response intact; regression test included |
| 100 | P2 | Facade log truncation never sets the `~` marker (helper truncates + re-adds `\n` before the ring sees it) | **ADDRESSED** | `ed0ed5e` — `format_stamped_record` pushes `~` itself (the ring never truncates) |
| 100 | P2 | `stamp_ms` as u32 wraps at 49.7 days → misleading sequence-diagnostic timestamps | **ADDRESSED** | `6f3d61c` — widened to u64 through `format_stamped_record` + the esp_timer cast |
| 107 | P1 | **ICC status decoded inverted** (`& 0x07`, comment "0=absent 2=active"; CCID: 0=present+active, 2=no ICC) | **ADDRESSED** | `ed0ed5e` — battery decodes `& 0x03` with the correct mapping (`:218`, `:245`) |
| 107 | P1 | Deassert DTR/RTS after every nucula open (DTR-asserted holder latches boot:0x5 on reset) | **ADDRESSED** | `ed0ed5e` — `setDTR(False); setRTS(False)` after open and in `reopen()` (`:95-96`, `:119-120`) |
| 107 | P1 | Late responses across polling windows are lost (no seq accumulation) → in-cap recoveries read as NO RECOVERY | **ADDRESSED** | `510b797` — `conformance_battery.py:99-126`: seq-keyed `pending` dict; pre-drain (`:186-194`) stashes RDR frames BEFORE `reset_input_buffer` discards them; `_collect_response` pops the owning seq and surfaces late frames from earlier seqs — in-budget recoveries read as recoveries |
| 107 | P1 | Acquire `nucula-c3` + `m5stick` labgrid places before stopping pcscd / opening ports | **ADDRESSED** | `510b797` — `conformance_battery.py:546-553`: `labgrid-client -p` acquire of both places before `pcscd_stop()`/port open, `exit 2` on partial acquire after releasing what was held; released in the outer `finally` (`:577-578`) |

---

## Verification notes

- **PR 77**: file empty — no badged findings.
- **PR 107 items map to `conformance_battery.py`** (not `perf_ab.py`): the review names `power_on_expect`/`xfr_expect`/`reopen()`, all of which live there. All four P1s from the merged #107 head (`f035d9c`) are now closed: ICC-status decode + DTR-latch in `ed0ed5e`, late-response accumulation + labgrid acquisition in `510b797` (third refresh verified each site in the tree).
- **Skepticism cross-check vs `.omo/pr-triage.md`**: that prior triage marks PR 85 items 4/11/13/15, the PR 86 lump, and PR 98 as resolved; direct reads of `build.sh`, `crates/pn7160-nci/src/lib.rs`, `pn7160_i2c.rs`, `pn7160_v10raw.rs`, `board.py`, and `main.rs` contradict it. This table's UNADDRESSED verdicts for those items are backed by the quoted code sites above.
- **Spec check for PR 85 #11**: NCI CORE_SET_CONFIG_RSP = `[status, num_params, param_ids…]`; the crate's own `Frame::status()` doc (`lib.rs:138`) says SET_CONFIG_RSP leads with status — the `payload[1]` special case contradicts the file's own documentation.

---

## Refresh 2026-10-14 — open-PR sweep, PRs #158–#161 dumps

New sweep wave: `/tmp/opencode/pr-sweep/{158,159,160,161}.txt` against the open
PR heads. PR #159 (all 4 findings on `sisyphus/156-wtx-bound-timeext`, PR head
852bbd1) is fully dispositioned below; the shared-base-file findings split
assigned to PR #158's lane are tracked there (note: the `fix/pr158-codex`
commit c0e53b9 message lists "echo stash capacity" but its diff does NOT
contain that fix — it is dispositioned here, in the 159 lane).

| PR | Sev | Finding | Verdict | Evidence |
|---|---|---|---|---|
| 159 | P1 | Teardown `drain()` reads ONE frame; resync can queue several (late DATA, deactivate RSP+NTF, discover RSP) | **ADDRESSED** | `a29e695` — `reader::drain_link()` drains to empty, bounded ×`DRAIN_LINK_CAP`=16; used in the resync arm, `power_off` eager fallback, and end of `deactivate_to_discovery`; multi-frame mock tests added |
| 159 | P1 | Blocking teardown transaction accepts the FIRST non-NTF frame — a late DATA packet masquerades as the RSP | **ADDRESSED** | `a29e695` — `reader::transact_strict()` (send + poll until the frame answering THIS command, churn consumed) behind `deactivate_to_discovery` + `restart_discovery`; masquerade + bounded-timeout tests |
| 159 | P1 | Echo stash `[u8; 2+261+3]`=266 < 274 max wire frame — `arm()` silently truncates max XfrBlock echoes | **ADDRESSED** | `30b40f7` — stash is `[u8; MAX_FRAME_SIZE]`; `full_size_xfrblock_echo_survives_the_stash_verbatim` locks a 274-byte echo round-trip |
| 159 | P2 | XfrBlock time extension emitted as SlotStatus (0x81) instead of the in-flight command's response type | **ADDRESSED** | `a29e695` — interim is `RDR_to_PC_DataBlock` (0x80), CCID Rev 1.1 §6.1.4; byte-lock test updated; host tolerance verified in `reference/CCID/src` (ReadSerial type-agnostic, commands.c:1598 keys on bStatus) |
| 159 | P2 | `wtx_hammer.py` exits on ANY second frame — interim treated as final, real response discarded by next `reset_input_buffer()` | **ADDRESSED** | `a29e695` — `final_index()`: terminate only on a non-time-extension reader frame with the expected bSeq; echo-only timeout counts as no-response; interim check accepts 0x80+0x81 |

# Codex Review Sweep — 2026-10-14 round (PR 158 + follow-ups)

Scope: `/tmp/opencode/pr-sweep/158.txt` (PR #158, merged d4666e2) plus the bot's
round-2/round-3 findings on the fix PRs themselves. All items verified against
the tree by reading the flagged code; each row cites its landing commit.

| PR | Finding | Verdict | Evidence |
|---|---|---|---|
| 158 | P1 tick-vs-ms deadline (`ccid_serial_server.rs:173`) | ADDRESSED | c0e53b9 — `response_window_ticks(configTICK_RATE_HZ)` (pdMS_TO_TICKS expansion); host tests lock 100 Hz → 250 |
| 158 | P1 SPP deadline sampled pre-handler (`spp_server.rs:1148`) | ADDRESSED | c0e53b9 — `pump_rx<F: Fn() -> u32>` sampled per Respond after `feed_byte` |
| 158 | P2 parked retry bypasses expiry (`spp_server.rs:365`) | ADDRESSED | c0e53b9 — `SppLink::park(…, Option<deadline>)` + `pending_expired` wraparound-safe retry drop |
| 158 | P2 stale 0xD1 flag on late-drop (`ccid_serial_server.rs:372`) | ADDRESSED | c0e53b9 — `record_late_response()` consumes the flag |
| 158 | P1 drain-time stamping of queued frames (`main.rs:212`, round 2) | ADDRESSED | #168 ab30919 → refined #174 eb70765 — arrival floors advance only on drain evidence (short/empty read); UART drain = single pre-dispatch floor |
| 158 | P2 parked-0xD1 flag outlives its packet (`spp_server.rs:1400`, round 2) | ADDRESSED | #168 9d164b4 → reworked #174 24f5e97 — intent rides in `SppLink.pending_snapshot`, consumed only by the retry that writes the bytes |
| 168 | P1 floor advances to last_dispatch (round 3) | ADDRESSED | #174 eb70765 |
| 168 | P2 replacement park inherits 0xD1 reboot (round 3) | ADDRESSED | #174 24f5e97 |

Note: the 2026-10-14 brief for PR 158 listed a fifth finding (266-byte echo
stash / `arm()` truncation) that does NOT exist in the PR-158 review — it was
misattributed from PR 159's sweep (`159.txt`). PR 159's own brief tracks it.

Open follow-ups: #172 (bench hardware verification of #153 + floors),
#173 (esp32-build matrix lacks m5stick-spp/wifi-ccid; no esp32 clippy CI gate).

*2026-10-14 second refresh (post-merge rounds for PRs 159–162)*: PR #159's
four in-merge fixes were dispositioned above (a29e695/30b40f7); the
remaining three closed as: deadline-growth + bridge-test serialization →
PR #179 e3bab63; FWITOX restore → issue #180 (Reference-First: the
extended-tag CORE_GET_CONFIG shape is unverified). PR #160: five findings
superseded by the #158/#168/#174 main fixes (the branch predated them);
F-1/F-2/F-3 verified genuinely fixed in the merged tree (handler + tests
present); auto-power-off timing corrected in #179 dc8f796 (verified
against upstream pin 6cadd81); per-command window → issue #181.
PR #161: all three findings superseded by c0e53b9-era main fixes.
PR #162: README stale claim fixed in #179 2305e50. Every finding across
158–168–174–179 now carries a reply on its PR with a commit hash or an
issue number.

# Codex Review Sweep — 2026-10-15 round (merged-PR gap: 111–191)

Scope: the merged PRs since the last full sweep (77–107) NOT already
dispositioned by the 2026-10-14 refreshes (which covered 158–162, 168,
174): PRs 111, 116, 145, 148, 150, 169, 184, 185, 187, 188, 190, 191.
Dumps in `/tmp/opencode/pr-sweep2/`. Every item verified against main at
`0ce8667` by reading the flagged code. PRs 174/175/178/179/186/189 carry
no badged Codex findings. 31 findings total.

**Totals this round: 17 ADDRESSED, 14 UNADDRESSED/partial → issues
#195–#198. Every PR carries a disposition reply.**

| PR | Sev | Finding | Verdict | Evidence |
|---|---|---|---|---|
| 111 | P1 | MCU feature missing from CT30/K30 legs | ADDRESSED | 7263087 — full `stm32f469,profile-…` legs + check_release_config.sh pairing guard |
| 111 | P1 | Release checkouts lack submodules | ADDRESSED | `submodules: true` on both release.yml checkouts |
| 111 | P2 | verify-reproducibility example drops MCU | ADDRESSED | `PROFILE="${1:-default}"`; examples use `default` |
| 116 | P1 | ARM target not installed for pinned toolchain | ADDRESSED | rust-toolchain.toml `targets = [...]` |
| 116 | P1 | C3 nightly default for xtensa | ADDRESSED | per-dir toml removed (67bcfbc, one-Rust-version) |
| 116 | P1 | rust-src missing for pinned nightly | ADDRESSED | same removal; fork ships rust-src |
| 145 | P2 | wire-silence tail accepts control bytes | ADDRESSED | test rejects all but CR/LF/TAB (comment cites Codex #145 P2) |
| 145 | P1 | ESP_LOG_NONE suppresses the FWID banner | ADDRESSED | ordering C-silence→EspLogger→FWID→Off; HIL-proven; inline comment |
| 145 | P2 | rust-src for dated nightly (HIL) | ADDRESSED | nightly retired |
| 145 | P1 | HAL backport in compiled vendor | **UNADDRESSED → #195** | vendor/esp-idf-hal path-patch live; no canonical fork exists |
| 145 | P2 | silence check: port-drop = false PASS | PARTIAL → #197 | reopen-retry landed; quiet window not restarted after reconnect |
| 148 | P2 | precompiled-std doc claim | **UNADDRESSED → #198** | AGENTS passage unchanged |
| 150 | P2 | mutable `esp` alias for bench builds | **UNADDRESSED (low) → #198** | board.py:605 alias; CI pins via espup -v |
| 150 | P2 | build_firmware lacks espup env | **UNADDRESSED (low) → #198** | env has RUSTUP_TOOLCHAIN only; loud-failure mitigation |
| 169 | P2 | apdu() wraps Lc >255 | **UNADDRESSED → #196** | `data.len() as u8` live in ccid-pcsc-host |
| 184 | P1×2 | detached F469 fails nightly instead of skip | ADDRESSED | SKIP≠FAIL #183: dut_absent_reason gates every leg |
| 184 | P2 | silent place-release failure | **UNADDRESSED → #197** | release check=False, rc ignored |
| 184 | P1 | unsafe nucula CDC probe on schedule | PARTIAL → #197 | broker fast path (#190); raw opener still pyserial-defaults |
| 185 | P1 | thread timeout bypasses teardown | ADDRESSED | #186 `--timeout-method=signal` + 45m job cap |
| 185 | P1 | bench lock not gating CCID suite | **UNADDRESSED → #197** | test_ccid_hil has no bench_lock dependency |
| 187 | P1 | runbook hard-codes bench host | **UNADDRESSED → #198** | tools/hil/README.md re-registration |
| 187 | P1 | hand-maintained device state in AGENTS | ADDRESSED | generated STATUS.md doctrine (#183); legacy table is historical |
| 187 | P1 | service must ExecStart runsvc.sh | **UNADDRESSED → #198** | unit ExecStarts Runner.Listener directly |
| 188 | P2 | F469 skip gate matches VID:PID not serial | **UNADDRESSED → #197** | `046a:003e in lsusb` gate; F746 shares it |
| 188 | P2 | SystemExit escapes absence gate | **UNADDRESSED → #197** | resolve raises SystemExit; `except Exception` misses it |
| 188 | P2 | pcscd pause before m5stick UART probe | UNVERIFIED → #197 | folded into the cluster |
| 190 | P1 | broker check before pausing pcscd | ADDRESSED | #190 broker-aware fast path |
| 190 | P2 | 'Nucula CCID' substring matches wifi IFD | **UNADDRESSED → #197** | substring match live |
| 191 | P2 | install docs point at the unit | ADDRESSED | tools/hil README system-unit pass (2026-10-15) |
| 191 | P2 | lint filter misses scripts/ruff inputs | **UNADDRESSED → #198** | filter lacks scripts/**, ruff.toml |

---

## Sweep 4 FINAL (2026-10-18) — PRs 108–270: closed

Full-window verification at HEAD `62f9f9d` (111 findings, 44 PRs, three
parallel verification passes; every disposition HEAD-quoted — full
tables in Amperstrand/pr-review-audit `ccid-sweep-4-report.md` and the
[#252 checkpoint](https://github.com/Amperstrand/ccid-firmware-rs/issues/252)).

**Totals (reconciled 2026-10-18, post-merge Codex P2 on #279): 111
classified comment-rows = 110 UNIQUE findings — the #222 PN532-log P1
was verified in two chunks and counted once. 83 resolved at HEAD
(ADDRESSED/ALREADY-FIXED/OBSOLETE, including the #258 doc trio via
main's `5fa216d`) + 27 unique STILL-ACTIONABLE = 110. Every
still-actionable row has exactly one destination:**

| Destination | Findings |
|---|---|
| Fixed in #277 (`db59b2d`) | #269 dwLength wrap P1, #222 PN532 wire log P1, #259 ×3 (probe default/compare/stopbits), #230 IRQ-order, #237 cat guard — 7 rows |
| Fixed in #279 (`1a45f5f`, rebased `48e3bd7`) | #111 example, #150 residual doc, #162, #187, #191, #206 ×3 — 8 rows (the #258 ×3 trio was superseded at rebase by main's `5fa216d`, which fixed the same passages) |
| Tracked #275 (bench lane) | #192 ×5 (m5stick_lcd), #230 BusPins |
| Tracked #276 | #269 PIN-counter bypass |
| Pre-tracked #180 / #183 | #159 FWITOX, #234 unverified stamp |
| ALREADY-FIXED / OBSOLETE (dispositions replied) | #269 CYCCNT, #270 --names |

All 28 still-actionable threads replied with disposition + evidence;
PRs #250/#253/#254 carried zero findings. The residual-sweep window is
CLOSED — future sweeps re-run from the latest merged PR per the
standard procedure.

---

# Codex Review Sweep — Triage (2026-10-21, post-rule-0 era)

Scope: PRs **#321–#391** (72 dumps in `.omo/pr-sweep/`, 26 carried findings, **103 items**).
Tree at `a2b2d5b7` + the fix branches of this window.

**Totals: 103 items — 97 ADDRESSED, 2 VERIFIED-OPEN, 4 ANALYSIS (all six in #394).**

Method: (a) per-PR fix-commit citation audit (`git log --grep="#<pr>"` — every finding-carrying
PR has named follow-up fixes, the post-rule-0 lanes sweeping their own rounds); (b) two deep
file verifications — `tests/hardware/nfc/j3r180_gpg_lifecycle.py` (#325/#329/#333/#341
clusters: ledger-required-before-auth, identity-level CPLC entries, rollback-aborts, status-only
read-only — fixed in `ca4387bb`, `454604b1`, `afa1cde9` with inline `Codex P1 on #N` markers)
and `tests/hardware/nfc/gempc_t1.py` (#347's 21: SC-guard at the transceive boundary,
zero-risk CLI allowlist, seq-matched replies, flock-on-exception, framing-desync — fix rounds
r1–r7 named in commits `892f12d7`…`36a47db2`); (c) per-finding verification of the open set.

**Open set (all #390, tracked in #394):**
- **VERIFIED OPEN**: `union_matrix.py --filter <no-match>` prints `[]` exit 0 — contradicts its
  own documented contract (line 32); a typo'd dispatch filter silently skips the matrix job
  (vacuous green).
- **VERIFIED OPEN**: `union-matrix.yml:95` interpolates `${{ inputs.combo-filter }}` directly
  into the shell command — route through an env var.
- ANALYSIS ×2: matrix completeness vs build.sh's board table; feature validation reads only
  `[features]` (implicit optional-dep features unvalidated).

**#391 — rule-0 miss (merged ahead of checks)**: the bot review never landed pre-merge and the
`python-collect` check went FAILURE on the resulting main (`F401` unused `os` + `F841` unused
`deadline` in `tests/hardware/nfc/test_vpicc_table.py`) — caught by the local CI gate during
this sweep's verification runs; fixed in #393. Flagged on #391 for the audit trail.

Mechanics note: thread-reply REST endpoints 404 for these PRs' threads — lane triage replies
live in the PR conversation comments (issues API), not thread replies; sweeps must check both.

---

# Codex Review Sweep — Addendum: gap range #285–#319 (2026-10-21, same window)

Closes the record gap between the prior sweep's end and the #321–#391 section above.
34 findings across 10 PRs — **34/34 ADDRESSED**:

- #300 ×5, #310 ×2, #315 ×1, #317 ×1, #318 ×1 — the local-gate lane's own PRs, each
  fixed+replied in its round (#311, #316, #318, #319 and PR-conversation replies).
- #287 ×2 (`af7ece9a`), #295 ×2 (retire-264 follow-ups), #297 ×3 (`0d3d293e` + merge),
  #299 ×15 (bench rounds through `fix(#313)`/`fix(#314)`) — citing-commit evidence.
- #289 ×2 (defer LCD redraws / transition updates) — no citing commit, verified by
  mechanism at main: `m5stick_lcd.rs` lines 18 + 596–603 (dirty-flag lazy redraw,
  `try_lock`-only presence re-push every poll — landed via `e72ccd0e`/`af7ece9a`
  for the same-class #287/#281 findings).

---

# Codex Review Sweep — range #395–#566 (2026-11-12, post-hardware-absence window)

First sweep since the 2026-10-21 addendum. 115 merged PRs in range, 28 carried
bot findings (~57 total): **52 ADDRESSED / 3 fixed in #569 / 1 deferred to #570 / 1 addressed-by-triage**.

## ADDRESSED (verified; nearly all carry citing comments)

- **#512** ×5 (fwt_arm_probe): raw-timer-readback verdict (#519), f[4] payload,
  resolve()-returns-str, Part10 `>I`, INCONCLUSIVE verdicts — every fix cites its finding.
- **#461** ×4 (OTA rollback): `ota_validity.rs` gate + evidence-after-send +
  `if sent` UART guard + `GATE_TEST_LOCK` test isolation.
- **#425** ×4 + **#439** make_bundle item (bundle format): bootloader offset
  DERIVED per chip with contradiction refusal, complete-ESP32 refusal, STM32
  layoutless shape, `boot_signature_reject` CLI+manifest.
- **#514** ×3 (HIL-CI-PRACTICES doc): restore-as-failure-only, per-PR concurrency
  vs bench serialization, unit-gating adoption gap — the doc now teaches all three.
- **#496** ×3 (guard times): N=0 reprogram, ResetParameters restore, RM0090-verbatim
  reference-derived mapping.
- **#478** ×3 (fuzz-nightly): cutoff in jq, full-window paginated probe, canary queue self-heal.
- **#515** ×2 (bench_window trap release), **#498** ×2 (pending_baud_change),
  **#495** ×2 (OTA endpoint resolution doc), **#483** ×2 (broker frame-gap
  reference-lock "Codex P1 on #483" + shared partial-frame predicate),
  **#402** ×2 (COMBO_FILTER via env — the old sweep's VERIFIED-OPEN item, since fixed).
- **#439** P1 (bundle-id bypass): byte-anchored — check 1 recomputes every target
  sha256 before the same-id idempotent bypass.
- Singles: **#531** (cadence probe 16-byte D3, c6440f6e), **#530** (dirty-tree refusal),
  **#513** (contact-slot Abort split), **#509** (JavaCard RESET silence, cites P1),
  **#490** (build.sh bootloader-by-chip), **#487** (failed reconnect = unsuccessful),
  **#486** (shlex.split), **#457** (both time-extension shapes), **#456**
  (coordinated-restart failure fails the soak), **#441** (anchored .gitignore).
- **#428** (PN532 reset-in-self-test): ADDRESSED-BY-TRIAGE — the landed code
  consciously re-inits in the stateless self-test with an explicit rationale
  comment (pn532_driver.rs:314-320); revisit only if a serving-path self-test
  ever resets a live session.

## OPEN → fixed in PR #569

- **#500 P2**: `--verbose` declared + documented, never wired → now prints
  per-exchange hex dumps.
- **#500 P2**: runbook stage 2 consumed `cherry.json` that nothing created →
  stage 1 now writes it.
- **#439 P2**: `flash_bundle.py` target-path containment (resolve + refuse
  escapes before digest; escape-REFUSED/negative-clean validated).

## OPEN → deferred to tracking issue #570

- **#409 P1**: virtual-card.yml unmanaged-Python before pip (runs green on the
  current runner image; environmental-robustness debt).

Sweep mechanics: `scripts/codex_sweep.sh` over the 115-PR gap (empty files =
no bot pass, consistent with the bot reviewing head-push windows); triage by
tree-read at current main, not keyword-grep (protocol §"How to sweep").

---

# Codex Review Sweep — range #576–#601 (2026-11-23)

23 merged PRs in range (the post-virtualization wave: bench fixes, OTA/
rollout gates, NFC-lab docs, the virtualization stack #576–#601 incl.
sibling-lane work): **0 bot findings — the reviewer produced no review
on ANY PR in the range.** Combined with the #395–#575 sweep (which
itself saw the bot engage only through ~#515), the bot has effectively
been dark since late October. Rule-0 merges in this period all rode the
0b self-review fallback with posted records. OWNER NOTE: if the Codex
reviewer is expected to gate merges, its integration needs a look (it
may have lost its trigger/token); if 0b is the accepted mode now, the
AGENTS rule-0 text should say so explicitly.
