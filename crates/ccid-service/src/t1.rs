//! ISO 7816-3 §11 T=1 block endpoint — the reader terminates the host's
//! T=1 protocol and relays plain APDUs to the card (NFC ISO-DEP).
//!
//! WHY THIS EXISTS (the libccidtwin T=1 wall, root-caused 2026-10-09):
//! libccid's serial (GemPC Twin) backend has no CCID descriptor
//! negotiation — it hardcodes the host as T=1 initiator and exchanges
//! raw T=1 blocks through XfrBlock. A reader that merely relays those
//! bytes to the card gets SW=6E00 for every S-block (`00 C1 01 FE` IFS
//! request answered by the card as a garbage APDU). This module makes
//! the FIRMWARE the T=1 responder instead: S-blocks are answered
//! locally, I-block INF fields are assembled into APDUs, card responses
//! are re-framed as I-block chains.
//!
//! Block layout (§11.3): NAD(1) | PCB(1) | LEN(1) | INF(LEN) | LRC(1).
//! LRC = XOR of all preceding bytes (§11.3.3.1). The endpoint is the
//! T=1 "card" side; the host (libccid t1.c) is the initiator.
//!
//! PCBs (§11.4.2; bit names b8..b1, b1 = LSB — audit
//! docs/t1_pcb_layout_audit.md):
//! - I-block: 0 N(S) M N(R) 0 0 0 0  — ns<<6 | m<<5 | nr<<4
//!   (N(R) at b5/weight 0x10 — the SAME position as in R-blocks; the
//!   piggybacked ACK of the host's last chain, NOT an RFU violation)
//! - R-block: 1 0 0 N(R) 0 0 err     — 0x80 | nr<<4 | err
//! - S-block request/response: C0/E0 RESYNC, C1/E1 IFS, C2/E2 ABORT,
//!   C3/E3 WTX (response = request | 0x20 — b6, weight 0x20).
//!
//! SPEC-CITED INVARIANTS:
//! - §11.6.2: S(IFS request N) announces the SENDER's new receive size;
//!   the peer replies S(IFS response N). libccid always opens with
//!   `00 C1 01 FE` — answered D1 FE, our send limit becomes 254.
//! - §11.6.2.2: chaining — N(S) alternates after EVERY I-block; M=1 means
//!   more to follow; the receiver ACKs a chain piece with R(N(R)) = !N(S),
//!   and the next piece carries that N(S) (openct `proto-t1.c` advances
//!   its chain only on a DIFFERENT N(R) — a same-number ACK is "resend").
//! - §11.6.2 WTX: the responder needing more than BWT sends
//!   S(WTX request m); the initiator grants S(WTX response m) and waits
//!   m × BWT. Without this, card ops slower than the host's BWT
//!   (BWI=4 → ~177 ms; on-card RSA runs seconds) would time out.

use ccid_protocol::atr::t1_bwt_ms;
use heapless::Vec;

/// Max INF field (§11.6.2 IFS ceiling is 254). Quote-locked (#142 G-03)
/// to the host engine's own block buffer — the largest INF any openct
/// peer will ever frame or accept:
// T1_H: #define T1_BUFFER_SIZE (3 + 254 + 2)
pub const MAX_IFSC: usize = 254;
/// Relay capacity: max APDU/response assembled from a chain. Public so
/// the CCID handler's copy buffer derives from it — independent sizes
/// caused the G-03 silent-truncation bug.
///
/// Lock (#142 G-03): `feed` rejects any piece that would cross this
/// bound with R(N(R), EDC) (`chain_overflow_answers_r_other_error`),
/// and the handler's copy buffer is `[u8; MAX_RELAY]` by derivation
/// (`chained_apdu_over_254_reaches_card_untruncated`) — truncation is
/// impossible by construction on both sides of the relay.
pub const MAX_RELAY: usize = 512;

/// Quote-locked (#142 G-03): the host engine's DEFAULT send chunk is 32
/// when the ATR carries no TA3 — everything larger arrives as a chain,
/// which is why 32 is the correct pre-negotiation accept size:
// T1: t1->ifsc = 32;
const DEFAULT_HOST_IFSD: usize = 32;

// G-04/G-05: the BWI our synthetic ATR advertises in TB3 and the baud
// the host computes BWT in (no TA1 in the ATR → default Fi 372/Di 1 in
// the card clock domain — the same 4 MHz/372 = 10752 the STM32 locks
// its BWT tests against). BWT(BWI=4) ≈ 1.43 s: comfortably above the
// bench card's 18–25 ms answer floor, so WTX fires only for
// seconds-class on-card crypto — exactly when §11.6.2 intends it.
const ATR_TB3_BWI: u8 = 4;
const HOST_DEFAULT_BAUD: u32 = 10_752;
// Serial turnaround margin folded into the WTX m size (our block TX +
// host processing, beyond the card exchange itself).
const WTX_TURNAROUND_MS: u32 = 100;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Pcb {
    /// N(S), more-chaining bit, N(R)
    I { ns: u8, more: bool, nr: u8 },
    /// N(R), error code 0..3 (0 = retransmit-request/ACK semantics)
    R { nr: u8, err: u8 },
    /// S-block; kind tag and whether request or response
    S { kind: SKind, response: bool },
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SKind {
    Resync,
    Ifs,
    Abort,
    Wtx,
}

fn parse_pcb(pcb: u8) -> Option<Pcb> {
    // ISO 7816-3 Table 45 (§11.4.2): N(S) at b7 (weight 0x40), M at b6
    // (0x20), N(R) at b5 (0x10) — in BOTH I- and R-blocks. b4..b1 are
    // 0 (I) / error code (R). Bit names are b8..b1 with b1 = LSB.
    //
    // Block-type prefixes, triangulated across BOTH tracked engines
    // (#142 G-01 quote-lock; docs/t1_pcb_layout_audit.md):
    // T1_H: #define T1_I_BLOCK 0x00
    // T1_H: #define T1_R_BLOCK 0x80
    // T1_H: #define T1_S_BLOCK 0xC0
    // ST_T1: #define T1_I_BLOCK 0x00U /* PCB (I-block: b8 = 0) */
    // ST_T1: #define T1_R_BLOCK 0x80U /* PCB (R-block: b8 b7 = 10) */
    // ST_T1: #define T1_S_BLOCK 0xC0U /* PCB (S-block: b8 b7 = 11) */
    match pcb & 0x80 {
        0x00 => Some(Pcb::I {
            ns: (pcb >> 6) & 1,
            more: pcb & 0x20 != 0,
            nr: (pcb >> 4) & 1,
        }),
        0x80 => match pcb & 0xC0 {
            0x80 => Some(Pcb::R {
                nr: (pcb >> 4) & 1,
                err: pcb & 0x03,
            }),
            _ => {
                let response = pcb & 0x20 != 0;
                let kind = match pcb & 0x03 {
                    0x00 => SKind::Resync,
                    0x01 => SKind::Ifs,
                    0x02 => SKind::Abort,
                    0x03 => SKind::Wtx,
                    _ => return None,
                };
                Some(Pcb::S { kind, response })
            }
        },
        _ => None,
    }
}

fn lrc(bytes: &[u8]) -> u8 {
    bytes.iter().fold(0, |a, b| a ^ b)
}

fn block(pcb: u8, inf: &[u8]) -> Vec<u8, 520> {
    let mut v = Vec::new();
    let _ = v.extend_from_slice(&[0x00, pcb, inf.len() as u8]);
    let _ = v.extend_from_slice(inf);
    let checksum = lrc(&v);
    let _ = v.push(checksum);
    v
}

/// Serial-dialect I-block PCB: b8=0, b7=N(S), b6=M, b5=N(R), b4..b1=0.
/// N(R) at b5 (weight 0x10) is the piggybacked ACK of the host's last
/// chain — conformant, and UNCHECKED by the host engine (it validates a
/// received I-block's N(S) at b7 only). Audit: docs/t1_pcb_layout_audit.md.
fn i_pcb(ns: u8, more: bool, nr: u8) -> u8 {
    // T1: #define T1_I_SEQ_SHIFT 6
    // ST_T1: #define T1_I_SEQ_SHIFT 6U /* N(S) position (bit 7) */
    (ns << 6) | ((more as u8) << 5) | (nr << 4)
}

fn r_pcb(nr: u8, err: u8) -> u8 {
    // T1: #define T1_R_SEQ_SHIFT 4
    // ST_T1: #define T1_R_SEQ_SHIFT 4U /* N(R) position (b5) */
    0x80 | (nr << 4) | err
}

fn s_pcb(kind: SKind, response: bool) -> u8 {
    let base = match kind {
        SKind::Resync => 0xC0,
        SKind::Ifs => 0xC1,
        SKind::Abort => 0xC2,
        SKind::Wtx => 0xC3,
    };
    // §11.4.2: S-response sets b6 (weight 0x20), per proto-t1.c
    // `#define T1_S_RESPONSE 0x20`. The host engine validates
    // `pcb == S | 0x20 | type` (proto-t1.c t1_negotiate_ifsd) and
    // rejects 0x1x-encodings.
    // T1: #define T1_S_RESPONSE 0x20
    // ST_T1: #define T1_S_RESPONSE 0x20U /* If response: set bit b6, if request reset b6 in PCB S-Block */
    base | ((response as u8) << 5)
}

#[derive(Debug, PartialEq, Eq)]
pub enum FeedResult {
    /// Bytes to return to the host immediately (no card I/O).
    Immediate(Vec<u8, 520>),
    /// A complete APDU assembled from (possibly chained) I-blocks:
    /// relay it to the card, then call [`T1Endpoint::card_response`].
    Apdu(Vec<u8, MAX_RELAY>),
}

pub struct T1Endpoint {
    /// Our send sequence number (0/1), toggles per completed chain.
    ns: u8,
    /// Host send sequence we expect next (0/1), toggles per complete
    /// host chain.
    host_ns: u8,
    /// Max INF we send (§11.6.2 — raised by the host's IFS negotiation).
    send_ifsc: usize,
    /// Max INF we accept from the host.
    host_ifsd: usize,
    /// Incoming chain accumulator (host → card).
    recv_chain: Vec<u8, MAX_RELAY>,
    /// Outgoing chain remainder (card → host) after the first block.
    send_chain: heapless::Vec<u8, MAX_RELAY>,
    /// Last block we sent (for R-block retransmit, §11.5.3.3).
    last_sent: Option<Vec<u8, 520>>,
    /// Card response held while the WTX dance runs.
    wtx_pending: bool,
    /// The BWI the host currently believes (BWT = `t1_bwt_ms(bwi, …)`);
    /// drives the WTX request size (G-04). Defaults to the BWI our
    /// synthetic ATR advertises in TB3; updated by SetParameters.
    host_bwi: u8,
    /// #101 retry-idempotence: ns of the last COMPLETED host chain
    /// (pre-toggle) whose answer already went out. A retransmitted
    /// I-block carrying this ns means our answer was lost on the wire.
    retry_ns: Option<u8>,
    /// First frame of the answer to the last completed host chain
    /// (the WTX request while the dance runs, the first I-block after
    /// the grant). Replaying it never re-executes the APDU — a
    /// double-INSTALL-class hazard — and never dead-airs the host
    /// (libccid answers our old R(N(R),0) with a resend, forever).
    retry_first_frame: Option<Vec<u8, 520>>,
}

impl Default for T1Endpoint {
    fn default() -> Self {
        Self::new()
    }
}

impl T1Endpoint {
    pub fn new() -> Self {
        T1Endpoint {
            ns: 0,
            host_ns: 0,
            send_ifsc: 32,
            host_ifsd: DEFAULT_HOST_IFSD,
            recv_chain: Vec::new(),
            send_chain: Vec::new(),
            last_sent: None,
            wtx_pending: false,
            host_bwi: ATR_TB3_BWI,
            retry_ns: None,
            retry_first_frame: None,
        }
    }

    /// Apply the host-negotiated T=1 timing from SetParameters (G-04):
    /// `bwi` sizes future WTX requests against the BWT the host
    /// actually believes; `ifsc` raises the INF size we accept from
    /// host chains (§6.1.7 bIFSC).
    pub fn set_host_timing(&mut self, bwi: u8, ifsc: u8) {
        self.host_bwi = bwi;
        self.host_ifsd = (ifsc as usize).clamp(16, MAX_IFSC);
    }

    pub fn reset(&mut self) {
        *self = T1Endpoint::new();
    }

    /// Test-only: the live (ns, host_ns) counters — #330 regression
    /// coverage asserts the SetParameters reset actually zeroed them.
    /// Cross-crate test instrumentation (t_72e1e2ed): pub because the
    /// #330 regression tests live in the esp32-ccid test build too.
    pub fn debug_ns(&self) -> (u8, u8) {
        (self.ns, self.host_ns)
    }

    /// Process one host block (an XfrBlock payload while T=1 is active).
    pub fn feed(&mut self, bytes: &[u8]) -> FeedResult {
        if bytes.len() < 4 {
            return self.bad_block();
        }
        let (nad, pcb, len) = (bytes[0], bytes[1], bytes[2] as usize);
        let inf_end = 3 + len;
        if bytes.len() != inf_end + 1 || len > MAX_IFSC {
            return self.bad_block();
        }
        if lrc(&bytes[..inf_end]) != bytes[inf_end] {
            return self.bad_block();
        }
        let inf = &bytes[3..inf_end];

        match parse_pcb(pcb) {
            Some(Pcb::S { kind, response }) => {
                if response {
                    self.on_s_response(kind, inf)
                } else {
                    self.on_s_request(kind, inf)
                }
            }
            Some(Pcb::R { .. }) => {
                // Any R-block: retransmit the last block (§11.5.3.3).
                // Our chains are only ever ACKed mid-flight, so treating
                // every R as "send next/repeat" is the interoperable move.
                if self.wtx_pending {
                    // A WTX response arrives as an S-block, not R — but a
                    // stray R here means the host never saw the WTX: resend it.
                    if let Some(last) = &self.last_sent {
                        return FeedResult::Immediate(last.clone());
                    }
                }
                if let Some(rest) = self.take_next_chain_block() {
                    return FeedResult::Immediate(rest);
                }
                if let Some(last) = &self.last_sent {
                    return FeedResult::Immediate(last.clone());
                }
                self.bad_block()
            }
            Some(Pcb::I { ns, more, nr: _ }) => {
                let _ = nad;
                if ns != self.host_ns {
                    // Not the piece we expect. After a COMPLETED chain the
                    // only legal carrier of the old ns is a retransmission of
                    // the final piece (our answer was lost): serve the cache
                    // (#101 retry-idempotence — never re-execute the APDU).
                    if Some(ns) == self.retry_ns && !more {
                        if let Some(frame) = &self.retry_first_frame {
                            return FeedResult::Immediate(frame.clone());
                        }
                    }
                    // §11.6.3.2 Rule 5: R(N(R)) requests I(N(S) = N(R)). This
                    // is also the re-ACK of a chain piece whose R was lost
                    // (host_ns = ns ^ 1): never re-append it.
                    return self.chain_ack();
                }
                if inf.len() > self.host_ifsd {
                    return self.bad_block();
                }
                if self.recv_chain.len() + inf.len() > MAX_RELAY {
                    return self.bad_block();
                }
                let _ = self.recv_chain.extend_from_slice(inf);
                // §11.6.2.2 (openct proto-t1.c, R-block branch): N(S)
                // alternates after EVERY I-block, chained or not. A chained
                // piece is acknowledged with R(N(R)) = !N(S), and the host
                // advances only when N(R) differs from the N(S) it just sent
                // — a same-number ACK means "send that piece again", which is
                // how every chained APDU used to livelock (2026-12-02).
                self.host_ns ^= 1;
                if more {
                    return self.chain_ack();
                }
                let apdu = core::mem::replace(&mut self.recv_chain, Vec::new());
                FeedResult::Apdu(apdu)
            }
            None => self.bad_block(),
        }
    }

    fn on_s_request(&mut self, kind: SKind, inf: &[u8]) -> FeedResult {
        match kind {
            SKind::Resync => {
                // §11.5.3.2: reset and reply S(RESYNC response).
                self.ns = 0;
                self.host_ns = 0;
                self.recv_chain.clear();
                self.send_chain.clear();
                self.wtx_pending = false;
                self.retry_ns = None;
                self.retry_first_frame = None;
                let rsp = block(s_pcb(SKind::Resync, true), &[]);
                self.last_sent = Some(rsp.clone());
                FeedResult::Immediate(rsp)
            }
            SKind::Ifs => {
                let new_ifs = *inf.first().unwrap_or(&32) as usize;
                // Host announces its receive size: bound OUR sends by it.
                self.send_ifsc = new_ifs.min(MAX_IFSC);
                let rsp = block(s_pcb(SKind::Ifs, true), inf);
                self.last_sent = Some(rsp.clone());
                FeedResult::Immediate(rsp)
            }
            SKind::Abort => {
                // The abort ends the chained exchange in BOTH directions:
                // drop the staged answer too, or a WTX grant that is
                // still in flight delivered the aborted card answer
                // (found 2026-12-02).
                self.recv_chain.clear();
                self.send_chain.clear();
                self.wtx_pending = false;
                let rsp = block(s_pcb(SKind::Abort, true), inf);
                self.last_sent = Some(rsp.clone());
                FeedResult::Immediate(rsp)
            }
            SKind::Wtx => {
                // Host-requested WTX is unusual (initiator-side); echo the
                // response to keep the exchange legal. The host engine's
                // own WTX S-block contract expects LEN=1 (#142 G-04):
                // T1: case T1_S_WTX:
                // T1: if (sdata[LEN] != 1)
                let rsp = block(s_pcb(SKind::Wtx, true), inf);
                self.last_sent = Some(rsp.clone());
                FeedResult::Immediate(rsp)
            }
        }
    }

    /// R(N(R)) for the piece just accepted — and, as of 2026-12-04, the
    /// block to retransmit when the terminal's R-block asks for it (ISO
    /// 7816-3 Rule 7.4.2; ETSI TS 102 230-1 §7.3.8/7.3.9, found by the
    /// lane scenarios in #641). The R-block handler replays `last_sent`;
    /// a chain ACK that never got stored there came back as the previous
    /// S-response.
    fn chain_ack(&mut self) -> FeedResult {
        let ack = block(r_pcb(self.host_ns, 0), &[]);
        self.last_sent = Some(ack.clone());
        FeedResult::Immediate(ack)
    }

    fn on_s_response(&mut self, kind: SKind, inf: &[u8]) -> FeedResult {
        match kind {
            SKind::Wtx if self.wtx_pending => {
                // Host granted the WTX: send the deferred first block.
                // Rule 3: an I-block follows the grant. When the card
                // exchange yielded nothing there is no staged chain, and
                // this used to answer R(NAK, EDC) with ns un-toggled
                // (`00 91 00 91`, found 2026-12-02) — an error block
                // where the host engine waits for an I-block.
                self.wtx_pending = false;
                let b = self
                    .take_next_chain_block()
                    .unwrap_or_else(|| self.final_empty_block());
                // The real answer supersedes the WTX request as the
                // cached replay frame (#101).
                self.retry_first_frame = Some(b.clone());
                FeedResult::Immediate(b)
            }
            _ => {
                let _ = inf;
                // Unsolicited response: retransmit last (interop-safe).
                if let Some(last) = &self.last_sent {
                    FeedResult::Immediate(last.clone())
                } else {
                    self.bad_block()
                }
            }
        }
    }

    /// Frame a card response. `took_ms` drives the WTX dance: if the
    /// card exceeded the host's BWT budget, return S(WTX request m)
    /// first; the actual I-block goes out when the host's WTX response
    /// (or any next XfrBlock) arrives.
    pub fn card_response(&mut self, rsp: &[u8], took_ms: u32) -> Vec<u8, 520> {
        // Stage the full response as the outgoing chain.
        self.send_chain.clear();
        let cap = rsp.len().min(MAX_RELAY);
        let _ = self.send_chain.extend_from_slice(&rsp[..cap]);

        // G-04 (§11.6.2): request WTX only when the card exchange
        // threatens the host's BWT window, and size m to cover it — the
        // host multiplies its read timeout by m exactly once
        // (proto-t1.c t1_xcv), so m = elapsed/BWT rounded up plus a
        // turnaround margin. The old fixed m=2 at a flat 150 ms was
        // detached from every window the host actually runs.
        //
        // The host-side extension, quote-locked (#142 G-04):
        // T1: if (t1->wtx > 1)
        // T1: {
        // T1: /* set the new temporary timeout at WTX card request */
        // T1: ccid_desc->readTimeout *=  t1->wtx;

        // m ceiling 59, cross-cited to the NFC side (#142 G-04): the
        // ISO-DEP WTX multiplier shares the 7816-3 lineage and the same
        // 1..59 legal range (14443-4 §7.3) — our canonical 14443
        // reference enforces it in check_wtx:
        // ISODEP: /// §7.3: the INF field is one byte whose low six bits code a WTXM of 1
        // ISODEP: /// to 59; 0 and 60 to 63 are RFU. A peer that keeps asking for more time
        // ISODEP: if !(1..=59).contains(&wtxm) {
        let bwt = t1_bwt_ms(self.host_bwi, HOST_DEFAULT_BAUD);
        if took_ms + WTX_TURNAROUND_MS > bwt {
            let m = ((took_ms + WTX_TURNAROUND_MS).div_ceil(bwt)).clamp(2, 59) as u8;
            self.wtx_pending = true;
            let wtx = block(s_pcb(SKind::Wtx, false), &[m]);
            self.last_sent = Some(wtx.clone());
            self.cache_retry_answer(wtx.clone());
            return wtx;
        }
        let first = self
            .take_next_chain_block()
            .unwrap_or_else(|| self.final_empty_block());
        self.cache_retry_answer(first.clone());
        first
    }

    /// Arm the #101 replay cache: `frame` is the first frame of the
    /// answer to the chain that just completed (`host_ns` already
    /// toggled in `feed`, so the answered ns is the complement).
    fn cache_retry_answer(&mut self, frame: Vec<u8, 520>) {
        self.retry_ns = Some(self.host_ns ^ 1);
        self.retry_first_frame = Some(frame);
    }

    /// Empty-payload final I-block: still a real final block — toggles
    /// N(S) (§11.6.3) and latches last_sent for §11.5.3.3 retransmit, or
    /// every later block runs one ns behind the host engine.
    fn final_empty_block(&mut self) -> Vec<u8, 520> {
        let b = block(i_pcb(self.ns, false, self.host_ns), &[]);
        self.ns ^= 1;
        self.last_sent = Some(b.clone());
        b
    }

    /// Next outgoing chain block (first call after staging, then one
    /// per host R-ACK). Send-side truncation policy (#142 G-03
    /// quote-lock): chunk at the negotiated IFS and set the M bit —
    /// exactly the host engine's own send-side behavior:
    // T1: if (len > t1->ifsc) {
    // T1: pcb |= T1_MORE_BLOCKS;
    // T1: len = t1->ifsc;
    // T1: more = true;
    // T1: }
    fn take_next_chain_block(&mut self) -> Option<Vec<u8, 520>> {
        if self.send_chain.is_empty() {
            return None;
        }
        let chunk = self.send_ifsc.min(self.send_chain.len());
        let more = self.send_chain.len() > chunk;
        let mut inf: heapless::Vec<u8, MAX_RELAY> = Vec::new();
        let _ = inf.extend_from_slice(&self.send_chain[..chunk]);
        for _ in 0..chunk {
            self.send_chain.remove(0);
        }
        let b = block(i_pcb(self.ns, more, self.host_ns), &inf);
        // §11.6.2.2: N(S) alternates after every I-block, chained or not —
        // the host ACKs each piece with R(N(R)) = !N(S) and rejects a second
        // block carrying the same N(S) ("wrong nr", proto-t1.c).
        self.ns ^= 1;
        self.last_sent = Some(b.clone());
        Some(b)
    }

    fn bad_block(&mut self) -> FeedResult {
        // §11.5.3: answer with R(N(R), parity-error) demanding retransmit.
        // Error code 0x01 = EDC error in both tracked engines (#142 G-01
        // quote-lock — the err nibble of the Table-45 R-block layout):
        // T1: #define T1_IS_ERROR(pcb) ((pcb) & 0x0F)
        // T1: #define T1_EDC_ERROR 0x01
        // ST_T1: #define T1_EDC_ERROR 0x01U /* [b6..b1] = 0-N(R)-0001 */
        FeedResult::Immediate(block(r_pcb(self.host_ns, 1), &[]))
    }
}

/// Monotonic microseconds for the WTX decision (§11.6.2): the card path
/// can run seconds (on-card RSA) — beyond any host BWT.
///
/// Clock is INJECTED (t_72e1e2ed crate boundary): the kernel crate has
/// no ESP-IDF dependency, so target mains install the platform clock
/// (`install_clock`, esp-idf `esp_timer_get_time`) at boot — same hook
/// pattern as [`crate::ccid_serial_server::time_extension`]. Before
/// install (and on host builds) the clock reads 0, exactly the old
/// host-build behavior.
static CLOCK_FN: core::sync::atomic::AtomicUsize = core::sync::atomic::AtomicUsize::new(0);

/// Install the platform monotonic clock (microseconds). Firmware bins
/// call this as the first serving-setup step; the kernel never calls it.
pub fn install_clock(clock: fn() -> i64) {
    CLOCK_FN.store(clock as usize, core::sync::atomic::Ordering::SeqCst);
}

pub fn now_us() -> i64 {
    let raw = CLOCK_FN.load(core::sync::atomic::Ordering::SeqCst);
    if raw == 0 {
        return 0;
    }
    // Sound: `raw` was stored by `install_clock` from a `fn() -> i64`.
    let clock: fn() -> i64 = unsafe { core::mem::transmute(raw) };
    clock()
}

pub fn elapsed_ms_since(started_us: i64) -> u32 {
    ((now_us() - started_us) / 1000).max(0) as u32
}

/// True for an S-block REQUEST (RESYNC/IFS/ABORT/WTX) — the reader's own
/// link-layer duty per ISO 7816-3 §11.5.2: negotiation is answered by the
/// reader itself and does not require an active card session. I-blocks and
/// R-blocks DO need the card (APDU payload / retransmission of a card-bound
/// response) and stay gated on PresentActive.
pub fn is_s_block_request(bytes: &[u8]) -> bool {
    // Block layout §11.3: NAD(1) | PCB(1) | LEN(1) | INF | LRC.
    if bytes.len() < 4 {
        return false;
    }
    let pcb = bytes[1];
    // S-block: 11 b5 0 kind — request has bit 4 clear (response sets it).
    // Type prefix quote-locked to both tracked engines (#142 G-01):
    // T1_H: #define T1_S_BLOCK 0xC0
    (pcb & 0xC0) == 0xC0 && (pcb & 0x10) == 0
}

#[cfg(test)]
mod tests {
    use super::*;

    fn host_i(ns: u8, more: bool, nr: u8, inf: &[u8]) -> Vec<u8, 520> {
        block(i_pcb(ns, more, nr), inf)
    }

    #[test]
    fn pcb_bit_layout_locked_to_iso_7816_3_table_45() {
        // GREAT EXPECTATION: byte literals, not builder calls — the
        // pre-7f136a0 bug (R(1) emitted 0x88, reserved bit set) was
        // invisible to tests that asserted against r_pcb() itself.
        assert_eq!(r_pcb(0, 0), 0x80);
        assert_eq!(r_pcb(0, 1), 0x81);
        assert_eq!(r_pcb(1, 0), 0x90);
        assert_eq!(r_pcb(1, 1), 0x91);
        assert_eq!(i_pcb(0, false, 0), 0x00);
        assert_eq!(i_pcb(0, false, 1), 0x10);
        assert_eq!(i_pcb(0, true, 0), 0x20);
        assert_eq!(i_pcb(1, false, 0), 0x40);
        match parse_pcb(0x90) {
            Some(Pcb::R { nr, err }) => assert_eq!((nr, err), (1, 0)),
            other => panic!("0x90 must decode as R(1, 0), got {other:?}"),
        }
        match parse_pcb(0x10) {
            Some(Pcb::I { ns, more, nr }) => assert_eq!((ns, more, nr), (0, false, 1)),
            other => panic!("0x10 must decode as I(0, M=0, nr=1), got {other:?}"),
        }
    }

    /// GOLDEN CORPUS for the host-side T=1 twin (2026-12-01).
    ///
    /// `tests/hardware/host/gempc_t1_sim.py` re-implements this
    /// endpoint in Python so the serial-CCID stack can be exercised with
    /// no hardware. Its own tests assert against its own builders — the
    /// failure mode `pcb_bit_layout_locked_to_iso_7816_3_table_45`
    /// exists to prevent — so "the twin matches the firmware" was an
    /// unverified claim (an independent review found six divergences,
    /// among them a 254-vs-32 initial send IFS).
    ///
    /// This test makes the claim checkable: the REAL endpoint is driven
    /// through a fixed scenario list and its outputs are written to
    /// `t1_golden.txt`, one hex frame per line, `;`-separated per
    /// scenario step. `test_gempc_t1_golden.py` replays the same
    /// scenarios through the twin and requires byte-identical frames.
    /// The file is regenerated on every run, so a firmware change shows
    /// up as a diff in the Python test rather than as silent drift.
    ///
    /// `took_ms` is fixed at 0: the WTX request is derived from elapsed
    /// card time (G-04), which the twin deliberately does not model.
    #[test]
    fn emit_golden_corpus_for_the_python_twin() {
        use std::fmt::Write as _;
        let apdu = [
            0x00u8, 0xA4, 0x04, 0x00, 0x07, 0xD2, 0x76, 0x00, 0x00, 0x85, 0x01, 0x01,
        ];
        // `feed` takes a byte slice, so steps hold plain owned byte
        // buffers (std::vec::Vec) — only the endpoint's OUTPUT is a
        // heapless Vec. Building the inputs as heapless Vecs fought the
        // two `vec!` macros for no benefit.
        type Buf = std::vec::Vec<u8>;
        type Step = (Buf, Option<Buf>);
        fn i(ns: u8, more: bool, inf: &[u8]) -> Buf {
            block(i_pcb(ns, more, 0), inf).to_vec()
        }
        fn r(nr: u8) -> Buf {
            block(r_pcb(nr, 0), &[]).to_vec()
        }
        fn s(kind: SKind, resp: bool, inf: &[u8]) -> Buf {
            block(s_pcb(kind, resp), inf).to_vec()
        }
        fn hex(bytes: &[u8]) -> String {
            bytes.iter().map(|b| format!("{b:02x}")).collect()
        }
        // None on a step that assembles an APDU = answer with `sw`.
        fn run(name: &str, steps: &[Step], sw: &[u8], out: &mut String) {
            let mut ep = T1Endpoint::new();
            let mut line: std::vec::Vec<String> = vec![name.to_string()];
            for (host, reply) in steps {
                match ep.feed(host) {
                    FeedResult::Immediate(bytes) => line.push(hex(&bytes)),
                    FeedResult::Apdu(apdu_out) => {
                        let answer = reply.clone().unwrap_or_else(|| sw.to_vec());
                        let bytes = ep.card_response(&answer, 0);
                        line.push(format!("apdu={}", hex(&apdu_out)));
                        line.push(hex(&bytes));
                    }
                }
            }
            let (ns, host_ns) = ep.debug_ns();
            line.push(format!("state=ns{ns},host_ns{host_ns}"));
            let _ = writeln!(out, "{}", line.join(";"));
        }
        let mut out = String::new();
        let apdu_v = apdu.to_vec();
        let sw = vec![0x90u8, 0x00];
        let big: Buf = (0u8..=99).collect();
        let long: Buf = (0u8..40).collect();
        let oversize = vec![0xAAu8; 200];

        let scenarios: std::vec::Vec<(&str, std::vec::Vec<Step>)> = vec![
            (
                "single-exchange",
                vec![(i(0, false, &apdu_v), Some(sw.clone()))],
            ),
            (
                "four-exchanges",
                vec![
                    (i(0, false, &apdu_v), Some(sw.clone())),
                    (i(1, false, &apdu_v), Some(sw.clone())),
                    (i(0, false, &apdu_v), Some(sw.clone())),
                    (i(1, false, &apdu_v), Some(sw.clone())),
                ],
            ),
            (
                "response-chained-at-default-ifs",
                vec![(i(0, false, &apdu_v), Some(big.clone()))],
            ),
            (
                "ifs-request-resizes-chain",
                vec![
                    (i(0, false, &apdu_v), Some(big.clone())),
                    (s(SKind::Ifs, false, &[16]), None),
                    (r(1), None),
                    (r(1), None),
                    (r(1), None),
                    (r(1), None),
                    (r(1), None),
                    (r(1), None),
                ],
            ),
            (
                "host-chained-apdu",
                vec![
                    (i(0, true, &long[..16]), None),
                    (i(1, true, &long[16..32]), None),
                    (i(0, false, &long[32..]), Some(sw.clone())),
                ],
            ),
            (
                "duplicate-final-iblock-replays-cache",
                vec![
                    (i(0, false, &apdu_v), Some(sw.clone())),
                    (i(0, false, &apdu_v), Some(sw.clone())),
                ],
            ),
            (
                "sequence-violation-then-recover",
                vec![
                    (i(1, false, &apdu_v), None),
                    (i(0, false, &apdu_v), Some(sw.clone())),
                ],
            ),
            (
                "resync-resets-counters",
                vec![
                    (i(0, false, &apdu_v), Some(sw.clone())),
                    (s(SKind::Resync, false, &[]), None),
                    (i(0, false, &apdu_v), Some(sw.clone())),
                ],
            ),
            (
                "abort",
                vec![
                    (i(0, false, &apdu_v), Some(sw.clone())),
                    (s(SKind::Abort, false, &[]), None),
                ],
            ),
            (
                "wtx-request-from-host",
                vec![(s(SKind::Wtx, false, &[3]), None)],
            ),
            ("oversize-host-inf", vec![(i(0, false, &oversize), None)]),
            (
                "unsolicited-s-response",
                vec![(s(SKind::Wtx, true, &[3]), None)],
            ),
            // R-block with nothing to retransmit.
            ("r-block-with-nothing-sent", vec![(r(0), None)]),
        ];
        for (name, steps) in &scenarios {
            run(name, steps, &sw, &mut out);
        }
        let path = concat!(
            env!("CARGO_MANIFEST_DIR"),
            "/../../tests/hardware/host/t1_golden.txt"
        );
        std::fs::write(path, &out)
            .unwrap_or_else(|e| panic!("cannot write golden corpus {path}: {e}"));
        assert_eq!(out.lines().count(), scenarios.len(), "corpus truncated");
    }

    /// GREAT EXPECTATION (2026-10-20 audit, docs/t1_pcb_layout_audit.md):
    /// the SERIAL dialect's I-PCB bytes pinned to the ISO 7816-3 §11.4.2
    /// Table-45 layout as triangulated against tracked sources (openct
    /// proto-t1.c `T1_I_SEQ_SHIFT 6` / `T1_R_SEQ_SHIFT 4` + ST template +
    /// G-01/G-02, commit 7f136a0): b8=0, b7=N(S), b6=M, b5=N(R), b4..b1=0.
    ///
    /// All eight (N(S), M, N(R)) combinations as BYTE LITERALS — a builder
    /// regression must be visible as a number, not as a shifted copy of
    /// itself. If this test breaks, re-verify against the audit's quotes —
    /// never "fix" the literals to match new unverified bytes.
    #[test]
    fn serial_i_pcb_matches_7816_3_section_11_quote() {
        assert_eq!(i_pcb(0, false, 0), 0x00);
        assert_eq!(i_pcb(0, false, 1), 0x10); // N(R)=1: piggybacked ACK (bench 2026-10-20 byte #1)
        assert_eq!(i_pcb(0, true, 0), 0x20);
        assert_eq!(i_pcb(0, true, 1), 0x30);
        assert_eq!(i_pcb(1, false, 0), 0x40); // bench 2026-10-20 byte #2
        assert_eq!(i_pcb(1, false, 1), 0x50);
        assert_eq!(i_pcb(1, true, 0), 0x60);
        assert_eq!(i_pcb(1, true, 1), 0x70);

        // Per-bit properties over the full (N(S), M, N(R)) domain.
        for ns in [0u8, 1] {
            for more in [false, true] {
                for nr in [0u8, 1] {
                    let pcb = i_pcb(ns, more, nr);
                    assert_eq!(pcb >> 7, 0, "b8 must be 0 (I-block type)");
                    assert_eq!((pcb >> 6) & 1, ns, "b7 = N(S)");
                    assert_eq!((pcb >> 5) & 1, u8::from(more), "b6 = M (chaining)");
                    assert_eq!((pcb >> 4) & 1, nr, "b5 = N(R) — the piggyback ACK bit");
                    assert_eq!(pcb & 0x0F, 0, "b4..b1 are RFU and must be 0");
                    // Round-trip through our own decoder.
                    match parse_pcb(pcb) {
                        Some(Pcb::I {
                            ns: pns,
                            more: pm,
                            nr: pnr,
                        }) => {
                            assert_eq!((pns, pm, pnr), (ns, more, nr));
                        }
                        other => panic!("pcb {pcb:#04x} must decode as I, got {other:?}"),
                    }
                    // Host-compat: openct classifies I-blocks via `pcb & 0xC0`
                    // — anything other than R (0x80) / S (0xC0) is I, so the
                    // ns bit (0x40) is legal type-wise — and reads N(S) via
                    // `(pcb >> T1_I_SEQ_SHIFT) & 1` (proto-t1.c
                    // t1_block_type/t1_seq).
                    assert!(
                        !matches!(pcb & 0xC0, 0x80 | 0xC0),
                        "openct block-type class must be I"
                    );
                    assert_eq!((pcb >> 6) & 1, ns, "openct t1_seq reads N(S)");
                }
            }
        }
    }

    /// The 2026-10-20 bench wire captures, pinned WITH their sequence
    /// context so the bytes carry their provenance (audit §3): response #1
    /// is I(N(S)=0, M=0, N(R)=1) = 0x10 — N(R)=1 because the host's ns=0
    /// chain completed and `host_ns` toggled — and response #2 is
    /// I(N(S)=1, M=0, N(R)=0) = 0x40. Neither bit is an artifact.
    #[test]
    fn bench_capture_2026_10_20_pinned_conformant_serial_i_pcbs() {
        let mut ep = T1Endpoint::new();
        match ep.feed(&host_i(0, false, 0, &[0x00])) {
            FeedResult::Apdu(_) => {}
            other => panic!("expected Apdu, got {other:?}"),
        }
        let rsp = ep.card_response(&[0x90, 0x00], 5);
        assert_eq!(rsp[1], 0x10, "I(0, M=0, N(R)=1) — the captured 0x10");
        // Second exchange: host ns toggled to 1 (and its nr=1 ACKs our I(0)).
        match ep.feed(&host_i(1, false, 1, &[0x00])) {
            FeedResult::Apdu(_) => {}
            other => panic!("expected Apdu, got {other:?}"),
        }
        let rsp2 = ep.card_response(&[0x90, 0x00], 5);
        assert_eq!(rsp2[1], 0x40, "I(1, M=0, N(R)=0) — the captured 0x40");
    }

    #[test]
    fn chain_overflow_answers_r_other_error() {
        // G-03 guard: the piece that would cross MAX_RELAY is rejected
        // with R(N(R), other-error=1) — never silently truncated.
        let mut ep = T1Endpoint::new();
        let piece = [0xAA; 32];
        let n = MAX_RELAY / 32;
        for i in 0..n {
            let ns = (i & 1) as u8;
            match ep.feed(&host_i(ns, true, 0, &piece)) {
                FeedResult::Immediate(r) => assert_eq!(r[1], r_pcb(ns ^ 1, 0)),
                other => panic!("expected chain ACK, got {other:?}"),
            }
        }
        let last_ns = (n & 1) as u8;
        match ep.feed(&host_i(last_ns, true, 0, &[0xBB])) {
            FeedResult::Immediate(r) => assert_eq!(r[1], r_pcb(last_ns, 1)),
            other => panic!("expected R(other-error) on overflow, got {other:?}"),
        }
    }

    #[test]
    fn ifs_negotiation_is_answered_locally() {
        // libccid always opens with S(IFS request FE) (bench strace,
        // 2026-10-09): `00 C1 01 FE` + LRC.
        let mut ep = T1Endpoint::new();
        let fe = FeedResult::Immediate(block(s_pcb(SKind::Ifs, true), &[0xFE]));
        assert_eq!(ep.feed(&[0x00, 0xC1, 0x01, 0xFE, 0x3E]), fe);
        assert_eq!(ep.send_ifsc, 254);
    }

    #[test]
    fn single_apdu_roundtrip_and_sequence_toggle() {
        let mut ep = T1Endpoint::new();
        // host I(0, M=0) carrying a SELECT
        let sel = [0x00, 0xA4, 0x04, 0x00, 0x02, 0x3F, 0x00];
        match ep.feed(&host_i(0, false, 0, &sel)) {
            FeedResult::Apdu(a) => assert_eq!(a.as_slice(), &sel),
            other => panic!("expected Apdu, got {other:?}"),
        }
        let rsp = ep.card_response(&[0x90, 0x00], 5);
        // our I(0, nr=1) reply: N(R) = next expected host ns = 1
        assert_eq!(rsp[1], i_pcb(0, false, 1));
        assert_eq!(&rsp[3..5], &[0x90, 0x00]);
        assert_eq!(lrc(&rsp[..rsp.len() - 1]), rsp[rsp.len() - 1]);

        // second exchange: host ns toggled to 1, our ns to 1
        let get = [0x00, 0xCA, 0x00, 0x6E];
        match ep.feed(&host_i(1, false, 0, &get)) {
            FeedResult::Apdu(a) => assert_eq!(a.as_slice(), &get),
            other => panic!("expected Apdu, got {other:?}"),
        }
        let rsp2 = ep.card_response(&[0x02, 0x01, 0x02, 0x90, 0x00], 5);
        assert_eq!(rsp2[1], i_pcb(1, false, 0));
    }

    #[test]
    fn host_chain_is_acked_then_assembled() {
        let mut ep = T1Endpoint::new();
        // §11.6.2.2 / proto-t1.c: N(S) alternates per piece; each chained
        // piece is ACKed with R(N(R)) = !N(S) and the next piece carries it.
        let p1 = vec![0xAA; 32];
        let p2 = vec![0xBB; 8];
        let p3 = vec![0xCC; 3];
        match ep.feed(&host_i(0, true, 0, &p1)) {
            FeedResult::Immediate(r) => assert_eq!(r[1], r_pcb(1, 0), "ACK = R(!N(S))"),
            other => panic!("expected R-ACK, got {other:?}"),
        }
        match ep.feed(&host_i(1, true, 0, &p2)) {
            FeedResult::Immediate(r) => assert_eq!(r[1], r_pcb(0, 0)),
            other => panic!("expected R-ACK, got {other:?}"),
        }
        match ep.feed(&host_i(0, false, 0, &p3)) {
            FeedResult::Apdu(a) => assert_eq!(
                a.as_slice(),
                &[p1.as_slice(), p2.as_slice(), p3.as_slice()].concat(),
                "no piece dropped, no piece duplicated"
            ),
            other => panic!("expected Apdu, got {other:?}"),
        }
        // N(S) alternated three times: the next host block carries ns = 1.
        match ep.feed(&host_i(1, false, 0, &[0x00])) {
            FeedResult::Apdu(_) => {}
            other => panic!("expected Apdu after toggle, got {other:?}"),
        }
    }

    #[test]
    fn sequence_violation_requests_retransmission() {
        let mut ep = T1Endpoint::new();
        // host sends ns=1 while we expect 0
        match ep.feed(&host_i(1, false, 0, &[0x00])) {
            FeedResult::Immediate(r) => assert_eq!(r[1], r_pcb(0, 0)),
            other => panic!("expected R, got {other:?}"),
        }
    }

    #[test]
    fn oversized_card_response_is_sent_as_chain() {
        let mut ep = T1Endpoint::new();
        ep.feed(&[0x00, 0xC1, 0x01, 0xFE, 0x3E]); // IFS → 254
        ep.feed(&host_i(0, false, 0, &[0x00])); // trigger
        let rsp = [0xAB; 300];
        let first = ep.card_response(&rsp, 5);
        assert_eq!(first[1], i_pcb(0, true, 1), "first block: M=1, 254B INF");
        assert_eq!(first[2], 254);

        // host R-ACKs with R(!N(S)) → second block carries the toggled N(S)
        let ack = block(r_pcb(1, 0), &[]);
        match ep.feed(&ack) {
            FeedResult::Immediate(second) => {
                assert_eq!(second[1], i_pcb(1, false, 1));
                assert_eq!(second[2], 46);
            }
            other => panic!("expected chain tail, got {other:?}"),
        }
        // N(S) alternated twice: the next exchange starts at ns = 0
        ep.feed(&host_i(1, false, 0, &[0x00]));
        let tail = ep.card_response(&[0x90, 0x00], 5);
        assert_eq!(tail[1], i_pcb(0, false, 0));
    }

    #[test]
    fn r_block_retransmits_last() {
        let mut ep = T1Endpoint::new();
        ep.feed(&host_i(0, false, 0, &[0x00]));
        let first = ep.card_response(&[0x90, 0x00], 5);
        // host asks for retransmission (§11.5.3.3)
        match ep.feed(&block(r_pcb(0, 0), &[])) {
            FeedResult::Immediate(again) => assert_eq!(again, first),
            other => panic!("expected retransmit, got {other:?}"),
        }
    }

    /// pcscd gp-install death sequence (bench 2026-10-11, issue #59):
    /// a >150ms exchange does the S(WTX) dance, then the host sends a
    /// CHAINED I-block pair (33-byte INSTALL[FOR LOAD] > ifsc=32). The
    /// whole dance must keep ns/nr bookkeeping per proto-t1.c rules.
    /// A slow exchange whose card answer is EMPTY: the WTX grant must be
    /// followed by the I-block (Rule 3), not by R(NAK, EDC). Until
    /// 2026-12-02 this answered `00 91 00 91` and left ns un-toggled.
    #[test]
    fn wtx_grant_with_empty_card_answer_sends_the_iblock() {
        let mut ep = T1Endpoint::new();
        match ep.feed(&host_i(0, false, 0, &[0x00])) {
            FeedResult::Apdu(_) => {}
            other => panic!("expected Apdu, got {other:?}"),
        }
        let wtx = ep.card_response(&[], 1_500);
        assert_eq!(wtx[1], s_pcb(SKind::Wtx, false));
        let grant = block(s_pcb(SKind::Wtx, true), &[0x02]);
        match ep.feed(&grant) {
            FeedResult::Immediate(b) => {
                assert_eq!(b[1], i_pcb(0, false, 1), "the I-block follows the grant");
                assert_eq!(b[2], 0, "empty INF");
            }
            other => panic!("expected the deferred I-block, got {other:?}"),
        }
        assert_eq!(ep.debug_ns(), (1, 1), "ns consumed by the I-block");
    }

    /// S(ABORT request) during a pending WTX drops the staged answer: a
    /// WTX grant still in flight must not deliver the aborted card
    /// answer (it did until 2026-12-02: `00 10 02 90 00 82`).
    #[test]
    fn abort_during_pending_wtx_drops_the_staged_answer() {
        let mut ep = T1Endpoint::new();
        match ep.feed(&host_i(0, false, 0, &[0x00])) {
            FeedResult::Apdu(_) => {}
            other => panic!("expected Apdu, got {other:?}"),
        }
        let wtx = ep.card_response(&[0x90, 0x00], 1_500);
        assert_eq!(wtx[1], s_pcb(SKind::Wtx, false));
        match ep.feed(&block(s_pcb(SKind::Abort, false), &[])) {
            FeedResult::Immediate(r) => assert_eq!(r[1], s_pcb(SKind::Abort, true)),
            other => panic!("expected S(ABORT response), got {other:?}"),
        }
        let grant = block(s_pcb(SKind::Wtx, true), &[0x02]);
        match ep.feed(&grant) {
            // Unsolicited S-response after the abort: retransmit the
            // last block (the ABORT response) — never the aborted answer.
            FeedResult::Immediate(r) => {
                assert_eq!(r[1], s_pcb(SKind::Abort, true), "no stale card answer")
            }
            other => panic!("expected retransmit of the ABORT response, got {other:?}"),
        }
    }

    /// ETSI TS 102 230-1 §7.3.8/7.3.9 through the lane scenarios (#641):
    /// after the endpoint ACKs a chained piece, a terminal R-block — EDC
    /// error or not — asks for that ACK again. It used to replay the
    /// previous S-response (`00 E1 01 FE 1E` instead of `00 90 00 90`).
    #[test]
    fn chain_ack_is_retransmitted_on_r_block() {
        let mut ep = T1Endpoint::new();
        let _ = ep.feed(&block(s_pcb(SKind::Ifs, false), &[0xFE]));
        match ep.feed(&host_i(0, true, 0, &[0xAA; 32])) {
            FeedResult::Immediate(ack) => assert_eq!(ack[1], r_pcb(1, 0)),
            other => panic!("expected the chain ACK, got {other:?}"),
        }
        for err in [0u8, 1] {
            match ep.feed(&block(r_pcb(0, err), &[])) {
                FeedResult::Immediate(r) => {
                    assert_eq!(r[1], r_pcb(1, 0), "R(err={err}) must get the ACK again")
                }
                other => panic!("expected the ACK retransmitted, got {other:?}"),
            }
        }
        // the chain itself is undisturbed: the final piece still assembles
        match ep.feed(&host_i(1, false, 0, &[0xBB; 8])) {
            FeedResult::Apdu(a) => assert_eq!(a.len(), 40),
            other => panic!("expected Apdu, got {other:?}"),
        }
    }

    #[test]
    fn wtx_dance_then_chained_apdu_keeps_sequence() {
        let mut ep = T1Endpoint::new();
        // slow exchange: host I(0) → card answer staged, WTX requested
        match ep.feed(&host_i(0, false, 0, &[0x80, 0x50, 0x00, 0x00, 0x08])) {
            FeedResult::Apdu(_) => {}
            other => panic!("expected Apdu, got {other:?}"),
        }
        let wtx = ep.card_response(&[0x00, 0x00, 0x90, 0x00], 1_500);
        assert_eq!(wtx[1], s_pcb(SKind::Wtx, false));

        // host grants S(WTX response 02) → deferred I-block(ns=0, nr=1)
        let grant = block(s_pcb(SKind::Wtx, true), &[0x02]);
        match ep.feed(&grant) {
            FeedResult::Immediate(r) => assert_eq!(r[1], i_pcb(0, false, 1)),
            other => panic!("expected deferred I-block, got {other:?}"),
        }

        // chained 33-byte APDU, proto-t1.c numbering: I#1(ns=1, M=1, 32B)
        // → R(0); I#2 carries ns=0.
        let p1 = vec![0x84, 0xE6, 0x02, 0x00, 0x1B];
        let p1b = [p1.as_slice(), &[0xAA; 27][..]].concat();
        match ep.feed(&host_i(1, true, 0, &p1b[..32])) {
            FeedResult::Immediate(r) => assert_eq!(r[1], r_pcb(0, 0)),
            other => panic!("expected chain R-ACK, got {other:?}"),
        }
        // I#2(ns=0, M=0, 1B) → assembled 33-byte APDU
        match ep.feed(&host_i(0, false, 0, &[0xBB])) {
            FeedResult::Apdu(a) => assert_eq!(a.len(), 33),
            other => panic!("expected assembled Apdu, got {other:?}"),
        }
        // fast answer: I(ns=1, nr=1) — host_ns toggled per piece
        let rsp = ep.card_response(&[0x90, 0x00], 30);
        assert_eq!(rsp[1], i_pcb(1, false, 1));

        // and the NEXT exchange still alternates cleanly (host ns = 1)
        match ep.feed(&host_i(1, false, 1, &[0x00, 0xC0, 0x00, 0x00, 0x00])) {
            FeedResult::Apdu(_) => {}
            other => panic!("expected Apdu after dance, got {other:?}"),
        }
        let tail = ep.card_response(&[0x90, 0x00], 5);
        assert_eq!(tail[1], i_pcb(0, false, 0));
    }

    /// An empty card payload (failed exchange answered by an error
    /// DataBlock) must still consume the ns slot and set last_sent, or
    /// every later block is one ns behind the host engine.
    #[test]
    fn empty_card_response_toggles_ns_and_sets_last_sent() {
        let mut ep = T1Endpoint::new();
        match ep.feed(&host_i(0, false, 0, &[0x00])) {
            FeedResult::Apdu(_) => {}
            other => panic!("expected Apdu, got {other:?}"),
        }
        let empty = ep.card_response(&[], 30);
        assert_eq!(empty[1], i_pcb(0, false, 1));

        // retransmit request must repeat that very block (§11.5.3.3)
        match ep.feed(&block(r_pcb(0, 0), &[])) {
            FeedResult::Immediate(again) => assert_eq!(again, empty),
            other => panic!("expected retransmit of empty I-block, got {other:?}"),
        }

        // next exchange: host ns=1; our reply must carry ns=1
        match ep.feed(&host_i(1, false, 0, &[0x00])) {
            FeedResult::Apdu(_) => {}
            other => panic!("expected Apdu, got {other:?}"),
        }
        let rsp = ep.card_response(&[0x90, 0x00], 5);
        assert_eq!(rsp[1], i_pcb(1, false, 0));
    }

    #[test]
    fn resync_resets_state() {
        let mut ep = T1Endpoint::new();
        ep.feed(&host_i(0, false, 0, &[0x00]));
        ep.card_response(&[0x90, 0x00], 5);
        match ep.feed(&[0x00, 0xC0, 0x00, 0xC0]) {
            FeedResult::Immediate(r) => assert_eq!(r[1], s_pcb(SKind::Resync, true)),
            other => panic!("expected D0, got {other:?}"),
        }
        // after resync both sides restart at ns=0
        match ep.feed(&host_i(0, false, 0, &[0x00])) {
            FeedResult::Apdu(_) => {}
            other => panic!("expected Apdu post-resync, got {other:?}"),
        }
        let r = ep.card_response(&[0x90, 0x00], 5);
        assert_eq!(r[1], i_pcb(0, false, 1));
    }

    #[test]
    fn bad_lrc_demands_retransmission() {
        let mut ep = T1Endpoint::new();
        let mut b = host_i(0, false, 0, &[0x00]);
        let n = b.len();
        b[n - 1] ^= 0xFF; // corrupt LRC
        match ep.feed(&b) {
            FeedResult::Immediate(r) => assert_eq!(r[1] & 0x80, 0x80, "R-block"),
            other => panic!("expected R, got {other:?}"),
        }
    }

    #[test]
    fn slow_card_runs_wtx_dance() {
        let mut ep = T1Endpoint::new();
        ep.feed(&host_i(0, false, 0, &[0x00]));
        // §11.6.2: exchange beyond BWT (default BWI=4 → ~1.43 s) →
        // S(WTX request m) first, I-block after the grant
        let wtx = ep.card_response(&[0x90, 0x00], 1_500);
        assert_eq!(wtx[1], s_pcb(SKind::Wtx, false));
        assert_eq!(wtx[3], 2); // ceil((1500+100)/1430) = 2
        match ep.feed(&[0x00, 0xE3, 0x01, 0x02, 0xE0]) {
            FeedResult::Immediate(b) => {
                assert_eq!(b[1], i_pcb(0, false, 1));
                assert_eq!(&b[3..5], &[0x90, 0x00]);
            }
            other => panic!("expected deferred I-block, got {other:?}"),
        }
    }

    #[test]
    fn wtx_m_sized_from_negotiated_bwt() {
        // G-04: m covers the elapsed exchange against the BWT the host
        // believes — not a fixed 2.
        let mut ep = T1Endpoint::new();
        ep.feed(&host_i(0, false, 0, &[0x00]));
        // 3.2 s card crypto vs 1.43 s default BWT → ceil(3300/1430) = 3
        let wtx = ep.card_response(&[0x90, 0x00], 3_200);
        assert_eq!(wtx[3], 3);

        // Host negotiates BWI=0 (BWT 91 ms at default baud): a 200 ms
        // exchange needs m = ceil(300/91) = 4.
        let mut ep = T1Endpoint::new();
        ep.set_host_timing(0, 254);
        ep.feed(&host_i(0, false, 0, &[0x00]));
        let wtx = ep.card_response(&[0x90, 0x00], 200);
        assert_eq!(wtx[3], 4);

        // Normal bench-class exchange (25 ms ≪ 1430 ms): no WTX at all.
        let mut ep = T1Endpoint::new();
        ep.feed(&host_i(0, false, 0, &[0x00]));
        let rsp = ep.card_response(&[0x90, 0x00], 25);
        assert_eq!(rsp[1] & 0xC0, 0x00, "plain I-block, no WTX dance");
    }

    /// #101: a retransmitted final I-block (our answer was lost) must
    /// replay the cached answer — never re-execute the APDU (double-
    /// INSTALL hazard) and never answer R(N(R),0) (libccid resends into
    /// the R forever: the bench dead-air spiral).
    #[test]
    fn retransmitted_final_iblock_replays_cached_answer() {
        let mut ep = T1Endpoint::new();
        let install = [0x84, 0xE6, 0x02, 0x00, 0x00];
        match ep.feed(&host_i(0, false, 0, &install)) {
            FeedResult::Apdu(a) => assert_eq!(a.as_slice(), &install),
            other => panic!("expected Apdu, got {other:?}"),
        }
        let first = ep.card_response(&[0x90, 0x00], 30);

        // answer lost on the wire → host retransmits I(0); twice, to
        // prove the cache is stable across replays
        for _ in 0..2 {
            match ep.feed(&host_i(0, false, 0, &install)) {
                FeedResult::Immediate(replay) => assert_eq!(replay, first),
                other => panic!("duplicate final I-block must replay cache, got {other:?}"),
            }
        }

        // host finally advances: a fresh chain (ns=1) still executes
        match ep.feed(&host_i(1, false, 0, &[0x00, 0xCA, 0x00, 0x00])) {
            FeedResult::Apdu(_) => {}
            other => panic!("fresh ns after replay must execute, got {other:?}"),
        }
        let next = ep.card_response(&[0x90, 0x00], 5);
        assert_eq!(next[1], i_pcb(1, false, 0));
    }

    #[test]
    fn retransmitted_chain_piece_is_re_acked_without_re_append() {
        // Our R-ACK of piece #1 is lost: the host re-sends piece #1 (still
        // carrying ns=0 while we expect 1). Re-ACK with the same R and never
        // append it twice; piece #2 then assembles exactly p1 + p2.
        let mut ep = T1Endpoint::new();
        let p1 = vec![0xAA; 32];
        let p2 = vec![0xBB; 8];
        match ep.feed(&host_i(0, true, 0, &p1)) {
            FeedResult::Immediate(r) => assert_eq!(r[1], r_pcb(1, 0)),
            other => panic!("expected chain ACK, got {other:?}"),
        }
        match ep.feed(&host_i(0, true, 0, &p1)) {
            FeedResult::Immediate(r) => assert_eq!(r[1], r_pcb(1, 0), "re-ACK, no re-append"),
            other => panic!("duplicate chain piece must re-ACK, got {other:?}"),
        }
        match ep.feed(&host_i(1, false, 0, &p2)) {
            FeedResult::Apdu(a) => assert_eq!(a.len(), 40, "p1 counted once"),
            other => panic!("expected Apdu, got {other:?}"),
        }
    }

    #[test]
    fn retransmitted_final_piece_after_completion_replays_cache() {
        // Duplicate FINAL piece after the chain completed: the cached answer
        // is replayed, never re-executed and never re-appended.
        let mut ep = T1Endpoint::new();
        let p1 = vec![0xAA; 32];
        let p2 = vec![0xBB; 8];
        ep.feed(&host_i(0, true, 0, &p1));
        match ep.feed(&host_i(1, false, 0, &p2)) {
            FeedResult::Apdu(_) => {}
            other => panic!("expected Apdu, got {other:?}"),
        }
        let first = ep.card_response(&[0x90, 0x00], 5);

        match ep.feed(&host_i(1, false, 0, &p2)) {
            FeedResult::Immediate(replay) => assert_eq!(replay, first),
            other => panic!("duplicate final piece must replay cache, got {other:?}"),
        }
    }

    #[test]
    fn retransmit_during_and_after_wtx_dance_replays_the_live_frame() {
        // Slow exchange → S(WTX request) goes out. If the WTX request
        // is lost, the host retransmits its I-block: replay the WTX.
        // After the grant defers the real I-block, a later duplicate
        // replays THAT block instead.
        let mut ep = T1Endpoint::new();
        let apdu = [0x80, 0x50, 0x00, 0x00, 0x08];
        match ep.feed(&host_i(0, false, 0, &apdu)) {
            FeedResult::Apdu(_) => {}
            other => panic!("expected Apdu, got {other:?}"),
        }
        let wtx = ep.card_response(&[0x00, 0x00, 0x90, 0x00], 1_500);
        assert_eq!(wtx[1], s_pcb(SKind::Wtx, false));
        match ep.feed(&host_i(0, false, 0, &apdu)) {
            FeedResult::Immediate(replay) => assert_eq!(replay, wtx, "WTX replayed while pending"),
            other => panic!("duplicate during WTX must replay WTX, got {other:?}"),
        }

        let grant = block(s_pcb(SKind::Wtx, true), &[0x02]);
        let deferred = match ep.feed(&grant) {
            FeedResult::Immediate(b) => {
                assert_eq!(b[1], i_pcb(0, false, 1));
                b
            }
            other => panic!("expected deferred I-block, got {other:?}"),
        };
        match ep.feed(&host_i(0, false, 0, &apdu)) {
            FeedResult::Immediate(replay) => {
                assert_eq!(replay, deferred, "post-grant duplicate replays the I-block")
            }
            other => panic!("duplicate after grant must replay I-block, got {other:?}"),
        }
    }

    #[test]
    fn resync_clears_the_retry_cache() {
        // §11.5.3.2: RESYNC restarts the protocol — a stale cached
        // answer must not survive it.
        let mut ep = T1Endpoint::new();
        ep.feed(&host_i(0, false, 0, &[0x00]));
        ep.card_response(&[0x90, 0x00], 5);
        match ep.feed(&[0x00, 0xC0, 0x00, 0xC0]) {
            FeedResult::Immediate(r) => assert_eq!(r[1], s_pcb(SKind::Resync, true)),
            other => panic!("expected D0, got {other:?}"),
        }
        // Post-resync a wrong-ns block is a plain sequence violation
        // again (R retransmit-request), NOT a cache replay.
        match ep.feed(&host_i(1, false, 0, &[0x00])) {
            FeedResult::Immediate(r) => assert_eq!(r[1], r_pcb(0, 0), "no stale cache post-resync"),
            other => panic!("expected R-block, got {other:?}"),
        }
    }
}
