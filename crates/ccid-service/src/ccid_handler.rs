//! Thin CCID handler wrapper (docs/PERF_AND_DRY_STRATEGY.md §3.1):
//! command dispatch, slot lifecycle, escapes, parameters and the
//! APDU-level pipeline live in the shared, transport-agnostic
//! `ccid-core` handler ([`CcidHandlerCore`]); this wrapper keeps the
//! ESP32-specific T=1 endpoint routing (`t1.rs`, the libccidtwin TPDU
//! path) wired around it. Wire behavior is byte-identical to the
//! pre-extraction monolith (conformance-battery gate, #92 fuzz suite).

use crate::ccid_types::{
    build_bstatus, CcidHeader, SlotState, CCID_HEADER_SIZE, CMD_NOT_SUPPORTED,
    COMMAND_STATUS_FAILED, COMMAND_STATUS_NO_ERROR, ICC_NOT_ACTIVE, PC_TO_RDR_ESCAPE,
    PC_TO_RDR_XFR_BLOCK, RDR_TO_PC_DATABLOCK, RDR_TO_PC_ESCAPE,
};
use crate::nfc::{CardDriverAdapter, NfcDriver, PresenceState};
use crate::t1::{self, elapsed_ms_since, now_us, FeedResult, T1Endpoint, MAX_RELAY};
use crate::turnaround::TurnaroundStats;
use card_interface::{FrontendDiagnostics, FrontendErrorKind, FrontendHealth, FrontendStatus};
use ccid_core::handler::CcidHandlerCore;
use ccid_core::response::{write_message, write_slot_status};
use ccid_core::Diagnostics;

/// Optional card-presence sink installed by the firmware bin (the
/// t_72e1e2ed boundary inversion of the old direct
/// `m5stick_lcd::set_card_present` call): the handler pushes the
/// card-present line on every presence poll. The M5StickC-Plus LCD main
/// installs a forwarder to its screen (#275 defect 3 — the setter had
/// zero production callers, so the screen rendered `card: ---` all
/// session); host tests install a counter to keep the wiring
/// regression-covered. Unset = inert, exactly the old non-lcd stub.
static CARD_PRESENCE_SINK: core::sync::atomic::AtomicUsize =
    core::sync::atomic::AtomicUsize::new(0);

/// Install the firmware-side card-presence observer (e.g. an LCD status
/// screen). Call before serving; `sink` must be thread-safe (called from
/// the serve loop).
pub fn install_card_presence_sink(sink: fn(bool)) {
    CARD_PRESENCE_SINK.store(sink as usize, core::sync::atomic::Ordering::SeqCst);
}

fn push_card_presence(present: bool) {
    let raw = CARD_PRESENCE_SINK.load(core::sync::atomic::Ordering::SeqCst);
    if raw != 0 {
        // Sound: stored by `install_card_presence_sink` from a `fn(bool)`.
        let sink: fn(bool) = unsafe { core::mem::transmute(raw) };
        sink(present);
    }
}

// GEMPC: idVendor: 0x08E6 iManufacturer: Gemplus idProduct: 0x3437 iProduct: USB SmartCard Reader
const FIRMWARE_VERSION: &[u8] = b"GemPC Twin ESP32 1.0\0";

/// Issue #54: escape-negotiated link baud switch. Escape payload
/// `[0x05, code]` asks the reader to move the serial link to
/// `BAUD_TABLE[code]`; the reader ACKs at the CURRENT baud (payload
/// `[0x05, code, baud u32-LE]`) and latches the switch for the serve
/// loop, which executes it only after the ack fully clocked out
/// (ack-before-switch, same flush discipline as the 0xD1
/// ack-before-panic). Modeled on the ONLY speed negotiation in
/// libccid's serial driver — GemCoreSIMPro2's 9600→115200 dance:
/// probe at the current speed, `CmdEscape {0x01, 0x10, 0x20}`, host
/// pauses 250 ms, host `cfsetspeed` (reference/CCID/src/ccid_serial.c,
/// OpenSerialByName GEMCORESIMPRO2 arm). Stock libccidtwin ends that
/// function in a hardcoded `cfsetspeed(B115200)` for every serial
/// reader, so this escape stays INERT against pcscd until an upstream
/// speed knob lands (issue #54 host-side ceiling) — direct-serial
/// tooling exercises it today.
pub const ESCAPE_SET_BAUD: u8 = 0x05;

/// Issue #54 baud codes: `BAUD_TABLE[code - 0]` → baud rate. Index 0
/// is the link default (115200 — a re-negotiation back to it is legal
/// and self-heals a half-switched link); the tail covers the issue's
/// 921600 target and the FTDI FT232 ceiling (3 Mbaud). ESP32 UART
/// tolerates all of these; the HOST bridge is the real constraint.
pub const BAUD_TABLE: [(u8, u32); 9] = [
    (0x00, 115_200),
    (0x01, 230_400),
    (0x02, 460_800),
    (0x03, 576_000),
    (0x04, 921_600),
    (0x05, 1_000_000),
    (0x06, 1_500_000),
    (0x07, 2_000_000),
    (0x08, 3_000_000),
];

/// Resolve a #54 baud code to its rate (`None` = unknown code → the
/// escape answers CMD_NOT_SUPPORTED and the link stays put).
pub fn baud_from_code(code: u8) -> Option<u32> {
    BAUD_TABLE
        .iter()
        .find(|(c, _)| *c == code)
        .map(|(_, baud)| *baud)
}

/// Card-timeout status word, the SW libccid synthesizes host-side for
/// bError 0xF0 (reference/CCID/src/commands.c CCID_Receive "case 0xF0").
/// ONE definition for every failure path that answers a dead card —
/// the T=1 INF synthesis and the vpcd APDU arm (Codex #203 P1).
pub const CARD_TIMEOUT_SW: [u8; 2] = [0x64, 0x00];

pub struct CcidHandler<D: NfcDriver + FrontendDiagnostics> {
    core: CcidHandlerCore<CardDriverAdapter<D>>,
    t1: T1Endpoint,
    t1_armed: bool,
    /// Last frontend health seen by the serve-loop diagnostics refresh —
    /// the transition detector's memory (t_4864e74e: health changes are
    /// LOGGED once per transition, never per poll).
    last_frontend_health: Option<FrontendHealth>,
    /// #54: baud escapes are answered only on transports with a
    /// switchable link baud (the UART mains opt in; USB-CDC/SPP/TCP
    /// fall through to the core's CMD_NOT_SUPPORTED — an honest "no
    /// baud to switch" instead of an ack that does nothing).
    baud_escape_enabled: bool,
    /// #54: the latched baud from an accepted `[0x05, code]` escape —
    /// consumed once by the serve loop AFTER the ack clocked out.
    pending_baud_change: Option<u32>,
}

impl<D: NfcDriver + FrontendDiagnostics> CcidHandler<D> {
    pub fn new(nfc: D) -> Self {
        Self {
            core: CcidHandlerCore::new(CardDriverAdapter::new(nfc), FIRMWARE_VERSION),
            t1: T1Endpoint::new(),
            t1_armed: false,
            last_frontend_health: None,
            baud_escape_enabled: false,
            pending_baud_change: None,
        }
    }

    /// #54: opt the transport into the `[0x05, code]` baud-switch
    /// escape (call once from the UART serve path, before serving).
    pub fn enable_baud_escape(&mut self) {
        self.baud_escape_enabled = true;
    }

    /// #54: the baud latched by an accepted baud-switch escape — takes
    /// it exactly once (the serve loop executes the switch only after
    /// the ack is fully on the wire; a failed switch leaves the latch
    /// consumed — the host's re-open re-negotiates from 115200 anyway).
    pub fn take_baud_change(&mut self) -> Option<u32> {
        self.pending_baud_change.take()
    }

    /// Escape 0xD2 (issue #120): serve-loop stamp of the command
    /// turnaround (last command byte received → response flushed).
    pub fn record_turnaround_us(&mut self, us: u32) {
        self.core.driver_mut().1.record_turnaround_us(us);
    }

    /// Snapshot of the Escape 0xD2 counters.
    pub fn turnaround_stats(&self) -> TurnaroundStats {
        self.core.driver().1
    }

    pub fn take_snapshot_request(&mut self) -> bool {
        self.core.take_snapshot_request()
    }

    pub fn refresh_diagnostics(&mut self, uptime_ticks: u32) {
        self.core.refresh_diagnostics(uptime_ticks);
        // Frontend health logging (t_4864e74e): the uniform diagnostics
        // trait wired into the serve loop's existing refresh cadence.
        // Pull-not-push doctrine: a `log` facade line, never wire bytes
        // — on strict-wire builds the ceiling is Off, so this surfaces
        // only on diagnostic surfaces (ble/netlog/vpcd builds, host
        // tests). One line per TRANSITION, none per poll.
        let status = self.frontend_status();
        if self.last_frontend_health != Some(status.health) {
            log::warn!(
                "frontend health: {:?} -> {:?} (last_error={:?}, init_attempts={}, reinits={}, bus_errors={}, presence_polls={})",
                self.last_frontend_health.map(|h| format!("{h:?}")).unwrap_or_else(|| "unknown".into()),
                status.health,
                status.last_error,
                status.init_attempts,
                status.reinit_count,
                status.bus_errors,
                status.presence_polls,
            );
            self.last_frontend_health = Some(status.health);
        }
    }

    /// Pull the frontend diagnostics snapshot through the uniform
    /// trait surface (t_4864e74e) — the same data the transition logger
    /// and bench probes read.
    pub fn frontend_status(&self) -> FrontendStatus {
        self.core.driver().0.frontend_status()
    }

    /// Bring-up/stateless self-test through the uniform trait surface.
    pub fn frontend_self_test(&mut self) -> Result<(), FrontendErrorKind> {
        self.core.driver_mut().0.frontend_self_test()
    }

    /// Last health the transition logger observed (test/bench probe).
    pub fn last_frontend_health(&self) -> Option<FrontendHealth> {
        self.last_frontend_health
    }

    pub fn diagnostics(&self) -> &Diagnostics {
        self.core.diagnostics()
    }

    pub fn driver_mut(&mut self) -> &mut D {
        &mut self.core.driver_mut().0
    }

    pub fn diagnostics_mut(&mut self) -> &mut Diagnostics {
        self.core.diagnostics_mut()
    }

    pub fn record_nak(&mut self) {
        self.core.record_nak()
    }

    /// Presence poll — the one seam every serve path uses (serial
    /// server, SPP pump, classic mains). Also pushes current presence
    /// to the installed card-presence sink (t_72e1e2ed boundary
    /// inversion of the old direct `m5stick_lcd::set_card_present`
    /// call, #275 defect 3: the screen had zero production callers, so
    /// it rendered `card: ---` for the whole session). Inert until the
    /// firmware bin installs a sink; the display can never feed back
    /// into serving.
    pub fn check_card_change(&mut self) -> Option<bool> {
        let changed = self.core.check_card_change();
        // #444: the core latches the card-reset event for a session
        // lost WITHOUT removal (active-to-inactive transition — the RF
        // mid-exchange teardown). Disarm the T=1 route HERE, at event
        // time: process_command consumes the event only AFTER routing a
        // command, and the host's first post-event probe is pcscd's PPS
        // (`FF 01 FE`) which must echo as PPS, not feed the stale armed
        // endpoint (the #345 PPS-probe-kills-session shape — same
        // disarm, new trigger).
        if self.core.take_card_reset() {
            self.t1.reset();
            self.t1_armed = false;
        }
        push_card_presence(self.core.diagnostics().card_present);
        changed
    }

    pub fn slot_state(&self) -> SlotState {
        self.core.slot_state()
    }

    pub fn current_protocol(&self) -> u8 {
        self.core.current_protocol()
    }

    pub fn set_current_protocol(&mut self, protocol: u8) {
        self.core.set_current_protocol(protocol)
    }

    /// Test-only: live T=1 endpoint counters (#330 regression coverage).
    #[cfg(test)]
    pub fn t1_debug_ns(&self) -> (u8, u8) {
        self.t1.debug_ns()
    }

    pub fn presence_state(&self) -> PresenceState {
        self.core.presence_state()
    }

    pub fn sync_notifications(&self) -> bool {
        self.core.sync_notifications()
    }

    pub fn process_command(&mut self, ccid_msg: &[u8], response: &mut [u8]) -> usize {
        // libccidtwin T=1 wall fix (#101): at TPDU exchange level the
        // host's T=1 engine sends T=1 blocks (S-block IFSD requests,
        // I-blocks) as XfrBlock payloads. While SetParameters has armed
        // the route, they go through the local endpoint; the Relay path
        // re-enters the SAME shared APDU pipeline so unwrapped APDUs get
        // identical treatment. Everything else delegates to the core.
        if let Some(header) = CcidHeader::parse(ccid_msg) {
            if header.message_type == PC_TO_RDR_XFR_BLOCK
                && self.t1_armed
                && self.core.current_protocol() == 1
            {
                return self.xfr_via_t1(&header, ccid_msg, response);
            }
            // Escape 0xD2 (issue #120): turnaround counters, answered
            // here instead of the core's escape dispatch so the surface
            // stays local to the ESP32 serial profile (0xD0's 28-byte
            // core format is untouched).
            if header.message_type == PC_TO_RDR_ESCAPE
                && header.length == 1
                && ccid_msg.get(CCID_HEADER_SIZE) == Some(&0xD2)
            {
                let mut buf = [0u8; TurnaroundStats::SERIALIZED_SIZE];
                self.core.driver().1.to_bytes(&mut buf);
                return write_message(
                    RDR_TO_PC_ESCAPE,
                    header.slot,
                    header.seq,
                    build_bstatus(COMMAND_STATUS_NO_ERROR, self.core.slot_state().icc_status()),
                    0,
                    0,
                    &buf,
                    response,
                );
            }
            // Escape 0xD4 (issue #156 A3): PN7160 WTX advisory counters —
            // 8 bytes LE [last exchange, lifetime total]. The count of
            // 6F 17 00 RF_WTX notifications consumed during DATA
            // collection; bench model ≈ stall / 1.24 s (one advisory
            // per READER_FWITOX_NTF_CFG period, UM11495 Rev 1.8
            // Table 99 default 0x1000 × 4096/fc). Answered only on
            // backends that report WTX (PN7160) — elsewhere falls
            // through to the core's CMD_NOT_SUPPORTED.
            if header.message_type == PC_TO_RDR_ESCAPE
                && header.length == 1
                && ccid_msg.get(CCID_HEADER_SIZE) == Some(&0xD4)
            {
                if let Some((last, total)) = self.core.driver().0.wtx_counters() {
                    let payload = [last.to_le_bytes(), total.to_le_bytes()].concat();
                    return write_message(
                        RDR_TO_PC_ESCAPE,
                        header.slot,
                        header.seq,
                        build_bstatus(COMMAND_STATUS_NO_ERROR, self.core.slot_state().icc_status()),
                        0,
                        0,
                        &payload,
                        response,
                    );
                }
            }
            // Escape 0xD3 (issue #120): I2C poll-cadence probe — times N
            // back-to-back ComIrqReg reads (the exact transaction the
            // MFRC522 transceive poll loop performs) and reports
            // total_us, N, configured FWT. Payload out: 3 words LE,
            // plus a 4-byte RAW timer-register readback
            // [TMode, TPrescaler, TReloadHi, TReloadLo] when the
            // frontend provides one (#519: word 3 is the REQUESTED
            // cache — both firmware generations report the FWI-derived
            // request — so the registers are the only on-wire #180
            // fingerprint; 12-byte payloads stay the legacy shape).
            if header.message_type == PC_TO_RDR_ESCAPE
                && header.length == 2
                && ccid_msg.get(CCID_HEADER_SIZE) == Some(&0xD3)
            {
                let reads = u32::from(ccid_msg.get(CCID_HEADER_SIZE + 1).copied().unwrap_or(0));
                let regs = self.core.driver_mut().0.timer_registers();
                let (took_us, fwt_ms) = match self.core.driver_mut().0.i2c_timing_probe(reads) {
                    Some(us) => (us, self.core.driver().0.configured_fwt_ms()),
                    None => (u32::MAX, 0),
                };
                let mut payload = [
                    took_us.to_le_bytes(),
                    reads.to_le_bytes(),
                    fwt_ms.to_le_bytes(),
                ]
                .concat();
                if let Some(regs) = regs {
                    payload.extend_from_slice(&regs);
                }
                let cmd_status = if took_us == u32::MAX {
                    COMMAND_STATUS_FAILED
                } else {
                    COMMAND_STATUS_NO_ERROR
                };
                let b_error = if took_us == u32::MAX {
                    CMD_NOT_SUPPORTED
                } else {
                    0
                };
                return write_message(
                    RDR_TO_PC_ESCAPE,
                    header.slot,
                    header.seq,
                    build_bstatus(cmd_status, self.core.slot_state().icc_status()),
                    b_error,
                    0,
                    &payload,
                    response,
                );
            }
            // Escape [0x05, code] (issue #54): escape-negotiated link
            // baud switch, answered ONLY on opted-in transports (UART
            // mains — `enable_baud_escape`). Success ACKs at the
            // CURRENT baud with [0x05, code, baud u32-LE] and latches
            // the rate for the serve loop (`take_baud_change`), which
            // switches after the ack clocked out — the GemCoreSIMPro2
            // dance shape (ccid_serial.c: probe → CmdEscape → pause →
            // cfsetspeed), not its bytes. Wrong length or unknown code
            // is an explicit failed escape (link stays put); a
            // non-opted transport falls through to the core's
            // CMD_NOT_SUPPORTED.
            if header.message_type == PC_TO_RDR_ESCAPE
                && self.baud_escape_enabled
                && ccid_msg.get(CCID_HEADER_SIZE) == Some(&ESCAPE_SET_BAUD)
            {
                let code = ccid_msg.get(CCID_HEADER_SIZE + 1).copied();
                let accepted = if header.length == 2 {
                    code.and_then(baud_from_code)
                } else {
                    None
                };
                match accepted {
                    Some(baud) => {
                        self.pending_baud_change = Some(baud);
                        let payload: Vec<u8> = [ESCAPE_SET_BAUD, code.unwrap_or(0)]
                            .iter()
                            .copied()
                            .chain(baud.to_le_bytes())
                            .collect();
                        return write_message(
                            RDR_TO_PC_ESCAPE,
                            header.slot,
                            header.seq,
                            build_bstatus(
                                COMMAND_STATUS_NO_ERROR,
                                self.core.slot_state().icc_status(),
                            ),
                            0,
                            0,
                            &payload,
                            response,
                        );
                    }
                    None => {
                        return write_message(
                            RDR_TO_PC_ESCAPE,
                            header.slot,
                            header.seq,
                            build_bstatus(
                                COMMAND_STATUS_FAILED,
                                self.core.slot_state().icc_status(),
                            ),
                            0,
                            CMD_NOT_SUPPORTED,
                            &[],
                            response,
                        );
                    }
                }
            }
        }

        let len = self.core.process_command(ccid_msg, response);

        if self.core.take_parameters_accepted() {
            self.t1_armed = true;
            // #330: SetParameters(T=1) opens a NEW host T=1 session —
            // libccidtwin restarts its block counters on every
            // SCardConnect. A long-lived pcscd keeps the card powered
            // between clients (no power cycle, so the take_card_reset
            // disarm never fires) and the endpoint's ns/host_ns, chain
            // buffers and retry cache would survive the re-arm: the new
            // connection's very first I(ns=0) hits stale counters,
            // R-block churn garbles the applet traffic and every data
            // op reads 6A88/6E00 (bench 2026-10-20: GET DATA 220 B on a
            // fresh pcscd, 6A88 on a long-lived one, same wire bytes).
            // Reset the endpoint HERE, then apply the negotiated timing.
            self.t1.reset();
            // G-04: apply the negotiated T=1 timing to the endpoint —
            // WTX requests are then sized against the BWT the host
            // actually believes, and chain pieces up to the negotiated
            // IFSC are accepted.
            if let Some((bwi, _cwi, ifsc)) = self.core.applied_t1_timing() {
                self.t1.set_host_timing(bwi, ifsc);
            }
        }
        if self.core.take_card_reset() {
            // Card reset invalidates the negotiated protocol (CCID
            // spec §6.1.2: parameters do not survive ATR reset) — disarm
            // the T=1 route so pcscd's post-reset PPS probe (`FF 01 FE`,
            // sent BEFORE SetParameters) echoes as PPS instead of
            // feeding a stale T=1 endpoint (which parses it as garbage
            // and kills the session — bench-strace 2026-10-10: every
            // second connect failed "Card is unresponsive" exactly
            // here). SetParameters re-arms.
            self.t1.reset();
            self.t1_armed = false;
        }

        len
    }

    fn xfr_via_t1(&mut self, header: &CcidHeader, ccid_msg: &[u8], response: &mut [u8]) -> usize {
        let payload_len = header.length as usize;
        if ccid_msg.len() < CCID_HEADER_SIZE + payload_len {
            // Same direct-input truncation guard + single error count as
            // the core dispatcher (issue #114, Codex on #93): the early
            // return bypasses the post-dispatch status accounting.
            self.core.record_protocol_error();
            return write_slot_status(
                header.slot,
                header.seq,
                self.core.slot_state().icc_status(),
                COMMAND_STATUS_FAILED,
                CMD_NOT_SUPPORTED,
                0,
                response,
            );
        }
        let apdu = &ccid_msg[CCID_HEADER_SIZE..CCID_HEADER_SIZE + payload_len];

        // ISO 7816-3 §11.5.2 (issue #101 design note): S-block requests
        // (RESYNC/IFS/ABORT/WTX negotiation) are the READER's own
        // link-layer duty — answer them even without an active card
        // session, so battery/verification tooling can probe T=1
        // liveness on an empty slot. pcscd is unaffected (it negotiates
        // T=1 only after connect). I-blocks still need the card below.
        if t1::is_s_block_request(apdu) {
            if let FeedResult::Immediate(bytes) = self.t1.feed(apdu) {
                let len = write_message(
                    RDR_TO_PC_DATABLOCK,
                    header.slot,
                    header.seq,
                    build_bstatus(COMMAND_STATUS_NO_ERROR, self.core.slot_state().icc_status()),
                    0,
                    0,
                    &bytes,
                    response,
                );
                return self.account_failed_status(len, response);
            }
        }

        if self.core.slot_state() != SlotState::PresentActive {
            let len = write_message(
                RDR_TO_PC_DATABLOCK,
                header.slot,
                header.seq,
                build_bstatus(COMMAND_STATUS_FAILED, self.core.slot_state().icc_status()),
                ICC_NOT_ACTIVE,
                0,
                &[],
                response,
            );
            return self.account_failed_status(len, response);
        }

        match self.t1.feed(apdu) {
            FeedResult::Immediate(bytes) => write_message(
                RDR_TO_PC_DATABLOCK,
                header.slot,
                header.seq,
                build_bstatus(
                    COMMAND_STATUS_NO_ERROR,
                    SlotState::PresentActive.icc_status(),
                ),
                0,
                0,
                &bytes,
                response,
            ),
            FeedResult::Apdu(card_apdu) => {
                // G-03: GP STORE DATA (CAP install) chains case-3/4
                // APDUs past 254 — the old min() clamp at 254 corrupted
                // them while reporting success. Sized from t1::MAX_RELAY
                // (the assembler's Vec capacity), so truncation here is
                // impossible by construction.
                let mut apdu_buf = [0u8; MAX_RELAY];
                apdu_buf[..card_apdu.len()].copy_from_slice(&card_apdu);
                let an = card_apdu.len();
                let mut scratch = [0u8; 271];
                let started_us = now_us();
                let n = self
                    .core
                    .apdu_pipeline(header, &apdu_buf[..an], &mut scratch);
                let took = elapsed_ms_since(started_us);
                // #152: at TPDU exchange level the host runs its own
                // T=1 engine (libccid proto-t1.c t1_xcv → CCID_Receive)
                // and only ever sees the I-block INF we frame here — a
                // DataBlock bStatus never reaches the application. When
                // the card dies mid-exchange the pipeline answers a
                // FAILED DataBlock whose payload is empty; framing that
                // empty payload as a SUCCESS I-block (LEN=0) delivers
                // SUCCESS + 0 bytes to the app — the GlobalPlatformPro
                // ByteBuffer crash (gp #307, "newPosition < 0: -2").
                // Synthesize the card-timeout SW 64 00 as the INF: the
                // same SW libccid itself synthesizes for bError 0xF0
                // (commands.c CCID_Receive, "case 0xF0") — one
                // convention for both serial sub-paths.
                let payload: &[u8] = if scratch[7] & (COMMAND_STATUS_FAILED << 6) != 0 {
                    &CARD_TIMEOUT_SW
                } else {
                    // The pipeline returns a full DataBlock message;
                    // T=1 INF carries only the APDU-level payload —
                    // strip the 10-byte CCID header.
                    &scratch[10.min(n)..n]
                };
                let blocks = self.t1.card_response(payload, took);
                write_message(
                    RDR_TO_PC_DATABLOCK,
                    header.slot,
                    header.seq,
                    build_bstatus(
                        COMMAND_STATUS_NO_ERROR,
                        SlotState::PresentActive.icc_status(),
                    ),
                    0,
                    0,
                    &blocks,
                    response,
                )
            }
        }
    }

    /// Post-dispatch status accounting, identical to the core's: a
    /// failed bStatus in the written response counts one protocol error.
    fn account_failed_status(&mut self, len: usize, response: &[u8]) -> usize {
        if len > 7 && response[7] & 0x40 != 0 {
            self.core.record_protocol_error();
        }
        len
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ccid_types::{
        DEFAULT_T0_PARAMS, DEFAULT_T1_PARAMS, ICC_STATUS_NO_ICC, PC_TO_RDR_ESCAPE,
        PC_TO_RDR_GET_PARAMETERS, PC_TO_RDR_GET_SLOT_STATUS, PC_TO_RDR_ICC_POWER_OFF,
        PC_TO_RDR_ICC_POWER_ON, PC_TO_RDR_RESET_PARAMETERS, PC_TO_RDR_SET_PARAMETERS,
        RDR_TO_PC_ESCAPE, RDR_TO_PC_PARAMETERS, RDR_TO_PC_SLOTSTATUS,
    };
    use crate::nfc::MockNfcDriver;
    use std::vec::Vec;

    const ATR: [u8; 5] = [0x3B, 0x80, 0x80, 0x01, 0x01];
    const APDU_RESPONSE: [u8; 2] = [0x90, 0x00];

    // ---- t_4864e74e: frontend diagnostics trait wired into the
    // ---- serve-loop refresh (logging) path.

    fn diag_driver() -> MockNfcDriver {
        MockNfcDriver::new(false, &ATR, &APDU_RESPONSE)
    }

    #[test]
    fn frontend_status_pulls_counters_through_the_trait() {
        use card_interface::{FrontendErrorKind, FrontendHealth};
        let mut driver = diag_driver();
        driver.set_frontend_status(card_interface::FrontendStatus {
            health: FrontendHealth::Degraded,
            last_error: FrontendErrorKind::Bus,
            init_attempts: 4,
            reinit_count: 2,
            bus_errors: 11,
            presence_polls: 0, // served live from the mock's poll count
        });
        let handler = CcidHandler::new(driver);
        let status = handler.frontend_status();
        assert_eq!(status.health, FrontendHealth::Degraded);
        assert_eq!(status.last_error, FrontendErrorKind::Bus);
        assert_eq!(status.init_attempts, 4);
        assert_eq!(status.reinit_count, 2);
        assert_eq!(status.bus_errors, 11);
        // presence_polls is the live counter, not the scripted value.
        assert_eq!(status.presence_polls, 0);
    }

    #[test]
    fn frontend_self_test_rides_the_trait_surface() {
        let mut driver = diag_driver();
        driver.set_self_test_result(Err(card_interface::FrontendErrorKind::Timeout));
        let mut handler = CcidHandler::new(driver);
        assert_eq!(
            handler.frontend_self_test(),
            Err(card_interface::FrontendErrorKind::Timeout)
        );
    }

    #[test]
    fn refresh_diagnostics_tracks_health_transitions_once_per_change() {
        use card_interface::{FrontendHealth, FrontendStatus};
        let mut driver = diag_driver();
        driver.set_frontend_status(FrontendStatus {
            health: FrontendHealth::Healthy,
            ..FrontendStatus::ok()
        });
        let mut handler = CcidHandler::new(driver);
        assert_eq!(handler.last_frontend_health(), None);

        // First refresh observes and latches the initial health.
        handler.refresh_diagnostics(100);
        assert_eq!(
            handler.last_frontend_health(),
            Some(FrontendHealth::Healthy)
        );

        // Degradation: the transition fires and latches Degraded.
        handler.driver_mut().set_frontend_status(FrontendStatus {
            health: FrontendHealth::Degraded,
            ..FrontendStatus::ok()
        });
        handler.refresh_diagnostics(200);
        assert_eq!(
            handler.last_frontend_health(),
            Some(FrontendHealth::Degraded)
        );

        // Same health again: no transition — the latched value is
        // stable (one log line per CHANGE, never per poll).
        handler.refresh_diagnostics(300);
        assert_eq!(
            handler.last_frontend_health(),
            Some(FrontendHealth::Degraded)
        );
    }

    fn build_ccid_cmd(msg_type: u8, slot: u8, seq: u8, payload: &[u8]) -> Vec<u8> {
        let mut msg = Vec::new();
        msg.push(msg_type);
        let len = payload.len() as u32;
        msg.extend_from_slice(&len.to_le_bytes());
        msg.push(slot);
        msg.push(seq);
        msg.push(0x00);
        msg.push(0x00);
        msg.push(0x00);
        msg.extend_from_slice(payload);
        msg
    }

    fn build_set_parameters_cmd(slot: u8, seq: u8, protocol: u8, payload: &[u8]) -> Vec<u8> {
        let mut msg = build_ccid_cmd(PC_TO_RDR_SET_PARAMETERS, slot, seq, payload);
        msg[7] = protocol;
        msg
    }

    fn parse_response(bytes: &[u8]) -> (CcidHeader, &[u8]) {
        let header = CcidHeader::parse(bytes).expect("response header");
        let payload_len = header.length as usize;
        (
            header.clone(),
            &bytes[CCID_HEADER_SIZE..CCID_HEADER_SIZE + payload_len],
        )
    }

    fn new_handler(card_present: bool) -> CcidHandler<MockNfcDriver> {
        CcidHandler::new(MockNfcDriver::new(card_present, &ATR, &APDU_RESPONSE))
    }

    #[test]
    fn escape_0xd3_appends_raw_timer_readback() {
        // #519: with a timer-capable frontend the payload is 12 legacy
        // bytes + [TMode, TPrescaler, TReloadHi, TReloadLo] — the
        // on-wire #180 fingerprint (prescaler bits, not the request
        // cache in word 3).
        let mut driver = MockNfcDriver::new(false, &ATR, &APDU_RESPONSE);
        driver.set_timer_registers([0x82, 0x01, 0x4E, 0x20]); // presc 0x201
        let mut handler = CcidHandler::new(driver);
        let cmd = build_ccid_cmd(PC_TO_RDR_ESCAPE, 0, 50, &[0xD3, 32]);
        let mut response = [0u8; 271];

        let len = handler.process_command(&cmd, &mut response);
        let (header, payload) = parse_response(&response[..len]);

        assert_eq!(header.message_type, RDR_TO_PC_ESCAPE);
        assert_eq!(payload.len(), 16, "12 legacy bytes + 4 register bytes");
        assert_eq!(&payload[12..], &[0x82, 0x01, 0x4E, 0x20]);
        // legacy words unchanged at the front (backward-compatible append)
        assert_eq!(u32::from_le_bytes(payload[4..8].try_into().unwrap()), 32);
    }

    #[test]
    fn escape_0xd3_legacy_payload_without_timer_frontend() {
        // Backends without timer_registers() (PN7160/PN532, the mock
        // default) keep the exact legacy 12-byte shape.
        let mut handler = new_handler(false);
        let cmd = build_ccid_cmd(PC_TO_RDR_ESCAPE, 0, 51, &[0xD3, 32]);
        let mut response = [0u8; 271];

        let len = handler.process_command(&cmd, &mut response);
        let (header, payload) = parse_response(&response[..len]);

        assert_eq!(header.message_type, RDR_TO_PC_ESCAPE);
        assert_eq!(payload.len(), 12);
    }

    #[test]
    fn test_power_on_with_card_returns_atr() {
        let mut handler = new_handler(true);
        handler.check_card_change(); // simulate card detection poll
        let cmd = build_ccid_cmd(PC_TO_RDR_ICC_POWER_ON, 0, 7, &[]);
        let mut response = [0u8; 271];

        let len = handler.process_command(&cmd, &mut response);
        let (header, payload) = parse_response(&response[..len]);

        assert_eq!(header.message_type, RDR_TO_PC_DATABLOCK);
        assert_eq!(header.slot, 0);
        assert_eq!(header.seq, 7);
        assert_eq!(
            header.specific,
            [
                build_bstatus(
                    COMMAND_STATUS_NO_ERROR,
                    SlotState::PresentActive.icc_status()
                ),
                0,
                0
            ]
        );
        assert_eq!(payload, ATR);
        assert_eq!(handler.slot_state(), SlotState::PresentActive);
    }

    #[test]
    fn test_power_on_without_card_returns_slot_status_error() {
        let mut handler = new_handler(false);
        let cmd = build_ccid_cmd(PC_TO_RDR_ICC_POWER_ON, 0, 1, &[]);
        let mut response = [0u8; 271];

        let len = handler.process_command(&cmd, &mut response);
        let (header, payload) = parse_response(&response[..len]);

        assert_eq!(header.message_type, RDR_TO_PC_SLOTSTATUS);
        assert!(payload.is_empty());
        assert_eq!(
            header.specific[0],
            build_bstatus(COMMAND_STATUS_FAILED, ICC_STATUS_NO_ICC)
        );
        assert_eq!(header.specific[1], CMD_NOT_SUPPORTED);
        assert_eq!(handler.slot_state(), SlotState::Absent);
    }

    #[test]
    fn test_power_off_returns_present_inactive() {
        let mut handler = new_handler(true);
        handler.check_card_change();
        let mut response = [0u8; 271];
        let power_on = build_ccid_cmd(PC_TO_RDR_ICC_POWER_ON, 0, 2, &[]);
        handler.process_command(&power_on, &mut response);

        let cmd = build_ccid_cmd(PC_TO_RDR_ICC_POWER_OFF, 0, 3, &[]);
        let len = handler.process_command(&cmd, &mut response);
        let (header, payload) = parse_response(&response[..len]);

        assert_eq!(header.message_type, RDR_TO_PC_SLOTSTATUS);
        assert!(payload.is_empty());
        assert_eq!(
            header.specific[0],
            build_bstatus(
                COMMAND_STATUS_NO_ERROR,
                SlotState::PresentInactive.icc_status()
            )
        );
        assert_eq!(handler.slot_state(), SlotState::PresentInactive);
    }

    #[test]
    fn test_get_slot_status_with_card_reports_present() {
        let mut handler = new_handler(true);
        // Card presence not known until first poll
        handler.check_card_change();
        let cmd = build_ccid_cmd(PC_TO_RDR_GET_SLOT_STATUS, 0, 4, &[]);
        let mut response = [0u8; 271];

        let len = handler.process_command(&cmd, &mut response);
        let (header, _) = parse_response(&response[..len]);

        assert_eq!(header.message_type, RDR_TO_PC_SLOTSTATUS);
        assert_eq!(
            header.specific[0],
            build_bstatus(
                COMMAND_STATUS_NO_ERROR,
                SlotState::PresentInactive.icc_status()
            )
        );
        assert_eq!(handler.slot_state(), SlotState::PresentInactive);
    }

    #[test]
    fn test_get_slot_status_without_card_reports_not_present() {
        let mut handler = new_handler(false);
        let cmd = build_ccid_cmd(PC_TO_RDR_GET_SLOT_STATUS, 0, 5, &[]);
        let mut response = [0u8; 271];

        let len = handler.process_command(&cmd, &mut response);
        let (header, _) = parse_response(&response[..len]);

        assert_eq!(header.message_type, RDR_TO_PC_SLOTSTATUS);
        assert_eq!(
            header.specific[0],
            build_bstatus(COMMAND_STATUS_NO_ERROR, ICC_STATUS_NO_ICC)
        );
        assert_eq!(handler.slot_state(), SlotState::Absent);
    }

    #[test]
    fn test_xfr_block_succeeds_when_card_is_active() {
        let mut handler = new_handler(true);
        handler.check_card_change();
        let mut response = [0u8; 271];
        let power_on = build_ccid_cmd(PC_TO_RDR_ICC_POWER_ON, 0, 6, &[]);
        handler.process_command(&power_on, &mut response);

        let cmd = build_ccid_cmd(PC_TO_RDR_XFR_BLOCK, 0, 7, &[0x00, 0xA4, 0x04, 0x00, 0x00]);
        let len = handler.process_command(&cmd, &mut response);
        let (header, payload) = parse_response(&response[..len]);

        assert_eq!(header.message_type, RDR_TO_PC_DATABLOCK);
        assert_eq!(
            header.specific[0],
            build_bstatus(
                COMMAND_STATUS_NO_ERROR,
                SlotState::PresentActive.icc_status()
            )
        );
        assert_eq!(payload, APDU_RESPONSE);
    }

    #[test]
    fn test_xfr_block_when_not_powered_returns_icc_not_active() {
        let mut handler = new_handler(true);
        // Poll so handler knows card is present (but not powered)
        handler.check_card_change();
        let cmd = build_ccid_cmd(PC_TO_RDR_XFR_BLOCK, 0, 8, &[0x00, 0x84, 0x00, 0x00]);
        let mut response = [0u8; 271];

        let len = handler.process_command(&cmd, &mut response);
        let (header, payload) = parse_response(&response[..len]);

        assert_eq!(header.message_type, RDR_TO_PC_DATABLOCK);
        assert!(payload.is_empty());
        assert_eq!(
            header.specific[0],
            build_bstatus(
                COMMAND_STATUS_FAILED,
                SlotState::PresentInactive.icc_status()
            )
        );
        assert_eq!(header.specific[1], ICC_NOT_ACTIVE);
    }

    #[test]
    fn test_escape_firmware_returns_version_string() {
        let mut handler = new_handler(false);
        let cmd = build_ccid_cmd(PC_TO_RDR_ESCAPE, 0, 9, &[0x02]);
        let mut response = [0u8; 271];

        let len = handler.process_command(&cmd, &mut response);
        let (header, payload) = parse_response(&response[..len]);

        assert_eq!(header.message_type, RDR_TO_PC_ESCAPE);
        assert_eq!(
            header.specific[0],
            build_bstatus(COMMAND_STATUS_NO_ERROR, ICC_STATUS_NO_ICC)
        );
        assert_eq!(payload, FIRMWARE_VERSION);
    }

    #[test]
    fn test_escape_snapshot_arms_exactly_once() {
        let mut handler = new_handler(false);
        let cmd = build_ccid_cmd(PC_TO_RDR_ESCAPE, 0, 9, &[0xD1]);
        let mut response = [0u8; 271];

        assert!(!handler.take_snapshot_request());

        let len = handler.process_command(&cmd, &mut response);
        let (header, payload) = parse_response(&response[..len]);

        assert_eq!(header.message_type, RDR_TO_PC_ESCAPE);
        assert_eq!(payload, &[0xD1]);
        // The serve loop consumes the flag AFTER the ack went out; it must
        // fire exactly once so a retried 0xD1 is a fresh snapshot.
        assert!(handler.take_snapshot_request());
        assert!(!handler.take_snapshot_request());
    }

    #[test]
    fn escape_0xd2_returns_recorded_turnaround_bytes() {
        let mut handler = new_handler(true);
        handler.record_turnaround_us(3_200_000);
        handler.record_turnaround_us(2_100_000);
        handler.record_turnaround_us(1_500_000);

        let cmd = build_ccid_cmd(PC_TO_RDR_ESCAPE, 0, 40, &[0xD2]);
        let mut response = [0u8; 271];
        let len = handler.process_command(&cmd, &mut response);
        let (header, payload) = parse_response(&response[..len]);

        assert_eq!(header.message_type, RDR_TO_PC_ESCAPE);
        assert_eq!(header.specific[0] & 0xC0, 0x00, "command status OK");
        assert_eq!(payload.len(), TurnaroundStats::SERIALIZED_SIZE);
        let mut expected = [0u8; TurnaroundStats::SERIALIZED_SIZE];
        handler.turnaround_stats().to_bytes(&mut expected);
        assert_eq!(payload, expected);
        // last=1_500_000, max=3_200_000 in the first two LE words
        assert_eq!(
            u32::from_le_bytes(payload[0..4].try_into().unwrap()),
            1_500_000
        );
        assert_eq!(
            u32::from_le_bytes(payload[4..8].try_into().unwrap()),
            3_200_000
        );
    }

    #[test]
    fn escape_0xd2_zeroed_before_any_recording() {
        let mut handler = new_handler(false);
        let cmd = build_ccid_cmd(PC_TO_RDR_ESCAPE, 0, 41, &[0xD2]);
        let mut response = [0u8; 271];

        let len = handler.process_command(&cmd, &mut response);
        let (header, payload) = parse_response(&response[..len]);

        assert_eq!(header.message_type, RDR_TO_PC_ESCAPE);
        assert_eq!(payload.len(), TurnaroundStats::SERIALIZED_SIZE);
        assert!(payload.iter().all(|&b| b == 0));
    }

    #[test]
    fn escape_0xd2_only_matches_single_byte_payload() {
        // A longer escape carrying 0xD2 first must NOT hit the counters —
        // it falls through to the core dispatch, which rejects it as an
        // Escape-typed CMD_NOT_SUPPORTED failure (#141: unsupported escape
        // payloads answer RDR_to_PC_Escape, matching osmo + the STM32
        // sibling), not a SlotStatus frame.
        let mut handler = new_handler(false);
        let cmd = build_ccid_cmd(PC_TO_RDR_ESCAPE, 0, 42, &[0xD2, 0x00]);
        let mut response = [0u8; 271];

        let len = handler.process_command(&cmd, &mut response);
        let (header, _) = parse_response(&response[..len]);

        assert_eq!(
            header.message_type,
            crate::ccid_types::RDR_TO_PC_ESCAPE,
            "multi-byte escape is not the 0xD2 query"
        );
        assert_eq!(header.specific[1], CMD_NOT_SUPPORTED);
    }

    #[test]
    fn escape_0xd4_returns_wtx_counters_le() {
        // Issue #156 A3: 8 bytes LE [last exchange, lifetime total].
        let mut handler = new_handler(true);
        handler.driver_mut().set_wtx_counters(2, 5);

        let cmd = build_ccid_cmd(PC_TO_RDR_ESCAPE, 0, 43, &[0xD4]);
        let mut response = [0u8; 271];
        let len = handler.process_command(&cmd, &mut response);
        let (header, payload) = parse_response(&response[..len]);

        assert_eq!(header.message_type, RDR_TO_PC_ESCAPE);
        assert_eq!(header.specific[0] & 0xC0, 0x00, "command status OK");
        assert_eq!(payload.len(), 8);
        assert_eq!(u32::from_le_bytes(payload[0..4].try_into().unwrap()), 2);
        assert_eq!(u32::from_le_bytes(payload[4..8].try_into().unwrap()), 5);
    }

    #[test]
    fn escape_0xd4_without_wtx_backend_falls_through() {
        // MFRC522-class backends report no WTX counters — the escape
        // is not theirs to answer, so the core dispatch rejects it as
        // an Escape-typed CMD_NOT_SUPPORTED failure (#141 host
        // contract: unsupported escape payloads answer
        // RDR_to_PC_Escape, matching osmo + the STM32 sibling), not a
        // SlotStatus frame.
        let mut handler = new_handler(false);
        let cmd = build_ccid_cmd(PC_TO_RDR_ESCAPE, 0, 44, &[0xD4]);
        let mut response = [0u8; 271];

        let len = handler.process_command(&cmd, &mut response);
        let (header, _) = parse_response(&response[..len]);

        assert_eq!(
            header.message_type,
            crate::ccid_types::RDR_TO_PC_ESCAPE,
            "no WTX backend: core's Escape-typed rejection"
        );
        assert_eq!(header.specific[1], CMD_NOT_SUPPORTED);
    }

    // --- Issue #54: escape-negotiated link baud switch ---

    #[test]
    fn escape_baud_switch_acks_at_current_baud_and_latches_once() {
        // GREAT EXPECTATION (issue #54 wire contract — do not "fix"
        // without re-reading the ccid_serial.c GemCoreSIMPro2 arm this
        // is modeled on): the ACK to [0x05, code] echoes the subcommand
        // byte, the accepted code and the resolved rate u32-LE, at the
        // CURRENT baud — the serve loop switches only after this frame
        // clocked out. 921600 = 0x000E1000.
        let mut handler = new_handler(false);
        handler.enable_baud_escape();
        let cmd = build_ccid_cmd(PC_TO_RDR_ESCAPE, 0, 50, &[ESCAPE_SET_BAUD, 0x04]);
        let mut response = [0u8; 271];

        let len = handler.process_command(&cmd, &mut response);
        let (header, payload) = parse_response(&response[..len]);

        assert_eq!(header.message_type, RDR_TO_PC_ESCAPE);
        assert_eq!(header.specific[0] & 0xC0, 0x00, "command status OK");
        assert_eq!(
            payload,
            [0x05, 0x04, 0x00, 0x10, 0x0E, 0x00],
            "code echoed + 921600 u32-LE"
        );
        assert_eq!(handler.take_baud_change(), Some(921_600));
        assert_eq!(handler.take_baud_change(), None, "one-shot latch");
    }

    #[test]
    fn escape_baud_switch_default_code_returns_the_link_rate() {
        // Code 0x00 re-negotiates the default — a half-switched link
        // self-heals without a replug.
        let mut handler = new_handler(false);
        handler.enable_baud_escape();
        let cmd = build_ccid_cmd(PC_TO_RDR_ESCAPE, 0, 51, &[ESCAPE_SET_BAUD, 0x00]);
        let mut response = [0u8; 271];

        let len = handler.process_command(&cmd, &mut response);
        let (_, payload) = parse_response(&response[..len]);

        assert_eq!(
            u32::from_le_bytes(payload[2..6].try_into().unwrap()),
            115_200
        );
        assert_eq!(handler.take_baud_change(), Some(115_200));
    }

    #[test]
    fn escape_baud_switch_without_opt_in_falls_through_to_core() {
        // Non-opted transports (USB-CDC, SPP, TCP — no link baud to
        // switch) get the core's honest CMD_NOT_SUPPORTED, and nothing
        // latches.
        let mut handler = new_handler(false);
        let cmd = build_ccid_cmd(PC_TO_RDR_ESCAPE, 0, 52, &[ESCAPE_SET_BAUD, 0x04]);
        let mut response = [0u8; 271];

        let len = handler.process_command(&cmd, &mut response);
        let (header, payload) = parse_response(&response[..len]);

        assert_eq!(header.message_type, RDR_TO_PC_ESCAPE);
        assert_eq!(header.specific[0] & 0xC0, 0x40, "command status failed");
        assert_eq!(header.specific[1], CMD_NOT_SUPPORTED);
        assert!(payload.is_empty());
        assert_eq!(handler.take_baud_change(), None, "nothing latched");
    }

    #[test]
    fn escape_baud_switch_unknown_code_rejected_without_latch() {
        let mut handler = new_handler(false);
        handler.enable_baud_escape();
        let cmd = build_ccid_cmd(PC_TO_RDR_ESCAPE, 0, 53, &[ESCAPE_SET_BAUD, 0x7F]);
        let mut response = [0u8; 271];

        let len = handler.process_command(&cmd, &mut response);
        let (header, _) = parse_response(&response[..len]);

        assert_eq!(header.message_type, RDR_TO_PC_ESCAPE);
        assert_eq!(header.specific[1], CMD_NOT_SUPPORTED);
        assert_eq!(handler.take_baud_change(), None, "link stays put");
    }

    #[test]
    fn escape_baud_switch_wrong_length_rejected() {
        // Both a bare [0x05] and a trailing-garbage [0x05, code, extra]
        // are rejected: the negotiation payload is exactly 2 bytes.
        let mut handler = new_handler(false);
        handler.enable_baud_escape();
        for (seq, payload) in [
            (54u8, &[ESCAPE_SET_BAUD][..]),
            (55u8, &[ESCAPE_SET_BAUD, 0x04, 0x99][..]),
        ] {
            let cmd = build_ccid_cmd(PC_TO_RDR_ESCAPE, 0, seq, payload);
            let mut response = [0u8; 271];
            let len = handler.process_command(&cmd, &mut response);
            let (header, _) = parse_response(&response[..len]);
            assert_eq!(header.specific[1], CMD_NOT_SUPPORTED, "seq {seq}");
        }
        assert_eq!(handler.take_baud_change(), None);
    }

    #[test]
    fn baud_table_codes_are_unique_and_cover_the_issue_targets() {
        // The #54 ladder: 115200 default, 921600 first target, 3 Mbaud
        // FTDI ceiling. Codes unique by construction of the lookup.
        let rates: Vec<u32> = BAUD_TABLE.iter().map(|(_, r)| *r).collect();
        assert!(rates.contains(&115_200));
        assert!(rates.contains(&921_600), "the issue's first target");
        assert!(rates.contains(&3_000_000), "FTDI FT232 ceiling");
        let codes: Vec<u8> = BAUD_TABLE.iter().map(|(c, _)| *c).collect();
        let mut sorted = codes.clone();
        sorted.sort_unstable();
        sorted.dedup();
        assert_eq!(codes.len(), sorted.len(), "codes unique");
        assert_eq!(baud_from_code(0x09), None, "past the table: unknown");
    }

    #[test]
    fn card_exchange_recorded_through_apdu_pipeline() {
        // Host now_us() is a stub, so the adapter records a zero sample —
        // but the recording must happen for EVERY transmit_apdu, which we
        // observe through the stats snapshot staying consistent (a
        // non-stamp would leave the counters at their previous value
        // through a power-on + APDU exchange).
        let mut handler = new_handler_with_uid(true);
        power_on(&mut handler);
        handler.record_turnaround_us(999);
        let before = handler.turnaround_stats();

        let cmd = build_ccid_cmd(PC_TO_RDR_XFR_BLOCK, 0, 43, &[0x00, 0xA4, 0x04, 0x00, 0x00]);
        let mut response = [0u8; 271];
        handler.process_command(&cmd, &mut response);

        let after = handler.turnaround_stats();
        assert_eq!(after.last_turnaround_us(), 999, "serve stamp untouched");
        assert_eq!(
            after.last_card_exchange_us(),
            before.last_card_exchange_us(),
            "host clock stub records zero"
        );
    }

    #[test]
    fn test_escape_sync_notification_enables_sync_mode() {
        let mut handler = new_handler(false);
        let cmd = build_ccid_cmd(PC_TO_RDR_ESCAPE, 0, 10, &[0x01, 0x01, 0x01]);
        let mut response = [0u8; 271];

        let len = handler.process_command(&cmd, &mut response);
        let (header, payload) = parse_response(&response[..len]);

        assert_eq!(header.message_type, RDR_TO_PC_ESCAPE);
        assert_eq!(payload, [0x01, 0x01, 0x01]);
        assert!(handler.sync_notifications());
    }

    #[test]
    fn test_unknown_command_returns_cmd_not_supported() {
        let mut handler = new_handler(false);
        let cmd = build_ccid_cmd(0x71, 0, 11, &[]);
        let mut response = [0u8; 271];

        let len = handler.process_command(&cmd, &mut response);
        let (header, payload) = parse_response(&response[..len]);

        assert_eq!(header.message_type, RDR_TO_PC_SLOTSTATUS);
        assert!(payload.is_empty());
        assert_eq!(
            header.specific[0],
            build_bstatus(COMMAND_STATUS_FAILED, ICC_STATUS_NO_ICC)
        );
        assert_eq!(header.specific[1], CMD_NOT_SUPPORTED);
    }

    #[test]
    fn test_check_card_change_detects_insertion_and_removal() {
        let mut handler = new_handler(false);
        assert_eq!(handler.check_card_change(), None);

        handler.driver_mut().set_card_present(true);
        assert_eq!(handler.check_card_change(), Some(true));

        // full activation, then removal
        let mut response = [0u8; 271];
        let power_on = build_ccid_cmd(PC_TO_RDR_ICC_POWER_ON, 0, 30, &[]);
        handler.process_command(&power_on, &mut response);
        assert_eq!(handler.slot_state(), SlotState::PresentActive);

        handler.driver_mut().set_card_present(false);
        assert_eq!(handler.check_card_change(), Some(false));
        assert_eq!(handler.slot_state(), SlotState::Absent);
    }

    /// #275 defect 3 regression: the presence poll must DRIVE the
    /// installed presence sink — the old direct
    /// `m5stick_lcd::set_card_present` had zero production callers
    /// (screen showed `card: ---` all session). Asserted via a call
    /// COUNT (race-tolerant lower bound: parallel tests' own
    /// `check_card_change` polls only add calls — a value latch raced
    /// them, Codex P2 on #281); lcd/target builds exercise the real
    /// screen on the bench through the same installed sink.
    #[test]
    fn test_check_card_change_wires_display_presence() {
        use core::sync::atomic::{AtomicUsize, Ordering};

        static SINK_CALLS: AtomicUsize = AtomicUsize::new(0);
        fn counting_sink(_present: bool) {
            SINK_CALLS.fetch_add(1, Ordering::Relaxed);
        }
        install_card_presence_sink(counting_sink);

        let mut handler = new_handler(false);
        handler.driver_mut().set_card_present(true);

        let before = SINK_CALLS.load(Ordering::Relaxed);
        assert!(handler.check_card_change().is_some());
        handler.check_card_change();
        handler.driver_mut().set_card_present(false);
        assert!(handler.check_card_change().is_some());

        let calls = SINK_CALLS.load(Ordering::Relaxed);
        assert!(
            calls >= before + 3,
            "every presence poll must push to the sink: {calls} vs >= {}",
            before + 3
        );
    }

    #[test]
    fn test_session_lifecycle() {
        let mut handler = new_handler(true);
        handler.check_card_change();

        let mut response = [0u8; 271];
        let power_on = build_ccid_cmd(PC_TO_RDR_ICC_POWER_ON, 0, 16, &[]);
        let power_on_len = handler.process_command(&power_on, &mut response);
        let (power_on_header, power_on_payload) = parse_response(&response[..power_on_len]);

        assert_eq!(power_on_header.message_type, RDR_TO_PC_DATABLOCK);
        assert_eq!(power_on_payload, ATR);
        assert_eq!(handler.slot_state(), SlotState::PresentActive);
        assert!(handler.driver_mut().session_active());

        let xfr = build_ccid_cmd(PC_TO_RDR_XFR_BLOCK, 0, 17, &[0x00, 0x84, 0x00, 0x00]);
        let xfr_len = handler.process_command(&xfr, &mut response);
        let (xfr_header, xfr_payload) = parse_response(&response[..xfr_len]);

        assert_eq!(xfr_header.message_type, RDR_TO_PC_DATABLOCK);
        assert_eq!(xfr_payload, APDU_RESPONSE);
        assert_eq!(handler.slot_state(), SlotState::PresentActive);
        assert!(handler.driver_mut().session_active());

        let power_off = build_ccid_cmd(PC_TO_RDR_ICC_POWER_OFF, 0, 18, &[]);
        let power_off_len = handler.process_command(&power_off, &mut response);
        let (power_off_header, power_off_payload) = parse_response(&response[..power_off_len]);

        assert_eq!(power_off_header.message_type, RDR_TO_PC_SLOTSTATUS);
        assert!(power_off_payload.is_empty());
        assert_eq!(handler.slot_state(), SlotState::PresentInactive);
        assert!(!handler.driver_mut().session_active());
    }

    #[test]
    fn test_poll_skips_when_session_active() {
        let mut handler = new_handler(true);
        handler.check_card_change();

        let mut response = [0u8; 271];
        let power_on = build_ccid_cmd(PC_TO_RDR_ICC_POWER_ON, 0, 6, &[]);
        handler.process_command(&power_on, &mut response);

        assert_eq!(handler.check_card_change(), None);
        assert_eq!(handler.slot_state(), SlotState::PresentActive);
        assert!(handler.presence_state().present);
    }

    #[test]
    fn test_apdu_failure_downgrades_to_present_inactive_when_card_remains_present() {
        let mut handler = new_handler(true);
        handler.check_card_change();

        let mut response = [0u8; 271];
        let power_on = build_ccid_cmd(PC_TO_RDR_ICC_POWER_ON, 0, 6, &[]);
        handler.process_command(&power_on, &mut response);
        handler.driver_mut().power_off();

        let cmd = build_ccid_cmd(PC_TO_RDR_XFR_BLOCK, 0, 7, &[0x00, 0xA4, 0x04, 0x00]);
        let len = handler.process_command(&cmd, &mut response);
        let (header, payload) = parse_response(&response[..len]);

        assert_eq!(header.message_type, RDR_TO_PC_DATABLOCK);
        assert!(payload.is_empty());
        assert_eq!(
            header.specific[0],
            build_bstatus(
                COMMAND_STATUS_FAILED,
                SlotState::PresentInactive.icc_status()
            )
        );
        assert_eq!(handler.slot_state(), SlotState::PresentInactive);
    }

    #[test]
    fn test_get_parameters_returns_default_t1_params() {
        let mut handler = new_handler(true);
        handler.check_card_change();
        let cmd = build_ccid_cmd(PC_TO_RDR_GET_PARAMETERS, 0, 12, &[]);
        let mut response = [0u8; 271];

        let len = handler.process_command(&cmd, &mut response);
        let (header, payload) = parse_response(&response[..len]);

        assert_eq!(header.message_type, RDR_TO_PC_PARAMETERS);
        assert_eq!(
            header.specific[0],
            build_bstatus(
                COMMAND_STATUS_NO_ERROR,
                SlotState::PresentInactive.icc_status()
            )
        );
        assert_eq!(header.specific[2], 1);
        assert_eq!(payload, DEFAULT_T1_PARAMS);
    }

    #[test]
    fn test_set_parameters_updates_protocol_and_returns_t0_params() {
        let mut handler = new_handler(true);
        let cmd = build_set_parameters_cmd(0, 13, 0, &DEFAULT_T0_PARAMS);
        let mut response = [0u8; 271];

        let len = handler.process_command(&cmd, &mut response);
        let (header, payload) = parse_response(&response[..len]);

        assert_eq!(header.message_type, RDR_TO_PC_PARAMETERS);
        assert_eq!(header.specific[2], 0);
        assert_eq!(payload, DEFAULT_T0_PARAMS);
        assert_eq!(handler.current_protocol(), 0);
    }

    #[test]
    fn test_set_parameters_rejects_invalid_protocol_num() {
        // CCID Rev 1.1 §6.1.7: bProtocolNum is 0 (T=0) or 1 (T=1);
        // anything else must be rejected, not stored and echoed.
        let mut handler = new_handler(true);
        let cmd = build_set_parameters_cmd(0, 21, 2, &DEFAULT_T1_PARAMS);
        let mut response = [0u8; 271];

        let len = handler.process_command(&cmd, &mut response);
        let (header, payload) = parse_response(&response[..len]);

        assert_eq!(header.message_type, RDR_TO_PC_SLOTSTATUS);
        assert_eq!(header.seq, 21);
        assert!(payload.is_empty());
        assert_eq!(
            header.specific[0],
            build_bstatus(COMMAND_STATUS_FAILED, ICC_STATUS_NO_ICC)
        );
        assert_eq!(header.specific[1], CMD_NOT_SUPPORTED);
        assert_eq!(handler.current_protocol(), 1);
        assert!(!handler.t1_armed);
    }

    #[test]
    fn test_reset_parameters_restores_t1_defaults() {
        let mut handler = new_handler(true);
        let set_cmd = build_set_parameters_cmd(0, 14, 0, &DEFAULT_T0_PARAMS);
        let mut response = [0u8; 271];
        handler.process_command(&set_cmd, &mut response);

        let reset_cmd = build_ccid_cmd(PC_TO_RDR_RESET_PARAMETERS, 0, 15, &[]);
        let len = handler.process_command(&reset_cmd, &mut response);
        let (header, payload) = parse_response(&response[..len]);

        assert_eq!(header.message_type, RDR_TO_PC_PARAMETERS);
        assert_eq!(header.specific[2], 1);
        assert_eq!(payload, DEFAULT_T1_PARAMS);
        assert_eq!(handler.current_protocol(), 1);
    }

    #[test]
    fn test_xfr_block_increments_apdu_tx_count() {
        let mut handler = new_handler(true);
        handler.check_card_change();
        let mut response = [0u8; 271];
        let power_on = build_ccid_cmd(PC_TO_RDR_ICC_POWER_ON, 0, 6, &[]);
        handler.process_command(&power_on, &mut response);

        assert_eq!(handler.diagnostics().apdu_tx_count, 0);
        assert_eq!(handler.diagnostics().apdu_rx_count, 0);

        let cmd = build_ccid_cmd(PC_TO_RDR_XFR_BLOCK, 0, 7, &[0x00, 0xA4, 0x04, 0x00]);
        handler.process_command(&cmd, &mut response);

        assert_eq!(handler.diagnostics().apdu_tx_count, 1);
        assert_eq!(handler.diagnostics().apdu_rx_count, 1);
    }

    #[test]
    fn test_error_response_increments_error_count() {
        let mut handler = new_handler(false);
        let mut response = [0u8; 271];

        assert_eq!(handler.diagnostics().error_count, 0);

        let cmd = build_ccid_cmd(0x71, 0, 11, &[]);
        handler.process_command(&cmd, &mut response);

        assert_eq!(handler.diagnostics().error_count, 1);
    }

    #[test]
    fn test_card_present_reflected_in_diagnostics() {
        let mut handler = new_handler(false);
        handler.check_card_change();
        assert!(!handler.diagnostics().card_present);

        handler.driver_mut().set_card_present(true);
        handler.check_card_change();
        assert!(handler.diagnostics().card_present);

        handler.driver_mut().set_card_present(false);
        handler.check_card_change();
        assert!(!handler.diagnostics().card_present);
    }

    const CARD_UID: [u8; 7] = [0x04, 0xC4, 0x74, 0xFA, 0x96, 0x73, 0x80];

    fn new_handler_with_uid(card_present: bool) -> CcidHandler<MockNfcDriver> {
        let mut nfc = MockNfcDriver::new(card_present, &ATR, &APDU_RESPONSE);
        nfc.set_uid(&CARD_UID);
        CcidHandler::new(nfc)
    }

    fn power_on(handler: &mut CcidHandler<MockNfcDriver>) {
        handler.check_card_change();
        let cmd = build_ccid_cmd(PC_TO_RDR_ICC_POWER_ON, 0, 30, &[]);
        let mut response = [0u8; 271];
        handler.process_command(&cmd, &mut response);
        assert_eq!(handler.slot_state(), SlotState::PresentActive);
    }

    #[test]
    fn test_get_uid_pseudo_apdu_returns_uid_and_9000() {
        let mut handler = new_handler_with_uid(true);
        power_on(&mut handler);

        let cmd = build_ccid_cmd(PC_TO_RDR_XFR_BLOCK, 0, 31, &[0xFF, 0xCA, 0x00, 0x00, 0x00]);
        let mut response = [0u8; 271];
        let len = handler.process_command(&cmd, &mut response);
        let (header, payload) = parse_response(&response[..len]);

        assert_eq!(header.message_type, RDR_TO_PC_DATABLOCK);
        assert_eq!(
            header.specific[0],
            build_bstatus(
                COMMAND_STATUS_NO_ERROR,
                SlotState::PresentActive.icc_status()
            )
        );
        let mut expected = CARD_UID.to_vec();
        expected.extend_from_slice(&[0x90, 0x00]);
        assert_eq!(payload, expected.as_slice());
    }

    #[test]
    fn test_get_uid_bad_p1_p2_returns_6a86() {
        let mut handler = new_handler_with_uid(true);
        power_on(&mut handler);

        let cmd = build_ccid_cmd(PC_TO_RDR_XFR_BLOCK, 0, 32, &[0xFF, 0xCA, 0x01, 0x00, 0x00]);
        let mut response = [0u8; 271];
        let len = handler.process_command(&cmd, &mut response);
        let (_, payload) = parse_response(&response[..len]);

        assert_eq!(payload, [0x6A, 0x86]);
    }

    #[test]
    fn test_ff_cla_unsupported_ins_returns_6300() {
        let mut handler = new_handler_with_uid(true);
        power_on(&mut handler);

        // malformed_invalid_cla from the difftest matrix: the mock would
        // answer APDU_RESPONSE (9000) if this reached transmit_apdu.
        let cmd = build_ccid_cmd(
            PC_TO_RDR_XFR_BLOCK,
            0,
            33,
            &[0xFF, 0xA4, 0x00, 0x0C, 0x02, 0x3F, 0x00],
        );
        let mut response = [0u8; 271];
        let len = handler.process_command(&cmd, &mut response);
        let (_, payload) = parse_response(&response[..len]);

        assert_eq!(payload, [0x63, 0x00]);
    }

    #[test]
    fn test_short_ff_fragment_still_forwarded_to_card() {
        let mut handler = new_handler_with_uid(true);
        power_on(&mut handler);

        let cmd = build_ccid_cmd(PC_TO_RDR_XFR_BLOCK, 0, 34, &[0xFF]);
        let mut response = [0u8; 271];
        let len = handler.process_command(&cmd, &mut response);
        let (_, payload) = parse_response(&response[..len]);

        assert_eq!(payload, APDU_RESPONSE);
    }

    #[test]
    fn test_ff_pps_request_not_intercepted_as_pseudo_apdu() {
        let mut handler = new_handler_with_uid(true);
        power_on(&mut handler);

        let pps = [0xFF, 0x11, 0x00];
        let cmd = build_ccid_cmd(PC_TO_RDR_XFR_BLOCK, 0, 35, &pps);
        let mut response = [0u8; 271];
        let len = handler.process_command(&cmd, &mut response);
        let (_, payload) = parse_response(&response[..len]);

        assert_eq!(payload, pps);
    }

    #[test]
    fn test_get_uid_without_cached_uid_returns_6300() {
        let mut handler = new_handler(true);
        power_on(&mut handler);

        let cmd = build_ccid_cmd(PC_TO_RDR_XFR_BLOCK, 0, 36, &[0xFF, 0xCA, 0x00, 0x00, 0x00]);
        let mut response = [0u8; 271];
        let len = handler.process_command(&cmd, &mut response);
        let (_, payload) = parse_response(&response[..len]);

        assert_eq!(payload, [0x63, 0x00]);
    }

    #[test]
    fn test_get_uid_requires_active_slot() {
        let mut handler = new_handler_with_uid(true);
        handler.check_card_change();

        let cmd = build_ccid_cmd(PC_TO_RDR_XFR_BLOCK, 0, 37, &[0xFF, 0xCA, 0x00, 0x00, 0x00]);
        let mut response = [0u8; 271];
        let len = handler.process_command(&cmd, &mut response);
        let (header, payload) = parse_response(&response[..len]);

        assert_eq!(header.message_type, RDR_TO_PC_DATABLOCK);
        assert!(payload.is_empty());
        assert_eq!(header.specific[1], ICC_NOT_ACTIVE);
    }

    #[test]
    fn set_parameters_resets_stale_t1_endpoint_counters() {
        // Regression (#330, bench 2026-10-20): a long-lived pcscd keeps
        // the card POWERED between client connections — no power cycle,
        // so the take_card_reset disarm never fires. Each new client's
        // SCardConnect still sends SetParameters(T=1) + fresh ns=0
        // I-blocks. If the endpoint's counters survive the re-arm, the
        // first I(ns=0) hits the stale host_ns and the exchange
        // R-blocks/garbles the applet traffic (GET DATA → 6A88).
        let mut handler = new_handler_with_uid(true);
        power_on(&mut handler);
        let mut response = [0u8; 512];

        // Connection 1: arm the T=1 route and run one full exchange so
        // the endpoint's ns/host_ns toggle away from zero.
        let sp = build_set_parameters_cmd(0, 40, 1, &DEFAULT_T1_PARAMS);
        let _ = handler.process_command(&sp, &mut response);
        assert!(handler.t1_armed);

        let mut ib = Vec::new();
        ib.extend_from_slice(&[0x00, 0x00, 0x04, 0x00, 0xA4, 0x00, 0x00]);
        let mut x = 0u8;
        for &b in &ib {
            x ^= b;
        }
        ib.push(x);
        let payload = xfr_and_drive_wtx(&mut handler, 41, &ib);
        assert_eq!(
            payload[1] & 0x80,
            0x00,
            "sanity: connection-1 I-block must be answered with an I-block"
        );
        assert_ne!(
            handler.t1_debug_ns(),
            (0, 0),
            "sanity: counters must have advanced past the first exchange"
        );

        // Connection 2 WITHOUT a power cycle (long-lived pcscd): the new
        // client repeats SetParameters(T=1) then sends I(ns=0).
        let sp2 = build_set_parameters_cmd(0, 50, 1, &DEFAULT_T1_PARAMS);
        let _ = handler.process_command(&sp2, &mut response);
        assert_eq!(
            handler.t1_debug_ns(),
            (0, 0),
            "#330: SetParameters must reset the endpoint counters"
        );

        let payload2 = xfr_and_drive_wtx(&mut handler, 51, &ib);
        assert_eq!(
            payload2[1] & 0x80,
            0x00,
            "#330: fresh-session I(ns=0) must be answered with an I-block, \
             not R-block churn from stale counters"
        );
    }

    /// Send an I-block XfrBlock and drive the S(WTX) dance if the
    /// endpoint defers the answer behind one (DEFAULT_T1_PARAMS timing
    /// trips the WTX margin in the mock) — returns the final DataBlock
    /// T=1 payload.
    fn xfr_and_drive_wtx(handler: &mut CcidHandler<MockNfcDriver>, seq: u8, ib: &[u8]) -> Vec<u8> {
        let mut response = [0u8; 512];
        let xfr = build_ccid_cmd(PC_TO_RDR_XFR_BLOCK, 0, seq, ib);
        let len = handler.process_command(&xfr, &mut response);
        let payload = parse_response(&response[..len]).1.to_vec();
        if payload[1] == 0xC3 {
            let m = payload.get(3).copied().unwrap_or(2);
            let mut wtx_resp = vec![0x00, 0xE3, 0x01, m];
            let mut x = 0u8;
            for &b in &wtx_resp {
                x ^= b;
            }
            wtx_resp.push(x);
            let wxfr = build_ccid_cmd(PC_TO_RDR_XFR_BLOCK, 0, seq + 1, &wtx_resp);
            let len = handler.process_command(&wxfr, &mut response);
            return parse_response(&response[..len]).1.to_vec();
        }
        payload
    }

    #[test]
    fn power_on_disarms_stale_t1_route_for_pps_probe() {
        // Regression (bench-strace 2026-10-10): pcscd's connect sequence
        // sends a PPS probe (FF 01 FE) BEFORE SetParameters. If a prior
        // session left t1_armed set, the PPS feeds the T=1 endpoint and
        // the R-block garbage answer kills every subsequent connect.
        let mut handler = new_handler_with_uid(true);
        power_on(&mut handler);
        handler.t1_armed = true; // stale from a previous session
                                 // simulate the card reset of a NEW connect: power cycle
        let off = build_ccid_cmd(0x63, 0, 0, &[]);
        let mut response = [0u8; 271];
        let _ = handler.process_command(&off, &mut response);
        power_on(&mut handler);

        // After the card reset the route must be disarmed: a PPS request
        // echoes as PPS (direct path), not as a T=1 R-block.
        let pps = build_ccid_cmd(PC_TO_RDR_XFR_BLOCK, 0, 1, &[0xFF, 0x01, 0xFE]);
        let len = handler.process_command(&pps, &mut response);
        let (header, payload) = parse_response(&response[..len]);
        assert_eq!(header.message_type, RDR_TO_PC_DATABLOCK);
        assert_eq!(
            payload,
            &[0xFF, 0x01, 0xFE],
            "PPS must echo before SetParameters"
        );
    }

    #[test]
    fn session_loss_without_removal_disarms_t1_and_notifies() {
        // #444 (bench 2026-10-23, deaf-after-~7-cycles soft wedge): a
        // mid-exchange RF failure clears the driver session while the
        // card STAYS coupled — presence never flaps. Before the fix the
        // slot sat stale-PresentActive with a dead session, the armed
        // T=1 endpoint kept the dead conversation's counters, and pcscd
        // error-looped until ITS OWN restart (whose SetParameters was
        // the only endpoint reset that ever fired — the recovery
        // signature of the original report). Now: exactly one change
        // event, PresentInactive, and the T=1 route disarmed at EVENT
        // time (before the host's post-event PPS probe).
        let mut handler = new_handler_with_uid(true);
        power_on(&mut handler);
        let mut response = [0u8; 512];

        // Arm the T=1 route and advance the endpoint counters past the
        // first exchange (the #330 preamble).
        let sp = build_set_parameters_cmd(0, 40, 1, &DEFAULT_T1_PARAMS);
        let _ = handler.process_command(&sp, &mut response);
        assert!(handler.t1_armed);

        let mut ib = Vec::new();
        ib.extend_from_slice(&[0x00, 0x00, 0x04, 0x00, 0xA4, 0x00, 0x00]);
        let mut x = 0u8;
        for &b in &ib {
            x ^= b;
        }
        ib.push(x);
        let payload = xfr_and_drive_wtx(&mut handler, 41, &ib);
        assert_eq!(payload[1] & 0x80, 0x00);
        assert_ne!(handler.t1_debug_ns(), (0, 0));

        // Mid-exchange session death, card STILL on the coil.
        handler.driver_mut().set_session_active(false);
        assert_eq!(
            handler.check_card_change(),
            Some(true),
            "#444: session loss without removal is a card event"
        );
        assert_eq!(handler.slot_state(), SlotState::PresentInactive);
        assert!(!handler.t1_armed, "T=1 route disarmed at event time");
        assert_eq!(handler.t1_debug_ns(), (0, 0), "endpoint counters zeroed");

        // No event storm while the card sits inactive-but-coupled.
        assert_eq!(handler.check_card_change(), None);

        // The host's reconnect path, in pcscd's real order: IccPowerOn
        // re-activates the still-coupled card, THEN the PPS probe
        // echoes as PPS (direct path — the stale armed endpoint is
        // gone; SetParameters re-arms fresh).
        let on = build_ccid_cmd(PC_TO_RDR_ICC_POWER_ON, 0, 2, &[]);
        let len = handler.process_command(&on, &mut response);
        let (hdr, _pl) = parse_response(&response[..len]);
        assert_eq!(hdr.message_type, RDR_TO_PC_DATABLOCK);
        assert_eq!(handler.slot_state(), SlotState::PresentActive);

        let pps = build_ccid_cmd(PC_TO_RDR_XFR_BLOCK, 0, 3, &[0xFF, 0x01, 0xFE]);
        let len = handler.process_command(&pps, &mut response);
        let (_header, pl) = parse_response(&response[..len]);
        assert_eq!(pl, &[0xFF, 0x01, 0xFE], "PPS must echo after session loss");
    }

    #[test]
    fn session_loss_then_removal_still_reports_absent() {
        // The #444 transition must not swallow a later REAL removal:
        // presence bookkeeping continues from the (still-present) state
        // the session-loss branch recorded.
        let mut handler = new_handler_with_uid(true);
        power_on(&mut handler);

        handler.driver_mut().set_session_active(false);
        assert_eq!(handler.check_card_change(), Some(true));
        assert_eq!(handler.slot_state(), SlotState::PresentInactive);

        handler.driver_mut().set_card_present(false);
        assert_eq!(handler.check_card_change(), Some(false));
        assert_eq!(handler.slot_state(), SlotState::Absent);
    }

    #[test]
    fn s_block_answered_without_active_card() {
        // Issue #101 design note: S-block negotiation is the reader's own
        // link-layer duty (ISO 7816-3 s11.5.2) — the T=1 route must answer
        // an IFS request even when the slot has NO active card session
        // (battery/verification liveness probes), while I-blocks stay
        // gated on the card.
        let mut handler = new_handler(false); // card NOT present
        handler.t1_armed = true;
        handler.set_current_protocol(1);

        let ifsd = [0x00u8, 0xC1, 0x01, 0xFE, 0x3E];
        let msg = build_ccid_cmd(PC_TO_RDR_XFR_BLOCK, 0, 1, &ifsd);
        let mut resp = [0u8; 512];
        let n = handler.process_command(&msg, &mut resp);
        let (header, payload) = parse_response(&resp[..n]);
        assert_eq!(header.message_type, RDR_TO_PC_DATABLOCK);
        assert_eq!(
            payload,
            &[0x00, 0xE1, 0x01, 0xFE, 0x1E][..],
            "S-IFS must answer byte-exact with no card"
        );
        // command status OK despite inactive ICC
        assert_eq!(header.specific[0] & 0xC0, 0x00, "cmd status must be OK");

        // I-blocks still require the card:
        let iblock = [0x00u8, 0x02, 0x05, 0x00, 0xA4, 0x04, 0x00, 0x00, 0x00];
        let msg = build_ccid_cmd(PC_TO_RDR_XFR_BLOCK, 0, 1, &iblock);
        let n = handler.process_command(&msg, &mut resp);
        let (header, payload) = parse_response(&resp[..n]);
        assert!(
            header.specific[0] & 0xC0 != 0 || payload.is_empty(),
            "I-block without card must fail"
        );
    }

    #[test]
    fn t1_ifsd_request_answered_on_wire() {
        // The exact libccidtwin exchange (bench-proven bytes): the host
        // sends S-block IFS request 00 C1 01 FE LRC as an XfrBlock
        // payload; the reader must answer 00 E1 01 FE LRC — proto-t1.c
        // lines 795-810 reject anything else.
        let mut handler = new_handler_with_uid(true);
        power_on(&mut handler);
        handler.set_current_protocol(1);
        handler.t1_armed = true;
        let ifsd = [0x00u8, 0xC1, 0x01, 0xFE, 0x3E];
        let msg = build_ccid_cmd(PC_TO_RDR_XFR_BLOCK, 0, 1, &ifsd);
        let mut resp = [0u8; 512];
        let n = handler.process_command(&msg, &mut resp);
        let (_hdr, payload) = parse_response(&resp[..n]);
        assert_eq!(
            payload,
            &[0x00, 0xE1, 0x01, 0xFE, 0x1E][..],
            "S-block IFS response must be byte-exact"
        );
    }

    #[test]
    fn t1_i_block_apdu_relays_and_returns_i_block() {
        let mut handler = new_handler_with_uid(true);
        power_on(&mut handler);
        handler.set_current_protocol(1);
        handler.t1_armed = true;
        let mut resp = [0u8; 512];

        let apdu = [0x00u8, 0xA4, 0x04, 0x00, 0x00];
        let mut iblock = [0x00u8, 0x00, apdu.len() as u8, 0, 0, 0, 0, 0, 0, 0, 0, 0];
        iblock[3..3 + apdu.len()].copy_from_slice(&apdu);
        let end = 3 + apdu.len();
        iblock[end] = iblock[..end].iter().fold(0u8, |a, b| a ^ b);

        let msg = build_ccid_cmd(PC_TO_RDR_XFR_BLOCK, 0, 2, &iblock[..end + 1]);
        let n = handler.process_command(&msg, &mut resp);
        assert!(n >= 10);
        let (_hdr, payload) = parse_response(&resp[..n]);
        assert_eq!(payload[0], 0x00);
        assert_eq!(payload[1] & 0x80, 0x00, "I-block, not R/S");
        let plen = payload[2] as usize;
        assert_eq!(&payload[3..3 + plen], &[0x90, 0x00], "card answer in INF");
        let e = 3 + plen;
        assert_eq!(payload[e], payload[..e].iter().fold(0u8, |a, b| a ^ b));
    }

    #[test]
    fn chained_apdu_over_254_reaches_card_untruncated() {
        // G-03 regression: GP STORE DATA during CAP install chains a
        // case-3/4 APDU past 254 bytes; the relay used to clamp it to
        // 254 silently while reporting success.
        let mut handler = new_handler_with_uid(true);
        power_on(&mut handler);
        handler.set_current_protocol(1);
        handler.t1_armed = true;
        let mut resp = [0u8; 512];

        let apdu: Vec<u8> = std::iter::once(0x80)
            .chain(std::iter::repeat_n(0x5A, 298))
            .chain([0x90, 0x00].iter().copied())
            .collect();
        assert_eq!(apdu.len(), 301);

        let chunks: Vec<&[u8]> = apdu.chunks(32).collect();
        for (i, chunk) in chunks.iter().enumerate() {
            let more = i < chunks.len() - 1;
            // N(S) alternates per piece (§11.6.2.2, proto-t1.c); the
            // endpoint ACKs each piece with R(N(R)) = !N(S).
            let ns = (i & 1) as u8;
            let pcb = (ns << 6) | ((more as u8) << 5);
            let mut blk = vec![0x00u8, pcb, chunk.len() as u8];
            blk.extend_from_slice(chunk);
            blk.push(blk.iter().fold(0u8, |a, b| a ^ b));

            let msg = build_ccid_cmd(PC_TO_RDR_XFR_BLOCK, 0, 2, &blk);
            let n = handler.process_command(&msg, &mut resp);
            assert!(n >= 10);
            let (_hdr, payload) = parse_response(&resp[..n]);
            if more {
                assert_eq!(
                    payload[1],
                    0x80 | ((ns ^ 1) << 4),
                    "chain piece ACKed with R(!N(S))"
                );
            } else {
                let plen = payload[2] as usize;
                assert_eq!(&payload[3..3 + plen], &[0x90, 0x00]);
            }
        }

        assert_eq!(
            handler.core.driver_mut().0.last_apdu(),
            apdu.as_slice(),
            "full 301-byte APDU must reach the card — G-03 truncation"
        );
    }

    #[test]
    fn set_parameters_applies_t1_timing_to_endpoint() {
        // G-04: the negotiated BWI/IFSC must reach the endpoint, and
        // GetParameters must echo the accepted set (what pcscd believes)
        // instead of the static defaults.
        let mut handler = new_handler_with_uid(true);
        power_on(&mut handler);
        handler.set_current_protocol(1);
        handler.t1_armed = true;
        let mut resp = [0u8; 512];

        let mut params = DEFAULT_T1_PARAMS;
        params[5] = 0xFE; // bIFSC 254 — what the host derives from our TA3
        let cmd = build_set_parameters_cmd(0, 9, 1, &params);
        let n = handler.process_command(&cmd, &mut resp);
        let (header, payload) = parse_response(&resp[..n]);
        assert_eq!(header.message_type, RDR_TO_PC_PARAMETERS);
        assert_eq!(payload, params, "SetParameters must echo the accepted set");

        // A 64-byte INF piece exceeds DEFAULT_HOST_IFSD (32) but fits
        // the negotiated 254 — must be chain-ACKed, not bad_block'ed.
        let piece = [0x5Au8; 64];
        let pcb = 1u8 << 5; // I-block (bit 6 clear) + more-bit set (§11.3)
        let mut blk = vec![0x00u8, pcb, piece.len() as u8];
        blk.extend_from_slice(&piece);
        blk.push(blk.iter().fold(0u8, |a, b| a ^ b));
        let msg = build_ccid_cmd(PC_TO_RDR_XFR_BLOCK, 0, 10, &blk);
        let n = handler.process_command(&msg, &mut resp);
        let (_hdr, payload) = parse_response(&resp[..n]);
        assert_eq!(payload[1], 0x90, "chain piece ACKed with R(!N(S)) = R(1)");
    }

    #[test]
    fn malformed_block_under_t1_demands_retransmit() {
        // At TPDU level the host engine sends ONLY T=1 blocks; a 4-byte
        // fragment is a malformed block (LEN says 4, only 1 INF byte
        // arrived) — the endpoint answers R(N(R), error) per §11.5.3.
        let mut handler = new_handler_with_uid(true);
        power_on(&mut handler);
        handler.set_current_protocol(1);
        handler.t1_armed = true;
        let mut resp = [0u8; 512];

        let fragment = [0x00u8, 0xA4, 0x04, 0x00];
        let msg = build_ccid_cmd(PC_TO_RDR_XFR_BLOCK, 0, 3, &fragment);
        let n = handler.process_command(&msg, &mut resp);
        assert!(n >= 10);
        let (_hdr, payload) = parse_response(&resp[..n]);
        assert_eq!(payload[1] & 0xC0, 0x80, "R-block, not I/S");
    }

    #[test]
    fn retransmitted_t1_iblock_serves_cache_not_card() {
        // #101: a retransmitted I-block XfrBlock (our DataBlock was
        // lost on the wire) must return byte-identical bytes with NO
        // second card exchange — re-executing an INSTALL-class APDU is
        // the double-INSTALL hazard.
        let mut handler = new_handler_with_uid(true);
        power_on(&mut handler);
        handler.set_current_protocol(1);
        handler.t1_armed = true;
        let mut resp = [0u8; 512];

        let apdu = [0x84u8, 0xE6, 0x02, 0x00, 0x00];
        let mut iblock = [0u8; 3 + 5 + 1];
        iblock[0] = 0x00;
        iblock[1] = 0x00;
        iblock[2] = apdu.len() as u8;
        iblock[3..3 + apdu.len()].copy_from_slice(&apdu);
        let end = 3 + apdu.len();
        iblock[end] = iblock[..end].iter().fold(0u8, |a, b| a ^ b);

        let msg = build_ccid_cmd(PC_TO_RDR_XFR_BLOCK, 0, 2, &iblock[..end + 1]);
        let n = handler.process_command(&msg, &mut resp);
        let (_hdr, first_payload) = parse_response(&resp[..n]);
        let first_payload = first_payload.to_vec();
        let tx_after_first = handler.diagnostics().apdu_tx_count;

        let retry = build_ccid_cmd(PC_TO_RDR_XFR_BLOCK, 0, 3, &iblock[..end + 1]);
        let n2 = handler.process_command(&retry, &mut resp);
        let (_hdr2, retry_payload) = parse_response(&resp[..n2]);

        assert_eq!(
            first_payload, retry_payload,
            "replay must be byte-identical"
        );
        assert_eq!(
            handler.diagnostics().apdu_tx_count,
            tx_after_first,
            "no second card exchange"
        );
    }

    // GREAT EXPECTATION (#152): card death mid-exchange under an armed
    // T=1 route must answer with a synthesized card-timeout SW in the
    // I-block INF — NOT an empty INF. At TPDU level the host's own T=1
    // engine (libccid proto-t1.c t1_xcv) sees only the INF; an empty
    // INF delivers SUCCESS + 0 bytes to the app — the GlobalPlatformPro
    // ByteBuffer crash (gp #307). SW 64 00 = the same SW libccid
    // synthesizes for bError 0xF0 (commands.c CCID_Receive "case 0xF0").
    #[test]
    fn t1_card_death_mid_exchange_answers_synthesized_timeout_sw() {
        let mut handler = new_handler_with_uid(true);
        power_on(&mut handler);
        handler.set_current_protocol(1);
        handler.t1_armed = true;
        // Card dies mid-session: transmit_apdu now fails (mock: NoCard).
        handler.core.driver_mut().0.set_card_present(false);
        let mut resp = [0u8; 512];

        let apdu = [0x00u8, 0xA4, 0x04, 0x00, 0x00];
        let mut iblock = [0u8; 3 + 5 + 1];
        iblock[0] = 0x00;
        iblock[1] = 0x00;
        iblock[2] = apdu.len() as u8;
        iblock[3..3 + apdu.len()].copy_from_slice(&apdu);
        let end = 3 + apdu.len();
        iblock[end] = iblock[..end].iter().fold(0u8, |a, b| a ^ b);

        let msg = build_ccid_cmd(PC_TO_RDR_XFR_BLOCK, 0, 2, &iblock[..end + 1]);
        let n = handler.process_command(&msg, &mut resp);
        let (header, payload) = parse_response(&resp[..n]);

        assert_eq!(header.message_type, RDR_TO_PC_DATABLOCK);
        assert_eq!(header.specific[1], 0);
        // T=1 block = NAD + PCB + LEN + INF + LRC: I-block (PCB bit7=0)
        // whose INF is the synthesized SW: LEN=2, 64 00, valid LRC —
        // the app sees SW 6400, never empty data.
        assert_eq!(payload.len(), 6);
        assert_eq!(payload[0], 0x00);
        assert_eq!(payload[1] & 0x80, 0x00);
        assert_eq!(payload[2], 2);
        assert_eq!(payload[3..5], [0x64, 0x00]);
        assert_eq!(payload[5], payload[..5].iter().fold(0u8, |a, b| a ^ b));
        assert_eq!(handler.slot_state(), SlotState::PresentInactive);
    }
}
