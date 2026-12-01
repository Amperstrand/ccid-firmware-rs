#!/usr/bin/env python3
"""oracle_session — drive the canonical #540 probe sequence against a
target (the SIM's pty OR the real m5stick port) and write a wire_diff
-compatible JSONL capture.

Same frames, same order, both sides — then:
    python3 wire_diff.py oracle-captures/sim-baseline.jsonl device.jsonl

The sequence is the card-budget doctrine's zero-risk set (SELECT ISD,
GET DATA CPLC) plus the reader-lifecycle frames (GetSlotStatus,
IccPowerOn/Off) — the exchanges the #540 diagnosis cares about.
"""
import argparse
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "nfc"))

from conformance_battery import (  # noqa: E402
    MSG_GET_SLOT_STATUS, MSG_ICC_POWER_OFF, MSG_ICC_POWER_ON,
    MSG_XFR_BLOCK, frame,
)

SELECT_ISD = bytes.fromhex("00A4040008A000000151000000")
GET_DATA_CPLC = bytes.fromhex("80ca9f7f00")

SEQUENCE = [
    ("gss-1", MSG_GET_SLOT_STATUS, b""),
    ("power-on", MSG_ICC_POWER_ON, b""),
    ("gss-2", MSG_GET_SLOT_STATUS, b""),
    ("select-isd", MSG_XFR_BLOCK, SELECT_ISD),
    ("cplc", MSG_XFR_BLOCK, GET_DATA_CPLC),
    ("power-off", MSG_ICC_POWER_OFF, b""),
    ("gss-3", MSG_GET_SLOT_STATUS, b""),
]


def _has_non_echo(buf: bytes, wire: bytes) -> bool:
    """True once `buf` holds at least one LRC-valid frame that is not
    byte-for-byte the request we just sent (the line echo)."""
    return any(f != wire for f in _frames_as_bytes(buf))


def _frames_as_bytes(buf: bytes):
    """Yield each complete LRC-valid frame in `buf` as raw bytes.
    Same scan as the battery's parse_frames, keeping the bytes."""
    i = 0
    while i + 13 <= len(buf):
        if buf[i] != 0x03:
            i += 1
            continue
        dlen = int.from_bytes(buf[i + 3:i + 7], "little")
        end = i + 13 + dlen
        if end > len(buf):
            break
        x = 0
        for b in buf[i:end - 1]:
            x ^= b
        if x != buf[end - 1]:
            i += 1
            continue
        yield buf[i:end]
        i = end


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", required=True,
                    help="serial port (sim pty or the real m5stick)")
    ap.add_argument("--capture", required=True, metavar="FILE",
                    help="output JSONL (wire_diff-compatible)")
    args = ap.parse_args()

    import serial
    # SAFE OPENER (AGENTS / the battery's Reader): construct with
    # port=None, deassert DTR/RTS, THEN open. pyserial's one-argument
    # constructor opens with DTR asserted — on the m5stick bridge DTR is
    # wired to the ESP32 RESET line, so that open resets the board
    # mid-session (the first version of this driver did exactly that).
    # The try/except is for pty-class transports, which reject the
    # modem-line ioctls outright.
    s = serial.Serial(port=None, baudrate=115200, bytesize=8,
                      parity="N", stopbits=2, timeout=0.5)
    s.port = args.port
    try:
        s.dtr = False
        s.rts = False
    except OSError:
        pass
    s.open()

    with open(args.capture, "w", buffering=1) as cap:
        cap.write(json.dumps({"event": "session", "port": args.port,
                              "t": time.time()}) + "\n")
        seq = 0
        for name, mt, data in SEQUENCE:
            seq += 1
            wire = frame(mt, seq, data)
            s.reset_input_buffer()
            s.write(wire)
            cap.write(json.dumps({"event": "rx", "t": time.time(),
                                  "data": wire.hex(),
                                  "step": name}) + "\n")
            # Wait for the RESPONSE, not merely for any frame: GemPC
            # links echo the request, and parse_frames accepts the echo
            # as a valid frame — breaking on "a frame arrived" can stop
            # before the answer shows up (echo and response arrive
            # coalesced on a pty but as separate USB packets on an FTDI
            # bridge). Keep reading until the buffer holds a frame that
            # is not byte-identical to what we sent, or the window closes.
            buf = b""
            t0 = time.time()
            while time.time() - t0 < 2.0:
                n = s.in_waiting
                if n:
                    buf += s.read(n)
                    if _has_non_echo(buf, wire):
                        break
                time.sleep(0.02)
            if buf:
                cap.write(json.dumps({"event": "tx", "t": time.time(),
                                      "data": buf.hex(),
                                      "step": name}) + "\n")
            print(f"{name:12s} -> {buf.hex() or '<timeout>'}")
    s.close()
    print(f"capture: {args.capture}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
