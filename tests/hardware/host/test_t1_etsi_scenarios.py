"""ETSI TS 102 230-1 §7.3 (T=1 protocol) as lane tests through a REAL pcscd +
libccidtwin, with the firmware's T=1 endpoint playing the UICC.

ISO/IEC 7816-3 is paywalled. ETSI TS 102 230-1 ("UICC-Terminal interface
conformance test specification - Part 1: Terminal features", V17.2.0, free)
mirrors its T=1 clause as TEST CASES: a UICC simulator misbehaves in a
specified way and the terminal must react per acceptance criteria. In this
lane the TERMINAL is libccidtwin 1.5.5's T=1 engine (pcscd's ifdhandler, ccid
src/openct/proto-t1.c) and the UICC is `gempc_sim.py --t1-adversary
script:...` over either endpoint backend (the Python twin or the firmware's
own t1.rs). Scripts are `T1Script` steps, one per card->host block exchange;
the terminal's opening S(IFS request) is passed untouched (every procedure
starts when the terminal "shall be made to initiate a command").

The 13 cases (paraphrased from the spec text; "Lane?" is our verdict):

7.3.1 Character Waiting Time - UICC sends the answer I-block at CWT=11 etu
    and at CWT=43 etu; terminal shall acknowledge both. NOT TESTABLE: it is
    inter-character timing at etu granularity, and a T=1 block in a CCID
    payload on a pty has no character timing.
7.3.2 Block Timing - UICC measures BGT/BWT; d-3) UICC sends no I-block.
    Terminal: BGT >= 22 etu, acknowledge, and on d-3 send an R-block
    requesting retransmission. PARTIAL: BGT/BWT are not measurable here;
    d-3 is the unresponsive UICC, mechanised under 7.3.13 b.
7.3.3 BWT extension - c-1) error-free S(WTX request, m=2); c-2) S(WTX
    request) with parity error, NAD != '00', S(WTX response) instead of the
    request, another S(... response), LEN error; then the request again
    error-free. Terminal: S(WTX response) after c-1-1/c-2-2, an R-block after
    c-2-1. TESTABLE except the character parity. test_7303_*
7.3.4 Chaining - Respect of IFSC by Terminal - a) ATR without TA3 (IFSC 32),
    b) TA3='FE' (IFSC 254); UICC evaluates the lengths. Terminal: every
    chained I-block but the last has LEN = IFSC. PARTIAL: pcscd's
    SetParameters announces IFSC=254 in this stack whatever the ATR says, so
    only the announced value is checkable. test_7304_*
7.3.5 Chaining - IFSD management - UICC sends an I-block with LEN > IFSD.
    Terminal: R-block, then R-blocks with the right N(R). NOT TESTABLE: the
    terminal negotiates IFSD=254, the largest legal LEN (test_7305_* locks
    that fact as the evidence).
7.3.6 I-Block error correction - UICC answers each of the terminal's
    I-blocks, the last non-chained one included, with an R-block requesting
    retransmission. Terminal: resend each disputed I-block. TESTABLE.
    test_7306_*
7.3.7 I-Block error detection - UICC sends I-blocks with parity error,
    NAD != '00', wrong sequence number, the PCB of an R-block, the PCB of an
    S-block, LEN = 'FF', EDC error; then the block error-free. Terminal:
    R-block requesting retransmission (N(R) = sequence number of the invalid
    I-block), then acknowledge. TESTABLE except character parity, which a
    TPDU-level reader reports as CCID bError FDh (that IS tested).
    test_7307_*
7.3.8 R-Block error handling in non-chaining mode - UICC answers the
    terminal's non-chained I-block with a "resend" R-block carrying parity,
    NAD, wrong-sequence, b6=1, S-block-PCB, LEN or EDC errors, then
    retransmits the R-block error-free. Terminal: an R-block, then resend the
    first I-block. TESTABLE. For b6=1 the literal bytes of R(N(R)=0)|0x40
    ARE S(RESYNC request) and the terminal answers S(RESYNCH request)
    instead of an R-block: xfail(strict). test_7308_*
7.3.9 R-Block error handling in chaining mode - UICC ACKs the terminal's
    chain with an invalid R-block (parity, NAD, b6=1, S-block PCB, LEN, EDC),
    then the R-block error-free. Terminal: an R-block, then the rest of the
    chain. TESTABLE (b6=1 xfail as in 7.3.8). test_7309_*
7.3.10 Successive errors in both directions - UICC sends an invalid I-block,
    then (on the terminal's R-block) an invalid R-block; d-1) then the
    I-block error-free; d-2) a valid R-block requesting retransmission.
    Terminal: R-blocks after b) and c); after d-2-1) resend the previous
    R-block; acknowledge the error-free I-block. d-1 TESTABLE; in d-2 the
    terminal resends its I-block, not the previous R-block: xfail(strict).
    test_7310_*
7.3.11 Chaining - Abortion - a) UICC ACKs the terminal's first chain piece,
    then answers the second with S(ABORT request) and gives back the right
    to send; b) UICC sends a chain piece, then S(ABORT request), then
    restarts and completes the command. Terminal: S(ABORT response); R-blocks
    with the expected N(R). TESTABLE. Our endpoint has no abort-restart, so
    the restarted chain is scripted with the sequence numbers continuing.
    test_7311_*
7.3.12 Block repetition and resynchronization - UICC sends an erroneous
    block, then two more (or stays unresponsive); c-2) the S(RESYNCH
    response) carries parity, NAD, LEN, "request instead of response",
    another S-response or EDC errors. Terminal: an R-block, the same R-block
    two more times, then S(RESYNCH request); after c-2-1) resend S(RESYNCH
    request). TESTABLE with erroneous blocks; the terminal sends the R-block
    once more, not twice more, and accepts a LEN error or any S-response as
    the S(RESYNCH response): xfail(strict). test_7312_*
7.3.13 UICC is unresponsive - UICC stays silent at the start of the protocol
    and during it. Terminal: an R-block (or repeat its S-block), the same two
    more times, S(RESYNCH request) resent two more times, then reset or
    deactivate. TESTABLE as behaviour. The terminal sends NOTHING after its
    first unanswered block and fails the exchange: xfail(strict).
    test_7313_*

A deviation is reported, never bent: the assertion stays as the spec words
it and the test is xfail(strict=True) with the wire bytes in the reason.
"""
import json
import os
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
IFSD = bytes.fromhex("00c101fe3e")     # the terminal's opening S(IFS request, 254)
IFSD_ACK = bytes.fromhex("00e101fe1e")
WTX_REQ = bytes.fromhex("00c30102c0")  # S(WTX request, m=2)
WTX_RSP = bytes.fromhex("00e30102e0")  # S(WTX response, m=2)
RESYNC_REQ = bytes.fromhex("00c000c0")
RESYNC_RSP = bytes.fromhex("00e000e0")
ABORT_REQ = bytes.fromhex("00c200c2")
ABORT_RSP = bytes.fromhex("00e200e2")
R0, R1 = bytes.fromhex("00800080"), bytes.fromhex("00900090")   # R(N(R)), no error
R_EDC, R_OTHER = 1, 2                  # proto-t1.c T1_EDC_ERROR / T1_OTHER_ERROR
PARITY = ("fault", 0x40, 0xFD)         # RDR_to_PC_SlotStatus, failed, bError FDh

A_SELECT = "00a4040007d276000085010100"   # 11 bytes: one I-block from the terminal
A_CHAINED = "00a40400fe" + "11" * 254     # 259 bytes: the terminal chains it 254 + 5
PIECE2 = bytes.fromhex("004005111111111154")  # the terminal's I(1): the last 5 bytes
R_LONG = "aa" * 508 + "9000"              # 510 bytes: the UICC chains it 254 + 254 + 2
TWO_SESSIONS = [[A_SELECT], [A_SELECT]]   # the second one proves the recovery

_CLIENT = r'''
import hashlib, json, os, time
from smartcard.System import readers
def emit(**o):
    print(json.dumps(o), flush=True)
rs = [x for x in readers() if %r in str(x)]
assert rs, "no reader"
for si, apdus in enumerate(json.loads(os.environ["T1_ETSI_PLAN"])):
    conn = rs[0].createConnection()
    t0 = time.monotonic()
    try:
        conn.connect()
    except Exception as e:
        emit(ev="connect", session=si, ok=False, secs=round(time.monotonic() - t0, 1), err=str(e)[:200])
        continue
    emit(ev="connect", session=si, ok=True, secs=0)
    for i, a in enumerate(apdus):
        t0 = time.monotonic()
        try:
            d, s1, s2 = conn.transmit(list(bytes.fromhex(a)))
            emit(ev="tx", session=si, i=i, ok=True, sw="%%02X%%02X" %% (s1, s2), n=len(d),
                 sha=hashlib.sha256(bytes(d)).hexdigest(), secs=round(time.monotonic() - t0, 1))
        except Exception as e:
            emit(ev="tx", session=si, i=i, ok=False, secs=round(time.monotonic() - t0, 1), err=str(e)[:200])
            break
    try:
        conn.disconnect()
    except Exception:
        pass
''' % lane_pcscd.FRIENDLY


@pytest.fixture(scope="module")
def rust_backend():
    try:
        path = t1_rust.resolve()
    except (t1_rust.RustEndpointUnavailable, subprocess.CalledProcessError) as exc:
        if os.environ.get("T1_RUST_REQUIRED") or os.environ.get("T1_ENDPOINT_STDIO"):
            pytest.fail(f"the real T=1 endpoint is required in this tier: {exc}")
        pytest.skip(f"real T=1 endpoint not buildable: {exc}")
    saved = os.environ.get("T1_ENDPOINT_STDIO")
    os.environ["T1_ENDPOINT_STDIO"] = path
    yield path
    if saved is None:
        os.environ.pop("T1_ENDPOINT_STDIO", None)
    else:
        os.environ["T1_ENDPOINT_STDIO"] = saved


def _dialogue(capture: Path) -> list[tuple[str, object]]:
    """The T=1 dialogue in wire order. ("H", block) = what the terminal sent
    (PC_to_RDR_XfrBlock abData), ("C", x) = what the UICC answered: a block
    (RDR_to_PC_DataBlock), ("fault", bStatus, bError) for a failed
    RDR_to_PC_SlotStatus, or None where the sim deliberately stayed silent
    (the capture's `mute` event)."""
    out, open_xfr = [], False
    for line in capture.read_text().splitlines():
        rec = json.loads(line)
        if "data" not in rec:
            continue
        wire = bytes.fromhex(rec["data"])
        dlen = int.from_bytes(wire[3:7], "little")
        ev = rec["event"]
        if ev == "rx":
            open_xfr = wire[2] == 0x6F
            if open_xfr:
                out.append(("H", wire[12:12 + dlen]))
        elif ev == "tx" and open_xfr:
            if wire[2] == 0x80:
                out.append(("C", wire[12:12 + dlen]))
            elif wire[2] == 0x81:
                out.append(("C", ("fault", wire[9], wire[10])))
        elif ev == "mute" and open_xfr:
            out.append(("C", None))
    return out


def _run(tmp_path, request, backend, script, sessions, respond="9000", atr=None):
    """One lane, one client process. `sessions` is a list of APDU lists; each
    is one connect/transmit/disconnect cycle."""
    if backend == "rust":
        request.getfixturevalue("rust_backend")
    capture = tmp_path / f"wire-{len(list(tmp_path.iterdir()))}.jsonl"
    args = ["--respond", respond, "--t1", backend, "--capture", str(capture),
            "--t1-adversary", "script:" + script]
    if atr:
        args += ["--atr", atr]
    with lane_pcscd.LanePcscd(tmp_path, *args) as lane:
        env = lane.env()
        env["T1_ETSI_PLAN"] = json.dumps(sessions)
        r = subprocess.run([sys.executable, "-c", _CLIENT], env=env,
                           capture_output=True, text=True, timeout=120)
    events = [json.loads(line) for line in r.stdout.splitlines() if line.startswith("{")]
    assert any(e["ev"] == "connect" for e in events), (
        f"[{backend}/{script}] the client produced no events: rc={r.returncode} "
        f"{r.stdout[-300:]!r} {r.stderr[-400:]!r}")
    return {"backend": backend, "script": script, "events": events,
            "dialogue": _dialogue(capture)}


def _d(run):
    """The dialogue without the terminal's IFSD preamble."""
    d = run["dialogue"]
    return d[2:] if d[:2] == [("H", IFSD), ("C", IFSD_ACK)] else d


def _show(run, limit=400):
    return " | ".join(f"{who}:{b.hex() if isinstance(b, bytes) else b}"
                      for who, b in run["dialogue"])[:limit]


def _tx(run, session=0, i=0):
    return [e for e in run["events"] if e["ev"] == "tx" and e["session"] == session and e["i"] == i]


def assert_ok(run, session=0, i=0, n=None):
    """The exchange TERMINATED with the card's SW (the card answers a fixed
    R-APDU) and, when asked, with the card's data intact."""
    ev = _tx(run, session, i)
    assert ev and ev[0]["ok"] and ev[0]["sw"] == "9000", (
        f"[{run['backend']}/{run['script']}] exchange {session}.{i} did not end with the "
        f"card's SW: {ev or run['events'][-1:]} wire: {_show(run)}")
    if n is not None:
        assert ev[0]["n"] == n, (f"[{run['backend']}/{run['script']}] got {ev[0]['n']} data "
                                 f"bytes, want {n}: {_show(run)}")


def _kind(b) -> str:
    return {0x80: "R", 0xC0: "S"}.get(b[1] & 0xC0, "I")


def _ns(b):
    return (b[1] >> 6) & 1


def _nr(b):
    return (b[1] >> 4) & 1


def _err(b):
    return b[1] & 0x0F


def _lrc_ok(b: bytes) -> bool:
    x = 0
    for c in b:
        x ^= c
    return x == 0


def _is(who, b, kind, side=None, **bits):
    """Is this dialogue entry a block of `kind` ("H" = terminal, "C" = UICC)?
    Silence and CCID faults are never blocks."""
    if not isinstance(b, bytes) or _kind(b) != kind or (side and who != side):
        return False
    got = {"nr": _nr(b), "err": _err(b), "ns": _ns(b)}
    return all(got[k] == v for k, v in bits.items())


def _host_i(d):
    return [b for who, b in d if _is(who, b, "I", side="H")]


def _first(d, match):
    return next((k for k, (who, b) in enumerate(d) if match(who, b)), -1)


def _count(d, block):
    return sum(1 for who, b in d if who == "H" and b == block)


# --- 7.3.3 Block Waiting Time extension ---------------------------------------

def guard_7303_granted(run):
    return _count(_d(run), WTX_RSP) == 1


@pytest.mark.timeout(90)
@pytest.mark.parametrize("backend", BACKENDS)
def test_7303_error_free_wtx_request_is_granted(tmp_path, request, backend):
    """c-1: S(WTX request, BWT x2) -> the terminal shall send S(WTX response)."""
    run = _run(tmp_path, request, backend, "wtx", [[A_SELECT]])
    assert _d(run)[1][1][:5] == WTX_REQ, _show(run)     # the request reached the wire
    assert guard_7303_granted(run), f"[{backend}] no S(WTX response): {_show(run)}"
    assert_ok(run)


BAD_WTX = {  # c-2-1 errors in the S(WTX request); the clean request follows
    "nad": "NAD != '00'", "len": "LEN error",
    "resp": "S(WTX response) instead of the request",
    "other": "another S(... response) instead of the request"}


def guard_7303_error(run):
    d = _d(run)
    i = _first(d, lambda who, b: who == "C" and isinstance(b, bytes)
               and _kind(b) == "S" and not b.startswith(WTX_REQ))
    return i > 0 and _is(*d[i + 1], "R") and _count(d, WTX_RSP) == 1   # the terminal's


@pytest.mark.timeout(90)
@pytest.mark.parametrize("variant", sorted(BAD_WTX))
@pytest.mark.parametrize("backend", BACKENDS)
def test_7303_erroneous_wtx_request(tmp_path, request, backend, variant):
    """c-2-1: an erroneous S(WTX request) -> the terminal shall send an
    R-block requesting retransmission; after the retransmitted error-free
    request (c-2-2) it shall send S(WTX response)."""
    run = _run(tmp_path, request, backend, f"wtx-{variant},wtx", [[A_SELECT]])
    assert guard_7303_error(run), (
        f"[{backend}] no R-block after the S(WTX request) with: {BAD_WTX[variant]}: "
        f"{_show(run)}")
    assert_ok(run)


# --- 7.3.4 / 7.3.5 chaining sizes ----------------------------------------------

def guard_7304(run):
    pieces = _host_i(_d(run))
    return (len(pieces) >= 2 and all(p[2] == 254 and p[1] & 0x20 for p in pieces[:-1])
            and pieces[-1][2] <= 254 and not pieces[-1][1] & 0x20)


@pytest.mark.timeout(90)
@pytest.mark.parametrize("backend", BACKENDS)
def test_7304_terminal_chains_at_the_announced_ifsc(tmp_path, request, backend):
    """Every chained I-block but the last carries exactly the IFSC in force
    (254 here: pcscd's SetParameters, not the ATR, decides it in this stack)."""
    run = _run(tmp_path, request, backend, "ok", [[A_CHAINED]])
    assert guard_7304(run), f"[{backend}] chain shape: {_show(run)}"
    assert_ok(run)


@pytest.mark.timeout(90)
@pytest.mark.parametrize("backend", BACKENDS)
def test_7305_ifsd_is_negotiated_to_the_largest_len(tmp_path, request, backend):
    """Why 7.3.5 step b) is not mechanised: 'LEN > IFSD' has no legal bytes
    once the terminal asks for IFSD=254."""
    run = _run(tmp_path, request, backend, "ok", [[A_SELECT]])
    assert run["dialogue"][:2] == [("H", IFSD), ("C", IFSD_ACK)], _show(run)
    assert_ok(run)


# --- 7.3.6 I-Block error correction --------------------------------------------

def guard_7306_pieces(run):
    pieces = _host_i(_d(run))
    return len(pieces) == 3 and pieces[0] == pieces[1] and _ns(pieces[2]) == 1


def guard_7306_last(run):
    pieces = _host_i(_d(run))
    return len(pieces) == 4 and pieces[2] == pieces[3] and _ns(pieces[3]) == 1


@pytest.mark.timeout(90)
@pytest.mark.parametrize("backend", BACKENDS)
def test_7306_disputed_chain_pieces_are_resent(tmp_path, request, backend):
    """b) the UICC disputes the terminal's chained I-blocks with an R-block
    requesting retransmission; the terminal shall resend each disputed I-block."""
    run = _run(tmp_path, request, backend, "rblock0,ok,ok", [[A_CHAINED]])
    d = _d(run)
    assert d[1] == ("C", R0), _show(run)                     # the "resend I(0)" R(0)
    assert guard_7306_pieces(run), f"[{backend}] disputed pieces not resent: {_show(run)}"
    assert_ok(run)


@pytest.mark.timeout(90)
@pytest.mark.parametrize("backend", BACKENDS)
def test_7306_disputed_last_iblock_is_resent(tmp_path, request, backend):
    """b) "... including the last non-chained one": R(N(R)=1) disputes the
    terminal's final I(1); the terminal shall resend it."""
    run = _run(tmp_path, request, backend, "rblock0,ok,rblock0,ok", [[A_CHAINED]])
    d = _d(run)
    assert d[5] == ("C", R1), _show(run)                           # R(1): resend I(1)
    assert guard_7306_last(run), f"[{backend}] the last I-block was not resent: {_show(run)}"
    assert_ok(run)


# --- 7.3.7 I-Block error detection ---------------------------------------------

INVALID_I = {  # step -> the error class of the R-block the terminal must answer with
    "nad": R_OTHER, "wrongns": R_OTHER, "rblock": R_OTHER, "sresp": R_OTHER,
    "len": R_OTHER, "edc": R_EDC, "parity": R_EDC}


def guard_7307(run, err):
    d = _d(run)
    return len(d) > 3 and _is(*d[2], "R", nr=0, err=err) and _is(*d[3], "I", side="C")


@pytest.mark.timeout(90)
@pytest.mark.parametrize("step", sorted(INVALID_I))
@pytest.mark.parametrize("backend", BACKENDS)
def test_7307_invalid_iblocks(tmp_path, request, backend, step):
    """b) an I-block with one of the §7.3.7 errors -> the terminal shall send
    an R-block requesting retransmission (N(R) = 0, the invalid I-block's
    number); c) it shall acknowledge the error-free retransmission."""
    run = _run(tmp_path, request, backend, step, [[A_SELECT]])
    d = _d(run)
    kind = {"parity": None, "rblock": "R", "sresp": "S"}.get(step, "I")
    faulty = d[1][1] == PARITY if step == "parity" else (
        _is("C", d[1][1], kind, side="C") and d[1][1] != d[3][1])
    assert faulty, f"[{backend}/{step}] the fault did not reach the wire: {_show(run)}"
    assert guard_7307(run, INVALID_I[step]), (
        f"[{backend}/{step}] no R-block (N(R)=0, error {INVALID_I[step]}) after the invalid "
        f"I-block: {_show(run)}")
    assert_ok(run)


# --- 7.3.8 R-Block error handling in non-chaining mode -------------------------

INVALID_R = {"nad": R_OTHER, "wrongns": R_OTHER, "sblock": R_OTHER, "len": R_OTHER,
             "edc": R_EDC, "parity": R_EDC}
B6_REASON = (
    "libccidtwin 1.5.5 (proto-t1.c) does not send an R-block for 'PCB with b6=1' "
    "(7.3.8{where}): the literal bytes R(N(R)={nr})|0x40 = '{bad}' are an S-block PCB "
    "and are handled as S({kind}); T1_S_RESYNC reads 'the card is not allowed to send "
    "a resync' -> goto resync. The terminal answers S(RESYNCH request) '00 C0 00 C0', "
    "not an R-block.")


def guard_7308(run):
    d = _d(run)
    return len(d) > 5 and _is(*d[2], "R") and d[3] == ("C", R0) and d[4] == d[0]   # d[2]: the terminal


@pytest.mark.timeout(90)
@pytest.mark.parametrize("variant", sorted(INVALID_R))
@pytest.mark.parametrize("backend", BACKENDS)
def test_7308_invalid_rblocks_non_chaining(tmp_path, request, backend, variant):
    """b) the UICC's 'resend' R-block is invalid -> the terminal shall send an
    R-block requesting retransmission; c) the UICC retransmits its R-block
    error-free -> the terminal shall resend the first I-block."""
    step = "parity" if variant == "parity" else f"rnak-{variant}"
    run = _run(tmp_path, request, backend, f"{step},rblock0", [[A_SELECT]])
    d = _d(run)
    faulty = d[1][1] == PARITY if variant == "parity" else (
        _is("C", d[1][1], "S" if variant == "sblock" else "R", side="C"))
    assert faulty and d[1] != d[3], f"[{backend}/{variant}] the fault did not reach " \
                                    f"the wire: {_show(run)}"
    assert guard_7308(run), f"[{backend}/{variant}] the terminal did not answer the " \
                            f"invalid R-block with an R-block and then resend its " \
                            f"I-block: {_show(run)}"
    assert _err(d[2][1]) == INVALID_R[variant], _show(run)
    assert_ok(run)


@pytest.mark.timeout(90)
@pytest.mark.xfail(strict=True, reason=B6_REASON.format(
    where="", nr=0, bad="00 C0 00 C0", kind="RESYNC request"))
@pytest.mark.parametrize("backend", BACKENDS)
def test_7308_invalid_rblock_b6_set(tmp_path, request, backend):
    """b) 'PCB with b6=1' - the xfail reason carries the wire evidence."""
    run = _run(tmp_path, request, backend, "rnak-b6,rblock0", [[A_SELECT]])
    assert guard_7308(run), f"[{backend}] wire: {_show(run)}"


# --- 7.3.9 R-Block error handling in chaining mode -----------------------------

INVALID_ACK = {"nad": R_OTHER, "sblock": R_OTHER, "len": R_OTHER, "edc": R_EDC}


def guard_7309(run):
    d = _d(run)
    return (len(d) > 5 and _is(*d[2], "R", nr=0) and d[3] == ("C", R1)   # d[2]: the terminal
            and d[4] == ("H", PIECE2))


@pytest.mark.timeout(90)
@pytest.mark.parametrize("variant", sorted(INVALID_ACK))
@pytest.mark.parametrize("backend", BACKENDS)
def test_7309_invalid_rblocks_chaining(tmp_path, request, backend, variant):
    """b) the UICC ACKs the terminal's first chain piece with an invalid
    R-block -> the terminal shall send an R-block; c) the UICC retransmits
    the R-block error-free -> the terminal shall send the rest of the chain."""
    run = _run(tmp_path, request, backend, f"rbad-{variant},rack", [[A_CHAINED]])
    d = _d(run)
    assert _is("C", d[1][1], "S" if variant == "sblock" else "R", side="C") and d[1][1] != R1, (
        f"[{backend}/{variant}] the fault did not reach the wire: {_show(run)}")
    assert guard_7309(run), f"[{backend}/{variant}] wire: {_show(run)}"
    assert _err(d[2][1]) == INVALID_ACK[variant], _show(run)
    assert_ok(run)


@pytest.mark.timeout(90)
@pytest.mark.xfail(strict=True, reason=B6_REASON.format(
    where=" as in 7.3.9", nr=1, bad="00 D0 00 D0", kind="request of reserved shape"))
@pytest.mark.parametrize("backend", BACKENDS)
def test_7309_invalid_rblock_b6_set(tmp_path, request, backend):
    """b) 'PCB with b6=1' on the chain ACK R(1) - the xfail reason carries
    the wire evidence."""
    run = _run(tmp_path, request, backend, "rbad-b6,rack", [[A_CHAINED]])
    assert guard_7309(run), f"[{backend}] wire: {_show(run)}"


@pytest.mark.timeout(90)
@pytest.mark.xfail(strict=True, reason=(
    "FIRMWARE SIDE (both backends: t1.rs and its twin): after the endpoint ACKs a "
    "terminal chain piece, the terminal's R(N(R)=0, EDC error) '00 81 00 81' is "
    "answered by retransmitting the STALE S(IFS response) '00 E1 01 FE 1E' (the "
    "chain-ACK path never updates last_sent), not the chain ACK R(1) '00 90 00 90'. "
    "The terminal takes it for a wrong S-response (R again by rule 7.2), then "
    "resynchronizes; the exchange still ends 9000. ISO 7816-3 11.5.3.3 expects the "
    "UICC's last block, the ACK."))
@pytest.mark.parametrize("backend", BACKENDS)
def test_7309_endpoint_retransmits_its_chain_ack(tmp_path, request, backend):
    run = _run(tmp_path, request, backend, "rbad-edc", [[A_CHAINED]])
    d = _d(run)
    assert _is(*d[2], "R", nr=0, err=R_EDC), _show(run)   # the terminal's R(0, EDC error)
    assert d[3] == ("C", R1), _show(run)
    assert_ok(run)


# --- 7.3.10 Successive errors in both directions --------------------------------

def guard_7310_d1(run):
    d = _d(run)
    return (len(d) > 5 and _is(*d[2], "R", nr=0, err=R_EDC) and d[2] == d[4]   # d[2], d[4]: the terminal
            and _is(*d[5], "I", side="C"))


@pytest.mark.timeout(90)
@pytest.mark.parametrize("backend", BACKENDS)
def test_7310_d1_successive_errors_then_error_free(tmp_path, request, backend):
    """b) invalid I-block -> R-block; c) invalid R-block -> R-block (rule
    7.2: the same one); d-1) the error-free I-block is acknowledged."""
    run = _run(tmp_path, request, backend, "edc,rnak-edc,ok,ok", [[A_SELECT]])
    d = _d(run)
    assert not _lrc_ok(d[1][1]) and not _lrc_ok(d[3][1]) and _is("C", d[3][1], "R", side="C"), (
        _show(run))
    assert guard_7310_d1(run), f"[{backend}] wire: {_show(run)}"
    assert_ok(run)


def guard_7310_d2_recovers(run):
    d = _d(run)
    return len(d) > 6 and _is(*d[2], "R") and _is(*d[4], "R") and d[5] == ("C", R0)   # d[2], d[4]: the terminal


@pytest.mark.timeout(90)
@pytest.mark.parametrize("backend", BACKENDS)
def test_7310_d2_successive_errors_then_valid_rblock_recovers(tmp_path, request, backend):
    """d-2: after the two invalid blocks the UICC sends a valid R-block
    requesting retransmission; the exchange must still terminate with the
    card's SW (the resend itself is asserted by the next, xfailing test)."""
    run = _run(tmp_path, request, backend, "edc,rnak-edc,rblock0,ok", [[A_SELECT]])
    assert guard_7310_d2_recovers(run), f"[{backend}] wire: {_show(run)}"
    assert_ok(run)


@pytest.mark.timeout(90)
@pytest.mark.xfail(strict=True, reason=(
    "libccidtwin 1.5.5 (proto-t1.c) does not 'resend the previous R-Block' after "
    "7.3.10 step d-2-1: the UICC's valid 'resend' R-block '00 80 00 80', following "
    "the terminal's own R(0, EDC error) '00 81 00 81', is taken as a request for the "
    "terminal's I-block - the terminal retransmits its command I-block "
    "'00 00 0D 00 A4 04 00 07 D2 76 00 00 85 01 01 00 8B' instead of the previous "
    "R-block."))
@pytest.mark.parametrize("backend", BACKENDS)
def test_7310_d2_terminal_resends_the_previous_rblock(tmp_path, request, backend):
    run = _run(tmp_path, request, backend, "edc,rnak-edc,rblock0,ok", [[A_SELECT]])
    d = _d(run)
    assert d[5] == ("C", R0), _show(run)
    assert d[6] == d[2], _show(run)
    assert_ok(run)


# --- 7.3.11 Chaining - Abortion --------------------------------------------------

def guard_7311_a(run):
    d = _d(run)
    i = _first(d, lambda who, b: who == "C" and b == ABORT_REQ)
    return i > 0 and d[i + 1] == ("H", ABORT_RSP)


def guard_7311_b(run):
    d = _d(run)
    i = _first(d, lambda who, b: who == "C" and b == ABORT_REQ)
    return i > 0 and d[i + 1] == ("H", ABORT_RSP) and \
        [_nr(b) for who, b in d[i + 2:] if _is(who, b, "R", side="H")] == [0, 1]


@pytest.mark.timeout(90)
@pytest.mark.parametrize("backend", BACKENDS)
def test_7311_a_uicc_aborts_the_terminal_chain(tmp_path, request, backend):
    """a-3) after the terminal's second I-block the UICC sends S(ABORT
    request); the terminal shall send S(ABORT response)."""
    run = _run(tmp_path, request, backend, "ok,abort,rts", [[A_CHAINED]])
    assert guard_7311_a(run), f"[{backend}] no S(ABORT response): {_show(run)}"
    assert_ok(run)


@pytest.mark.timeout(90)
@pytest.mark.parametrize("backend", BACKENDS)
def test_7311_b_uicc_aborts_its_own_chain_and_restarts(tmp_path, request, backend):
    """b-3) the UICC sends S(ABORT request) in place of its second piece;
    the terminal shall send S(ABORT response) and b-5) acknowledge the
    restarted I-blocks with R-blocks carrying the expected N(R)."""
    run = _run(tmp_path, request, backend, "ok,abort,restart", [[A_SELECT]], respond=R_LONG)
    assert guard_7311_b(run), f"[{backend}] wire: {_show(run)}"
    assert_ok(run)


@pytest.mark.timeout(90)
@pytest.mark.xfail(strict=True, reason=(
    "libccidtwin 1.5.5 (proto-t1.c T1_S_ABORT) keeps the chain piece it received "
    "BEFORE the UICC's S(ABORT request): the receive buffer is not reset, so the "
    "restarted chain is appended to it. Wire: I(0,M) 254 bytes, R(1), '00 C2 00 C2', "
    "'00 E2 00 E2', restart I(1,M) / R(0) / I(0,M) / R(1) / I(1): pcscd returns 762 "
    "data bytes for a 508-byte card answer (the stale 254-byte prefix first)."))
@pytest.mark.parametrize("backend", BACKENDS)
def test_7311_b_terminal_discards_the_pre_abort_data(tmp_path, request, backend):
    run = _run(tmp_path, request, backend, "ok,abort,restart", [[A_SELECT]], respond=R_LONG)
    assert guard_7311_b(run), _show(run)
    assert_ok(run, n=508)


# --- 7.3.12 Block repetition and resynchronization ------------------------------

def _r_blocks_before_resync(run):
    d = _d(run)
    i = _first(d, lambda who, b: who == "H" and b == RESYNC_REQ)
    return [b for who, b in d[:i] if _is(who, b, "R", side="H")]


def guard_7312_c1(run):
    pre = _r_blocks_before_resync(run)
    return len(pre) >= 2 and len(set(pre)) == 1 and _err(pre[0]) == R_EDC and _nr(pre[0]) == 0


@pytest.mark.timeout(90)
@pytest.mark.parametrize("backend", BACKENDS)
def test_7312_c1_block_repetition_then_resync(tmp_path, request, backend):
    """b) an erroneous block -> an R-block; c) two more erroneous blocks ->
    the same R-block again, then S(RESYNCH request); c-1-1) after the
    S(RESYNCH response) the next command completes without error."""
    run = _run(tmp_path, request, backend, "edc*3", [[A_SELECT]])
    d = _d(run)
    assert len(d) > 7 and d[1][1] == d[3][1] == d[5][1] and not _lrc_ok(d[1][1]), (
        f"[{backend}] the three erroneous blocks did not reach the wire: {_show(run)}")
    assert guard_7312_c1(run), f"[{backend}] wire: {_show(run)}"
    assert d[6] == ("H", RESYNC_REQ) and d[7] == ("C", RESYNC_RSP), _show(run)
    assert_ok(run)


@pytest.mark.timeout(90)
@pytest.mark.xfail(strict=True, reason=(
    "libccidtwin 1.5.5 (proto-t1.c t1_transceive) resynchronizes one erroneous block "
    "early: with three erroneous blocks it sends R(0, EDC error) '00 81 00 81' TWICE "
    "(after the 1st, and again after the 2nd by rule 7.2) and answers the 3rd directly "
    "with S(RESYNCH request) '00 C0 00 C0'. The acceptance criterion asks for the same "
    "R-block 'two more times' (three in all) before the S(RESYNCH request)."))
@pytest.mark.parametrize("backend", BACKENDS)
def test_7312_c1_r_block_repeated_twice_more(tmp_path, request, backend):
    run = _run(tmp_path, request, backend, "edc*3", [[A_SELECT]])
    pre = _r_blocks_before_resync(run)
    assert len(set(pre)) == 1 and len(pre) == 3, _show(run)


LEN_OR_OTHER = pytest.mark.xfail(strict=True, reason=(
    "libccidtwin 1.5.5 (proto-t1.c) accepts ANY S-response while in RESYNCH state "
    "(T1_S_IS_RESPONSE && state == RESYNCH -> rule 6.2, no LEN or type check): the "
    "S(RESYNCH response) with a LEN error '00 E0 01 00 E1', or replaced by S(IFS "
    "response) '00 E1 01 FE 1E', is taken as the answer and the terminal proceeds "
    "with I(0) '00 00 0D 00 A4 04 00 07 ...' instead of resending S(RESYNCH request) "
    "'00 C0 00 C0'. (The spec's 'LEN error (!= 01)' is itself odd - an S(RESYNCH "
    "response) has LEN 00; read here as a LEN different from 00.)"))

BAD_RESYNC_RSP = [  # c-2-1 errors in the S(RESYNCH response)
    pytest.param("nad", id="nad"), pytest.param("req", id="req"),
    pytest.param("edc", id="edc"), pytest.param("len", id="len", marks=LEN_OR_OTHER),
    pytest.param("other", id="other", marks=LEN_OR_OTHER)]


@pytest.mark.timeout(90)
@pytest.mark.parametrize("variant", BAD_RESYNC_RSP)
@pytest.mark.parametrize("backend", BACKENDS)
def test_7312_c2_invalid_resync_response(tmp_path, request, backend, variant):
    """c-2-1) an erroneous S(RESYNCH response) -> the terminal shall resend
    S(RESYNCH request); c-2-2) after the error-free one the next command
    completes without error."""
    run = _run(tmp_path, request, backend, f"edc*3,resync-{variant}", [[A_SELECT]])
    d = _d(run)
    assert len(d) > 7 and d[6] == ("H", RESYNC_REQ) and d[7] != ("C", RESYNC_RSP), (
        f"[{backend}/{variant}] the fault did not reach the wire: {_show(run)}")
    assert _count(d, RESYNC_REQ) == 2, (
        f"[{backend}/{variant}] S(RESYNCH request) not resent after the S(RESYNCH "
        f"response) variant '{variant}': {_show(run)}")
    assert_ok(run)


# --- 7.3.13 UICC is unresponsive -------------------------------------------------

UNRESPONSIVE = {  # where -> (script, what pcscd reports for the first session)
    "a_start_of_protocol": ("mute-start", "connect"),
    "b_during_protocol": ("silent-session", "tx")}


def _clean_giveup(run, failed_ev):
    """The UICC's silence is on the record and the client got a clean error
    (no hang) in its first session."""
    d = _d(run)
    if _first(d, lambda who, b: who == "C" and b is None) < 0:
        return False
    failed = [e for e in run["events"] if e["ev"] == failed_ev and e["session"] == 0]
    return bool(failed) and not failed[0]["ok"] and failed[0]["secs"] < 30


@pytest.mark.timeout(120)
@pytest.mark.parametrize("where", sorted(UNRESPONSIVE))
@pytest.mark.parametrize("backend", BACKENDS)
def test_7313_unresponsive_uicc_gives_up_cleanly_and_recovers(tmp_path, request, backend, where):
    """The terminal must not hang; after the give-up a new card session
    (IccPowerOn) serves again."""
    step, failed_ev = UNRESPONSIVE[where]
    run = _run(tmp_path, request, backend, step, TWO_SESSIONS)
    assert _clean_giveup(run, failed_ev), (
        f"[{backend}/{where}] no clean error after the silence: {run['events'][:3]} "
        f"wire: {_show(run)}")
    if failed_ev == "tx":       # b): the client's disconnect + connect is an IccPowerOn
        assert_ok(run, session=1)


NO_REPEAT = pytest.mark.xfail(strict=True, reason=(
    "libccidtwin 1.5.5 never retries an unanswered block: a serial read timeout in "
    "t1_xcv (CCID_Receive != IFD_SUCCESS, ~4 s at the lane's BWT) returns -1 and "
    "t1_transceive goes 'fatal: transmit/receive failed' -> state DEAD. Wire for a): "
    "S(IFS request) '00 C1 01 FE 3E' once, then silence - not 'repeated two more "
    "times'; for b): the command I(0) '00 00 0D 00 A4 ...' once, then silence - no "
    "'R-Block with N(R)=0', no S(RESYNCH request), and after the give-up the next "
    "connect repeats the S(IFS request) with no IccPowerOn in between (no reset or "
    "deactivation). pcscd then reports the failure "
    "(connect: 'Card is unresponsive' 0x80100066; transmit: 'Transaction failed'), "
    "which is only the LAST of the three levels the spec allows."))


@NO_REPEAT
@pytest.mark.timeout(120)
@pytest.mark.parametrize("backend", BACKENDS)
def test_7313_a_terminal_repeats_its_s_block(tmp_path, request, backend):
    """a-1/a-2: 'Repeat the S-Block ... two more times'."""
    run = _run(tmp_path, request, backend, "mute-start", TWO_SESSIONS)
    assert run["dialogue"][:3] == [("H", IFSD)] * 3, _show(run)


@NO_REPEAT
@pytest.mark.timeout(120)
@pytest.mark.parametrize("backend", BACKENDS)
def test_7313_b_terminal_sends_r_blocks_then_resync(tmp_path, request, backend):
    """b-2/b-3: 'send an R-Block with N(R)=sequence number of previous
    I-Block', the same two more times, then S(RESYNCH request)."""
    run = _run(tmp_path, request, backend, "silent-session", TWO_SESSIONS)
    d = _d(run)
    assert d[1][1] is None and _is(*d[2], "R", nr=0), _show(run)   # d[2]: the terminal


@NO_REPEAT
@pytest.mark.timeout(120)
@pytest.mark.parametrize("backend", BACKENDS)
def test_7313_a_terminal_resets_or_deactivates_the_uicc(tmp_path, request, backend):
    """a-2): '... then reset or deactivate the UICC' - after the give-up a new
    card session must work. pcscd's next connect repeats the S(IFS request)
    with no IccPowerOn in between (wire: '00 C1 01 FE 3E' / silence /
    '00 C1 01 FE 3E' / silence), so the UICC is never reset."""
    run = _run(tmp_path, request, backend, "mute-start", TWO_SESSIONS)
    assert_ok(run, session=1)


# --- non-vacuity: every guard must FAIL once its injection is removed -----------

def _neutralise(script, structural):
    """Replace every step that is not needed to keep the dialogue's shape
    with `ok` - the injection removed, the scenario skeleton kept."""
    return ",".join(s if s in structural else "ok" for s in script.split(","))


def _guard_7307_edc(run):
    return guard_7307(run, R_EDC)


MUTATIONS = [  # (id, script, sessions, structural steps, guard)
    ("7303-granted", "wtx", [[A_SELECT]], (), guard_7303_granted),
    ("7303-error", "wtx-nad,wtx", [[A_SELECT]], ("wtx",), guard_7303_error),
    ("7306-pieces", "rblock0,ok,ok", [[A_CHAINED]], (), guard_7306_pieces),
    ("7306-last", "rblock0,ok,rblock0,ok", [[A_CHAINED]], (), guard_7306_last),
    ("7307-edc", "edc", [[A_SELECT]], (), _guard_7307_edc),
    ("7307-parity", "parity", [[A_SELECT]], (), _guard_7307_edc),
    ("7308-nad", "rnak-nad,rblock0", [[A_SELECT]], ("rblock0",), guard_7308),
    ("7309-edc", "rbad-edc,rack", [[A_CHAINED]], ("rack",), guard_7309),
    ("7310-d1", "edc,rnak-edc,ok,ok", [[A_SELECT]], ("ok",), guard_7310_d1),
    ("7310-d2", "edc,rnak-edc,rblock0,ok", [[A_SELECT]], ("ok",), guard_7310_d2_recovers),
    ("7311-a", "ok,abort,rts", [[A_CHAINED]], ("ok", "rts"), guard_7311_a),
    ("7312-c1", "edc*3", [[A_SELECT]], (), guard_7312_c1),
    ("7312-c2", "edc*3,resync-nad", [[A_SELECT]], (), lambda r: _count(_d(r), RESYNC_REQ) == 2),
    ("7313-b", "silent-session", TWO_SESSIONS, (), lambda r: _clean_giveup(r, "tx")),
]
REPRESENTATIVE = "7307-edc"


@pytest.mark.timeout(90)
@pytest.mark.parametrize("backend", BACKENDS)
def test_guards_fail_without_the_injection(tmp_path, request, backend):
    """The permanent self-test: with the fault removed the guard is FALSE
    (a guard that holds without its injection tests nothing). The whole table
    runs with T1_ETSI_MUTATION_ALL=1."""
    rows = MUTATIONS if os.environ.get("T1_ETSI_MUTATION_ALL") else [
        m for m in MUTATIONS if m[0] == REPRESENTATIVE]
    for mid, script, sessions, structural, guard in rows:
        run = _run(tmp_path, request, backend, _neutralise(script, structural), sessions)
        assert not guard(run), (
            f"[{backend}] guard {mid} still holds without its injection: {_show(run, 300)}")
