#!/usr/bin/env python3
"""gempc_sim — GemPC Twin serial-reader simulator on a pty (#virtualization lane).

Speaks the SAME serial CCID framing the firmware does (reference-locked in
crates/ccid-transport-serial + tests/hardware/nfc/conformance_battery.py):
  [SYNC 0x03][CTRL 0x06/0x15][10-byte CCID header][data][LRC = XOR]
at 115200 8N2, answering as a reader with a scripted virtual card behind
slot 0. Purpose:

  1. ZERO-HARDWARE serial-CCID testing: point a lane pcscd reader.conf at
     the printed pty path and the full pcscd -> libccidtwin -> serial-CCID
     -> card stack runs on the host.
  2. Wire oracle for #540-class diagnosis: run the same APDU through the
     sim and the real m5stick, diff the wire bytes — known-good against
     device-under-test.

Card brain mirrors hce_relay.py's modes (--respond fixed hex, --script
CAPDU=RAPDU table, default 9000; --atr default = the #551 bench card).

Usage:
  python3 gempc_sim.py                       # prints pty path, serves forever
  python3 gempc_sim.py --atr 3B... --script card.txt --once 10
"""
import argparse
import json
import os
import pty
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "nfc"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from conformance_battery import (  # noqa: E402
    MSG_ESCAPE, MSG_GET_SLOT_STATUS, MSG_ICC_POWER_OFF,
    MSG_ICC_POWER_ON, MSG_XFR_BLOCK, frame, lrc,
)
from gempc_t1_sim import (  # noqa: E402
    CcidFault, T1Adversary, T1Endpoint, T1Script, looks_like_block,
    make_adversary,
)
from gempc_t1_sim import parse_script as parse_t1_script  # noqa: E402
from t1_rust import RustEndpoint  # noqa: E402

# CCID message types per CCID_SPEC §6.1 (docs/CCID_SPEC_AUDIT.md — matches
# crates/ccid-protocol/src/types.rs; NOT the battery's legacy mislabels).
PC_GET_PARAMETERS = 0x6C
PC_SET_PARAMETERS = 0x61
PC_RESET_PARAMETERS = 0x6D
RDR_DATABLOCK = 0x80
RDR_SLOTSTATUS = 0x81
RDR_PARAMETERS = 0x82
RDR_ESCAPE = 0x83
# RDR_to_PC_NotifySlotChange — a bare 2-byte sequence, NOT a SYNC-framed
# CCID message: ccid_serial_server.rs writes it "between echo and
# response" via notify(), built by build_slot_change_notification()
# (crates/ccid-transport-serial/src/lib.rs).
RDR_NOTIFY_SLOT_CHANGE = 0x50
CARD_PRESENT, CARD_ABSENT = 0x03, 0x02

# bStatus composition (CCID §6.2.2): bmICCStatus[1:0] | bmCommandStatus[7:6]
ICC_ACTIVE = 0x00
ICC_INACTIVE = 0x01
ICC_ABSENT = 0x02
CMD_FAILED = 0x40
CMD_TIME_EXT = 0x80

# The #551 bench card (T=1) — the exact ATR the #540 diagnosis targets.
DEFAULT_ATR = bytes.fromhex("3B858131FE458073C8211084")

# T=1 default parameters — REFERENCE-LOCKED to the firmware's
# DEFAULT_T1_PARAMS (crates/ccid-protocol/src/types.rs:120): the bytes a
# bench-proven reader reports. Fi/Di 372/1, guard 0, BWI/CWI, IFSC 32.
T1_PARAMS = bytes([0x11, 0x00, 0x00, 0x03, 0x00, 0x20, 0x00])
PROTO_T1 = 0x01  # rides in bSpecific for RDR_to_PC_Parameters (CCID §6.1.5)


ADVERSARY_PROFILES = ("wtx-storm", "seq-violation", "chain-abort")


def normalize_adversary(profile: str | None) -> str | None:
    """Validate `--t1-adversary`. `wtx-storm[:m]` takes a multiplier; the
    other profiles take none. (The help always advertised `wtx-storm[:m]`;
    an argparse `choices=` list used to reject it.)"""
    if profile is None:
        return None
    name, _, arg = profile.partition(":")
    if name == "script":
        # ETSI TS 102 230-1 §7.3 scenarios (tests/hardware/host/
        # test_t1_etsi_scenarios.py): one scripted misbehavior per
        # card->host block. The twin's parse_script is the validator.
        if not arg:
            raise ValueError("T=1 adversary script is empty: "
                             "script:<step>[*n][,<step>...]")
        parse_t1_script(arg)
        return profile
    if name not in ADVERSARY_PROFILES:
        raise ValueError(f"unknown T=1 adversary profile {name!r} "
                         f"(choose from {', '.join(ADVERSARY_PROFILES)})")
    if arg and not (name == "wtx-storm" and arg.isdigit() and int(arg) >= 1):
        raise ValueError(f"adversary profile {name!r} takes no argument "
                         "(only wtx-storm[:m])")
    return profile


def parse_script(lines, source: str = "<script>") -> dict:
    """CAPDU_HEX=RAPDU_HEX lines; loud on anything ambiguous (hce_relay shape)."""
    table: dict = {}
    for n, raw in enumerate(lines, 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if "=" not in line:
            raise SystemExit(f"{source}:{n}: not CAPDU_HEX=RAPDU_HEX: {line!r}")
        capdu, rapdu = (side.strip() for side in line.split("=", 1))
        try:
            table[bytes.fromhex(capdu)] = bytes.fromhex(rapdu)
        except ValueError as e:
            raise SystemExit(f"{source}:{n}: bad hex ({e}): {line!r}")
    return table


class GemPcSim:
    """Reader-side state machine: frame in, frame out, one slot."""

    def __init__(self, atr: bytes, table: dict, fixed: bytes | None,
                 adversary: str | None = None,
                 self_marked: bool = False,
                 t1_backend: str = "twin",
                 card_took_ms: int = 0,
                 t1_endpoint: str | None = None):
        self.atr = atr
        self.table = table
        self.fixed = fixed
        # T=1 endpoint behind the pcscd path: "twin" = the Python port
        # (gempc_t1_sim), "rust" = the firmware's own `t1.rs` over the
        # t1_endpoint_stdio example. The port agreed with the firmware
        # while both were wrong (#628, #631); "rust" removes that class.
        self.t1_backend = t1_backend
        self.card_took_ms = card_took_ms  # rust only: simulated card time
        # ICC lifecycle fidelity (found via the battery's card-relative
        # cases): a present card reads PRESENT+INACTIVE (bmICCStatus 1)
        # until IccPowerOn — never ACTIVE-at-boot; the battery's
        # power_on_expect depends on exactly this pre-activation state.
        self.card_active = True   # seated (presence)
        self.card_powered = False  # bmICCStatus: 1 until PowerOn, 0 after
        # #444 / #513: "the session died but the card is still there".
        self.die_after = 0          # answered APDUs before the session dies
        self.session_dead = False   # True once it has
        self.notify_pending = False  # a bare 0x50 notification is owed
        self.on_death = "demote"     # see --on-death
        self.flap_absent = False     # next command is answered "absent"
        self.exchanges = 0
        self.naks = 0
        # pcscd's internal T=1 stack speaks BLOCKS through XfrBlock
        # (libccidtwin is TPDU-level): the card side carries the endpoint
        # twin (gempc_t1 — port of the firmware's t1.rs). Direct-serial
        # consumers keep getting raw-APDU dispatch.
        self.t1 = (RustEndpoint(t1_endpoint) if t1_backend == "rust"
                   else T1Endpoint())
        self.adversary = make_adversary(adversary, self.t1) if adversary else None
        self.self_marked = self_marked

    def _card_response(self, answer: bytes) -> bytes:
        """The endpoint's wire answer to one card response."""
        if self.t1_backend == "rust":
            return self.t1.card_response(answer, self.card_took_ms)
        return self.t1.card_response(answer)

    def _status(self, cmd: int = 0) -> int:
        if not self.card_active or self.flap_absent:
            return ICC_ABSENT | cmd
        if self.session_dead or not self.card_powered:
            return ICC_INACTIVE | cmd
        return ICC_ACTIVE | cmd

    def _card_answer(self, payload: bytes):
        """Answer one XfrBlock payload. #444 modelling: the RF session dies
        after the N-th real APDU has been ANSWERED — that APDU's answer goes
        out as a normal success and only then does the slot demote. T=1
        control blocks (chain ACKs, S-block replies) are not card exchanges
        and do not count. (A first cut counted every payload and flipped the
        state before building the frame, so the "dying" exchange itself was
        reported as ICC_MUTE — a simulator artefact that made the host fail
        one exchange too early.)

        Returns the RDR_to_PC_DataBlock payload, a CcidFault (answer
        RDR_to_PC_SlotStatus with that bError), or None for a UICC that
        stays silent on this block."""
        if looks_like_block(payload):  # T=1 dialect (pcscd path)
            kind, out = self.t1.feed(payload)
            if kind == "imm":
                if self.adversary is None:
                    return out            # protocol reply; the card was not touched
                return self.adversary.answer_imm(out, payload)
            plain = self._plain_answer(out)
            if self.adversary is None:
                answer = self._card_response(plain)
            else:
                answer = self.adversary.answer(out, plain, payload)
        else:
            answer = self._plain_answer(payload)
        self.exchanges += 1
        return answer

    def _note_answered(self) -> None:
        """Called once the frame built from `_card_answer` is complete."""
        if self.die_after and self.exchanges >= self.die_after:
            self.session_dead = True
            # The firmware emits a slot-change notification on the
            # active->inactive-without-removal transition (handler.rs sets
            # card_reset_event; the serial glue turns it into a notify). The
            # payload says PRESENT — the card is still coupled; it is the
            # SESSION that died. It is written ahead of the response to the
            # NEXT command, not pushed on its own (ccid_serial_server.rs).
            if self.on_death == "absent-then-present":
                self.flap_absent = True
            else:
                self.notify_pending = True


    def _plain_answer(self, apdu: bytes) -> bytes:
        if self.fixed is not None:
            return self.fixed
        if apdu in self.table:
            return self.table[apdu]
        if self.self_marked and len(apdu) >= 2:
            # Self-marked doctrine (#261): the vpicc_table's synthetic
            # GP-smoke answers — one source of truth for the
            # never-real-crypto shapes (marker + A5/5A filler), the
            # same answers on every emulated surface. Lazy import: the
            # sibling dir is not a package.
            sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "nfc"))
            from vpicc_table import default_table
            prefix_table = default_table()
            key = (apdu[0], apdu[1])
            if key in prefix_table:
                return prefix_table[key]
        return bytes.fromhex("6a82")

    def on_frame(self, msg_type: int, seq: int, payload: bytes) -> bytes | None:
        """Return the full wire response (frame()'d), or None for silence.
        bStatus/bError/bSpecific ride in the CCID HEADER (frame()'s
        extended args); data carries only ATR / APDU answer / params."""
        if self.flap_absent:
            # While "absent": every command gets a bare slot status with no
            # card. The flap ends only once a STATUS POLL has seen it —
            # pcscd's state machine acts on polls (its background thread),
            # not on the transmit that happens to fail first. (Ending it on
            # the first command let a transmit swallow the whole flap, so
            # pcscd never observed a removal at all.)
            resp = frame(RDR_SLOTSTATUS, seq, b"", bstatus=self._status())
            if msg_type == MSG_GET_SLOT_STATUS:
                self.flap_absent = False
            return resp
        if msg_type == MSG_GET_SLOT_STATUS:
            return frame(RDR_SLOTSTATUS, seq, b"", bstatus=self._status())
        if msg_type == MSG_ICC_POWER_ON:
            if not self.card_active:
                return frame(RDR_SLOTSTATUS, seq, b"",
                             bstatus=self._status(CMD_FAILED))
            self.card_powered = True
            self.session_dead = False   # a real power-on restores the session
            if self.t1_backend == "rust":
                self.t1.reset()        # fresh T=1 state for the new session
            else:
                self.t1 = T1Endpoint()  # fresh T=1 state for the new session
            if self.adversary is not None:
                if isinstance(self.adversary, T1Script):
                    # A script is the scenario, not card state: it survives
                    # the reset the spec asks the terminal to perform.
                    self.adversary.on_power_on(self.t1)
                else:
                    self.adversary = T1Adversary(self.adversary.name, self.t1)
            return frame(RDR_DATABLOCK, seq, self.atr,
                         bstatus=self._status())
        if msg_type == MSG_ICC_POWER_OFF:
            self.card_powered = False  # present+inactive again (§6.2.2)
            return frame(RDR_SLOTSTATUS, seq, b"", bstatus=self._status())
        if msg_type == MSG_XFR_BLOCK:
            if self.session_dead:
                # crates/ccid-core handler.rs: a dead session answers FAILED
                # with CCID_ERR_ICC_MUTE (0xFE) and relays nothing to the card.
                return frame(RDR_SLOTSTATUS, seq, b"",
                             bstatus=self._status(CMD_FAILED), berror=0xFE)
            if not self.card_active or not self.card_powered:
                return frame(RDR_SLOTSTATUS, seq, b"",
                             bstatus=self._status(CMD_FAILED))
            answer = self._card_answer(payload)
            if isinstance(answer, CcidFault):
                # The reader could not exchange a block (e.g. a character
                # parity error on the UICC line): the failure rides the CCID
                # status, not a T=1 block.
                resp = frame(RDR_SLOTSTATUS, seq, b"",
                             bstatus=self._status(CMD_FAILED), berror=answer.berror)
            elif answer is None:
                resp = None         # an unresponsive UICC: nothing on the wire
            else:
                resp = frame(RDR_DATABLOCK, seq, answer, bstatus=self._status())
            self._note_answered()   # the slot demotes only AFTER this frame
            return resp
        if msg_type in (PC_GET_PARAMETERS, PC_SET_PARAMETERS,
                        PC_RESET_PARAMETERS):
            # T=1 is the 7-byte structure (T=0 is 5); on the Twin wire the
            # protocol number rides in header byte 7 (libccid commands.c
            # SetParameters: cmd[7] = protocol), so the payload starts with
            # Fi/Di. param[3] = BWI<<4 | CWI, param[5] = IFSC (ifdhandler.c).
            if msg_type == PC_SET_PARAMETERS and len(payload) == 7:
                # Mirror the firmware handler (ccid_handler.rs
                # applied_t1_timing -> t1.rs set_host_timing). Without it
                # the endpoint kept its 32-byte default and no lane test
                # could carry an APDU longer than 32 bytes (2026-12-02).
                self.t1.set_host_timing((payload[3] & 0xF0) >> 4, payload[5])
            return frame(RDR_PARAMETERS, seq, T1_PARAMS,
                         bstatus=self._status(), bspecific=PROTO_T1)
        if msg_type == MSG_ESCAPE:
            ident = b"GemPC Twin SIM 1.0"
            if payload[:1] == bytes([0x02]):
                return frame(RDR_ESCAPE, seq, ident, bstatus=self._status())
            if payload[:1] == bytes([0xD3]):
                # The #519/#531 cadence-probe shape: 16-byte body
                # [total_us u32][reads u32][fwt_ms u32] + raw timer
                # readback [TMode, TPrescaler, TReloadHi, TReloadLo].
                # Synthetic post-fix-class values (FWI-13 arming,
                # 32 polls): the probe's verdict machinery runs
                # end-to-end against them.
                n = payload[1] if len(payload) > 1 else 32
                import struct
                body = struct.pack("<III", n * 1000, n, 2483) + bytes(
                    [0x0A, 0x83, 0x0C, 0x40])
                return frame(RDR_ESCAPE, seq, body, bstatus=self._status())
            return frame(RDR_ESCAPE, seq, b"", bstatus=self._status())
        # Unknown type: cmd_not_supported, named per the honest-error contract
        return frame(RDR_SLOTSTATUS, seq, b"",
                     bstatus=self._status(CMD_FAILED), berror=0xFF)


def serve(master_fd: int, sim: GemPcSim, once: int = 0,
          capture=None, boot_noise: bytes = b"",
          boot_noise_after: int = 0) -> None:
    """Reader loop with GemPC-Twin ECHO semantics (reference:
    reference/CCID/src/ccid_serial.c — the Twin echoes received bytes on
    the line; libccidtwin's ReadSerial discards one echo-frame on its
    FIRST read (`echo = true`, consumed at the first successful frame).
    The bench m5stick echoes the same way (AGENTS: 'the m5stick echoes
    interleaved'). Without the echo, libccidtwin's open-handshake
    CmdEscape (firmware query) times out — found live against a real
    lane pcscd.)"""
    os.set_blocking(master_fd, False)
    buf = b""
    noise_pending = boot_noise
    noise_after = boot_noise_after  # emit before the Nth reply (0 = first open)
    replies = 0
    while True:
        try:
            chunk = os.read(master_fd, 4096)
            if chunk:
                if noise_pending and replies >= noise_after:
                    # arrives AHEAD of our next reply on the same wire
                    os.write(master_fd, noise_pending)
                    noise_pending = b""
                buf += chunk
        except BlockingIOError:
            pass
        # manual frame scan (the raw consumed bytes ARE the echo payload)
        i = 0
        while i + 13 <= len(buf):
            if buf[i] != 0x03:  # SYNC
                i += 1
                continue
            dlen = int.from_bytes(buf[i + 3:i + 7], "little")
            end = i + 13 + dlen
            if end > len(buf):
                # Stray-SYNC restart (reference: ccid-transport-serial
                # FrameParser — "a stray SYNC means the previous SYNC
                # was garbage: restart collection on the new SYNC").
                # Without this, a truncated/oversized dwLength wedges
                # the scanner forever waiting for bytes that never
                # come — found live by the battery's fuzz leg.
                nxt = buf.find(b"\x03", i + 1)
                if nxt == -1 and len(buf) - i < 13 + 4096:
                    break  # plausible partial — wait for more bytes
                i += 1  # declared length is unbelievable: resync scan
                continue
            if lrc(buf[i:end - 1]) != buf[end - 1]:
                i += 1
                continue
            wire = buf[i:end]
            i = end
            if capture is not None:
                capture.write(json.dumps(
                    {"event": "rx", "t": time.time(),
                     "data": wire.hex()}) + "\n")
            os.write(master_fd, wire)  # the ECHO (line semantics)
            if sim.notify_pending:
                # bare 2 bytes, no SYNC/CTRL/LRC — the firmware's shape
                os.write(master_fd, bytes([RDR_NOTIFY_SLOT_CHANGE, CARD_PRESENT]))
                sim.notify_pending = False
                if capture is not None:
                    capture.write(json.dumps(
                        {"event": "ntf", "t": time.time(),
                         "data": f"{RDR_NOTIFY_SLOT_CHANGE:02x}{CARD_PRESENT:02x}"}) + "\n")
            mt, seq, payload = wire[2], wire[8], wire[12:12 + dlen]
            resp = sim.on_frame(mt, seq, payload)
            replies += 1
            if resp is not None:
                if capture is not None:
                    capture.write(json.dumps(
                        {"event": "tx", "t": time.time(),
                         "data": resp.hex()}) + "\n")
                os.write(master_fd, resp)
            elif mt == MSG_XFR_BLOCK and capture is not None:
                # Positive evidence of a deliberately silent UICC (a test
                # must not pass just because a frame went missing).
                capture.write(json.dumps(
                    {"event": "mute", "t": time.time(), "data": wire.hex()}) + "\n")
            if once and sim.exchanges >= once:
                # Drain grace: closing the pty master discards unread
                # slave-side data (the final response lost to the close
                # race — found live via the test's third exchange).
                time.sleep(0.3)
                return
        buf = buf[i:]
        if once is None:
            time.sleep(0.01)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--atr", default=DEFAULT_ATR.hex(),
                    help="card ATR hex (default: the #551 bench card)")
    ap.add_argument("--respond", metavar="HEX",
                    help="answer every C-APDU with this fixed R-APDU")
    ap.add_argument("--script", type=argparse.FileType("r"),
                    help="CAPDU_HEX=RAPDU_HEX table file (unmatched -> 6A82)")
    ap.add_argument("--once", type=int, default=0, metavar="N",
                    help="exit after N card exchanges (0 = forever)")
    ap.add_argument("--self-marked", action="store_true",
                    help="default card = the vpicc_table synthetic "
                         "GP-smoke answers (marker + A5/5A filler — "
                         "never real crypto; the #261 doctrine)")
    ap.add_argument("--boot-noise-after", type=int, default=0, metavar="N",
                    help="emit the --boot-noise bytes before reply N "
                         "(default 0 = at first open). Use e.g. 12 to "
                         "place a reset banner AFTER a working session.")
    ap.add_argument("--boot-noise", type=int, default=0, metavar="N",
                    help="#551 repro: emit N bytes of non-frame noise "
                         "(printable boot-banner bytes) once, when the "
                         "host first opens the port — before any reply")
    ap.add_argument("--session-dies-after", type=int, default=0, metavar="N",
                    help="#444 repro: after N real APDUs have been ANSWERED "
                         "the RF session dies while the card stays coupled. "
                         "Models the firmware's #513 path: the slot demotes to "
                         "PresentInactive, T=1 is DISARMED, a bare "
                         "RDR_to_PC_NotifySlotChange (50 03) is sent ahead of "
                         "the next response, and XfrBlocks fail ICC_MUTE until "
                         "an IccPowerOn.")
    ap.add_argument("--on-death", default="demote",
                    choices=["demote", "absent-then-present"],
                    help="#444 experiment: what the slot reports after the "
                         "session dies. 'demote' = the firmware's #513 "
                         "behaviour (present+inactive, notify 50 03). "
                         "'absent-then-present' = report the card ABSENT for "
                         "one host command, then present+inactive again — a "
                         "clean removal+reinsertion, so pcscd runs its normal "
                         "insertion path (which includes IccPowerOn).")
    ap.add_argument("--capture", default=None, metavar="FILE",
                    help="JSONL wire capture: every frame in/out with "
                         "timestamps (the #540 wire-oracle harness)")
    ap.add_argument("--t1-adversary", default=None,
                    metavar="PROFILE",
                    help="T=1 misbehavior instrument (host-stack "
                         "characterization; wtx-storm[:m], seq-violation, "
                         "chain-abort, or script:<step>[*n][,<step>...] for "
                         "the ETSI TS 102 230-1 §7.3 scenarios — see "
                         "gempc_t1_sim.SCRIPT_STEPS)")
    ap.add_argument("--t1", default=None, choices=["twin", "rust"],
                    help="T=1 endpoint behind the pcscd path: the Python "
                         "twin, or the firmware's own t1.rs via the "
                         "t1_endpoint_stdio example (real code on the wire). "
                         "Default: rust wherever T1_ENDPOINT_STDIO names a "
                         "binary, else twin")
    ap.add_argument("--card-took-ms", type=int, default=0, metavar="N",
                    help="with --t1 rust: how long the simulated card took "
                         "to answer (drives the real endpoint's WTX decision)")
    ap.add_argument("--t1-endpoint", default=None, metavar="PATH",
                    help="path to a built t1_endpoint_stdio binary "
                         "(else $T1_ENDPOINT_STDIO, else cargo build)")
    args = ap.parse_args(argv)
    try:
        args.t1_adversary = normalize_adversary(args.t1_adversary)
    except ValueError as e:
        ap.error(str(e))

    # The tier that provides the real endpoint runs the firmware's code
    # everywhere the simulator is launched — no test has to opt in and
    # none can silently fall back to the twin's behaviour.
    t1_backend = args.t1 or ("rust" if os.environ.get("T1_ENDPOINT_STDIO")
                             else "twin")

    table = parse_script(args.script) if args.script else {}
    fixed = bytes.fromhex(args.respond) if args.respond else None
    sim = GemPcSim(bytes.fromhex(args.atr), table, fixed,
                   adversary=args.t1_adversary,
                   self_marked=args.self_marked,
                   t1_backend=t1_backend,
                   card_took_ms=args.card_took_ms,
                   t1_endpoint=args.t1_endpoint)
    sim.die_after = args.session_dies_after
    sim.on_death = args.on_death
    sim.die_after = args.session_dies_after

    master, slave = pty.openpty()
    print(Path(os.ttyname(slave)), flush=True)  # the reader.conf DEVICENAME
    # Positive evidence of WHICH T=1 code is on the wire: the lane tests
    # pass on both backends, so a log or capture must be able to tell
    # which one answered.
    print(f"gempc-sim: t1 backend={t1_backend}", file=sys.stderr, flush=True)
    capture = None
    if args.capture:
        capture = open(args.capture, "a", buffering=1)
        capture.write(json.dumps({"event": "session", "atr": args.atr,
                                  "t1": t1_backend, "t": time.time()}) + "\n")
    noise = (b"ets Jul 20 2026\r\nrst:0x1 (POWERON_RESET),boot:0x13 "
             b"(SPI_FAST_FLASH_BOOT)\r\n" * 4)[:args.boot_noise] if args.boot_noise else b""
    serve(master, sim, args.once or None, capture=capture, boot_noise=noise,
          boot_noise_after=args.boot_noise_after)
    return 0


if __name__ == "__main__":
    sys.exit(main())
