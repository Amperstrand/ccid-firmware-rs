#!/usr/bin/env python3
"""lane_pcscd — one lane pcscd instance against the GemPC simulator.

Shared by the host tests that need a REAL pcscd + libccidtwin
(test_gempc_lane_e2e, test_gempc_reconnect_soak, test_t1_livelock_600,
test_551_stray_byte_desync). They used to hand-roll the same
start-sim -> reader.conf -> systemd-socket-activate -> teardown
sequence with small variations, which is how a real portability bug
reached CI (see SOCKET DIRECTORY below) and why its failure was hard
to read: every copy sent the daemon's stderr to DEVNULL.

SOCKET DIRECTORY. The bench's lane instances live under /run
(pcscd-lane@<lane>.socket, AGENTS "Host pcscd instances"). /run is
root-owned. These tests run as root on the bench and as an
unprivileged user on a hosted runner, where
`systemd-socket-activate -l /run/...` fails with "Permission denied"
— found live on this gate's first hosted run. So: use the bench path
when it is writable, otherwise a private temp dir. Never fail to bind,
never silently skip.
"""
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
LIBCCIDTWIN = "/usr/lib/pcsc/drivers/serial/libccidtwin.so"
FRIENDLY = "GemPC Twin SIM (gempc_sim)"

HAVE_PCSCD = bool(
    __import__("shutil").which("/usr/sbin/pcscd")
    or __import__("shutil").which("pcscd"))
HAVE_TWIN = Path(LIBCCIDTWIN).exists()


def pcscd_available() -> bool:
    """True where these tests can actually exercise pcscd."""
    return HAVE_PCSCD and HAVE_TWIN


def _writable(d: Path) -> bool:
    try:
        return d.is_dir() and os.access(d, os.W_OK)
    except OSError:
        return False


def _socket_dir() -> Path:
    if _writable(Path("/run")):
        return Path("/run")           # the bench: keep the documented path
    d = Path(tempfile.gettempdir()) / "ccid-lane-pcscd"
    d.mkdir(mode=0o700, exist_ok=True)
    return d


class LanePcscd:
    """Context manager. Starts the simulator on a pty, a lane pcscd on a
    private socket, and exposes:

      .sock     PCSCLITE_CSOCK_NAME for client processes (.env())
      .port     the simulator's pty (a serial port to the "reader")
      .sim_args extra gempc_sim.py arguments

    The daemon's output goes to a file (`.daemon_log`) instead of
    DEVNULL: when the lane does not come up, the reason is in there.
    """

    def __init__(self, tmp_path, *sim_args):
        self._tmp = Path(tmp_path)
        self._sim_args = sim_args
        self.sock = None
        self.port = None
        self.daemon_log = None
        self._sim = None
        self._act = None

    def __enter__(self):
        self._tmp.mkdir(parents=True, exist_ok=True)
        self.daemon_log = self._tmp / "pcscd.log"
        self._sim = subprocess.Popen(
            [sys.executable, str(HERE / "gempc_sim.py"), *self._sim_args],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.port = self._sim.stdout.readline().decode().strip()
        assert self.port.startswith("/dev/pts/"), (
            f"simulator gave no pty: {self.port!r}")

        conf = self._tmp / "conf"
        conf.mkdir(exist_ok=True)
        (conf / "reader.conf").write_text(
            f'FRIENDLYNAME "{FRIENDLY}"\n'
            f"DEVICENAME {self.port}:GemPCTwin\n"
            f"LIBPATH {LIBCCIDTWIN}\n")

        self.sock = str(_socket_dir() / f"pcscd-lane-{os.getpid()}.sock")
        try:
            os.unlink(self.sock)
        except FileNotFoundError:
            pass
        log = open(self.daemon_log, "w")
        self._act = subprocess.Popen(
            # --disable-polkit is scoped to THIS instance on purpose.
            # pcscd authorizes clients through polkit; the installed
            # policy is allow_active=yes / allow_any=no, so only an
            # active local seat may connect. A CI runner has no seat,
            # and its unprivileged client is refused: "Rejected
            # unauthorized PC/SC client" -> 0x8010006A (reproduced
            # here as an unprivileged user). This daemon is private to
            # the test — own socket in a 0700 dir, no real readers,
            # torn down at the end of the test — so nothing is exposed
            # by disabling the check for it. Do NOT copy this flag onto
            # the system pcscd or a shared lane instance.
            ["systemd-socket-activate", "-l", self.sock, "--",
             "/usr/sbin/pcscd", "--foreground", "--disable-polkit",
             "-c", str(conf)],
            stdout=log, stderr=subprocess.STDOUT)
        # Fail loudly if the lane could not be created at all (rather
        # than later, inside a client, as an opaque EstablishContext
        # error).
        for _ in range(40):
            if os.path.exists(self.sock):
                break
            if self._act.poll() is not None:
                raise AssertionError(
                    "systemd-socket-activate exited "
                    f"{self._act.returncode} before listening; log:\n"
                    f"{self.daemon_log.read_text()[-1200:]}")
            time.sleep(0.05)
        else:
            raise AssertionError(
                "lane socket never appeared; log:\n"
                f"{self.daemon_log.read_text()[-1200:]}")
        return self

    def env(self):
        return dict(os.environ, PCSCLITE_CSOCK_NAME=self.sock)

    def restart_daemon(self):
        """Stop the lane's pcscd and start it again on the SAME socket.

        For tests of recovery across a daemon restart (the reconnect
        soak). `systemd-socket-activate` listens and execs pcscd on the
        first connection, so terminating the process leaves no listener:
        re-arm it the same way, then wait for the socket to exist.
        """
        # ONLY the daemon: the simulator is the "reader" and must
        # survive, or the restarted pcscd has nothing to open.
        self._stop("act")
        try:
            os.unlink(self.sock)
        except FileNotFoundError:
            pass
        log = open(self.daemon_log, "a")
        self._act = subprocess.Popen(
            ["systemd-socket-activate", "-l", self.sock, "--",
             "/usr/sbin/pcscd", "--foreground", "--disable-polkit",
             "-c", str(self._tmp / "conf")],
            stdout=log, stderr=subprocess.STDOUT)
        for _ in range(40):
            if os.path.exists(self.sock):
                return
            if self._act.poll() is not None:
                raise AssertionError(
                    "lane did not come back after restart; log:\n"
                    f"{self.daemon_log.read_text()[-1200:]}")
            time.sleep(0.05)
        raise AssertionError("lane socket never reappeared after restart")

    def _stop(self, which: str):
        """Terminate and reap one of the helper's processes ('sim' or
        'act'), leaving the other alone."""
        p = {"sim": self._sim, "act": self._act}[which]
        if p is not None and p.poll() is None:
            p.terminate()
        if p is not None:
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
        if which == "sim":
            self._sim = None
        else:
            self._act = None

    def _stop_processes(self):
        self._stop("sim")
        self._stop("act")

    def __exit__(self, *exc):
        self._stop_processes()
        try:
            os.unlink(self.sock)
        except FileNotFoundError:
            pass
        return False
