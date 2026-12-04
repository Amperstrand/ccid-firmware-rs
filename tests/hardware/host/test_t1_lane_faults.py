"""T=1 fault injection through a REAL pcscd + libccidtwin: whatever the
card side does to the protocol, an exchange must TERMINATE and the next
one must work. The profiles come from `gempc_sim.py --t1-adversary`; each
runs on both T=1 backends (the Python twin and the firmware's real
`t1.rs`). #600's chain-abort livelock is locked separately in
`test_t1_livelock_600.py` (that one stalls the host by design).

Each test also reads the sim's wire capture to prove the fault actually
reached the wire — a test that would pass without the adversary is not a
test of the adversary.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("smartcard")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import lane_pcscd  # noqa: E402
import t1_rust  # noqa: E402

if not lane_pcscd.pcscd_available():
    pytest.skip("pcscd / libccidtwin not installed", allow_module_level=True)

BACKENDS = ["twin", "rust"]
SELECT = "00A4040007D276000085010100"

_CLIENT = r'''
import time
from smartcard.System import readers
rs = [x for x in readers() if "%s" in str(x)]
conn = rs[0].createConnection()
conn.connect()
for i in range(4):
    d, s1, s2 = conn.transmit(list(bytes.fromhex("%s")))
    assert (s1, s2) == (0x90, 0x00), "tx%%d SW=%%02X%%02X" %% (i, s1, s2)
print("OK")
'''


@pytest.fixture(scope="module")
def rust_backend():
    try:
        path = t1_rust.resolve()
    except (t1_rust.RustEndpointUnavailable, subprocess.CalledProcessError) as exc:
        import os
        if os.environ.get("T1_RUST_REQUIRED") or os.environ.get("T1_ENDPOINT_STDIO"):
            pytest.fail(f"the real T=1 endpoint is required in this tier: {exc}")
        pytest.skip(f"real T=1 endpoint not buildable: {exc}")
    import os
    saved = os.environ.get("T1_ENDPOINT_STDIO")
    os.environ["T1_ENDPOINT_STDIO"] = path
    yield path
    if saved is None:
        os.environ.pop("T1_ENDPOINT_STDIO", None)
    else:
        os.environ["T1_ENDPOINT_STDIO"] = saved


def _payloads(capture: Path, event: str) -> list[bytes]:
    """CCID payloads of one direction from the sim's JSONL wire capture
    (GemPC Twin serial framing: 12-byte header, dwLength LE at 3..7)."""
    out = []
    for line in capture.read_text().splitlines():
        rec = json.loads(line)
        if rec.get("event") != event:
            continue
        wire = bytes.fromhex(rec["data"])
        dlen = int.from_bytes(wire[3:7], "little")
        out.append(wire[12:12 + dlen])
    return out


def _run(tmp_path, request, backend: str, profile: str):
    if backend == "rust":
        request.getfixturevalue("rust_backend")
    capture = tmp_path / "wire.jsonl"
    with lane_pcscd.LanePcscd(tmp_path, "--respond", "9000", "--t1", backend,
                              "--t1-adversary", profile,
                              "--capture", str(capture)) as lane:
        r = subprocess.run(
            [sys.executable, "-c", _CLIENT % (lane_pcscd.FRIENDLY, SELECT)],
            env=lane.env(), capture_output=True, text=True, timeout=40)
        assert "OK" in r.stdout, (f"[{backend}/{profile}] the 4 exchanges did not all "
                                 f"complete: rc={r.returncode} {r.stdout[-200:]!r} {r.stderr[-300:]!r}")
    return capture


@pytest.mark.timeout(90)
@pytest.mark.parametrize("backend", BACKENDS)
def test_wtx_storm_terminates_and_recovers(tmp_path, request, backend):
    """Three S(WTX request) before every answer: the host grants each and
    every exchange still returns the card's SW."""
    cap = _run(tmp_path, request, backend, "wtx-storm")
    wtx = sum(p.count(b"\x00\xc3\x01") for p in _payloads(cap, "tx"))
    assert wtx >= 12, f"[{backend}] only {wtx} S(WTX request) blocks on the wire (3 per APDU x 4)"


@pytest.mark.timeout(90)
@pytest.mark.parametrize("backend", BACKENDS)
def test_seq_violation_terminates_and_recovers(tmp_path, request, backend):
    """A wrong N(S) once per APDU: the host must react (R-block / RESYNC)
    and still deliver every exchange."""
    cap = _run(tmp_path, request, backend, "seq-violation")
    # R-blocks and S(RESYNC) only: the host's opening S(IFS request) is
    # on the wire in every session, violation or not.
    host = _payloads(cap, "rx")
    reacted = sum(1 for p in host
                  if len(p) >= 2 and ((p[1] & 0xC0) == 0x80 or p[1] == 0xC0))
    assert reacted >= 1, f"[{backend}] the host never sent an R-block or S(RESYNC): the violation did not reach the wire"


def test_adversary_script_profile_parsing():
    """`script:<steps>` (ETSI §7.3 scenarios) validates through the twin's
    parser; the legacy names keep their own rules."""
    import gempc_sim
    import gempc_t1_sim
    good = "script:edc*3,resync-nad,ok"
    assert gempc_sim.normalize_adversary(good) == good
    assert gempc_t1_sim.parse_script("edc*3,resync-nad") == ["edc", "edc", "edc", "resync-nad"]
    for bad in ("script:", "script:bogus", "script:edc*0", "script:edc*x", "script"):
        with pytest.raises(ValueError):
            gempc_sim.normalize_adversary(bad)


@pytest.mark.parametrize("profile,want", [
    ("wtx-storm", "wtx-storm"), ("wtx-storm:3", "wtx-storm:3"), ("seq-violation", "seq-violation"),
    ("chain-abort", "chain-abort"), (None, None),
])
@pytest.mark.parametrize("bad", ["wtx-storm:x", "wtx-storm:0", "chain-abort:2", "bogus", "seq-violation:1"])
def test_adversary_profile_parsing(profile, want, bad):
    import gempc_sim
    assert gempc_sim.normalize_adversary(profile) == want
    with pytest.raises(ValueError):
        gempc_sim.normalize_adversary(bad)
