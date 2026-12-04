#!/usr/bin/env python3
"""iso7816_card.py - host-side ISO 7816-3 contact CARD for the ccid-firmware
Renode rig (run_f469_usbip.py --card).

Role: the contact card in the STM32F469's slot. The firmware under Renode
runs its real USART2 smartcard-mode session against it - the ATR after
"VCC on + RST released" (ISO 7816-3 section 6), the PPS echo (section 9) and
the T=1 card role, the same one the serial lane uses (the firmware's own
T=1 endpoint twin, tests/hardware/host/gempc_t1_sim.py).

The card is never silent while it is powered: a block with a bad LEN/LRC
gets the endpoint's own R(EDC-error) answer, exactly like the firmware's
T=1 endpoint answers it. Silence is the one failure this rig cannot afford -
the firmware waits out its (virtual-time) response timeout for minutes of
real time, answers no other USB request meanwhile, and pcscd drops the
reader (bench 2026-12-04, PR #640).

Wire path - Renode 1.17.1 has NO working host backend for USART2 (a pyserial
write to a pty slave never raised RXNE; UART.STM32_UART is not IConnectable
for `connector Connect`), so both directions ride the Renode monitor/log:
  firmware -> card : the DR-write hook (card-hooks.resc.tmpl) logs
                     `CARDUART TX 0xNN` followed by a `CARDUART SEP` line;
                     this process tails renode.out. Renode collapses
                     consecutive IDENTICAL log entries (a repeated entry is
                     not written; the earlier one comes back with a " (N)"
                     count when a different entry follows) - the SEP line
                     keeps every byte's entry distinct, and parse_log_line
                     still understands the " (N)" form.
  card -> firmware : `sysbus.usart2 WriteChar 0xNN` on the monitor socket -
                     ONE monitor command per byte.
  card pins        : PWR (PC5) / RST (PG10) levels arrive as `CARDPIN n = v`
                     lines from the GPIO sink (card_pins.cs); GPIO ports
                     take no monitor hooks.
COST: the monitor hop is ~0.1 s PER BYTE (bench 2026-12-03): an ATR is
~1.5 s and one APDU round trip ~0.65 s. The proper fix is a small C# UART
replacement at 0x40004400 driven by a socket - deliberately not in this rig.

Pure parts (stdlib only; unit-tested in test_f469_renode_usbip.py):
answer(), atr_tck(), parse_log_line(), CardBrain, ReaderBlocks.

  iso7816_card.py --monitor-port N --renode-out PATH --log PATH
                  [--atr-delay-ms 15] [--gap-ms 50] [--rsp-delay-ms 25]

The process ends by itself when the monitor connection drops (Renode
stopped); the rig also stops it by PID.
"""

from __future__ import annotations

import argparse
import importlib.util
import queue
import re
import socket
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
# The firmware's T=1 endpoint twin (a port of crates/ccid-service/src/t1.rs).
T1_SIM = HERE.parent / "host" / "gempc_t1_sim.py"

# GREAT EXPECTATION: the serial lane's bench card ATR (tests/hardware/host/
# gempc_sim.py DEFAULT_ATR, the #551 bench card): TS=3B T0=85 | TD1=81 (T=1)
# | TD2=31 | TA3=FE (IFSC 254) | TB3=45 (BWI 4, CWI 5) | hist 80 73 C8 21 10
# | TCK 84. T=1 with no TA1, so the reader sends no PPS (smartcard.rs:463).
ATR = bytes.fromhex("3B858131FE458073C8211084")

SW_OK = b"\x90\x00"
SW_INS_NOT_SUPPORTED = b"\x6D\x00"
# SELECT by AID (P1 = 04, ISO 7816-4): the GlobalPlatform ISD AID.
SELECT_AID = bytes.fromhex("00A4040007A0000000031010")
# GET DATA CPLC (GlobalPlatform Card Specification, tag 9F7F), Le = 256.
GET_DATA_CPLC = bytes.fromhex("80CA9F7F00")
# The virtual card's fixed CPLC answer: a synthetic 4-byte ramp + 9000 (a
# real CPLC is 42 bytes). Short on purpose: every response byte costs ~0.1 s
# on the monitor hop and libccid waits only ~3.3 s for a T=1 block with this
# ATR - 10 wire bytes here cost ~1.1 s (8 data bytes: 1.6 s, measured).
CPLC_DATA = bytes.fromhex("00010203")

# CardPins local pin numbers (card_pins.cs).
PIN_PWR, PIN_RST = 0, 1

# The ` (N)` tail is Renode's log aggregation (Logger.cs
# FlushAggregatedLogs / TextBackend): identical consecutive entries are
# counted, not written; when a different entry follows, the counted entry
# is written once more with " (N)" and that line stands for N copies. The
# first copy has its own plain line (a run of two logs two plain lines).
LOG_EVENT = re.compile(r"CARD(?:PIN (?P<pin>\d) = (?P<level>\d)(?: #\d+)?"
                       r"|UART TX 0x(?P<byte>[0-9A-Fa-f]{2})(?: \((?P<count>\d+)\))?)")


# ---------------------------------------------------------------- pure parts

def answer(apdu: bytes) -> bytes:
    """The card's answer table: SELECT by AID (CLA 00 INS A4 P1 04) -> 9000;
    GET DATA CPLC (CLA 80 INS CA P1 9F P2 7F, any Le) -> CPLC_DATA + 9000;
    anything else -> 6D00 (INS not supported)."""
    if len(apdu) < 4:
        return SW_INS_NOT_SUPPORTED
    if apdu[:3] == SELECT_AID[:3]:
        return SW_OK
    if apdu[:4] == GET_DATA_CPLC[:4]:
        return CPLC_DATA + SW_OK
    return SW_INS_NOT_SUPPORTED


def atr_tck(atr: bytes) -> int:
    """ISO 7816-3 section 8.1: the exclusive OR of T0..TCK is 0 for a valid ATR."""
    x = 0
    for b in atr[1:]:
        x ^= b
    return x


def parse_log_line(line: str):
    """A renode.out line -> ('pin', n, level) | ('tx', byte, copies) | None.
    `copies` is 1, or N for an aggregated line ("TX 0x00 (2)" = two)."""
    m = LOG_EVENT.search(line)
    if not m:
        return None
    if m.group("pin") is not None:
        return ("pin", int(m.group("pin")), int(m.group("level")))
    return ("tx", int(m.group("byte"), 16), int(m.group("count") or 1))


def load_t1_sim():
    """The T=1 twin module (tests/hardware/host/gempc_t1_sim.py), stdlib only."""
    mod = sys.modules.get("iso7816_card_t1_sim")
    if mod is None:
        spec = importlib.util.spec_from_file_location("iso7816_card_t1_sim", T1_SIM)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
    return mod


class CardBrain:
    """Pure card state machine: pin levels and reader bytes in, card bytes
    out (no I/O). Fresh T=1 state on every activation."""

    def __init__(self, atr: bytes = ATR):
        self.atr = atr
        self.pwr = False   # VCC off
        self.rst = True    # RST released - the firmware's reset state (PWR high, RST high)
        self.ep = None     # None until the first activation
        self.atrs_sent = 0

    def on_pin(self, pin: int, level: int) -> bool:
        """Apply one pin level; True when it starts an ATR - the transition
        INTO 'VCC on AND RST released' (a cold reset's RST rising edge, or
        VCC applied while RST is already high)."""
        before = (self.pwr, self.rst)
        if pin == PIN_PWR:
            self.pwr = not level     # PC5 low = VCC on
        elif pin == PIN_RST:
            self.rst = bool(level)   # PG10 high = released
        else:
            return False
        if self.pwr and self.rst and before != (self.pwr, self.rst):
            self.ep = load_t1_sim().T1Endpoint(ifsc=254)   # the ATR's TA3 IFSC
            self.atrs_sent += 1
            return True
        return False

    def on_block(self, block: bytes) -> list[tuple[bytes, str]]:
        """One reader->card byte run -> [(bytes to send, label)] (may be empty)."""
        if not (self.pwr and self.rst):
            return []      # VCC off or RST asserted: the card is silent
        if block[:1] == b"\xff":
            # ISO 7816-3 section 9: the card answers a PPS request by echoing it
            return [(bytes(block), "PPS-RSP")]
        if self.ep is None:
            return []      # bytes from the reader before any activation: dropped
        # No pre-filter here: feed() answers a block with a bad LEN/LRC with
        # R(EDC error) itself. Dropping it silently would leave the firmware
        # waiting for an answer that never comes.
        kind, out = self.ep.feed(block)
        if kind == "imm":  # an S-block answer, a chain ACK (R-block), a retransmit, R(EDC)
            return [(out, "T1 ctrl")]
        return [(self.ep.card_response(answer(out)), "T1 I-block")]


class ReaderBlocks:
    """Firmware->card framing (pure). The firmware sends a block's bytes back
    to back (TX is instant in the Renode UART model), so a block ends at the
    first inter-byte silence of `gap` seconds on the caller's clock."""

    def __init__(self, gap: float):
        self.gap = gap
        self.buf = bytearray()
        self.last = 0.0

    def feed(self, byte: int, now: float) -> None:
        self.buf.append(byte)
        self.last = now

    def poll(self, now: float):
        """The completed block, once, when `gap` seconds passed since the last byte."""
        if self.buf and now - self.last >= self.gap:
            block, self.buf = bytes(self.buf), bytearray()
            return block
        return None


# --------------------------------------------------------------------- I/O

class Monitor:
    """Line client of Renode's monitor (telnet) socket. Replies are drained
    and discarded; a dropped connection (Renode stopped) sets `closed`."""

    def __init__(self, port: int, timeout: float = 60.0):
        deadline = time.monotonic() + timeout
        while True:
            try:
                self.sock = socket.create_connection(("127.0.0.1", port), timeout=5)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.2)
        # The connect timeout must not leak into recv(): the card idles for
        # as long as the reader is not powered, and a 5 s socket timeout
        # reads as a dropped connection (found on the bench 2026-12-04).
        self.sock.settimeout(None)
        self.closed = threading.Event()
        threading.Thread(target=self._drain, daemon=True).start()
        time.sleep(0.2)   # the banner drains before the first command

    def _drain(self) -> None:
        try:
            while self.sock.recv(65536):
                pass
        except OSError:
            pass
        finally:
            self.closed.set()

    def write_char(self, byte: int) -> None:
        self.sock.sendall(b"sysbus.usart2 WriteChar 0x%02X\n" % byte)


def tail_events(path: Path, events: queue.Queue) -> None:
    """Follow `path` from its END; push parsed CARD* events into the queue."""
    pos = path.stat().st_size if path.exists() else 0
    buf = b""
    with open(path, "rb") as fh:
        fh.seek(pos)
        while True:
            chunk = fh.read(65536)
            if not chunk:
                time.sleep(0.0005)
                continue
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                event = parse_log_line(line.decode("utf-8", "replace"))
                if event:
                    events.put(event)


def run(a: argparse.Namespace) -> None:
    logf = open(a.log, "a", encoding="utf-8")

    def log(msg: str) -> None:
        stamp = time.strftime("%H:%M:%S", time.localtime()) + ".%03d" % (int(time.time() * 1000) % 1000)
        line = stamp + " " + msg
        print(line, flush=True)
        logf.write(line + "\n")
        logf.flush()

    def send(data: bytes, what: str) -> None:
        for b in data:
            mon.write_char(b)
            if mon.closed.is_set():
                break
        log("card>reader %-8s %s" % (what, data.hex(" ").upper()))

    brain = CardBrain()
    frames = ReaderBlocks(a.gap_ms / 1e3)
    events: queue.Queue = queue.Queue()
    threading.Thread(target=tail_events, args=(a.renode_out, events), daemon=True).start()
    mon = Monitor(a.monitor_port)
    atr_due = None
    log("CARD READY: ATR %s; RX via monitor 127.0.0.1:%d (sysbus.usart2 WriteChar); "
        "TX+pins tailed from %s" % (brain.atr.hex(" ").upper(), a.monitor_port, a.renode_out))
    while not mon.closed.is_set():
        try:
            while True:
                event = events.get_nowait()
                if event[0] == "tx":
                    for _ in range(event[2]):
                        frames.feed(event[1], time.monotonic())
                    continue
                starts_atr = brain.on_pin(event[1], event[2])
                if starts_atr:
                    atr_due = time.monotonic() + a.atr_delay_ms / 1e3
                log("pin   PWR=%d RST=%d%s" % (brain.pwr, brain.rst,
                                               ("  -> ATR #%d" % brain.atrs_sent) if starts_atr else ""))
        except queue.Empty:
            pass
        now = time.monotonic()
        if atr_due is not None and now >= atr_due:
            atr_due = None
            if brain.pwr and brain.rst:
                send(brain.atr, "ATR #%d" % brain.atrs_sent)
            else:
                log("ATR #%d cancelled: the reader dropped VCC/RST before it started" % brain.atrs_sent)
        block = frames.poll(now)
        if block is not None:
            log("reader>card %s" % block.hex(" ").upper())
            for data, what in brain.on_block(block):
                time.sleep(a.rsp_delay_ms / 1e3)
                send(data, what)
        time.sleep(0.0005)
    log("CARD STOP: monitor connection closed")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--monitor-port", type=int, required=True, help="Renode monitor (telnet) port")
    ap.add_argument("--renode-out", type=Path, required=True, help="Renode stdout log to tail")
    ap.add_argument("--log", type=Path, required=True, help="this card's own log (appended)")
    ap.add_argument("--atr-delay-ms", type=float, default=15.0,
                    help="RST released -> first ATR byte (default 15; ISO 7816-3 section 6)")
    ap.add_argument("--gap-ms", type=float, default=50.0,
                    help="reader inter-byte silence that ends a block (default 50)")
    ap.add_argument("--rsp-delay-ms", type=float, default=25.0,
                    help="card thinking time before a PPS/T=1 answer (default 25)")
    run(ap.parse_args(argv))
    return 0


if __name__ == "__main__":
    sys.exit(main())
