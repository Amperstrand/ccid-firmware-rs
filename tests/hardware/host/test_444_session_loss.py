#!/usr/bin/env python3
"""#444 reproduced with zero hardware: the reader recovers, the host does not.

#444: "m5stick reader goes deaf after ~7 sustained payment cycles; only
`systemctl restart pcscd` restores it." The #513 fix (merged) makes the
firmware demote the slot to PresentInactive, disarm T=1 and emit a
RDR_to_PC_NotifySlotChange when the RF session dies while the card stays
coupled — "so the host reconnects through the standard power-on path".

This module models that firmware behaviour on the GemPC simulator and
asks real pcscd + libccidtwin to recover. Result on pcscd 2.0.3 /
libccid 1.5.5:

  * the reader IS recoverable: a real IccPowerOn restores the session
    and the card answers again (test_reader_revives_on_power_on);
  * the host NEVER issues that PowerOn. After the slot change pcscd
    marks the card removed, and every route back fails:
      LEAVE_CARD / UNPOWER_CARD reconnect -> transmit ICC_MUTE
      RESET reconnect                     -> 0x8010000F (bad ATR after
                                             reset — the #551 class)
      a brand-new connection              -> Transaction failed
    Only restarting pcscd clears it — the #444 fingerprint.

So the fix's premise is half right: the host does notice the change
event, but noticing is not recovering.

A SECOND model was then tried as a candidate firmware fix: on death,
report the card ABSENT until a status poll has seen it, then present
again — a clean removal + reinsertion (the 'absent-then-present' mode).
Result:

  * the reader is fully revived AND the host takes the whole power-on
    path: IccPowerOn -> ATR -> SetParameters -> PPS all succeed
    (test_clean_reinsertion_revives_the_reader);
  * the host STILL does not restore service to the application
    (test_clean_reinsertion_still_does_not_restore_service).

So "pcscd never re-powers the card" is true of the firmware's demote
model but NOT of a clean reinsertion — and it does not matter: service
is not restored either way. Whatever keeps #444 alive on the host is
downstream of everything the firmware controls.

WHAT THIS DOES NOT SHOW: that the bench m5stick behaves exactly like
this model. It shows what the HOST does when a reader behaves the way
the firmware's source says it does. The bench check that would confirm
or refute: when the reader goes deaf, read the pcscd journal for the
"Card was removed" transition and whether any IccPowerOn follows.

Two earlier versions of this model were wrong and are recorded so they
are not reintroduced: the session died one exchange early (protocol
ACK blocks were counted as card exchanges), and no slot-change
notification was emitted at all (the firmware sends a bare `50 03`
ahead of the response to the next command). Both produced the same
headline failure for the wrong reasons.
"""
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import lane_pcscd  # noqa: E402

pytest.importorskip("smartcard")
if not lane_pcscd.pcscd_available():
    pytest.skip("pcscd / libccidtwin not installed", allow_module_level=True)

sys.path.insert(0, str(HERE.parent / "nfc"))  # the battery's frame helpers
from conformance_battery import (  # noqa: E402
    MSG_GET_SLOT_STATUS, MSG_ICC_POWER_ON, MSG_XFR_BLOCK, parse_frames,
)
from gempc_sim import DEFAULT_ATR, GemPcSim  # noqa: E402

SELECT = bytes.fromhex("00A4040007D276000085010100")

# Modes are pyscard's SCardReconnect disposition values.
MODES = {0: "LEAVE_CARD", 1: "RESET", 2: "UNPOWER_CARD"}

CLIENT = r"""
import time
from smartcard.System import readers
from smartcard.Exceptions import (CardConnectionException, NoCardException)
SEL = list(bytes.fromhex("00A4040007D276000085010100"))
def tx(c, tag):
    try:
        c.transmit(SEL); return f"{tag}=OK"
    except (CardConnectionException, NoCardException) as e:
        return f"{tag}=FAIL:{type(e).__name__}"
r = readers()[0]
c = r.createConnection(); c.connect()
out = [tx(c, "e1"), tx(c, "e2")]          # the session dies AFTER e2
time.sleep(1.0)                            # let pcscd's thread see the change
out.append(tx(c, "e3"))
try:
    c.reconnect(MODE, c.getProtocol()); out.append("reconnect=OK")
except (CardConnectionException, NoCardException) as e:
    out.append(f"reconnect=FAIL:{type(e).__name__}")
out.append(tx(c, "tx-after-reconnect"))
c.disconnect()
try:
    c2 = r.createConnection(); c2.connect()
    out.append(tx(c2, "tx-after-FRESH-connect")); c2.disconnect()
except (CardConnectionException, NoCardException) as e:
    out.append(f"fresh-connect=FAIL:{type(e).__name__}")
print("|".join(out))
"""


def _fresh_connect_failed(result):
    """A brand-new connection must not restore service. The client reports
    that either as the fresh transmit failing OR the fresh connect itself
    failing — both mean the same thing here."""
    return any(v.startswith("FAIL") for k, v in result.items()
               if "FRESH" in k or "fresh" in k)


def _run(mode, *extra_sim_args, capture=None):
    args = ["--respond", "9000", "--session-dies-after", "2", *extra_sim_args]
    if capture:
        args += ["--capture", str(capture)]
    with lane_pcscd.LanePcscd(Path("/tmp/opencode/c444"), *args) as lane:
        r = subprocess.run(
            [sys.executable, "-c", f"MODE = {mode}\n" + CLIENT],
            env=lane.env(), capture_output=True, text=True, timeout=90)
    assert r.returncode == 0, r.stderr[-400:]
    return dict(item.split("=", 1) for item in r.stdout.strip().split("|"))


def test_reader_revives_on_power_on():
    """The READER side of #513 works as documented: after the session
    dies it reports present+inactive, and a real IccPowerOn restores it."""
    sim = GemPcSim(DEFAULT_ATR, {SELECT: bytes.fromhex("9000")}, None)
    sim.die_after = 1

    class Reply:
        """Named view of parse_frames' (type, seq, bStatus, bError, payload)."""
        def __init__(self, wire):
            self.type, _, self.status, self.error, self.data = parse_frames(wire)[0]

    def reply(wire):
        return Reply(wire)

    sim.on_frame(MSG_ICC_POWER_ON, 1, b"")
    sim.on_frame(MSG_XFR_BLOCK, 2, SELECT)              # answer goes out, then:
    assert sim.session_dead
    assert sim.notify_pending, "no slot-change notification was armed"
    assert reply(sim.on_frame(MSG_GET_SLOT_STATUS, 3, b"")).status == 1   # present+INACTIVE
    dead = reply(sim.on_frame(MSG_XFR_BLOCK, 4, SELECT))
    assert dead.type == 0x81 and dead.error == 0xFE                       # SlotStatus, ICC_MUTE
    assert reply(sim.on_frame(MSG_ICC_POWER_ON, 5, b"")).status == 0      # active again
    ok = reply(sim.on_frame(MSG_XFR_BLOCK, 6, SELECT))
    assert ok.type == 0x80 and ok.data.endswith(bytes.fromhex("9000"))    # card answers


@pytest.mark.timeout(120)
def test_host_does_not_recover_after_session_loss():
    """The HOST side: pcscd never takes the recovery path."""
    result = _run(0)  # LEAVE_CARD
    assert result["e1"] == "OK" and result["e2"] == "OK", result
    assert result["e3"].startswith("FAIL"), result          # host saw the change
    assert result["reconnect"] == "OK", result              # reconnect is accepted...
    assert result["tx-after-reconnect"].startswith("FAIL"), result  # ...but useless
    assert _fresh_connect_failed(result), result
    # Everything AFTER the session died must have failed. (e1/e2 are OK by
    # design — they are the exchanges before the death — so "no OK anywhere"
    # would contradict the first assertion; an earlier version did exactly
    # that and failed on a correct result.)
    assert all(v.startswith("FAIL") for k, v in result.items()
               if k.startswith("e3") or "after" in k or "fresh" in k), result


@pytest.mark.timeout(120)
@pytest.mark.parametrize("mode", sorted(MODES))
def test_no_reconnect_mode_recovers(mode):
    """None of pcscd's three reconnect dispositions restores service."""
    result = _run(mode)
    assert result["e2"] == "OK", (MODES[mode], result)
    assert result["tx-after-reconnect"].startswith("FAIL"), (MODES[mode], result)
    assert _fresh_connect_failed(result), (MODES[mode], result)


def _wire(capture):
    import json
    return [json.loads(l) for l in Path(capture).read_text().splitlines() if l.strip()]


def _msg(event):
    b = bytes.fromhex(event["data"])
    return b[2], b[9]            # (CCID message type, bStatus)


@pytest.mark.timeout(120)
def test_clean_reinsertion_revives_the_reader(tmp_path):
    """The 'absent-then-present' model: a real removal + reinsertion.
    The reader comes back AND the host completes the full power-on
    path. (An earlier version ended the flap on the first command, which
    was a transmit — pcscd never observed the removal, and the result
    was inconclusive. The flap now lasts until a STATUS POLL sees it.)"""
    cap = tmp_path / "wire.jsonl"
    _run(0, "--on-death", "absent-then-present", capture=cap)
    wire = [e for e in _wire(cap) if e.get("event") in ("rx", "tx")]
    absent_at = next(i for i, e in enumerate(wire)
                     if e["event"] == "tx" and (_msg(e)[1] & 3) == 2)
    assert any(e["event"] == "rx" and _msg(e)[0] == 0x65 for e in wire[:absent_at]), \
        "no status poll preceded the ABSENT answer"
    after = wire[absent_at + 1:]
    # host re-powered the card ...
    power = [i for i, e in enumerate(after) if e["event"] == "rx" and _msg(e)[0] == 0x62]
    assert power, "host never sent IccPowerOn after the card returned"
    # ... the reader answered with a live ATR and 'active' ...
    first = power[0]
    reply = after[first + 1]
    assert reply["event"] == "tx" and _msg(reply)[0] == 0x80
    assert (_msg(reply)[1] & 3) == 0                      # active
    assert bytes.fromhex(reply["data"])[12:].startswith(bytes.fromhex("3b858131fe45"))
    # ... and negotiation proceeded (SetParameters answered 0x82). Look
    # over the whole remainder of the capture: pcscd may issue more than
    # one IccPowerOn (it sends two here before SetParameters), so a short
    # window after the first one can end before the reply. (A 6-frame
    # window did exactly that and failed on a correct result.)
    assert any(e["event"] == "tx" and _msg(e)[0] == 0x82 for e in after), \
        "no SetParameters reply after re-power"
    # The reader's answer to the LAST re-power is the live one.
    last = power[-1]
    final_reply = after[last + 1]
    assert _msg(final_reply)[0] == 0x80 and (_msg(final_reply)[1] & 3) == 0


@pytest.mark.timeout(120)
def test_clean_reinsertion_still_does_not_restore_service():
    """... and yet the application still cannot talk to the card."""
    result = _run(0, "--on-death", "absent-then-present")
    assert result["e2"] == "OK", result
    assert result["tx-after-reconnect"].startswith("FAIL"), result
    assert _fresh_connect_failed(result), result
