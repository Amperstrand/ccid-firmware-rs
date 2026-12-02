#!/usr/bin/env python3
"""gempc_sim lane-pcscd END-TO-END test — the committed form of the
proof that lived only in /tmp scripts (wiped twice by reboots).

Banks the positive path (PR #596's VERDICT: PASS recipe): sim on a pty
-> lane pcscd via systemd-socket-activate (the AGENTS doctrine
mechanism) -> pyscard enumerates the reader, SCardConnect through
pcscd's internal T=1, transmits round-trip. Skips where pcscd /
libccidtwin / pyscard are absent (CI minimal envs).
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

SELECT = "00A4040007D276000085010100"


@pytest.mark.timeout(90)
def test_lane_pcscd_end_to_end(tmp_path):
    with lane_pcscd.LanePcscd(tmp_path, "--respond", "9000") as lane:
        r = subprocess.run(
            [sys.executable, "-c", f"""
from smartcard.System import readers
rs = [x for x in readers() if "{lane_pcscd.FRIENDLY}" in str(x)]
assert rs, f"no sim reader: {{[str(x) for x in readers()]}}"
conn = rs[0].createConnection()
conn.connect()
atr = bytes(conn.getATR())
assert atr.hex().upper() == "3B858131FE458073C8211084", atr.hex()
d, s1, s2 = conn.transmit(list(bytes.fromhex("{SELECT}")))
assert (s1, s2) == (0x90, 0x00), f"SW={{s1:02X}}{{s2:02X}}"
d, s1, s2 = conn.transmit(list(bytes.fromhex("80CA9F7F00")))
assert (s1, s2) == (0x90, 0x00)
print("E2E-OK")
"""],
            env=lane.env(), capture_output=True, text=True, timeout=60)
        assert "E2E-OK" in r.stdout, (
            f"stdout={r.stdout[-300:]!r} stderr={r.stderr[-300:]!r}")
        assert r.returncode == 0, r.stderr[-300:]


# A 260-byte case-3 APDU: larger than the ATR's IFSC (TA3 = 0xFE -> 254),
# so libccidtwin sends it as a CHAINED I-block sequence (proto-t1.c
# t1_build + the R-block branch at "If the card terminal requests the next
# sequence number, it received the previous block successfully").
CHAINED = "00A40400FF" + "AA" * 255


@pytest.mark.timeout(90)
def test_lane_pcscd_chained_apdu_round_trips(tmp_path):
    """ISO 7816-3 §11.6.2.2 through the REAL host driver: every chained
    I-block is acknowledged by R(N(R)) = !N(S) and the next piece carries
    that N(S). The endpoint used to ACK with R(N(S)) and never toggle, so
    the host re-sent the same piece forever (found 2026-12-02; the golden
    corpus had recorded a 40-byte chain relayed with bytes 10..1F dropped).
    """
    with lane_pcscd.LanePcscd(tmp_path, "--respond", "9000") as lane:
        r = subprocess.run(
            [sys.executable, "-c", f"""
from smartcard.System import readers
rs = [x for x in readers() if "{lane_pcscd.FRIENDLY}" in str(x)]
assert rs, f"no sim reader: {{[str(x) for x in readers()]}}"
conn = rs[0].createConnection()
conn.connect()
d, s1, s2 = conn.transmit(list(bytes.fromhex("{CHAINED}")))
assert (s1, s2) == (0x90, 0x00), f"SW={{s1:02X}}{{s2:02X}}"
print("E2E-OK")
"""],
            env=lane.env(), capture_output=True, text=True, timeout=25)
        assert "E2E-OK" in r.stdout, (
            f"chained APDU did not complete against the real host driver: "
            f"rc={r.returncode} stdout={r.stdout[-300:]!r} stderr={r.stderr[-300:]!r}")
