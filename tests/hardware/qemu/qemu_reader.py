#!/usr/bin/env python3
"""qemu_reader.py - the REAL esp32-ccid m5stick firmware as the "reader" of a
pcscd lane. It boots unaided in Espressif's QEMU (`esp32` machine); its
UART0 is a pty. A stand-in for tests/hardware/host/gempc_sim.py, started
through `lane_pcscd.LanePcscd(..., reader=[argv])`.

stdout contract: the FIRST line is the pty path (/dev/pts/N) = the
reader.conf DEVICENAME. It is printed only once the firmware ANSWERS
(readiness below); the process then lives until it is SIGTERMed - forwarded
to QEMU - and exits when QEMU exits. Nothing else is ever written to stdout;
a failure leaves stdout empty and puts its one-line reason on stderr (which
the lane merges into stdout, so it becomes the line the lane reads).

READINESS, not a sleep. The boot time of the emulated firmware follows the host
load (first answer at 1.5-1.6 s on a quiet bench host, 2026-12-03; nothing is
known about a loaded one except that it is slower). A fixed delay lets pcscd
open the port on a firmware that is still booting. So the wrapper holds the
slave in raw mode and sends
PC_to_RDR_GetSlotStatus (a pure status read) until an LRC-valid
RDR_to_PC_SlotStatus answers, then waits for the wire to fall silent and
releases the port.

PTY PATH. QEMU prints "char device redirected to /dev/pts/N", but that
stream is block-buffered when redirected: the line only surfaces at QEMU
exit (measured 2026-12-03). The path is therefore discovered live - the
/dev/pts diff cross-checked against the tty-index of QEMU's own fds
(/proc/<pid>/fdinfo) - and QEMU's line is compared against it at exit.
No agreement, no fallback: the wrapper fails.

SAFETY (shared bench). QEMU runs headless with -snapshot (the image is never
written) and -monitor none. Only the QEMU this process started is ever
signalled, through its Popen handle - never a name pattern: other QEMUs
belong to other lanes. pcscd is not this script's business. If the process
that started the wrapper goes away, QEMU is stopped too (no orphan).

usage: qemu_reader.py IMAGE [--ready-timeout 90] [--pidfile PATH] [--log PATH]
env:   QEMU_XTENSA - the qemu-system-xtensa binary
exit:  QEMU's exit code (143 = it was SIGTERMed); 2 = prerequisite, pty or
       readiness failure; 3 = QEMU's own pty line disagrees with the one found
"""
from __future__ import annotations

import argparse
import os
import re
import select
import signal
import struct
import subprocess
import sys
import termios
import threading
import time
from dataclasses import dataclass
from pathlib import Path

DEFAULT_QEMU = ("~/.espressif/tools/qemu-xtensa/esp_develop_9.2.2_20260417/qemu/bin/"
                "qemu-system-xtensa")
MACHINE = "esp32"
IMAGE_SIZE = 4 * 1024 * 1024

# GemPC Twin serial framing, reference-locked in
# crates/ccid-transport-serial/src/lib.rs:15-17 and
# tests/hardware/nfc/conformance_battery.py (frame/lrc):
#   [SYNC 0x03][CTRL 0x06][10-byte CCID header][payload][LRC = XOR of all before]
SYNC, CTRL = 0x03, 0x06
# CCID Rev 1.1 section 6.1 message types (DWG_Smart-Card_CCID_ReV110).
PC_TO_RDR_GET_SLOT_STATUS = 0x65
RDR_TO_PC_SLOTSTATUS = 0x81

PTY_TIMEOUT = 10.0       # QEMU allocates the pty within ~0.1 s
READY_TIMEOUT = 90.0     # 1.6 s quiet host, ~9 s loaded: ample margin
PROBE_PERIOD = 0.5
SETTLE = 0.5             # silence required after the first answer
EVIDENCE_BYTES = 600
EXIT_STOPPED = 143       # 128 + SIGTERM: QEMU was terminated through us

REDIRECTED = re.compile(rb"char device redirected to (/dev/pts/\d+)")


class ReaderError(Exception):
    """A prerequisite failed, or the firmware/QEMU did not behave."""


class Stopped(Exception):
    """A signal reached the wrapper while QEMU was still starting."""


# ------------------------------------------------------------- pure parts
def qemu_binary(env: dict | None = None) -> str:
    env = os.environ if env is None else env
    return os.path.expanduser(env.get("QEMU_XTENSA") or DEFAULT_QEMU)


def qemu_argv(exe: str, image: str) -> list[str]:
    """Headless, snapshot (the image file is never written), UART0 on a pty."""
    if "," in image:
        raise ReaderError(f"image path contains a comma (QEMU -drive option parser): {image}")
    return [exe, "-display", "none", "-machine", MACHINE, "-snapshot",
            "-drive", f"file={image},if=mtd,format=raw",
            "-serial", "pty", "-monitor", "none"]


def qemu_tty_indexes(proc_root: str | Path, pid: int) -> set[int]:
    """tty-index values of the ptys process `pid` holds a master for
    (/proc/<pid>/fdinfo/<fd>, Linux >= 4.1)."""
    out: set[int] = set()
    try:
        fds = os.listdir(os.path.join(proc_root, str(pid), "fdinfo"))
    except OSError:
        return out
    for fd in fds:
        try:
            with open(os.path.join(proc_root, str(pid), "fdinfo", fd), encoding="ascii") as fh:
                for line in fh:
                    if line.startswith("tty-index:"):
                        out.add(int(line.split()[1]))
        except (OSError, ValueError):
            continue          # a fd closed meanwhile: not ours to worry about
    return out


def pick_pty(new_pts, indexes: set[int], devpts: str = "/dev/pts") -> str | None:
    """The pty QEMU just allocated, or None.

    Exactly one of the /dev/pts names that appeared since QEMU started must
    carry a tty-index QEMU holds. Two matches, or none, mean some other
    process is allocating ptys at the same time or the fdinfo trick does not
    work on this kernel - both are "fail loudly", never "fall back".
    """
    owned = [n for n in sorted(set(new_pts), key=int) if int(n) in indexes]
    return os.path.join(devpts, owned[0]) if len(owned) == 1 else None


def qemu_pids_by_exe(exe: str, proc_root: str | Path = "/proc") -> list[int]:
    """Pids running THE binary `exe`, by file identity (device + inode of
    /proc/<pid>/exe), not by name: `qemu-system-sh4` and `qemu-system-x86_64`
    of other lanes live on the same host and must never be mistaken for ours."""
    try:
        want = os.stat(exe)
    except OSError:
        return []
    mine = (want.st_dev, want.st_ino)
    pids = []
    try:
        entries = os.listdir(proc_root)
    except OSError:
        return []
    for name in entries:
        if not name.isdigit():
            continue
        try:
            st = os.stat(os.path.join(proc_root, name, "exe"))
        except OSError:
            continue          # no such process, kernel thread, or another user's
        if (st.st_dev, st.st_ino) == mine:
            pids.append(int(name))
    return sorted(pids)


def redirected_pty(output: bytes) -> str | None:
    """The path in QEMU's own `char device redirected to ...` line, if any."""
    m = REDIRECTED.search(output)
    return m.group(1).decode() if m else None


def lrc(data: bytes) -> int:
    x = 0
    for b in data:
        x ^= b
    return x


def frame(msg_type: int, seq: int, data: bytes = b"") -> bytes:
    """[SYNC][CTRL][dwMessageType][dwLength LE32][bSlot 0][bSeq][bStatus 0]
    [bError 0][bSpecific 0][payload][LRC]."""
    body = (bytes((SYNC, CTRL, msg_type)) + struct.pack("<I", len(data))
            + bytes((0, seq, 0, 0, 0)) + data)
    return body + bytes((lrc(body),))


@dataclass(frozen=True)
class Reply:
    seq: int
    status: int
    lrc_ok: bool


def parse_replies(buf: bytes, msg_type: int):
    """Reply frames of `msg_type` found in `buf` (SYNC/CTRL-anchored, so boot
    text ahead of the first frame is skipped). Stops at an incomplete frame:
    its bytes may still be arriving."""
    i = 0
    while i + 13 <= len(buf):
        if buf[i] == SYNC and buf[i + 1] == CTRL and buf[i + 2] == msg_type:
            n = int.from_bytes(buf[i + 3:i + 7], "little")
            end = i + 13 + n
            if n > 4096:
                i += 1
                continue
            if end > len(buf):
                return
            f = buf[i:end]
            yield Reply(f[8], f[9], lrc(f[:-1]) == f[-1])
            i = end
        else:
            i += 1


def answered(buf: bytes, sent_seqs: set[int]) -> bool:
    """An LRC-valid RDR_to_PC_SlotStatus answering one of our probes."""
    return any(r.seq in sent_seqs and r.lrc_ok for r in parse_replies(buf, RDR_TO_PC_SLOTSTATUS))


def raw_termios(attrs: list) -> list:
    """libccidtwin's line settings, as it applies them on every open
    (reference/CCID/src/ccid_serial.c OpenSerialByName): raw 8N2 at 115200,
    no echo - an echoing pty would feed the firmware's own boot text back
    to its UART."""
    out = list(attrs)
    out[0] = termios.IGNBRK | termios.IGNPAR
    out[1] = 0
    out[2] = ((out[2] & ~termios.CBAUD) | termios.B115200 | termios.CS8 | termios.CSTOPB
              | termios.CREAD | termios.CLOCAL)
    out[3] = 0
    return out


# ------------------------------------------------------------- the live part
class Logger:
    """Diagnostics never touch stdout: the pty line must be its first. With a
    path they go to the file at once; without one they wait for `release()`
    (the lane merges stderr into stdout) and then go to stderr."""

    def __init__(self, path: str | None):
        self.path = path
        self.held: list[str] = []
        self.released = path is not None

    def __call__(self, msg: str) -> None:
        line = f"[{time.strftime('%H:%M:%S')}] {msg}"
        if self.path:
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        elif not self.released:
            self.held.append(line)
        else:
            print(line, file=sys.stderr, flush=True)

    def release(self) -> None:
        self.released = True
        for line in self.held:
            print(line, file=sys.stderr, flush=True)
        self.held = []


def _tail(b: bytes) -> bytes:
    return b[-EVIDENCE_BYTES:]


def wait_ready(fd: int, timeout: float, log: Logger, *, stopped=None, gone=None) -> float:
    """Probe with GetSlotStatus until the firmware answers; returns the
    seconds until that first answer. Keeps reading until the wire has been
    silent for SETTLE (late answers to earlier probes must not be left for
    the next opener) and leaves the input queue empty."""
    t0 = time.monotonic()
    sent: set[int] = set()
    seen = bytearray()
    first = None
    next_tx = 0.0
    last_rx = t0

    def uart_gone(exc: OSError) -> Exception:
        """EIO on the slave: QEMU closed the master side. A stop we asked
        for stays a clean stop; anything else is reported with its bytes."""
        if stopped is not None and stopped():
            return Stopped()
        rc = gone() if gone is not None else None
        return ReaderError(f"UART0 went away ({exc.strerror}); QEMU exit code {rc}; "
                           f"raw bytes seen ({len(seen)} B): {_tail(bytes(seen))!r}")

    while True:
        now = time.monotonic()
        if stopped is not None and stopped():
            raise Stopped()
        if gone is not None and (rc := gone()) is not None:
            raise ReaderError(f"QEMU exited with {rc} while the firmware was expected to answer; "
                              f"raw bytes from UART0: {_tail(bytes(seen))!r}")
        if first is None:
            elapsed = now - t0
            if elapsed >= timeout:
                raise ReaderError(
                    f"the firmware never answered PC_to_RDR_GetSlotStatus within {timeout:.0f}s "
                    f"({len(sent)} probes sent); raw bytes from UART0 ({len(seen)} B): "
                    f"{_tail(bytes(seen))!r}")
            if elapsed >= next_tx:
                seq = (0xA0 + len(sent)) & 0xFF
                try:
                    os.write(fd, frame(PC_TO_RDR_GET_SLOT_STATUS, seq))
                except OSError as exc:
                    raise uart_gone(exc) from None
                sent.add(seq)
                next_tx = elapsed + PROBE_PERIOD
            wait = 0.05
        else:
            wait = SETTLE - (now - last_rx)
            if wait <= 0 or now - first > 4 * SETTLE:
                break
        ready, _, _ = select.select([fd], [], [], max(wait, 0.0))
        if ready:
            try:
                seen += os.read(fd, 4096)
            except OSError as exc:
                raise uart_gone(exc) from None
            last_rx = time.monotonic()
            if first is None and answered(bytes(seen), sent):
                first = last_rx
                log(f"firmware answered RDR_to_PC_SlotStatus at t={first - t0:.2f}s "
                    f"({len(sent)} probes sent, {len(seen)} B seen)")
    termios.tcflush(fd, termios.TCIFLUSH)
    return first - t0


@dataclass
class Options:
    image: str
    ready_timeout: float
    pidfile: str | None
    log: str | None


def parse_args(argv: list[str] | None = None) -> Options:
    p = argparse.ArgumentParser(prog="qemu_reader.py", description=__doc__.split("\n")[0])
    p.add_argument("image", help="merged flash image (tests/hardware/qemu/esp32_image.sh)")
    p.add_argument("--ready-timeout", type=float, default=READY_TIMEOUT,
                   help="seconds to wait for the firmware's first answer (default %(default)s)")
    p.add_argument("--pidfile", help="where to write QEMU's pid (kept after exit)")
    p.add_argument("--log", help="diagnostic log file (default: stderr, after the pty line)")
    a = p.parse_args(argv)
    return Options(a.image, a.ready_timeout, a.pidfile, a.log)


def _stop(qemu: subprocess.Popen) -> None:
    """TERM, wait up to 5 s, KILL - for the QEMU THIS process started (its
    Popen handle), never a name. Idempotent."""
    if qemu.poll() is None:
        qemu.terminate()
        try:
            qemu.wait(timeout=5)
        except subprocess.TimeoutExpired:
            qemu.kill()
    qemu.wait()


def _preflight(opts: Options) -> tuple[str, str]:
    exe = qemu_binary()
    image = os.path.abspath(opts.image)
    if not (os.path.isfile(image) and os.access(image, os.R_OK)):
        raise ReaderError(f"image is not a readable file: {image}")
    if os.path.getsize(image) != IMAGE_SIZE:
        raise ReaderError(f"image is {os.path.getsize(image)} bytes, expected a padded "
                          f"{IMAGE_SIZE} (esp32_image.sh merge-bin --pad-to-size 4MB): {image}")
    if not (os.path.isfile(exe) and os.access(exe, os.X_OK)):
        raise ReaderError(f"Espressif QEMU not found or not executable: {exe} (set $QEMU_XTENSA)")
    return exe, image


def run(opts: Options, log: Logger) -> int:
    exe, image = _preflight(opts)
    before = set(os.listdir("/dev/pts"))
    launcher = os.getppid()
    state = {"qemu": None, "sig": None}

    def forward(signum, _frame):
        # installed BEFORE QEMU starts: no window in which a signal orphan it
        state["sig"] = signum
        if state["qemu"] is not None and state["qemu"].poll() is None:
            state["qemu"].terminate()

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, forward)

    argv = qemu_argv(exe, image)
    log(f"starting qemu: {' '.join(argv)}")
    state["qemu"] = qemu = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                            stderr=subprocess.STDOUT)
    t0 = time.monotonic()
    if opts.pidfile:
        Path(opts.pidfile).write_text(f"{qemu.pid}\n", encoding="ascii")
    out = bytearray()

    def drain():
        # QEMU's merged output. Its pty line is block-buffered: it arrives
        # here at exit, which is where it is used (cross-check below).
        while True:
            try:
                d = qemu.stdout.read(256)
            except (OSError, ValueError):
                return
            if not d:
                return
            out.extend(d)

    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    try:
        return _serve(opts, log, qemu, before, launcher, state, t0, out)
    finally:
        # whatever happened, the QEMU we started does not outlive us
        _stop(qemu)
        state["qemu"] = None
        reader.join(timeout=2)
        qemu.stdout.close()


def _serve(opts: Options, log: Logger, qemu: subprocess.Popen, before: set, launcher: int,
           state: dict, t0: float, out: bytearray) -> int:
    path = None
    while time.monotonic() - t0 < PTY_TIMEOUT and path is None:
        if (rc := qemu.poll()) is not None:
            raise ReaderError(f"QEMU exited with {rc} before allocating a pty; "
                              f"its output: {bytes(out)!r}")
        path = pick_pty(sorted(set(os.listdir("/dev/pts")) - before),
                        qemu_tty_indexes("/proc", qemu.pid))
        if path is None:
            time.sleep(0.05)
    if path is None:
        raise ReaderError(
            f"QEMU pid {qemu.pid} allocated no identifiable pty within {PTY_TIMEOUT:.0f}s; "
            f"its output: {bytes(out)!r}")

    fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        termios.tcsetattr(fd, termios.TCSANOW, raw_termios(termios.tcgetattr(fd)))
        ready_after = wait_ready(fd, opts.ready_timeout, log,
                                 stopped=lambda: state["sig"] is not None,
                                 gone=qemu.poll)
    finally:
        os.close(fd)
    log(f"pty {path} (QEMU pid {qemu.pid}, tty-index cross-check): firmware ready after "
        f"{ready_after:.2f}s; port released for the host")

    try:
        print(path, flush=True)            # <- the reader.conf DEVICENAME
    except BrokenPipeError:
        log("stdout is gone (launcher died): stopping QEMU")
        return 2
    log.release()

    while qemu.poll() is None:
        if os.getppid() != launcher:
            log(f"launcher is gone: stopping QEMU pid {qemu.pid}")
            _stop(qemu)
            break
        time.sleep(0.2)
    rc = qemu.returncode
    claimed = redirected_pty(bytes(out))
    if claimed is None:
        verdict = "QEMU's own `char device redirected to` line is not in its output"
    elif claimed == path:
        verdict = "QEMU's own `char device redirected to` line agrees"
    else:
        verdict = f"MISMATCH: QEMU's own line says {claimed!r}"
    log(f"qemu pid {qemu.pid} exited rc={rc} after {time.monotonic() - t0:.1f}s "
        f"forwarded_signal={state['sig']}; {verdict}; its output: {bytes(out)!r}")
    if claimed is not None and claimed != path:
        return 3
    if rc < 0:                             # terminated by a signal: our forward
        return EXIT_STOPPED
    return rc


def main(argv: list[str] | None = None) -> int:
    opts = parse_args(argv)
    log = Logger(opts.log)
    try:
        return run(opts, log)
    except Stopped:
        log("stopped by a signal while QEMU was starting")
        return EXIT_STOPPED
    except ReaderError as e:
        log(f"ERROR {e}")
        print(f"qemu_reader: {e}", file=sys.stderr, flush=True)
        return 2


if __name__ == "__main__":
    sys.exit(main())
