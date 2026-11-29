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
    MSG_XFR_BLOCK, frame, parse_frames,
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


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--port", required=True,
                    help="serial port (sim pty or the real m5stick)")
    ap.add_argument("--capture", required=True, metavar="FILE",
                    help="output JSONL (wire_diff-compatible)")
    args = ap.parse_args()

    import serial
    s = serial.Serial(port=args.port, baudrate=115200, bytesize=8,
                      parity="N", stopbits=2, timeout=0.5)
    try:
        s.dtr = False
        s.rts = False
    except OSError:
        pass  # pty-class transports (the battery's documented pattern)

    with open(args.capture, "w", buffering=1) as cap:
        cap.write(json.dumps({"event": "session", "port": args.port,
                              "t": time.time()}) + "\n")
        seq = 0
        for name, mt, data in SEQUENCE:
            seq += 1
            wire = frame(mt, seq, data)
            s.write(wire)
            cap.write(json.dumps({"event": "rx", "t": time.time(),
                                  "data": wire.hex(),
                                  "step": name}) + "\n")
            # read the answer (echo included — the sim echoes; the
            # reader does too per the GemPC line semantics)
            buf = b""
            t0 = time.time()
            while time.time() - t0 < 2.0:
                n = s.in_waiting
                if n:
                    buf += s.read(n)
                    if parse_frames(buf):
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
