#!/usr/bin/env python3
"""The real esp32-ccid m5stick firmware (serial CCID) against a REAL pcscd lane,
under Espressif's QEMU - the qemu sibling of test_f469_renode_usbip.py.

Three tiers in one file (tests/hardware/qemu/README.md):

  * lane seam - `lane_pcscd.LanePcscd(reader=[argv])` puts an EXTERNAL reader
    process behind the lane. The daemon is a recording fake: stdlib only, no
    pcscd needed, so `python-collect` and the `virtual-stack` CI tier run it;
  * wrapper - tests/hardware/qemu/qemu_reader.py's pure parts on fake /proc
    trees, and its stdout/signal contract against a fake QEMU (a python
    script holding a pty and answering like the firmware) - no QEMU needed;
  * ONE gated test that boots the REAL firmware for real. It is skipped unless
    $QEMU_ESP32_IMAGE names a readable merged image and the QEMU binary exists;
    then pcscd + libccidtwin + pyscard must be present too.

GREAT EXPECTATION: the identity below is derived from the firmware's own
source (crates/ccid-service/src/ccid_handler.rs FIRMWARE_VERSION) and locked
to what libccidtwin logged on the bench (2026-12-03, `--info` lane pcscd):
`Firmware: GemPC Twin ESP32 1.0`. If they ever disagree, re-verify against the
citation before touching either.

NOT covered: the card side (QEMU models no I2C/MFRC522 - every connect is a
clean "no card") and CI (no QEMU on the runners yet).
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
QEMU_DIR = HERE.parent / "qemu"
for _p in (str(QEMU_DIR), str(HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import lane_pcscd  # noqa: E402  (stdlib-only module)
import qemu_reader  # noqa: E402  (stdlib-only module; QEMU/pyscard are never imported here)

WRAPPER = QEMU_DIR / "qemu_reader.py"
IMAGE_SCRIPT = QEMU_DIR / "esp32_image.sh"
REPO_ROOT = HERE.parents[2]
FIRMWARE_HANDLER_RS = Path("crates/ccid-service/src/ccid_handler.rs")

# ---------------------------------------------------------------- gate
IMAGE = os.environ.get("QEMU_ESP32_IMAGE", "")
QEMU = qemu_reader.qemu_binary()
FRIENDLY = "GemPC Twin QEMU (esp32 m5stick)"


def gate_reason() -> str:
    """Why the real-firmware lane cannot run here ('' = it can)."""
    if not IMAGE:
        return "set QEMU_ESP32_IMAGE=<merged flash image from tests/hardware/qemu/esp32_image.sh>"
    if not (os.path.isfile(IMAGE) and os.access(IMAGE, os.R_OK)):
        return f"QEMU_ESP32_IMAGE={IMAGE!r} is not a readable file"
    if not (os.path.isfile(QEMU) and os.access(QEMU, os.X_OK)):
        return f"Espressif QEMU not found at {QEMU} (set $QEMU_XTENSA)"
    return ""


GATE = gate_reason()
gated = pytest.mark.skipif(GATE != "", reason=f"real-firmware QEMU lane: {GATE}")

# PC/SC return codes and reader states (reference/pcsc-lite/src/PCSC/reader.h).
SCARD_S_SUCCESS = 0x00000000
SCARD_E_TIMEOUT = 0x8010000A
SCARD_E_NO_SMARTCARD = 0x8010000C
SCARD_STATE_CHANGED = 0x00000002
SCARD_STATE_UNKNOWN = 0x00000004
SCARD_STATE_UNAVAILABLE = 0x00000008
SCARD_STATE_EMPTY = 0x00000010
# crates/ccid-core/src/diagnostics.rs:48 SERIALIZED_SIZE = 28 (7 fields x 4 bytes, LE)
DIAGNOSTICS_SIZE = 28
# pcsc-lite 2.0.3 pcscdaemon.c: a socket-ACTIVATED pcscd never binds nor
# removes this path; only the non-activated path does (bench incident
# 2026-12-03, lane_pcscd.py). The lane must leave it exactly as found.
SYSTEM_PCSCD_SOCK = "/run/pcscd/pcscd.comm"
CONNECT_MAX_SECONDS = 10   # measured ~0.0 s: the firmware answers the power-on at once; a hang is what is bounded

# ------------------------------------------------------------ constants
BENCH_FIRMWARE = "GemPC Twin ESP32 1.0"
FIRMWARE_LINE = re.compile(r'const FIRMWARE_VERSION: &\[u8\] = b"([^"]*)\\0";')
# Bench evidence 2026-12-03 (raw UART0 bytes of the real image under a real
# QEMU `esp32`): PC_to_RDR_GetSlotStatus seq 1, and the firmware's answer.
BENCH_GET_SLOT_STATUS = bytes.fromhex("03 06 65 00 00 00 00 00 01 00 00 00 61")
BENCH_SLOT_STATUS_REPLY = bytes.fromhex("03 06 81 00 00 00 00 00 01 02 00 00 87")


def firmware_version(repo_root: Path = REPO_ROOT) -> str:
    """What the firmware answers to Escape 0x02 - libccidtwin's "get the
    reader firmware" at open (reference/CCID/src/ccid_serial.c OpenSerialByName)
    - read from the firmware's own source."""
    text = (repo_root / FIRMWARE_HANDLER_RS).read_text(encoding="utf-8")
    m = FIRMWARE_LINE.search(text)
    if not m:
        raise AssertionError(f"{FIRMWARE_HANDLER_RS}: FIRMWARE_VERSION not found (did the constant move?)")
    return m.group(1)


# ------------------------------------------------ lane seam (stdlib only)
class _FakeActivator:
    """The lane's `systemd-socket-activate ... pcscd`: records its argv,
    creates the socket path so the lane sees it, leaves on terminate()."""

    def __init__(self, argv, **_kw):
        self.argv = list(argv)
        self.returncode = None
        self.sock = self.argv[self.argv.index("-l") + 1]
        Path(self.sock).write_text("", encoding="ascii")

    def poll(self):
        return self.returncode

    def terminate(self):
        if self.returncode is None:
            self.returncode = 0
            os.unlink(self.sock)

    def kill(self):
        self.terminate()

    def wait(self, timeout=None):
        self.terminate()
        return self.returncode


class _FakeSim:
    """A reader process that only shows the lane a pty path."""

    def __init__(self, line: bytes):
        import io
        self.stdout = io.BytesIO(line)

    def poll(self):
        return None

    def terminate(self):
        pass

    def wait(self, timeout=None):
        return 0


class _SubprocessShim:
    """The `subprocess` name as seen inside lane_pcscd: the daemon becomes a
    recording fake (no pcscd involved), everything else is the real Popen."""
    PIPE = subprocess.PIPE
    STDOUT = subprocess.STDOUT
    DEVNULL = subprocess.DEVNULL
    TimeoutExpired = subprocess.TimeoutExpired
    started: list[list[str]] = []

    @classmethod
    def Popen(cls, args, *a, **kw):
        args = [str(x) for x in args]
        cls.started.append(args)
        if "/usr/sbin/pcscd" in args:
            return _FakeActivator(args, **kw)
        if any(x.endswith("gempc_sim.py") for x in args):
            return _FakeSim(b"/dev/pts/7\n")
        return subprocess.Popen(args, *a, **kw)


# A reader process with the lane's stdout contract: the FIRST stdout line is
# its pty path; it lives until SIGTERM. Its pid goes to argv[1].
STUB_READER = """\
#!%s
import os, pty, sys, time
master, slave = pty.openpty()
print(os.ttyname(slave), flush=True)
open(sys.argv[1], "w").write(str(os.getpid()))
while True:
    time.sleep(0.1)
""" % sys.executable

# The same, but it announces no pty (a reader that fails to come up).
MUTE_READER = """\
#!%s
import os, sys, time
open(sys.argv[1], "w").write(str(os.getpid()))
print("no pty here", flush=True)
while True:
    time.sleep(0.1)
""" % sys.executable


def _script(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    return path


def _daemon_argvs(started):
    return [a for a in started if "/usr/sbin/pcscd" in a]


def test_daemon_argv_default_list_and_extra_args_follow_disable_polkit():
    base = ["systemd-socket-activate", "-l", "/run/x.sock",
            "-E", f"PCSCLITE_FILTER_IGNORE_READER_NAMES={lane_pcscd.USB_FILTER}",
            "--",
            "/usr/sbin/pcscd", "--foreground", "--disable-polkit", "-c", "/tmp/c"]
    assert lane_pcscd._daemon_argv("/run/x.sock", Path("/tmp/c"), ()) == base
    argv = lane_pcscd._daemon_argv("/run/x.sock", Path("/tmp/c"), ("--info",))
    assert argv[argv.index("--disable-polkit") + 1] == "--info"
    assert argv[argv.index("--info") + 1:] == ["-c", "/tmp/c"]
    # pcscd is exec'd DIRECTLY: sd_listen_fds() ties the socket fds to
    # LISTEN_PID, so a strace or shell in between would make pcscd take its
    # non-activated path - which unlinks the SYSTEM's /run/pcscd/pcscd.comm
    # and binds its own there (bench incident 2026-12-03, lane_pcscd.py).
    for a in (base, argv):
        assert a[a.index("--") + 1] == "/usr/sbin/pcscd"


def test_daemon_argv_passes_the_usb_reader_filter_with_E_not_the_environment():
    """#657: a variable exported around LanePcscd never reaches its pcscd -
    on systemd 255, systemd-socket-activate execs the daemon with only
    LISTEN_FDS, LISTEN_PID and what -E (--setenv) names (measured on
    ai-legion with /usr/bin/env as the service). So the USB reader filter
    rides the argv, ahead of the '--' separator (-E is the activator's
    option, not pcscd's), and a caller that owns other readers passes its
    own list."""
    def value(argv):
        i = argv.index("-E")
        name, eq, val = argv[i + 1].partition("=")
        assert eq and name == "PCSCLITE_FILTER_IGNORE_READER_NAMES"
        return val

    argv = lane_pcscd._daemon_argv("/run/x.sock", Path("/tmp/c"), ())
    assert argv.index("-E") < argv.index("--")
    assert value(argv) == lane_pcscd.USB_FILTER
    # The bench lane instances' list (pcscd-lane@<lane>.service.d/
    # override.conf), locked here: a new USB reader on the bench extends
    # it in this ONE place.
    assert lane_pcscd.USB_FILTER == "Cherry:ACS:OMNIKEY:Gemalto"
    own = lane_pcscd._daemon_argv("/run/x.sock", Path("/tmp/c"), (),
                                  usb_filter="Cherry")
    assert value(own) == "Cherry"


def test_external_reader_replaces_the_sim_and_pcscd_args_reach_both_argv_lists(tmp_path, monkeypatch):
    shim = _SubprocessShim
    shim.started = []
    monkeypatch.setattr(lane_pcscd, "subprocess", shim)
    pidfile = tmp_path / "reader.pid"
    argv = [str(_script(tmp_path / "reader.py", STUB_READER)), str(pidfile)]
    friendly = "GemPC Twin QEMU (seam test)"
    lane_dir = tmp_path / "lane"
    with lane_pcscd.LanePcscd(lane_dir, reader=argv, friendly=friendly,
                              pcscd_args=("--info",)) as lane:
        assert shim.started[0] == argv                 # launched exactly as given
        assert lane.friendly == friendly
        assert lane.port.startswith("/dev/pts/") and Path(lane.port).exists()
        conf = (lane_dir / "conf" / "reader.conf").read_text(encoding="utf-8")
        assert f'FRIENDLYNAME "{friendly}"' in conf
        assert f"DEVICENAME {lane.port}:GemPCTwin" in conf
        assert f"LIBPATH {lane_pcscd.LIBCCIDTWIN}" in conf
        lane.restart_daemon()                          # the reader must survive it
        daemons = _daemon_argvs(shim.started)
        assert len(daemons) == 2 and len(shim.started) == 3
        for d in daemons:
            assert d[d.index("--disable-polkit") + 1] == "--info"
            assert d[d.index("-c") + 1] == str(lane_dir / "conf")
            # the filter reaches the daemon LanePcscd actually starts, on
            # start AND restart alike
            assert d[d.index("-E") + 1] == \
                f"PCSCLITE_FILTER_IGNORE_READER_NAMES={lane_pcscd.USB_FILTER}"
        pid, sock = int(pidfile.read_text()), lane.sock
        assert Path(f"/proc/{pid}").exists()
    assert not Path(f"/proc/{pid}").exists()            # stopped AND reaped by __exit__
    assert not os.path.exists(sock)


def test_default_lane_still_launches_gempc_sim_with_its_sim_args(tmp_path, monkeypatch):
    shim = _SubprocessShim
    shim.started = []
    monkeypatch.setattr(lane_pcscd, "subprocess", shim)
    with lane_pcscd.LanePcscd(tmp_path, "--respond", "9000") as lane:
        assert shim.started[0] == [sys.executable, str(lane_pcscd.HERE / "gempc_sim.py"),
                                   "--respond", "9000"]
        assert lane.friendly == lane_pcscd.FRIENDLY and lane.port == "/dev/pts/7"
        daemon, = _daemon_argvs(shim.started)
        assert "--info" not in daemon                  # error-only level, as before
        assert daemon[daemon.index("--disable-polkit") + 1] == "-c"
        assert f'FRIENDLYNAME "{lane_pcscd.FRIENDLY}"' in \
            (tmp_path / "conf" / "reader.conf").read_text(encoding="utf-8")


def test_reader_and_sim_args_are_mutually_exclusive(tmp_path):
    with pytest.raises(ValueError, match="either sim args or reader="):
        lane_pcscd.LanePcscd(tmp_path, "--respond", "9000", reader=["/bin/true"])
    with pytest.raises(ValueError, match="non-empty argv"):
        lane_pcscd.LanePcscd(tmp_path, reader=[])


def test_exit_without_a_socket_is_harmless(tmp_path):
    """A caller's finally block may call __exit__ after a failed __enter__:
    sock is None then, and that must not raise."""
    lane = lane_pcscd.LanePcscd(tmp_path)
    assert lane.__exit__(None, None, None) is False


def test_failed_enter_stops_the_reader_it_started(tmp_path, monkeypatch):
    shim = _SubprocessShim
    shim.started = []
    monkeypatch.setattr(lane_pcscd, "subprocess", shim)
    pidfile = tmp_path / "reader.pid"
    argv = [str(_script(tmp_path / "reader.py", MUTE_READER)), str(pidfile)]
    with pytest.raises(AssertionError, match="gave no pty"):
        with lane_pcscd.LanePcscd(tmp_path, reader=argv):
            pass
    assert shim.started == [argv]                      # never got as far as the daemon
    assert not Path(f"/proc/{int(pidfile.read_text())}").exists()


# --------------------------------------------------- wrapper: pure parts
def test_frame_and_reply_parser_match_the_bench_bytes():
    assert qemu_reader.frame(qemu_reader.PC_TO_RDR_GET_SLOT_STATUS, 1) == BENCH_GET_SLOT_STATUS
    (reply,) = list(qemu_reader.parse_replies(BENCH_SLOT_STATUS_REPLY, qemu_reader.RDR_TO_PC_SLOTSTATUS))
    assert (reply.seq, reply.status, reply.lrc_ok) == (1, 0x02, True)
    boot_text = b"ets Jul 29 2019 12:21:46\r\nentry 0x40080578\r\n"
    wire = BENCH_GET_SLOT_STATUS + BENCH_SLOT_STATUS_REPLY      # the firmware echoes first
    assert qemu_reader.answered(boot_text + wire, {1})
    assert not qemu_reader.answered(boot_text + wire, {2})      # not an answer to our probe
    bad = bytearray(wire)
    bad[-1] ^= 0xFF
    assert not qemu_reader.answered(bytes(bad), {1})            # LRC must hold
    assert not qemu_reader.answered(wire[:-1], {1})             # incomplete frame: keep waiting


def test_qemu_argv_is_headless_snapshot_and_monitor_none(tmp_path):
    argv = qemu_reader.qemu_argv("/opt/qemu-system-xtensa", str(tmp_path / "flash.bin"))
    assert argv[:7] == ["/opt/qemu-system-xtensa", "-display", "none", "-machine", "esp32",
                        "-snapshot", "-drive"]
    assert argv[7] == f"file={tmp_path / 'flash.bin'},if=mtd,format=raw"
    assert argv[8:] == ["-serial", "pty", "-monitor", "none"]
    with pytest.raises(qemu_reader.ReaderError, match="comma"):
        qemu_reader.qemu_argv("/opt/qemu-system-xtensa", "/tmp/a,b/flash.bin")


def test_qemu_binary_comes_from_the_env_or_the_pinned_default():
    assert qemu_reader.qemu_binary({"QEMU_XTENSA": "/opt/qemu"}) == "/opt/qemu"
    assert qemu_reader.qemu_binary({}).endswith("/esp_develop_9.2.2_20260417/qemu/bin/qemu-system-xtensa")


def _fdinfo(proc: Path, pid: int, fd: str, text: str | None):
    d = proc / str(pid) / "fdinfo"
    d.mkdir(parents=True, exist_ok=True)
    if text is not None:
        (d / fd).write_text(text, encoding="ascii")


def test_tty_indexes_come_from_the_fdinfo_of_the_given_pid(tmp_path):
    proc = tmp_path / "proc"
    _fdinfo(proc, 4242, "3", "pos:\t0\nflags:\t01240002\nmnt_id:\t21\nino:\t3\ntty-index:\t84\n")
    _fdinfo(proc, 4242, "4", "pos:\t0\nflags:\t02\nmnt_id:\t21\n")          # a plain file
    _fdinfo(proc, 4242, "5", "pos:\t0\ntty-index:\tnot-a-number\n")         # unreadable: skipped
    _fdinfo(proc, 1, "3", "pos:\t0\ntty-index:\t99\n")                      # another process
    assert qemu_reader.qemu_tty_indexes(proc, 4242) == {84}
    assert qemu_reader.qemu_tty_indexes(proc, 999999) == set()


def test_pick_pty_needs_exactly_one_new_pts_owned_by_qemu():
    pick = qemu_reader.pick_pty
    assert pick(["84"], {84}) == "/dev/pts/84"
    assert pick(["84", "85"], {84}) == "/dev/pts/84"       # a concurrent pty: not ours
    assert pick(["84", "85"], {84, 85}) is None            # two candidates: refuse
    assert pick(["84"], {99}) is None                      # nothing of QEMU's: refuse
    assert pick([], set()) is None


def test_qemu_pids_by_exe_matches_file_identity_not_names(tmp_path):
    proc = tmp_path / "proc"
    (proc / "1").mkdir(parents=True)                      # no exe link: a kernel thread
    (proc / "not-a-pid").mkdir()
    mine = tmp_path / "qemu-system-xtensa"
    mine.write_bytes(b"\x7fELF")
    (tmp_path / "other").mkdir()
    foreign = tmp_path / "other" / "qemu-system-xtensa"    # same NAME, other file: not ours
    foreign.write_bytes(b"\x7fELF")
    for pid, target in (("10", foreign), ("11", mine), ("12", tmp_path / "gone"), ("13", mine)):
        (proc / pid).mkdir()
        os.symlink(target, proc / pid / "exe")
    assert qemu_reader.qemu_pids_by_exe(str(mine), proc) == [11, 13]
    assert qemu_reader.qemu_pids_by_exe(str(tmp_path / "missing"), proc) == []
    assert qemu_reader.qemu_pids_by_exe(str(mine), tmp_path / "nowhere") == []


def test_redirected_pty_is_qemu_own_announcement_line():
    out = b"char device redirected to /dev/pts/84 (label serial0)\nAdding SPI flash device\n"
    assert qemu_reader.redirected_pty(out) == "/dev/pts/84"
    assert qemu_reader.redirected_pty(b"Adding SPI flash device\n") is None


def test_raw_termios_is_libccidtwins_line_settings():
    attrs = qemu_reader.raw_termios([0, 4, 0xBF, 0xA30, [255] * 32])
    t = qemu_reader.termios
    assert attrs[0] == t.IGNBRK | t.IGNPAR
    assert attrs[1] == 0 and attrs[3] == 0                       # raw, no echo
    assert attrs[2] == (t.B115200 | t.CS8 | t.CSTOPB | t.CREAD | t.CLOCAL)   # 8N2, NOT also B38400


# ------------------------------------------- wrapper: contract, fake QEMU
# A stand-in for Espressif's qemu-system-xtensa: holds a pty master (so the
# wrapper's tty-index cross-check finds it), prints QEMU's announcement line,
# and answers GetSlotStatus the way the firmware does - echo first, then
# RDR_to_PC_SlotStatus (the BENCH_* bytes above).
FAKE_QEMU = """\
#!%s
import functools, os, pty, select, sys, time
master, slave = pty.openpty()
sys.stdout.write("char device redirected to %%s (label serial0)\\n" %% os.ttyname(slave))
sys.stdout.flush()
time.sleep(0.3)                               # a "boot": answers only from here on
while True:
    select.select([master], [], [], None)
    data = os.read(master, 4096)
    if len(data) == 13 and data[:3] == b"\\x03\\x06\\x65":
        body = b"\\x03\\x06\\x81" + data[3:7] + b"\\x00" + data[8:9] + b"\\x02\\x00\\x00"
        os.write(master, data + body + bytes([functools.reduce(lambda a, b: a ^ b, body, 0)]))
""" % sys.executable


def _sparse_image(path: Path) -> Path:
    """A 4 MB file that occupies no disk (the wrapper insists on the size)."""
    with open(path, "wb") as fh:
        fh.truncate(qemu_reader.IMAGE_SIZE)
    return path


def _gone(pid: int) -> bool:
    return not Path(f"/proc/{pid}").exists()


def _wait_gone(pid: int, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and not _gone(pid):
        time.sleep(0.05)
    return _gone(pid)


def _wrapper_cmd(exe: Path, image: Path, pidfile: Path, log: Path, ready_timeout="10") -> list[str]:
    return [sys.executable, str(WRAPPER), str(image), "--ready-timeout", str(ready_timeout),
            "--pidfile", str(pidfile), "--log", str(log)]


def test_wrapper_stdout_contract_signals_and_identity_with_a_fake_qemu(tmp_path):
    exe = _script(tmp_path / "qemu-system-xtensa", FAKE_QEMU)
    image = _sparse_image(tmp_path / "flash.bin")
    pidfile, log = tmp_path / "qemu.pid", tmp_path / "wrapper.log"
    proc = subprocess.Popen(_wrapper_cmd(exe, image, pidfile, log),
                            env=dict(os.environ, QEMU_XTENSA=str(exe)),
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)
    try:
        line = proc.stdout.readline().strip()            # blocks until the "firmware" answers
        assert line.startswith("/dev/pts/"), f"first stdout line was {line!r}"
        time.sleep(0.3)
        assert proc.poll() is None, "the wrapper must live as long as QEMU does"
        qemu_pid = int(pidfile.read_text())
        # (a script's /proc/<pid>/exe is its interpreter, so identity-by-exe is
        # covered on the fake /proc tree above, not here)
        assert qemu_reader.qemu_tty_indexes("/proc", qemu_pid)   # the pty is the fake's own
        assert Path(line).exists()
        proc.terminate()                                  # what lane_pcscd._stop does
        assert proc.wait(timeout=10) in (0, qemu_reader.EXIT_STOPPED)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
    assert _wait_gone(qemu_pid), "QEMU outlived the wrapper's SIGTERM"
    assert proc.stdout.read() == "", "something other than the pty line reached stdout"
    text = log.read_text(encoding="utf-8")
    assert "firmware answered RDR_to_PC_SlotStatus" in text
    assert "line agrees" in text and f"forwarded_signal={signal.SIGTERM}" in text
    assert "ERROR" not in text


def test_wrapper_stops_qemu_when_its_launcher_dies(tmp_path):
    """pytest-timeout's thread method exits the test process without running
    any finally block: the wrapper must not leave a QEMU behind then."""
    exe = _script(tmp_path / "qemu-system-xtensa", FAKE_QEMU)
    image = _sparse_image(tmp_path / "flash.bin")
    pidfile, log = tmp_path / "qemu.pid", tmp_path / "wrapper.log"
    launcher = (
        "import subprocess, sys\n"
        "p = subprocess.Popen(sys.argv[1:], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE)\n"
        "p.stdout.readline()\n"                                   # the wrapper announced its pty
        "sys.exit(0)\n")                                          # ... and its launcher is gone
    r = subprocess.run([sys.executable, "-c", launcher, *_wrapper_cmd(exe, image, pidfile, log)],
                       env=dict(os.environ, QEMU_XTENSA=str(exe)), capture_output=True, text=True,
                       timeout=60, check=False)
    assert r.returncode == 0, r.stderr[-800:]
    assert _wait_gone(int(pidfile.read_text())), "QEMU outlived its dead launcher"


def test_wrapper_refuses_a_missing_or_unpadded_image_before_starting_qemu(tmp_path):
    exe = _script(tmp_path / "qemu-system-xtensa", FAKE_QEMU)
    small = tmp_path / "small.bin"
    small.write_bytes(b"\xff" * 1024)
    for image, want in ((tmp_path / "absent.bin", "not a readable file"), (small, "1024 bytes")):
        r = subprocess.run(_wrapper_cmd(exe, image, tmp_path / "qemu.pid", tmp_path / "wrapper.log"),
                           env=dict(os.environ, QEMU_XTENSA=str(exe)), capture_output=True,
                           text=True, timeout=30, check=False)
        assert r.returncode == 2 and r.stdout == "", (r.returncode, r.stdout, r.stderr[-500:])
        assert r.stderr.startswith("qemu_reader: ") and want in r.stderr, r.stderr
        assert not (tmp_path / "qemu.pid").exists()


def test_wrapper_reports_a_qemu_whose_uart_never_answers(tmp_path):
    """The readiness handshake is what stands between pcscd and a firmware
    that is still booting: a silent UART0 must fail loudly, with its bytes."""
    silent = _script(tmp_path / "qemu-system-xtensa", FAKE_QEMU.replace("if len(data) == 13", "if False"))
    image = _sparse_image(tmp_path / "flash.bin")
    pidfile = tmp_path / "qemu.pid"
    t0 = time.monotonic()
    r = subprocess.run(_wrapper_cmd(silent, image, pidfile, tmp_path / "wrapper.log", ready_timeout=2),
                       env=dict(os.environ, QEMU_XTENSA=str(silent)), capture_output=True,
                       text=True, timeout=60, check=False)
    elapsed = time.monotonic() - t0
    assert r.returncode == 2 and r.stdout == "", (r.returncode, r.stdout, r.stderr[-500:])
    assert 1.5 < elapsed < 30, f"the readiness timeout did not bound the wait: {elapsed:.1f} s"
    assert r.stderr.startswith("qemu_reader: the firmware never answered PC_to_RDR_GetSlotStatus")
    assert "probes sent)" in r.stderr and "raw bytes from UART0" in r.stderr, r.stderr
    assert not Path(f"/proc/{pidfile.read_text().strip()}").exists(), "the QEMU was left running"


# ------------------------------------------------------ safety-rule locks
FORBIDDEN = ("systemctl", "modprobe", "rmmod", "pkill", "killall", "pgrep", "apt-get", "apt install",
             "pip install", "udevadm", "/dev/ttyUSB", "/dev/ttyACM", "usbip")


def _code_lines(path: Path) -> str:
    return "\n".join(line.split("#", 1)[0] for line in path.read_text(encoding="utf-8").splitlines())


def test_the_rig_never_touches_the_host_itself():
    """The bench rules, as a test: no service control, no module loads, no
    package installs, no name-pattern process lookups or kills, no real
    reader ports - anywhere in the code lines of the wrapper and the recipe."""
    for path in (WRAPPER, IMAGE_SCRIPT):
        hits = [tok for tok in FORBIDDEN if tok in _code_lines(path)]
        assert hits == [], f"{path.name}: forbidden host-touching commands {hits}"
    assert qemu_reader.READY_TIMEOUT == 90.0 and qemu_reader.EXIT_STOPPED == 143
    assert qemu_reader.MACHINE == "esp32"


def test_bench_expectations_are_locked():
    """The identity the lane asserts on is the firmware's own constant, and it
    is still the one libccidtwin logged on the bench."""
    assert firmware_version() == BENCH_FIRMWARE
    assert DIAGNOSTICS_SIZE == 28


# ------------------------------------------------------ the gated lane
# Runs in a child (its own pcscd context); prints ONE json object.
CLIENT = r'''
import json, sys, time, traceback
from smartcard import scard
FRIENDLY, WAIT = sys.argv[1], float(sys.argv[2])
res = {}

def unwrap(r):
    return (r[0], list(r[1:])) if isinstance(r, (list, tuple)) else (r, [])

def secs(t0):
    return round(time.monotonic() - t0, 3)

try:
    rv, rest = unwrap(scard.SCardEstablishContext(scard.SCARD_SCOPE_USER))
    ctx = rest[0]
    # (a) enumerate. The lane's daemon starts on this very connection, and
    # pyscard raises SystemError from SCardListReaders while no reader exists.
    t0, polls, readers, error = time.monotonic(), 0, [], None
    while True:
        polls += 1
        try:
            rv_l, rest = unwrap(scard.SCardListReaders(ctx, []))
            readers, error = [str(r) for r in (rest[0] if rest else [])], None
        except Exception as e:
            rv_l, readers, error = None, [], repr(e)[:160]
        if any(FRIENDLY in r for r in readers) or time.monotonic() - t0 > WAIT:
            break
        time.sleep(0.2)
    res["enumerate"] = {"rv": rv_l, "readers": readers, "polls": polls, "error": error,
                        "seconds": secs(t0)}
    hits = [r for r in readers if FRIENDLY in r]
    if len(hits) != 1:
        raise RuntimeError("expected exactly one reader matching %r, pcscd lists %r" % (FRIENDLY, readers))
    reader = hits[0]
    # (d) the reader's status through pcscd's own event loop
    t0 = time.monotonic()
    rv, rest = unwrap(scard.SCardGetStatusChange(ctx, 0, [(reader, scard.SCARD_STATE_UNAWARE)]))
    row = rest[0][0] if rest and rest[0] else None
    state = row[1] if row else None
    res["status"] = {"rv": rv, "seconds": secs(t0), "state": state, "atr": list(row[2]) if row else None}
    # ... and a 1 s wait for a change on a stable card-less reader
    t0 = time.monotonic()
    rv, rest = unwrap(scard.SCardGetStatusChange(ctx, 1000, [(reader, state or 0)]))
    row = rest[0][0] if rest and rest[0] else None
    res["status_wait"] = {"rv": rv, "seconds": secs(t0), "state": row[1] if row else None}
    # (c) the host's card connect
    t0 = time.monotonic()
    rv, rest = unwrap(scard.SCardConnect(ctx, reader, scard.SCARD_SHARE_SHARED,
                                          scard.SCARD_PROTOCOL_T0 | scard.SCARD_PROTOCOL_T1))
    res["connect_shared"] = {"rv": rv, "seconds": secs(t0)}
    # (d) SCardStatus needs a handle: a direct one is the card-less kind
    t0 = time.monotonic()
    rv, rest = unwrap(scard.SCardConnect(ctx, reader, scard.SCARD_SHARE_DIRECT, scard.SCARD_PROTOCOL_RAW))
    res["connect_direct"] = {"rv": rv, "seconds": secs(t0)}
    if rv == 0:
        handle = rest[0]
        rv, rest = unwrap(scard.SCardStatus(handle))
        res["status_direct"] = {"rv": rv, "state": rest[1] if len(rest) > 1 else None,
                                "protocol": rest[2] if len(rest) > 2 else None,
                                "atr_len": len(rest[3]) if len(rest) > 3 else None}
        # evidence only: the firmware's diagnostics struct through the real driver
        rv, rest = unwrap(scard.SCardControl(handle, scard.SCARD_CTL_CODE(1), [0xD0]))
        data = bytes(rest[0]) if rest and rest[0] is not None else b""
        res["escape_d0"] = {"rv": rv, "length": len(data), "hex": data.hex()}
        scard.SCardDisconnect(handle, scard.SCARD_LEAVE_CARD)
    scard.SCardReleaseContext(ctx)
except Exception:
    res["error"] = traceback.format_exc()[-1500:]
print(json.dumps(res))
'''


def _rv(x) -> int:
    v = (x or {}).get("rv")
    return v if isinstance(v, int) else -1


def _rows_from(client: dict) -> list[tuple[str, bool, str]]:
    """(name, ok, evidence) for every client check; a missing step is a failed row."""
    rows = []
    if "error" in client:
        rows.append(("client ran without an error", False, client["error"]))
    e = client.get("enumerate", {})
    hits = [r for r in e.get("readers", []) if FRIENDLY in r]
    rows.append(("(a) exactly one reader matching the lane's friendly name", len(hits) == 1,
                 f"pcscd lists {e.get('readers')!r} after {e.get('polls')} poll(s), {e.get('seconds')} s; "
                 f"matching={[r for r in hits]!r}; ListReaders rv=0x{_rv(e):08X} last error={e.get('error')!r}"))
    if len(hits) != 1:
        return rows                                   # nothing below can be trusted
    s, w = client.get("status") or {}, client.get("status_wait") or {}
    s_state = s.get("state") if isinstance(s.get("state"), int) else -1
    w_state = w.get("state") if isinstance(w.get("state"), int) else -1
    ok_status = _rv(s) == SCARD_S_SUCCESS and s_state & SCARD_STATE_EMPTY \
        and not s_state & (SCARD_STATE_UNAVAILABLE | SCARD_STATE_UNKNOWN) and s.get("atr") in ([], None) \
        and _rv(w) == SCARD_E_TIMEOUT and w_state & ~SCARD_STATE_CHANGED == s_state & ~SCARD_STATE_CHANGED
    rows.append(("(d) reader status through pcscd (GetStatusChange + a 1 s wait)", ok_status,
                 f"GetStatusChange(0): rv=0x{_rv(s):08X} dwEventState=0x{s_state & 0xFFFFFFFF:02X} "
                 f"ATR={s.get('atr')!r} in {s.get('seconds')} s; GetStatusChange(1000 ms): rv=0x{_rv(w):08X} "
                 f"state=0x{w_state & 0xFFFFFFFF:02X} after {w.get('seconds')} s (want EMPTY set, "
                 f"UNAVAILABLE/UNKNOWN clear, the wait timing out 0x{SCARD_E_TIMEOUT:08X} with the state unchanged)"))
    c = client.get("connect_shared") or {}
    rows.append(("(c) SCardConnect -> clean card-less result, promptly",
                 _rv(c) == SCARD_E_NO_SMARTCARD and 0 <= c.get("seconds", -1) <= CONNECT_MAX_SECONDS,
                  f"SCardConnect(shared, T0|T1): rv=0x{_rv(c):08X} after {c.get('seconds')} s "
                  f"(want 0x{SCARD_E_NO_SMARTCARD:08X} SCARD_E_NO_SMARTCARD within {CONNECT_MAX_SECONDS} s: "
                  f"QEMU models no I2C/MFRC522, so the real firmware answers the power-on with 'no card' "
                  f"instead of hanging)"))
    # Same card-less criterion as the Renode rig (run_f469_usbip.py
    # check_cardless): a status call that succeeds with an EMPTY ATR.
    # dwReaderState/dwProtocol are reported, not judged: pcsc-lite's
    # SCardStatus does not use the GetStatusChange bit meanings there
    # (bench 2026-12-03: 2 and 4 = SCARD_PROTOCOL_RAW on this host).
    d, sd = client.get("connect_direct") or {}, client.get("status_direct") or {}
    ok_direct = _rv(d) == SCARD_S_SUCCESS and _rv(sd) == SCARD_S_SUCCESS and sd.get("atr_len") == 0
    rows.append(("(d) SCardStatus through pcscd (direct handle)", ok_direct,
                 f"SCardConnect(direct, RAW): rv=0x{_rv(d):08X}; SCardStatus: rv=0x{_rv(sd):08X} "
                 f"dwReaderState={sd.get('state')!r} dwProtocol={sd.get('protocol')!r} "
                 f"ATR bytes={sd.get('atr_len')!r} (want success and 0 ATR bytes: clean 'no card')"))
    esc = client.get("escape_d0") or {}
    rows.append(("(evidence) Escape 0xD0 diagnostics through pcscd", True,
                 f"SCardControl(SCARD_CTL_CODE(1), [D0]): rv=0x{_rv(esc):08X} {esc.get('length')!r} bytes "
                 f"{esc.get('hex', '')!r} (the lane asserts nothing here: the host driver's ifdDriverOptions "
                 f"decides whether escapes are allowed)"))
    return rows


def _pids_with_argv_element(element: str) -> list[int]:
    """Processes whose argv contains `element` verbatim - the lane's own
    reader.conf dir, unique to this test run. A read of /proc, never a kill."""
    pids = []
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            argv = Path("/proc", name, "cmdline").read_bytes().split(b"\0")
        except OSError:
            continue
        if element.encode() in argv:
            pids.append(int(name))
    return sorted(pids)


def unix_listeners(proc_net: str | Path = "/proc/net/unix") -> dict[str, set[int]]:
    """Path -> inodes of the AF_UNIX sockets LISTENING on it (/proc/net/unix).

    Listening sockets only: the connections a daemon ACCEPTS carry the same
    local path, so including them would make the set change with unrelated
    client traffic."""
    out: dict[str, set[int]] = {}
    with open(proc_net, encoding="ascii", errors="replace") as fh:
        next(fh, None)                               # the header
        for line in fh:
            f = line.split()
            if len(f) >= 8 and f[5] == "01" and f[7].startswith("/"):   # St=01 LISTEN; unnamed sockets carry no path
                out.setdefault(f[7], set()).add(int(f[6]))
    return out


def socket_inodes(pid: int, proc: str | Path = "/proc") -> set[int]:
    """Inodes of the sockets process `pid` holds (/proc/<pid>/fd)."""
    try:
        fds = os.listdir(os.path.join(proc, str(pid), "fd"))
    except OSError:
        return set()
    out = set()
    for fd in fds:
        try:
            m = re.fullmatch(r"socket:\[(\d+)\]", os.readlink(os.path.join(proc, str(pid), "fd", fd)))
        except OSError:
            continue                                  # a fd that closed or is not a socket
        if m:
            out.add(int(m.group(1)))
    return out


PROC_NET_UNIX = """\
Num       RefCount Protocol Flags    Type St Inode Path
0000000000000000: 00000002 00000000 00010000 0001 01 10763 /run/pcscd/pcscd.comm
0000000000000001: 00000002 00000000 00000000 0001 03 334067519 /run/pcscd-lane-7.sock
0000000000000002: 00000002 00000000 00010000 0001 01 334067518 /run/pcscd-lane-7.sock
0000000000000003: 00000002 00000000 00000000 0002 01 55
0000000000000004: 00000002 00000000 00000000 0001 01 56 @/abstract
0000000000000005: 00000002 00000000 00000000 0001 03 263196571 /run/pcscd/pcscd.comm
"""


def test_unix_listeners_see_only_sockets_listening_on_a_path(tmp_path):
    """Bench shapes (2026-12-03): pcscd's accepted connections carry the
    listener's path; a datagram and an abstract socket are not path listeners."""
    f = tmp_path / "unix"
    f.write_text(PROC_NET_UNIX, encoding="ascii")
    assert unix_listeners(f) == {SYSTEM_PCSCD_SOCK: {10763},
                                 "/run/pcscd-lane-7.sock": {334067518}}


def test_socket_inodes_reads_the_sockets_of_one_pid(tmp_path):
    proc = tmp_path / "proc"
    (proc / "42" / "fd").mkdir(parents=True)
    os.symlink("socket:[334067518]", proc / "42" / "fd" / "3")
    os.symlink("/dev/null", proc / "42" / "fd" / "0")
    (proc / "42" / "fd" / "9").write_text("x", encoding="ascii")   # not a socket: skipped
    assert socket_inodes(42, proc) == {334067518}
    assert socket_inodes(999, proc) == set()


def _reap(pid: int) -> str:
    """The safety net for a QEMU the lane failed to stop: TERM then KILL, only
    this pid, only while it still runs the QEMU binary (identity, not name)."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        if pid not in qemu_reader.qemu_pids_by_exe(QEMU):
            break
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            break
        if _wait_gone(pid, timeout=5.0):
            break
    return "gone" if _gone(pid) else "STILL RUNNING"


@pytest.mark.timeout(240)
@gated
def test_real_esp32_firmware_serves_ccid_card_less_to_a_pcscd_lane(tmp_path):
    """Boots the unmodified m5stick serial-CCID image in Espressif's QEMU and
    puts a private pcscd lane (real libccidtwin) on its UART0. The system
    pcscd, the bench readers and other lanes' QEMUs are never touched."""
    pytest.importorskip("smartcard")
    if not lane_pcscd.pcscd_available():
        pytest.skip("pcscd / libccidtwin not installed")
    fw = firmware_version()
    pidfile, wlog, conf_dir = tmp_path / "qemu.pid", tmp_path / "qemu-reader.log", str(tmp_path / "conf")
    reader = [sys.executable, str(WRAPPER), os.path.abspath(IMAGE),
              "--pidfile", str(pidfile), "--log", str(wlog)]
    qemu_before = set(qemu_reader.qemu_pids_by_exe(QEMU))     # other lanes' xtensa QEMUs: left alone
    system_before = (os.path.exists(SYSTEM_PCSCD_SOCK),
                     unix_listeners().get(SYSTEM_PCSCD_SOCK, set()))
    client, client_error, t0 = {}, "", time.monotonic()
    daemon_live, held = [], []
    try:
        with lane_pcscd.LanePcscd(tmp_path, reader=reader, friendly=FRIENDLY,
                                  pcscd_args=("--info",)) as lane:
            port, sock = lane.port, lane.sock
            try:
                r = subprocess.run([sys.executable, "-c", CLIENT, FRIENDLY, "30"], env=lane.env(),
                                   capture_output=True, text=True, errors="replace", timeout=120, check=False)
                client = json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {}
                client_error = r.stderr[-800:] if r.stderr.strip() else ""
            except (subprocess.TimeoutExpired, IndexError, ValueError) as exc:
                client, client_error = {}, f"{type(exc).__name__}: {exc}"
            # while the lane is UP: does its daemon hold a socket on the system path?
            daemon_live = _pids_with_argv_element(conf_dir)
            system_inodes = unix_listeners().get(SYSTEM_PCSCD_SOCK, set())
            held = sorted(set().union(*(socket_inodes(p) for p in daemon_live)) & system_inodes)
    except AssertionError as exc:                    # the lane never came up: show why
        wtext = wlog.read_text(encoding="utf-8", errors="replace") if wlog.exists() else "(no wrapper log)"
        raise AssertionError(f"{exc}\n--- qemu_reader log:\n{wtext}") from exc
    wall = time.monotonic() - t0

    # ---- (b) the lane pcscd's own log: the driver asked, the firmware answered
    log = Path(lane.daemon_log).read_text(encoding="utf-8", errors="replace")
    firmware_lines = [l for l in log.splitlines() if "Firmware: " in l]
    rows = _rows_from(client)
    rows.insert(1, ("(b) lane pcscd logged the firmware's identity",
                    len(firmware_lines) == 1 and f"Firmware: {fw}" in firmware_lines[0],
                    f"Firmware lines={firmware_lines!r} (want exactly `Firmware: {fw}`: the answer to "
                    f"Escape 0x02 = {FIRMWARE_HANDLER_RS} FIRMWARE_VERSION); driver lines: "
                    f"{[l for l in log.splitlines() if 'GemPC' in l or 'slot(s)' in l][:6]!r}"))

    # ---- (e) cleanup, verified by identity
    qemu_pid = int(pidfile.read_text()) if pidfile.exists() else None
    qemu_after = set(qemu_reader.qemu_pids_by_exe(QEMU))
    leftover = sorted(qemu_after - qemu_before)
    ours_alive = qemu_pid is not None and qemu_pid in qemu_after
    recovered = f" (RECOVERED by the test: TERM/KILL pid {qemu_pid} -> {_reap(qemu_pid)})" if ours_alive else ""
    daemon_pids = _pids_with_argv_element(conf_dir)
    socket_gone = not os.path.exists(sock)
    pid_gone = qemu_pid is not None and _gone(qemu_pid)
    rows.append(("(e) cleanup verified: no QEMU of ours, lane daemon and socket gone",
                 pid_gone and not ours_alive and not leftover and not daemon_pids and socket_gone,
                 f"our QEMU pid {qemu_pid} (wrapper pid file) gone={pid_gone}; xtensa-QEMU pids "
                 f"now={sorted(qemu_after)} vs before={sorted(qemu_before)} -> leftover={leftover}; "
                 f"processes with our reader.conf dir in argv={daemon_pids}; lane socket {sock} "
                 f"exists={not socket_gone}{recovered}"))

    # ---- the bench rule, checked rather than promised: the system pcscd's
    # socket is neither bound by the lane daemon nor different afterwards.
    system_after = (os.path.exists(SYSTEM_PCSCD_SOCK),
                    unix_listeners().get(SYSTEM_PCSCD_SOCK, set()))
    rows.append(("(safety) the SYSTEM pcscd socket was left exactly as found",
                 system_after == system_before and not held,
                 f"{SYSTEM_PCSCD_SOCK} (exists, LISTENING socket inodes) before={system_before!r} "
                 f"after={system_after!r}; inodes of it held by the lane daemon (pids {daemon_live}) "
                 f"while up={held} (want none: a socket-activated pcscd never binds the system path)"))
    table = "\n".join(f"{'PASS' if ok else 'FAIL'}  {name}\n        {evidence}" for name, ok, evidence in rows)
    wtext = wlog.read_text(encoding="utf-8", errors="replace") if wlog.exists() else "(no wrapper log)"
    tail = "\n".join(log.splitlines()[-40:])
    print(f"\n{table}\n--- lane {wall:.1f} s, reader port {port}; client stderr: {client_error[-300:]!r}"
          f"\n--- qemu_reader log:\n{wtext}\n--- lane pcscd log tail:\n{tail}")
    failed = [name for name, ok, _ in rows if not ok]
    assert not failed, (f"QEMU lane checks failed: {failed}\n{table}\nclient stderr: {client_error[-800:]!r}"
                        f"\n--- qemu_reader log:\n{wtext}\n--- lane pcscd log (last 40 lines):\n{tail}")
