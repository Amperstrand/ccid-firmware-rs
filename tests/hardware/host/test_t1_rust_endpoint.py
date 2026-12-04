"""The firmware's real T=1 endpoint (``crates/ccid-service/src/t1.rs``)
through the ``t1_endpoint_stdio`` example — the same facts the lane
relies on when ``gempc_sim.py --t1 rust`` puts this code on the wire
instead of the Python twin.

Every test here pins something the twin got wrong or could not express
(#628 chain numbering, #631 the WTX grant and ABORT), now against the
source itself rather than a port of it.
"""
from __future__ import annotations

import os
import subprocess

import pytest

if "pytest" in __import__("sys").modules:
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import t1_rust  # noqa: E402

    IFS, ABORT, WTX = 0xC1, 0xC2, 0xC3

    def _lrc(data: bytes) -> int:
        x = 0
        for b in data:
            x ^= b
        return x

    def block(pcb: int, inf: bytes = b"") -> bytes:
        head = bytes([0x00, pcb, len(inf)]) + inf
        return head + bytes([_lrc(head)])

    def i_pcb(ns: int, more: bool, nr: int) -> int:
        return (ns << 6) | (int(more) << 5) | (nr << 4)

    def r_pcb(nr: int, err: int = 0) -> int:
        return 0x80 | (nr << 4) | err

    def s_pcb(kind: int, response: bool) -> int:
        return kind | (int(response) << 5)

    @pytest.fixture(scope="module")
    def ep_path():
        try:
            return t1_rust.resolve()
        except (t1_rust.RustEndpointUnavailable, subprocess.CalledProcessError) as e:
            # An explicitly configured path that does not exist, or a tier
            # that requires the real endpoint: FAIL. Only "nothing configured
            # and cannot build" may skip.
            if os.environ.get("T1_ENDPOINT_STDIO") or os.environ.get("T1_RUST_REQUIRED"):
                pytest.fail(f"the real T=1 endpoint is required here: {e}")
            pytest.skip(f"real T=1 endpoint not buildable: {e}")

    @pytest.fixture
    def ep(ep_path):
        e = t1_rust.RustEndpoint(ep_path)
        yield e
        e.close()

    def test_chained_host_apdu_assembles_with_alternating_ns(ep):
        # #628: every piece acknowledged with R(!N(S)); nothing dropped.
        p1, p2, p3 = b"\xaa" * 32, b"\xbb" * 8, b"\xcc" * 3
        assert ep.feed(block(i_pcb(0, True, 0), p1)) == ("imm", block(r_pcb(1)))
        assert ep.feed(block(i_pcb(1, True, 0), p2)) == ("imm", block(r_pcb(0)))
        assert ep.feed(block(i_pcb(0, False, 0), p3)) == ("apdu", p1 + p2 + p3)
        assert ep.counters() == (0, 1)

    def test_our_chain_alternates_ns_per_block(ep):
        # The other direction of #628: card -> host.
        assert ep.feed(block(i_pcb(0, False, 0), b"\x00"))[0] == "apdu"
        # the host raises our send size first (libccid always opens with this)
        assert ep.feed(block(s_pcb(IFS, False), b"\xfe")) == ("imm", block(s_pcb(IFS, True), b"\xfe"))
        first = ep.card_response(b"\xab" * 300)
        assert first[1] == i_pcb(0, True, 1) and first[2] == 254
        second = ep.feed(block(r_pcb(1)))[1]
        assert second[1] == i_pcb(1, False, 1) and second[2] == 46

    def test_wtx_grant_with_empty_card_answer_sends_the_iblock(ep):
        # #631: Rule 3 — an I-block follows the grant, never R(NAK, EDC).
        assert ep.feed(block(i_pcb(0, False, 0), b"\x00"))[0] == "apdu"
        assert ep.card_response(b"", 1500)[1] == s_pcb(WTX, False)
        assert ep.feed(block(s_pcb(WTX, True), b"\x02")) == ("imm", block(i_pcb(0, False, 1)))
        assert ep.counters() == (1, 1)

    def test_chain_ack_is_retransmitted_on_r_block(ep):
        # ISO 7816-3 Rule 7.4.2 (#641): a terminal R-block after a chain ACK
        # asks for the ACK again — not the previous S-response.
        assert ep.feed(block(i_pcb(0, True, 0), b"\xaa" * 32)) == ("imm", block(r_pcb(1)))
        for err in (0, 1):
            assert ep.feed(block(r_pcb(0, err))) == ("imm", block(r_pcb(1))), (
                f"R(err={err}) must get the ACK again")
        assert ep.feed(block(i_pcb(1, False, 0), b"\xbb" * 8)) == ("apdu", b"\xaa" * 32 + b"\xbb" * 8)

    def test_abort_during_pending_wtx_drops_the_staged_answer(ep):
        # #631: a late WTX grant must not deliver the aborted answer.
        assert ep.feed(block(i_pcb(0, False, 0), b"\x00"))[0] == "apdu"
        assert ep.card_response(b"\x90\x00", 1500)[1] == s_pcb(WTX, False)
        assert ep.feed(block(s_pcb(ABORT, False))) == ("imm", block(s_pcb(ABORT, True)))
        assert ep.feed(block(s_pcb(WTX, True), b"\x02")) == ("imm", block(s_pcb(ABORT, True)))

    def test_setparameters_timing_bounds_host_pieces(ep):
        piece = b"\x5a" * 64
        assert ep.feed(block(i_pcb(0, True, 0), piece)) == ("imm", block(r_pcb(0, 1)))
        ep.set_host_timing(4, 254)
        assert ep.feed(block(i_pcb(0, True, 0), piece)) == ("imm", block(r_pcb(1)))

    def test_reset_clears_the_sequence(ep):
        ep.feed(block(i_pcb(0, False, 0), b"\x00"))
        assert ep.counters() == (0, 1)
        ep.reset()
        assert ep.counters() == (0, 0)

    def test_bad_lines_are_reported_not_swallowed(ep):
        with pytest.raises(ValueError):
            ep._cmd("F zz")
        assert ep.feed(block(i_pcb(0, False, 0), b"\x00"))[0] == "apdu"
