#!/usr/bin/env python3
"""gempc_t1 — the python twin of the firmware's T=1 endpoint.

Faithful port of crates/ccid-service/src/t1.rs (the #101-hardened,
bench-proven endpoint) for the gempc_sim virtual card: pcscd's internal
T=1 stack speaks BLOCKS through XfrBlock (libccidtwin is TPDU-level),
so the card side must answer blocks exactly like the firmware does.

Wire contract (ISO 7816-3 §11, quote-locked in t1.rs):
  block   = NAD(1) | PCB(1) | LEN(1) | INF(LEN) | LRC(1)   (§11.3)
  I-block PCB = 0 N(S) M N(R) 0 0 0 0    (N(S)/N(R) at 0x40/0x10)
  R-block PCB = 1 0 N(R) 0 0 err err     (0x80 | nr<<4 | err)
  S-block PCB = 1 1 [resp 0x20] kind     (C0 resync C1 ifs C2 abort C3 wtx)
Behavioral rules ported verbatim: chain-piece ACK R(ns,0) (§11.6.3);
R-block → retransmit last / next chain block (§11.5.3.3); #101 retry
idempotence (duplicate final I-block replays the cached first frame,
duplicate chain piece re-ACKs, never re-appends); RESYNC resets both
counters; IFSD request bounds our sends; sequence violation → R(0).
The sim's card answers instantly, so WE never request WTX (the
firmware's BWT-derived m is relay territory); host WTX requests get
the §11-conformant response echo.
"""
from __future__ import annotations

MAX_IFSC = 254
MAX_RELAY = 512

RESYNC, IFS, ABORT, WTX = 0x00, 0x01, 0x02, 0x03


def lrc(data: bytes) -> int:
    x = 0
    for b in data:
        x ^= b
    return x


def block(pcb: int, inf: bytes = b"") -> bytes:
    head = bytes([0x00, pcb, len(inf)]) + inf
    return head + bytes([lrc(head)])


def i_pcb(ns: int, more: bool, nr: int) -> int:
    return (ns << 6) | ((1 if more else 0) << 5) | (nr << 4)


def r_pcb(nr: int, err: int = 0) -> int:
    return 0x80 | (nr << 4) | err


def s_pcb(kind: int, response: bool) -> int:
    return (0xC0 | kind) | (0x20 if response else 0)


def looks_like_block(data: bytes) -> bool:
    """Structural T=1 test: LEN must cover the payload exactly and the
    LRC must validate. Used to dispatch XfrBlock payloads between the
    T=1 endpoint and raw-APDU consumers (direct-serial tooling)."""
    return (len(data) >= 4 and data[2] == len(data) - 4
            and lrc(data[:-1]) == data[-1])


class T1Adversary:
    """Card-side misbehavior instrument (#T-1 characterization): wraps a
    T1Endpoint and injects protocol-level faults BETWEEN the endpoint's
    correct behavior and the wire — so pcscd's internal T=1 stack (the
    host-side engine the bench cannot otherwise stress unattended) gets
    exercised against WTX storms, chain abortions and sequence
    violations from a REAL pcscd, zero hardware.

    Profiles:
      wtx-storm[:m]    answer each APDU preceded by S(WTX request, m)
                       repeated 3x — stream-legal: pcscd's ReadSerial
                       consumes frames in sequence and its T=1 layer
                       answers each WTX, extending its window (the
                       timeout-multiplication path, quote-locked in
                       t1.rs G-04).
      seq-violation    answer with the WRONG N(S) once per APDU (host
                       must R-block / S(RESYNC); a RESYNC resets the
                       endpoint, so the experiment converges).
      chain-abort      answer the FIRST block of a chain (M bit set)
                       and never send the rest — every host R-block gets
                       the same M-block again. Characterizes the host
                       BWT-timeout/resync path against a stalling card.
    """

    def __init__(self, profile: str, ep: T1Endpoint):
        self.ep = ep
        name, _, arg = profile.partition(":")
        self.name = name
        self.arg = int(arg) if arg.isdigit() else None
        self._bad_next = True
        self._abort_frame: bytes | None = None

    def _mutate(self, frame: bytes) -> bytes:
        pcb = frame[1] ^ 0x40  # flip N(S)
        head = bytes([frame[0], pcb]) + frame[2:-1]
        return head + bytes([lrc(head)])

    def answer_imm(self, frame: bytes, host: bytes | None = None) -> bytes:
        """A protocol reply the endpoint produces without touching the card
        (chain ACK, retransmission, S-response). The three legacy profiles
        never alter these — only T1Script does."""
        return frame

    def answer(self, apdu: bytes, plain_answer: bytes,
               host: bytes | None = None) -> bytes:
        """One APDU exchange -> the wire bytes (possibly SEVERAL frames
        concatenated; the host reader consumes them in sequence). `host` is
        the terminal's final I-block (unused by the legacy profiles)."""
        if self.name == "wtx-storm":
            m = self.arg or 2
            wtx = block(s_pcb(WTX, False), bytes([m])) * 3
            return wtx + self.ep.card_response(plain_answer)
        if self.name == "seq-violation":
            first = self.ep.card_response(plain_answer)
            if self._bad_next:
                self._bad_next = False
                return self._mutate(first)
            self._bad_next = True
            return first
        if self.name == "chain-abort":
            if self._abort_frame is None:
                first = self.ep.card_response(plain_answer)
                if not first[1] & 0x20:  # short answer: force a chain by
                    # splitting — first half carries M, "rest" never comes
                    half = len(first) // 2
                    pcb = first[1] | 0x20
                    head = bytes([first[0], pcb, half]) + first[3:3 + half]
                    self._abort_frame = head + bytes([lrc(head)])
                else:
                    self._abort_frame = first
            return self._abort_frame
        return self.ep.card_response(plain_answer)


class T1Endpoint:
    """Card-side endpoint. feed(block) -> ('imm', bytes) to return
    immediately, or ('apdu', bytes) assembled APDU to answer via
    card_response(). Port of t1.rs T1Endpoint."""

    # t1.rs `T1Endpoint::new()`: send_ifsc 32 (the §11.6.2 default), NOT
    # the 254 IFSC ceiling — the first version of this twin used 254 and
    # so never chunked a response the way the firmware does (found by the
    # golden corpus, 2026-12-01). host_ifsd bounds the INF we accept from
    # a host chain (§6.1.7 bIFSC); default DEFAULT_HOST_IFSD = 32.
    DEFAULT_SEND_IFSC = 32
    DEFAULT_HOST_IFSD = 32

    def __init__(self, ifsc: int = DEFAULT_SEND_IFSC):
        self.ns = 0            # our send sequence
        self.host_ns = 0       # next expected host N(S)
        self.recv_chain: list[int] = []
        self.send_chain: bytes = b""
        self.send_ifsc = ifsc  # bounded by host IFSD requests
        self.host_ifsd = self.DEFAULT_HOST_IFSD
        self.last_sent: bytes | None = None
        self.retry_ns: int | None = None
        self.retry_first_frame: bytes | None = None

    # -- host block in ------------------------------------------------
    def set_host_timing(self, bwi: int, ifsc: int):
        # Mirror of t1.rs `set_host_timing`: the bIFSC accepted in
        # SetParameters bounds the INF the endpoint takes from a host chain
        # (clamped 16..MAX_IFSC). The firmware applies it in its handler;
        # the first version of this twin never did and so rejected every
        # chained piece with R(EDC) (found 2026-12-02).
        self.host_ifsd = max(16, min(ifsc, MAX_IFSC))

    def feed(self, data: bytes):
        if len(data) < 4:
            return self._bad()
        pcb, ln = data[1], data[2]
        if len(data) != 3 + ln + 1 or ln > MAX_IFSC:
            return self._bad()
        if lrc(data[:3 + ln]) != data[3 + ln]:
            return self._bad()
        inf = data[3:3 + ln]

        if pcb & 0xC0 == 0xC0:  # S-block
            if pcb & 0x20:
                # Unsolicited S-response: retransmit the last block
                # ("interop-safe" in t1.rs), or demand retransmit if
                # nothing has been sent. The first version answered
                # nothing here.
                if self.last_sent is not None:
                    return ("imm", self.last_sent)
                return self._bad()
            return self._s_request(pcb, inf)
        if pcb & 0xC0 == 0x80:  # R-block: retransmit (§11.5.3.3)
            nxt = self._take_next_chain_block()
            if nxt is not None:
                return ("imm", nxt)
            if self.last_sent is not None:
                return ("imm", self.last_sent)
            return self._bad()
        # I-block
        ns, more = (pcb >> 6) & 1, bool(pcb & 0x20)
        if ns != self.host_ns:
            if ns == self.retry_ns and not more:  # #101 duplicate FINAL piece
                if self.retry_first_frame is not None:
                    return ("imm", self.retry_first_frame)
            # Rule 5: R(N(R)) requests I(N(S) = N(R)); also the re-ACK of a
            # chain piece whose R was lost (host_ns == ns ^ 1).
            return self._chain_ack()
        if len(inf) > self.host_ifsd:
            return self._bad()
        if len(self.recv_chain) + len(inf) > MAX_RELAY:
            return self._bad()
        self.recv_chain += inf
        # §11.6.2.2 / openct proto-t1.c: N(S) alternates after EVERY I-block.
        # A chained piece is ACKed with R(N(R)) = !N(S)); the host advances
        # only when N(R) differs from the N(S) it just sent.
        self.host_ns ^= 1
        if more:
            return self._chain_ack()
        apdu, self.recv_chain = bytes(self.recv_chain), []
        return ("apdu", apdu)

    def _s_request(self, pcb: int, inf: bytes):
        kind = pcb & 0x03
        if kind == RESYNC:
            self.ns = self.host_ns = 0
            self.recv_chain = []
            self.send_chain = b""
            self.retry_ns = self.retry_first_frame = None
            rsp = block(s_pcb(RESYNC, True))
        elif kind == IFS:
            self.send_ifsc = min(inf[0] if inf else 32, MAX_IFSC)
            rsp = block(s_pcb(IFS, True), inf)
        elif kind == ABORT:
            self.recv_chain = []
            rsp = block(s_pcb(ABORT, True), inf)
        else:  # WTX: host-requested — answer with the §-conformant echo
            rsp = block(s_pcb(WTX, True), inf)
        self.last_sent = rsp
        return ("imm", rsp)

    # -- card answer out ----------------------------------------------
    def card_response(self, rsp: bytes) -> bytes:
        self.send_chain = rsp[:MAX_RELAY]
        first = self._take_next_chain_block()
        if first is None:
            first = block(i_pcb(self.ns, False, self.host_ns))
            self.ns ^= 1
            self.last_sent = first
        self.retry_ns = self.host_ns ^ 1
        self.retry_first_frame = first
        return first

    def _chain_ack(self):
        """Mirror of t1.rs `chain_ack`: the R(N(R)) for the piece just
        accepted, kept as the block to retransmit when the terminal's
        R-block asks for it (Rule 7.4.2; #641)."""
        ack = block(r_pcb(self.host_ns, 0))
        self.last_sent = ack
        return ("imm", ack)

    def _take_next_chain_block(self) -> bytes | None:
        if not self.send_chain:
            return None
        chunk, self.send_chain = (self.send_chain[:self.send_ifsc],
                                  self.send_chain[self.send_ifsc:])
        more = bool(self.send_chain)
        b = block(i_pcb(self.ns, more, self.host_ns), chunk)
        # §11.6.2.2: N(S) alternates after every I-block, chained or not.
        self.ns ^= 1
        self.last_sent = b
        return b

    def _bad(self):
        return ("imm", block(r_pcb(self.host_ns, 1)))  # R(ns, parity err)


class CcidFault:
    """A CCID-level fault answer instead of a T=1 block: the sim answers
    RDR_to_PC_SlotStatus with bmCommandStatus = 1 and this bError. A TPDU-level
    reader has no block to show for a character-level failure on the UICC line;
    it reports the failure in the CCID status (CCID Rev 1.1 §6.2.2) and the
    terminal maps it: ccid 1.5.5 commands.c CCID_Receive, bError FDh ->
    IFD_PARITY_ERROR -> proto-t1.c t1_xcv() returns -2 ("Parity error")."""

    def __init__(self, berror: int):
        self.berror = berror


PARITY_FAULT = CcidFault(0xFD)  # CCID §6.2.2: parity error during exchange


def relrc(data: bytes) -> bytes:
    """Re-stamp the LRC: everything before it may be wrong, the EDC is not."""
    return data + bytes([lrc(data)])


def _host_ns(host: bytes | None) -> int:
    """N(S) of the terminal's last I-block (0 when it sent none)."""
    if host is not None and len(host) > 1 and host[1] & 0x80 == 0x00:
        return (host[1] >> 6) & 1
    return 0


# T1Script step vocabulary. One step per card->host block exchange, consumed
# left to right; when the script is exhausted every block passes unchanged.
SCRIPT_STEPS = frozenset((
    "ok",            # pass the endpoint's block unchanged
    "edc",           # EDC error: flip the LRC, nothing else wrong
    "nad",           # NAD != '00' (LRC re-stamped: the NAD is the only error)
    "len",           # LEN error = 'FF' (reserved)
    "len01",         # LEN error on an R/S block: LEN = 01 where 00 is due
    "wrongns",       # I-block with the wrong N(S) (LRC re-stamped)
    "rblock",        # an R-block instead of the I-block the terminal expects
    "rblock0",       # R(N(R) = N(S) of the terminal's block): "resend" (valid)
    "rack",          # R(N(R) = N(S) ^ 1): the chain ACK again, error-free
    "rts",           # R(N(R) = the terminal's next N(S)): the right to send
    "rnak",          # R(N(R) = N(S) of the terminal's block, EDC error)
    "resync",        # S(RESYNC request) from the UICC
    "abort",         # S(ABORT request) from the UICC
    "sresp",         # unsolicited S(RESYNC response)
    "sresp-ifs",     # unsolicited S(IFS response, 254)
    "wtx",           # S(WTX request, m=2) then the endpoint's block
    "wtx-nad", "wtx-len", "wtx-resp", "wtx-other",  # erroneous S(WTX request)
    "parity",        # reader-level parity error (CCID bError FDh)
    "silent",        # this one exchange gets no answer at all
    "silent-session",  # no answer from the next block until the next IccPowerOn
    "mute-start",    # no answer from the very first block (the S(IFS request))
    "repeat",        # send the previous card->host block again
    "restart",       # the UICC restarts its aborted answer chain itself
    "rnak-nad", "rnak-wrongns", "rnak-b6", "rnak-sblock", "rnak-len", "rnak-edc",
    "rbad-nad", "rbad-b6", "rbad-sblock", "rbad-len", "rbad-edc",
    "resync-nad", "resync-len", "resync-req", "resync-other", "resync-edc",
))


def parse_script(text: str) -> list[str]:
    """`step[*n],step,...` -> the expanded step list. Loud on anything else."""
    steps: list[str] = []
    for item in text.split(","):
        name, star, count = item.partition("*")
        if name not in SCRIPT_STEPS:
            raise ValueError(f"unknown T=1 script step {name!r}")
        if star:
            if not count.isdigit() or int(count) < 1:
                raise ValueError(f"bad repeat count in script step {item!r}")
            steps += [name] * int(count)
        else:
            steps.append(name)
    return steps


def make_adversary(profile: str, ep: T1Endpoint) -> T1Adversary:
    """`script:<steps>` builds a T1Script; the legacy profiles a T1Adversary."""
    if profile.partition(":")[0] == "script":
        return T1Script(profile.partition(":")[2], ep)
    return T1Adversary(profile, ep)


class T1Script(T1Adversary):
    """ETSI TS 102 230-1 §7.3 style UICC simulator: a list of misbehaviors,
    one per card->host block exchange, in order. `gempc_sim.py
    --t1-adversary script:<step>[*n][,<step>...]`.

    Unlike the three legacy profiles this wraps EVERY card->host block, also
    the protocol replies the endpoint gives without touching the card (a
    chain ACK, a retransmission, an S-response) — the ETSI procedures corrupt
    exactly those. The steps survive an IccPowerOn (the terminal's reset is
    the recovery the spec asks for, the script is the scenario); only
    `silent-session` is lifted by it. Steps that need the terminal's block
    (rblock0, rnak, rnak-*) read its N(S); `restart` re-chains the last card
    answer with the sequence numbers CONTINUING, because the firmware's
    endpoint has no abort-restart of its own (only S(RESYNC) resets N(S)).
    """

    name = "script"

    def __init__(self, script: str, ep: T1Endpoint):
        self.ep = ep
        self.arg = None
        self.steps = parse_script(script)
        self.host_ifsd = 32        # what the terminal asked for (S(IFS request))
        self.last_plain = b""      # the card's answer behind the last APDU
        self.last_ns = 0           # N(S) of the last card I-block we passed
        self.chunk = 254           # INF of the last M-block we passed
        self.last_emitted: bytes | None = None
        self._own_chain = b""
        self._own_ns = 0
        self._host_nr = 0
        self._last_host_ns = 0     # N(S) of the terminal's last I-block
        self._silent_session = False

    def on_power_on(self, ep: T1Endpoint) -> None:
        """A fresh card session: re-bind to the reset endpoint, lift a
        session-scoped silence. The remaining steps stay."""
        self.ep = ep
        self._silent_session = False
        self._own_chain = b""

    def _observe(self, host: bytes | None) -> None:
        if host is None or len(host) < 3:
            return
        if host[1] == 0xC1:                     # S(IFS request)
            self.host_ifsd = host[3]
        if host[1] & 0x80 == 0x00:               # I-block: N(R) piggy-back
            self._host_nr ^= 1
            self._last_host_ns = (host[1] >> 6) & 1

    def _take(self) -> str:
        return self.steps.pop(0) if self.steps else "ok"

    def _emit(self, out):
        if isinstance(out, (bytes, bytearray)):
            if out[1] & 0x80 == 0x00:            # I-block
                self.last_ns = (out[1] >> 6) & 1
                if out[1] & 0x20:
                    self.chunk = out[2]
            self.last_emitted = bytes(out)
        return out

    def _own_piece(self) -> bytes:
        chunk, self._own_chain = self._own_chain[:self.chunk], self._own_chain[self.chunk:]
        out = block(i_pcb(self._own_ns, bool(self._own_chain), self._host_nr), chunk)
        self._own_ns ^= 1
        return out

    def _corrupt_r(self, kind: str, pcb: int) -> bytes:
        """An R-block carrying one of the §7.3.8/§7.3.9 errors (its N(R) kept
        from the block it stands in for)."""
        if kind == "nad":
            return relrc(bytes([0x01, pcb, 0x00]))
        if kind == "wrongns":                   # acknowledges instead of NAKs
            return block(pcb ^ 0x10)
        if kind == "b6":                        # b6 = 1: an S-block PCB
            return block(pcb | 0x40)
        if kind == "sblock":
            return block(s_pcb(RESYNC, True))   # unsolicited S(RESYNC response)
        if kind == "len":
            return block(pcb, b"\x00")          # LEN = 01 where 00 is due
        raise ValueError(f"unhandled R-block error {kind!r}")

    def _apply(self, step: str, frame: bytes, host: bytes | None,
               plain: bytes | None):
        if step == "restart" and not self.last_plain:
            raise ValueError("restart needs a chained card answer before it")
        if step == "ok":
            return frame
        if step == "edc":
            return frame[:-1] + bytes([frame[-1] ^ 0xFF])
        if step == "nad":
            return relrc(bytes([0x01]) + frame[1:-1])
        if step == "len":
            return bytes([frame[0], frame[1], 0xFF, frame[0] ^ frame[1] ^ 0xFF])
        if step == "len01":
            return block(frame[1], b"\x00")
        if step == "wrongns":
            return self._mutate(frame)
        if step == "rblock":
            return block(r_pcb(1, 0))           # asks for an I(1) nobody will send
        if step in ("rblock0", "rnak", "rack"):
            return block(r_pcb(_host_ns(host) ^ (step == "rack"), step == "rnak"))
        if step == "rts":
            return block(r_pcb(self._last_host_ns ^ 1, 0))
        if step == "resync":
            return block(s_pcb(RESYNC, False))
        if step == "abort":
            return block(s_pcb(ABORT, False))
        if step == "sresp":
            return block(s_pcb(RESYNC, True))
        if step == "sresp-ifs":
            return block(s_pcb(IFS, True), bytes([254]))
        if step == "wtx":
            return block(s_pcb(WTX, False), bytes([2])) + frame
        if step.startswith("wtx-"):
            if step == "wtx-nad":
                return relrc(bytes([0x01, 0xC3, 0x01, 0x02]))
            if step == "wtx-len":
                return block(s_pcb(WTX, False), bytes([2, 0]))   # LEN != 1
            if step == "wtx-resp":                # S(WTX response) instead of request
                return block(s_pcb(WTX, True), bytes([2]))
            return block(s_pcb(IFS, True), bytes([254]))         # another S-response
        if step == "parity":
            return PARITY_FAULT
        if step == "silent":
            return None
        if step in ("silent-session", "mute-start"):
            self._silent_session = True
            return None
        if step == "repeat":
            return self.last_emitted if self.last_emitted is not None else frame
        if step == "restart":
            self._own_chain = self.last_plain[:MAX_RELAY]
            self._own_ns = self.last_ns ^ 1
            return self._own_piece()
        if step.startswith(("rnak-", "rbad-", "resync-")):
            kind, variant = step.split("-", 1)
            base = {"rnak": block(r_pcb(_host_ns(host), 0)),
                    "rbad": frame,
                    "resync": block(s_pcb(RESYNC, True))}[kind]
            if variant == "edc":
                return base[:-1] + bytes([base[-1] ^ 0xFF])
            if kind == "resync":
                if variant == "nad":
                    return relrc(bytes([0x01]) + base[1:-1])
                if variant == "len":            # LEN error: 01 where 00 is due
                    return block(base[1], b"\x00")
                if variant == "req":            # the request instead of the response
                    return block(s_pcb(RESYNC, False))
                return block(s_pcb(IFS, True), bytes([254]))     # another S-response
            return self._corrupt_r(variant, base[1])
        raise ValueError(f"unhandled T=1 script step {step!r}")

    def _one(self, step: str, frame: bytes, host: bytes | None,
             plain: bytes | None):
        self._observe(host)
        if self._silent_session:
            return None
        if self._own_chain:
            return self._emit(self._own_piece())
        return self._emit(self._apply(step, frame, host, plain))

    def _next(self, frame: bytes, host: bytes | None):
        """The block to put on the wire for one card->host exchange."""
        if host is not None and len(host) > 1 and host[1] == 0xC1 \
                and not self._silent_session:
            # The terminal's IFSD negotiation is its preamble, not a §7.3
            # procedure: every procedure starts when the terminal "shall be
            # made to initiate a command". Pass it, consume nothing — unless
            # the scenario is "unresponsive from the very first block".
            if self.steps and self.steps[0] == "mute-start":
                return self._one(self._take(), frame, host, None)
            self._observe(host)
            return frame
        return self._one(self._take(), frame, host, None)

    def answer_imm(self, frame: bytes, host: bytes | None = None):
        return self._next(frame, host)

    def answer(self, apdu: bytes, plain_answer: bytes,
               host: bytes | None = None):
        self.last_plain = plain_answer
        return self._one(self._take(), self.ep.card_response(plain_answer),
                         host, plain_answer)
