# Oracle captures — the #540 wire-diff known-good side

`sim-baseline.jsonl`: the canonical probe sequence (lifecycle frames +
SELECT ISD + GET DATA CPLC — the zero-risk set) through `gempc_sim
--self-marked`, captured 2026-11-29. Regenerate anytime:

    (python3 ../host/gempc_sim.py --self-marked &)  # print pty
    python3 oracle_session.py --port <pty> --capture oracle-captures/sim-baseline.jsonl

Device side (bench, m5stick returned):

    python3 oracle_session.py --port /dev/serial/by-id/<m5stick> \
        --capture device.jsonl
    python3 wire_diff.py oracle-captures/sim-baseline.jsonl device.jsonl

The diff is timing-agnostic, per-exchange, names the first divergent
frame. The card answers differ by DESIGN when the device carries the
real card (non-synthetic CPLC/FCI) — for #540 the FRAMING and the
lifecycle/status semantics are the comparison surface; use
--self-marked on the sim and expect content differences in CPLC/FCI
payloads only (wire_diff reports them as divergent frames — read the
frame indices, not just the verdict).
