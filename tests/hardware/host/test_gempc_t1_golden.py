#!/usr/bin/env python3
"""The T=1 twin against the REAL endpoint — a golden corpus.

`gempc_t1_sim.py` re-implements `crates/ccid-service/src/t1.rs` so the
serial-CCID stack can be exercised with no hardware. Until this test
existed, "the twin matches the firmware" was unverified: the twin's
tests asserted against the twin's own builders, which cannot see a
divergence. An independent review found several (most visibly a
254-vs-32 initial send IFS).

The Rust test `emit_golden_corpus_for_the_python_twin` drives the real
endpoint through the scenarios below and writes `t1_golden.txt`. This
test replays the SAME scenarios through the twin and requires
byte-identical frames and end state per scenario.

If it fails, the firmware and the twin disagree. Decide which is right
BEFORE touching either: a firmware change means regenerate and update
the expectations here; a twin bug means fix the twin. Never edit
`t1_golden.txt` by hand — it is the firmware's output.
"""
import sys
from pathlib import Path

import pytest

try:
    HERE = Path(__file__).resolve().parent
    sys.path.insert(0, str(HERE))
    from gempc_t1_sim import T1Endpoint, block, i_pcb, r_pcb, s_pcb
    from gempc_t1_sim import ABORT, IFS, RESYNC, WTX
except ModuleNotFoundError:
    pytest.skip("t1 twin unavailable", allow_module_level=True)

GOLDEN = HERE / "t1_golden.txt"

# MUST be byte-identical to `apdu` in the Rust dumper. The first
# version of this file used a 13-byte APDU against Rust's 12-byte one,
# which made 6 of 13 scenarios "diverge" on the apdu= trace line
# while every emitted frame matched. Same inputs, or the test
# measures nothing.
APDU = bytes.fromhex("00A4040007D2760000850101")
SW = bytes.fromhex("9000")
BIG = bytes(range(100))
LONG = bytes(range(40))
OVERSIZE = b"\xAA" * 200


def i(ns, more, inf):
    return block(i_pcb(ns, more, 0), inf)


def r(nr):
    return block(r_pcb(nr, 0))


def s(kind, resp, inf=b""):
    return block(s_pcb(kind, resp), inf)


# name, steps; a step is (host block, card reply or None -> SW)
SCENARIOS = [
    ("single-exchange", [(i(0, False, APDU), SW)]),
    ("four-exchanges", [(i(0, False, APDU), SW), (i(1, False, APDU), SW),
                        (i(0, False, APDU), SW), (i(1, False, APDU), SW)]),
    ("response-chained-at-default-ifs", [(i(0, False, APDU), BIG)]),
    ("ifs-request-resizes-chain", [
        (i(0, False, APDU), BIG), (s(IFS, False, b"\x10"), None),
        (r(1), None), (r(1), None), (r(1), None),
        (r(1), None), (r(1), None), (r(1), None)]),
    ("host-chained-apdu", [
        (i(0, True, LONG[:16]), None), (i(1, True, LONG[16:32]), None),
        (i(0, False, LONG[32:]), SW)]),
    ("duplicate-final-iblock-replays-cache", [(i(0, False, APDU), SW),
                                              (i(0, False, APDU), SW)]),
    ("sequence-violation-then-recover", [(i(1, False, APDU), None),
                                         (i(0, False, APDU), SW)]),
    ("resync-resets-counters", [(i(0, False, APDU), SW),
                                (s(RESYNC, False), None),
                                (i(0, False, APDU), SW)]),
    ("abort", [(i(0, False, APDU), SW), (s(ABORT, False), None)]),
    ("wtx-request-from-host", [(s(WTX, False, b"\x03"), None)]),
    ("oversize-host-inf", [(i(0, False, OVERSIZE), None)]),
    ("unsolicited-s-response", [(s(WTX, True, b"\x03"), None)]),
    ("r-block-with-nothing-sent", [(r(0), None)]),
]


_REGEN = {"done": False, "cargo_ran": False}


def _regenerate_from_rust():
    """Re-derive the corpus from the Rust endpoint as it is in THIS tree.

    The committed `t1_golden.txt` is only a snapshot. If someone changes
    `t1.rs` without regenerating, a test that read the file would compare
    the twin against stale firmware and pass. So the source of truth is
    a fresh run of the Rust test whenever cargo is available; the
    committed file is the fallback for environments with no Rust.

    Failure policy — this matters because the test is a CI gate:
      - cargo ABSENT            -> fall back to the committed snapshot.
      - cargo PRESENT, run FAILS -> HARD FAIL. A dumper that does not
        compile or panics means the firmware endpoint cannot be
        exercised; comparing the twin against a stale file would turn a
        broken firmware change into a green gate.
    Runs once per pytest session (14 scenarios share the result).
    """
    import shutil
    import subprocess
    if _REGEN["done"]:
        return _REGEN["cargo_ran"]
    _REGEN["done"] = True
    if not shutil.which("cargo"):
        return None
    repo = HERE.parents[2]
    r = subprocess.run(
        ["cargo", "test", "-p", "ccid-service",
         "--target", "x86_64-unknown-linux-gnu", "emit_golden",
         "--quiet"],
        cwd=repo, capture_output=True, text=True, timeout=900)
    if r.returncode != 0:
        pytest.fail(
            "the Rust golden dumper failed, so the twin cannot be checked "
            f"against the current firmware (exit {r.returncode}).\n"
            "This is a build/test failure in crates/ccid-service, not a "
            "twin mismatch. Fix it first.\n"
            f"--- stderr (tail) ---\n{r.stderr[-1500:]}")
    _REGEN["cargo_ran"] = True
    return True


def load_golden():
    regenerated = _regenerate_from_rust()
    assert GOLDEN.exists(), (
        f"{GOLDEN.name} is missing — run `cargo test -p ccid-service "
        "emit_golden` to generate it from the real endpoint")
    out = {}
    for line in GOLDEN.read_text().splitlines():
        if not line.strip():
            continue
        parts = line.split(";")
        out[parts[0]] = [p for p in parts[1:] if p]
    if regenerated is None:
        import warnings
        warnings.warn("cargo is not available; comparing the twin against "
                      "the COMMITTED t1_golden.txt, which may be stale",
                      stacklevel=2)
    return out


def twin_trace(steps):
    """Same trace format as the Rust dumper, from the twin."""
    ep = T1Endpoint()
    line = []
    for host, reply in steps:
        kind, out = ep.feed(host)
        if kind == "imm":
            line.append(out.hex())
        else:
            answer = reply if reply is not None else SW
            line.append(f"apdu={out.hex()}")
            line.append(ep.card_response(answer).hex())
    line.append(f"state=ns{ep.ns},host_ns{ep.host_ns}")
    return line


def test_golden_corpus_covers_every_scenario():
    """The two scenario lists are kept in lockstep: a scenario added to
    one side without the other must fail loudly, not pass silently."""
    assert [n for n, _ in SCENARIOS] == list(load_golden().keys())


@pytest.mark.parametrize("name", [n for n, _ in SCENARIOS])
def test_twin_matches_the_real_endpoint(name):
    golden = load_golden()[name]
    steps = dict(SCENARIOS)[name]
    ours = twin_trace(steps)
    if ours == golden:
        return
    # Point at the first differing step rather than dumping both lists.
    for k, (g, o) in enumerate(zip(golden + [None] * 9, ours + [None] * 9)):
        if g != o:
            pytest.fail(
                f"{name}: step {k} differs.\n"
                f"  real endpoint (t1.rs): {g}\n"
                f"  twin (gempc_t1_sim):  {o}\n"
                f"  full real: {golden}\n  full twin: {ours}")
    pytest.fail(f"{name}: trace lengths differ {len(golden)} vs {len(ours)}")
