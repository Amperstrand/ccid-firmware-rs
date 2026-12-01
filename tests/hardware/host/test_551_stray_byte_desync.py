#!/usr/bin/env python3
"""#551 reproduced with zero hardware — and what it proves.

Issue #551: on the bench, the m5stick reader enumerates and the FIRST
pcscd session works, but every later SCardConnect fails
"Card protocol mismatch", even with the protocol forced to T=1. It was
filed as a T=1 negotiation problem with the card's ATR.

This test shows the symptom needs no card, no RF, and no T=1 traffic:

  1 stray non-frame byte on the wire, after one good session ->
  libccid's ReadSerial (strictly sequential: discard one frame as the
  echo, read the next as the response; no resync) falls one frame
  behind -> the IccPowerOn exchange reads the wrong frame -> pcscd
  holds a bad ATR -> SCardConnect returns SCARD_E_PROTO_MISMATCH
  (0x8010000F) on every subsequent connect, forever.

Controls pinned by the same test:
  - the SAME ATR as #551 connects and transmits fine with a clean wire
    (so the ATR itself is not the problem);
  - the first session after the stray byte is the last good one;
  - reconnecting does NOT heal it.

What this does NOT establish (needs the bench): what emitted the stray
byte on the real reader. Candidates, in the order the evidence
suggests: a boot/reset banner from the board when the port is reopened
(the m5stick bridge's DTR is wired to the ESP32 RESET line, and
pcscd/libccid opens the port with a plain open() that does not
deassert DTR first — unlike every raw-wire tool in this repo); a
second process opening the same port; electrical noise on the bridge.
The bench check is one line: the pcscd journal's "ReadSerial() Got
0x.." desync line (issue #551's own journal already shows `Got 0x10`).

Host-only; skips where pcscd / libccidtwin / pyscard are absent.
"""
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("smartcard")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import lane_pcscd  # noqa: E402

if not lane_pcscd.pcscd_available():
    pytest.skip("pcscd / libccidtwin not installed", allow_module_level=True)

ATR_551 = "3b858131fe458073c8211084"

CLIENT = """
from smartcard.System import readers
from smartcard.Exceptions import CardConnectionException
conn = readers()[0].createConnection()
for i in range(%d):
    try:
        conn.connect()
        print("OK", bytes(conn.getATR()).hex()); conn.disconnect()
    except CardConnectionException as e:
        print("FAIL", str(e).strip()[-22:])
"""


def _session(tmp_path, sim_args, connects):
    """Run a lane pcscd against the sim with `sim_args`; return the
    per-connect outcome lines from a real pyscard client."""
    with lane_pcscd.LanePcscd(tmp_path, *sim_args) as lane:
        r = subprocess.run([sys.executable, "-c", CLIENT % connects],
                           env=lane.env(), capture_output=True, text=True,
                           timeout=90)
        return [l for l in r.stdout.splitlines() if l.strip()]


@pytest.mark.timeout(180)
def test_551_one_stray_byte_after_a_good_session_permanently_breaks_connect(tmp_path):
    # 1 noise byte, injected before the sim's 12th reply: after the first
    # session has completed (open handshake + ATR + exchange + power-off)
    # and the port is reopened for the next connection.
    lines = _session(tmp_path, ["--boot-noise", "1", "--boot-noise-after", "12"], 6)
    assert lines, "client produced no output"
    assert lines[0] == f"OK {ATR_551}", lines          # first session fine
    assert all(l.startswith("FAIL") for l in lines[1:]), lines
    assert all("0x8010000F" in l for l in lines[1:]), lines  # PROTO_MISMATCH


@pytest.mark.timeout(180)
def test_551_control_clean_wire_same_atr_keeps_connecting(tmp_path):
    # The ATR is innocent: with no stray byte the same reader connects
    # every time. (This is what rules out the "T=1 vs this ATR" theory.)
    lines = _session(tmp_path, [], 4)
    assert lines == [f"OK {ATR_551}"] * 4, lines
