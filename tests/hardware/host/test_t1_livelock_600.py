#!/usr/bin/env python3
"""#600 regression lock: pcscd T=1 LIVES-LOCKS against the `chain-abort`
adversary.

Characterization test (documents upstream behavior, found via
gempc_sim's adversary): with `--t1-adversary chain-abort` the client's
SCardTransmit never completes — pcscd's T=1 stack loops instead of
surfacing an error.

MECHANISM — corrected 2026-12-01. The first version of this docstring
(and the source-read posted on #600) said the M-block path "never
decrements retries, so a sequence-correct infinite chain has no
ceiling". A wire capture of the actual loop disproves that: the steady
state contains NO chained M-blocks at all. What loops is an
UNSOLICITED S(RESYNC response) problem:

  after the endpoint answers the host's S(RESYNC request), its
  `last_sent` is the RESYNC *response* (`00 E0 00 E0`). The endpoint's
  R-block path retransmits `last_sent`, so every host R-block is then
  answered with another unsolicited S(RESYNC response). In
  proto-t1.c an S-response following an R-block takes the "Rule 7.2"
  branch (resend the R-block, no retry decrement); when retries do run
  out, `goto resync` sends S(RESYNC request), the endpoint answers it
  correctly, and the successful resync RE-ARMS the budgets
  (`resyncs = 3; retries = t1->retries`). Observed on the wire over
  10 s: 577 R-blocks (PCB 0x90) each answered by S(RESYNC response)
  (PCB 0xE0, 769 total), interleaved with 193 S(RESYNC request) +
  empty-I-block pairs, ~196 frames/s, sequence numbers climbing.

So the unguarded quantity is the successful-resync budget reset, not
the chain path. (The adversary's name is also a misnomer in the steady
state: it only sends a real M-block once, before the first resync.)

This test pins the SIGNATURE only — transmit does not complete within
the harness bound. It does not assert which loop produces it; the
mechanism above is recorded here and on #600 so nobody re-derives the
wrong one. If upstream ever fixes the liveness edge (or the endpoint
changes), this flips and tells us.

Host-only (needs pcscd + libccidtwin + pyscard — the bench/virtual-card
CI class); skipped anywhere those are absent.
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

CLIENT_TIMEOUT_S = 8  # far below the observed >120 s hang; the point
                      # is that NO fast error path exists


def test_chain_abort_livelock_is_bounded_by_harness_not_pcscd(tmp_path):
    with lane_pcscd.LanePcscd(tmp_path, "--t1-adversary", "chain-abort") as lane:
        try:
            r = subprocess.run(
                [sys.executable, "-c", """
from smartcard.System import readers
rs = readers()
assert rs, "no readers"
conn = rs[0].createConnection()
conn.connect()
d, s1, s2 = conn.transmit(list(bytes.fromhex("00A4040008A000000151000000")))
print(f"COMPLETED {s1:02X}{s2:02X}")
"""],
                env=lane.env(), capture_output=True, text=True,
                timeout=CLIENT_TIMEOUT_S)
            # If we get here the transmit COMPLETED — upstream behavior
            # changed: re-verify the mechanism and update #600.
            pytest.fail(
                "transmit completed under chain-abort (stdout: "
                f"{r.stdout.strip()!r}) — the livelock signature is GONE; "
                "re-check proto-t1.c and update issue #600")
        except subprocess.TimeoutExpired:
            pass  # the documented signature: hang, bounded only by us
