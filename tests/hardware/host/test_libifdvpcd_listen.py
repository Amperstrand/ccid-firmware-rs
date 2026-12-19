#!/usr/bin/env python3
"""IFDVPCD_LISTEN: where the listener of a vpcd reader is bound (#655).

As upstream has it, libifdvpcd binds every interface: whoever reaches the
host reaches the reader, and takes its slot, whatever a labgrid lease
says. The wifi firmware needs that (it speaks vpcd over the network), so
it stays the default. A reader whose card lives on the same host — a
lane instance — opts out with IFDVPCD_LISTEN=loopback
(libifdvpcd-listen.patch; build script and README in this directory).

Each case starts its OWN pcscd: socket-activated on a private socket,
one vpcd reader on a free port pair — never the system pcscd, never a
port a lane owns — and reads the listener's address from /proc/net/tcp.
Nothing connects to the vpcd port: the driver's listener takes one
waiting client (its backlog is 0), and a probe would take it.

The library under test is IFDVPCD_LIB, else libifdvpcd-amperstrand.so
next to this file (built by build_libifdvpcd_amperstrand.sh when
absent). Skips where pcscd is not installed.

    python3 -m pytest tests/hardware/host/test_libifdvpcd_listen.py -v

Able to fail: against a library built from the two earlier patches
alone (the build script as it was before this change), the two loopback
cases fail and the three "any" cases pass (bench, 2026-12-19):

    IFDVPCD_LIB=<library without the patch> \
        python3 -m pytest tests/hardware/host/test_libifdvpcd_listen.py -v
"""
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import lane_pcscd  # noqa: E402  (stdlib-only module)

if not lane_pcscd.HAVE_PCSCD:
    pytest.skip("pcscd not installed", allow_module_level=True)

HERE = Path(__file__).resolve().parent
BUILT = HERE / "libifdvpcd-amperstrand.so"
BUILD = HERE / "build_libifdvpcd_amperstrand.sh"

# /proc/net/tcp prints an IPv4 address as its four bytes in reverse order.
ANY = "00000000"       # 0.0.0.0: every interface, as upstream has it
LOOPBACK = "0100007F"  # 127.0.0.1
LISTENING = "0A"

# The USB readers of the bench are the system pcscd's: this pcscd is for
# its vpcd reader alone. The list is the bench lane instances'
# (pcscd-lane@<lane>.service.d/override.conf): pcsc-lite has no switch
# that turns USB hotplug off, only this name filter.
USB_FILTER = "Cherry:ACS:OMNIKEY:Gemalto"

NOT_KNOWN = ("libifdvpcd: IFDVPCD_LISTEN=sideway is not known (loopback or"
             " any): the listener stays on the loopback only")

cases = pytest.mark.parametrize("value, address, complaint", [
    (None, ANY, None),
    ("", ANY, None),
    ("any", ANY, None),
    ("loopback", LOOPBACK, None),
    ("sideway", LOOPBACK, NOT_KNOWN),
], ids=["unset", "empty", "any", "loopback", "unknown"])


@pytest.fixture(scope="module")
def library():
    """The driver under test: the one IFDVPCD_LIB names, else the one
    built next to this file (built here when absent: a fresh clone, CI)."""
    named = os.environ.get("IFDVPCD_LIB")
    if named:
        path = Path(named)
        if not path.is_file():
            pytest.fail(f"IFDVPCD_LIB names no file: {named}")
        return path
    if not BUILT.is_file():
        subprocess.run([str(BUILD), "build"], check=True,
                       capture_output=True, text=True, timeout=600)
    return BUILT


def _free_port_pair() -> int:
    """A TCP port with the one after it free too, on every interface:
    VPCDSLOTS=2 makes the driver listen on both (slot 0, slot 1)."""
    for _ in range(200):
        with socket.socket() as first:
            first.bind(("0.0.0.0", 0))
            port = first.getsockname()[1]
        if port == 65535:
            continue
        try:
            with socket.socket() as second:
                second.bind(("0.0.0.0", port + 1))
        except OSError:
            continue
        return port
    raise AssertionError("no free port pair for a vpcd reader")


class VpcdLane:
    """A pcscd of this test alone, carrying one vpcd reader.

    The daemon's command line is the serial lanes' (lane_pcscd.py):
    socket-activated on a private socket, which skips pcscd's
    second-instance check and leaves the system's /run/pcscd/pcscd.comm
    alone.
    """

    def __init__(self, tmp_path, library, value):
        self._tmp = Path(tmp_path)
        self._conf = self._tmp / "reader.conf"
        self._library = library
        self._value = value
        self.port = _free_port_pair()
        self.sock = None
        self.daemon_log = None
        self._log = None
        self._act = None

    def __enter__(self):
        self._tmp.mkdir(parents=True, exist_ok=True)
        channel = f"{self.port:04X}"
        self._conf.write_text(
            'FRIENDLYNAME "vpcd listen test"\n'
            f"DEVICENAME /dev/null:0x{channel}\n"
            f"LIBPATH {self._library}\n"
            f"CHANNELID 0x{channel}\n")
        self.sock = str(lane_pcscd._socket_dir()
                        / f"pcscd-vpcd-{os.getpid()}.sock")
        try:
            os.unlink(self.sock)
        except FileNotFoundError:
            pass
        self.daemon_log = self._tmp / "pcscd.log"
        self._log = open(self.daemon_log, "w")
        try:
            self._start()
            self._wake()
        except BaseException:
            self.__exit__()
            raise
        return self

    def _wake(self):
        # Socket activation starts pcscd on the FIRST connection: one
        # connection, closed at once, is the whole call. (The file shows
        # at bind; listen() follows — a refused first try is retried.)
        deadline = time.monotonic() + 5
        while True:
            try:
                with socket.socket(socket.AF_UNIX,
                                   socket.SOCK_STREAM) as client:
                    client.connect(self.sock)
                return
            except ConnectionRefusedError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.02)

    def _start(self):
        # systemd-socket-activate does not hand its own environment on:
        # a variable reaches the daemon with -E, as an Environment= line
        # does in a unit's override. So nothing set around this test
        # changes what the daemon loads.
        setenv = ["-E", f"PCSCLITE_FILTER_IGNORE_READER_NAMES={USB_FILTER}"]
        if self._value is not None:
            setenv += ["-E", f"IFDVPCD_LISTEN={self._value}"]
        argv = lane_pcscd._daemon_argv(self.sock, self._conf, ())
        cut = argv.index("--")
        self._act = subprocess.Popen(
            argv[:cut] + setenv + argv[cut:],
            stdout=self._log, stderr=subprocess.STDOUT)
        for _ in range(100):
            if os.path.exists(self.sock):
                return
            self._check_alive("the lane's socket never appeared")
            time.sleep(0.05)
        raise AssertionError("the lane's socket never appeared")

    def _check_alive(self, what):
        if self._act.poll() is not None:
            raise AssertionError(
                f"the lane died: {what}; exit {self._act.returncode};"
                f" log:\n{self._tail()}")

    def _tail(self):
        self._log.flush()
        return self.daemon_log.read_text()[-1500:]

    def listeners(self):
        """{port: address} of the sockets LISTENING on the reader's two
        ports. A lookup, never a connection (see the module docstring)."""
        wanted = (self.port, self.port + 1)
        found = {}
        for line in Path("/proc/net/tcp").read_text().splitlines()[1:]:
            parts = line.split()
            if len(parts) < 4 or parts[3] != LISTENING:
                continue
            address, _, port = parts[1].rpartition(":")
            if int(port, 16) in wanted:
                found[int(port, 16)] = address
        return found

    def wait_listeners(self, timeout=15.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            found = self.listeners()
            if len(found) == 2:
                return found
            self._check_alive("before its vpcd listener came up")
            time.sleep(0.05)
        raise AssertionError(
            f"no vpcd listener on ports {self.port} and {self.port + 1}"
            f" after {timeout:.0f} s; log:\n{self._tail()}")

    def __exit__(self, *exc):
        if self._act is not None and self._act.poll() is None:
            # systemd-socket-activate passes the signal on to pcscd.
            self._act.terminate()
            try:
                self._act.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._act.kill()
                self._act.wait()
        # The daemon must be gone before another case takes its ports.
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and self.listeners():
            time.sleep(0.05)
        if self.listeners():
            self._kill_daemon()
            time.sleep(0.2)
            left = self.listeners()
            note = f"the daemon of ports {sorted(left)} outlived its lane"
            if exc[0] is None and left:
                raise AssertionError(note)
            if left:
                print(f"{note} (killed)", file=sys.stderr)
        if self.sock is not None:
            try:
                os.unlink(self.sock)
            except FileNotFoundError:
                pass
        if self._log is not None:
            self._log.close()
        return False

    def _kill_daemon(self):
        """Found by its own argv — never by a command line some shell
        happens to carry."""
        conf = str(self._conf).encode()
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit():
                continue
            try:
                argv = (entry / "cmdline").read_bytes().split(b"\0")
            except OSError:
                continue
            if conf not in argv or b"--foreground" not in argv:
                continue
            try:
                os.kill(int(entry.name), signal.SIGKILL)
            except OSError:
                continue


@cases
def test_listener_follows_IFDVPCD_LISTEN(tmp_path, library, value,
                                         address, complaint):
    with VpcdLane(tmp_path, library, value) as lane:
        bound = lane.wait_listeners()
        log = lane.daemon_log.read_text()
    # VPCDSLOTS=2: the reader's own port, and the one after it (slot 1).
    assert bound == {lane.port: address, lane.port + 1: address}, (
        f"IFDVPCD_LISTEN={value!r}: listening on {bound}, log:\n{log}")
    if complaint is None:
        assert "is not known" not in log, log
    else:
        assert complaint in log, f"no complaint about {value!r}; log:\n{log}"
