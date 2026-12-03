"""The firmware's real T=1 endpoint, driven over stdio.

``gempc_sim.py --t1 rust`` uses :class:`RustEndpoint` in place of the
Python twin (``gempc_t1_sim.T1Endpoint``), so the pcscd lane exercises
``crates/ccid-service/src/t1.rs`` itself. The twin agreed with the
firmware while both were wrong (#628, #631); a port can only be as right
as its source, so the lane now talks to the source.

The server is the ``t1_endpoint_stdio`` example; build it with
``cargo build -p ccid-service --example t1_endpoint_stdio
--target x86_64-unknown-linux-gnu`` or let :func:`resolve` do it.
``T1_ENDPOINT_STDIO`` names a ready-built binary (CI sets it; when it is
set and the file is missing that is an error, never a silent skip).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
EXAMPLE = "t1_endpoint_stdio"
TARGET = "x86_64-unknown-linux-gnu"


class RustEndpointUnavailable(RuntimeError):
    """The real endpoint binary cannot be found or built."""


def build(release: bool = False) -> str:
    cargo = shutil.which("cargo")
    if not cargo:
        raise RustEndpointUnavailable("cargo not found")
    profile = "release" if release else "debug"
    cmd = [cargo, "build", "-q", "-p", "ccid-service", "--example", EXAMPLE,
           "--target", TARGET] + (["--release"] if release else [])
    subprocess.run(cmd, cwd=REPO, check=True)
    meta = subprocess.run([cargo, "metadata", "--format-version", "1", "--no-deps"],
                          cwd=REPO, check=True, capture_output=True, text=True).stdout
    target_dir = json.loads(meta)["target_directory"]
    return str(Path(target_dir) / TARGET / profile / "examples" / EXAMPLE)


def resolve(path: str | None = None) -> str:
    p = path or os.environ.get("T1_ENDPOINT_STDIO")
    if p:
        if not Path(p).is_file():
            raise RustEndpointUnavailable(
                f"{p} does not exist; build it with: cargo build -p ccid-service "
                f"--example {EXAMPLE} --target {TARGET}")
        return p
    return build()


class RustEndpoint:
    """Same surface as the twin as ``gempc_sim`` uses it: ``feed``,
    ``card_response``, ``set_host_timing`` (+ ``reset``/``counters``)."""

    def __init__(self, path: str | None = None):
        self.path = resolve(path)
        self.proc = subprocess.Popen([self.path], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, text=True, bufsize=1)

    def _cmd(self, line: str) -> str:
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()
        r = self.proc.stdout.readline()
        if not r:
            raise RustEndpointUnavailable(f"the endpoint exited on {line[:40]!r}")
        r = r.rstrip("\n")
        if r.startswith("E "):
            raise ValueError(r[2:])
        return r

    def feed(self, data: bytes) -> tuple[str, bytes]:
        r = self._cmd(f"F {data.hex()}")
        return ("imm" if r[0] == "I" else "apdu"), bytes.fromhex(r[2:])

    def card_response(self, rsp: bytes, took_ms: int = 0) -> bytes:
        r = self._cmd(f"R {int(took_ms)} {rsp.hex()}")
        assert r[0] == "B", r
        return bytes.fromhex(r[2:])

    def set_host_timing(self, bwi: int, ifsc: int) -> None:
        self._cmd(f"T {int(bwi)} {int(ifsc)}")

    def reset(self) -> None:
        self._cmd("X")

    def counters(self) -> tuple[int, int]:
        _, ns, host_ns = self._cmd("Q").split()
        return int(ns), int(host_ns)

    def close(self) -> None:
        try:
            self.proc.stdin.close()
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()
