#!/usr/bin/env python3
"""#444-class reconnect soak vs gempc_sim — committed, bounded form.

The full 200-cycle + 2-restart soak ran ad-hoc (200/200 OK, evidence on
issue #444, comment 7085582882). This banks the class as a fast
regression: N connect/transmit/disconnect cycles + one mid-soak pcscd
restart, asserting every cycle completes and latency never degrades
(the deafness signature = failures or escalating ms).
"""
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("smartcard")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import lane_pcscd  # noqa: E402

if not lane_pcscd.pcscd_available():
    pytest.skip("pcscd / libscd / libccidtwin not installed", allow_module_level=True)

CYCLES = 30
RESTART_AT = CYCLES // 2

CLIENT = """
import time
from smartcard.System import readers
t0 = time.time()
rs = [x for x in readers() if "GemPC Twin SIM" in str(x)]
assert rs, "no reader"
conn = rs[0].createConnection()
conn.connect()
conn.transmit(list(bytes.fromhex("00A4040007D276000085010100")))
conn.disconnect()
print(int((time.time() - t0) * 1000))
"""


@pytest.mark.timeout(240)
def test_reconnect_soak_with_pcscd_restart(tmp_path):
    latencies = []
    with lane_pcscd.LanePcscd(tmp_path, "--respond", "9000") as lane:
        env = lane.env()
        for i in range(CYCLES):
            if i == RESTART_AT:
                # Restart the DAEMON behind the same socket: the lane
                # helper owns it, so stop the old instance by its pid
                # via a fresh helper cycle is overkill — kill by socket.
                lane.restart_daemon()
                time.sleep(1.0)
            r = subprocess.run([sys.executable, "-c", CLIENT], env=env,
                               capture_output=True, text=True, timeout=60)
            assert r.returncode == 0, (
                f"cycle {i} failed: {r.stderr[-200:]!r}")
            latencies.append(int(r.stdout.strip().splitlines()[-1]))

    first = sum(latencies[: CYCLES // 4]) / (CYCLES // 4)
    last = sum(latencies[-(CYCLES // 4):]) / (CYCLES // 4)
    assert last < first * 2 + 200, (
        f"latency degraded: first~{first:.0f}ms last~{last:.0f}ms "
        f"all={latencies}")
