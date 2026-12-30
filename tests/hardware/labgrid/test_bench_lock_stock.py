"""The bench lock is the tollgate-lab stock; ccid keeps only an adapter.

Amperstrand/tollgate-lab#38 (ops#658 lane B): the flock is
``tollgate_lab.hardware.bench_lock.acquire_bench_lock`` and
``bench.bench_lock()`` is ccid's POLICY around it — the path, the
refusal the sessions read, and never a run without a lock. The copy that
lived in bench.py is retired.

Every test here redirects ``bench.BENCH_LOCK_PATH`` into a temporary
directory first; the live ``/tmp/amperstrand-bench.lock`` is never
opened, and the second sessions are child processes handed that same
path. The umask (0o666) and read-only-file cases are NOT repeated: they
live in test_bench_coordination.py and run through this adapter since
the copy was removed.

Run: python3 -m unittest tests/hardware/labgrid/test_bench_lock_stock.py
(also collected by pytest). No hardware required. Needs tollgate-lab at
the pinned ref (tools/hil/requirements-bench.txt) — absent, the lock
tests ERROR with the remedy, which is the adapter refusing, not a gap.
"""

from __future__ import annotations

import fcntl
import os
import select
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import bench  # noqa: E402

LABGRID_DIR = Path(__file__).resolve().parent

# A second session, through the SAME adapter: takes the lock on the path
# it is handed, says "held" once it has it, keeps it `hold_s`, exits.
_HOLDER = r"""
import sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import bench
bench.BENCH_LOCK_PATH = Path(sys.argv[2])
with bench.bench_lock():
    sys.stdout.write("held\n")
    sys.stdout.flush()
    time.sleep(float(sys.argv[3]))
"""

# A holder that writes NO note (the shape of a pre-#37 copy, or of any
# session that flocks the file without announcing itself).
_BARE_HOLDER = r"""
import fcntl, os, sys, time
fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o666)
fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
sys.stdout.write("held\n")
sys.stdout.flush()
time.sleep(float(sys.argv[2]))
"""

# The adapter with the stock genuinely absent: site-packages dropped from
# the path (bench.py itself is stdlib-only, so it still imports).
_NO_STOCK = r"""
import sys
from pathlib import Path
sys.path = [p for p in sys.path if "site-packages" not in p and "dist-packages" not in p]
sys.path.insert(0, sys.argv[1])
import bench
bench.BENCH_LOCK_PATH = Path(sys.argv[2])
try:
    with bench.bench_lock():
        print("ENTERED")
except Exception as e:
    print(f"REFUSED {type(e).__name__}: {e}")
"""


@contextmanager
def _redirect(tmp, name="bench.lock"):
    """Point the adapter at a lock file under `tmp` for the duration."""
    with _at(Path(tmp) / name) as lock:
        yield lock


@contextmanager
def _at(path):
    """Point the adapter at exactly `path` for the duration."""
    orig = bench.BENCH_LOCK_PATH
    bench.BENCH_LOCK_PATH = Path(path)
    try:
        yield Path(path)
    finally:
        bench.BENCH_LOCK_PATH = orig


def _start(script, *args):
    """Run `script` as a second session; return (proc, fd) once it says
    'held' — or fail with what it printed instead."""
    proc = subprocess.Popen(
        [sys.executable, "-c", script, *(str(a) for a in args)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    buf = b""
    deadline = time.monotonic() + 60
    fd = proc.stdout.fileno()
    while time.monotonic() < deadline and b"\n" not in buf:
        ready, _, _ = select.select([fd], [], [], 0.2)
        if ready:
            chunk = os.read(fd, 256)
            if not chunk:
                break
            buf += chunk
    if buf.split(b"\n", 1)[0].strip() != b"held":
        proc.kill()
        proc.wait(timeout=10)
        err = proc.stderr.read().decode(errors="replace")
        _close_pipes(proc)
        raise AssertionError(
            f"second session never took the lock: stdout={buf!r} "
            f"stderr={err.strip()[-600:]!r}")
    return proc


def _finish(proc):
    """Reap a second session (its exit IS the release) and close its pipes."""
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
    finally:
        _close_pipes(proc)


def _close_pipes(proc):
    for pipe in (proc.stdout, proc.stderr):
        pipe.close()


def _fd_count():
    return len(os.listdir("/proc/self/fd"))


def _is_locked_by_someone_else(path):
    """True when another descriptor of this process cannot take the flock."""
    fd = os.open(path, os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


class TheLockIsTheStock(unittest.TestCase):
    """Regression: fails on the local copy, passes on the adapter."""

    def test_bench_py_carries_no_lock_implementation_of_its_own(self):
        src = (LABGRID_DIR / "bench.py").read_text()
        self.assertNotIn(
            "fcntl", src,
            "bench.py flocks by itself again — the stock is the one home")
        self.assertIn("from tollgate_lab.hardware.bench_lock import", src,
                      "the lock must be taken through the stock")

    def test_the_lock_handed_out_is_the_stock_object_on_ccids_path(self):
        from tollgate_lab.hardware.bench_lock import BenchLock, read_bench_lock
        with tempfile.TemporaryDirectory() as td, _redirect(td) as lock:
            with bench.bench_lock() as held:
                self.assertIsInstance(held, BenchLock)
                self.assertEqual(Path(held.path), lock, "landed on ccid's path")
                self.assertEqual(held.holder["project"], "ccid-firmware-rs")
                self.assertEqual(held.holder["pid"], str(os.getpid()))
                self.assertTrue(_is_locked_by_someone_else(lock))
                self.assertEqual(read_bench_lock(lock)["pid"], str(os.getpid()))
            # released on exit, and release is idempotent
            self.assertEqual(held.fd, -1)
            held.release()
            self.assertFalse(_is_locked_by_someone_else(lock))

    def test_the_policy_path_is_the_stocks_own_default_file(self):
        # One lock, one home: ccid's path, as a stock name, IS the stock's
        # default (`amperstrand-bench` -> /tmp/amperstrand-bench.lock), so
        # every project flocks the same inode.
        self.assertEqual(str(bench.BENCH_LOCK_PATH), "/tmp/amperstrand-bench.lock")
        self.assertEqual(bench._stock_name(bench.BENCH_LOCK_PATH), "amperstrand-bench")
        with tempfile.TemporaryDirectory() as td:
            lock = Path(td) / "sub" / "bench.lock"
            self.assertEqual(Path(f"/tmp/{bench._stock_name(lock)}.lock"), lock)
        # A path off /tmp still resolves to itself through the stock's join.
        off = Path("/nonexistent-ccid-adapter-test/x/bench.lock")
        self.assertEqual(
            os.path.realpath(f"/tmp/{bench._stock_name(off)}.lock"), str(off))


class ContentionAcrossProcesses(unittest.TestCase):

    def test_a_held_lock_refuses_a_second_session_at_once_naming_the_holder(self):
        with tempfile.TemporaryDirectory() as td, _redirect(td) as lock:
            holder = _start(_HOLDER, LABGRID_DIR, lock, 1.5)
            try:
                t0 = time.monotonic()
                with self.assertRaises(bench.BenchLockHeld) as refused:
                    with bench.bench_lock():
                        self.fail("a held lock was entered")
                self.assertLess(time.monotonic() - t0, 1.0,
                                "timeout_s=0 must not wait")
                msg = str(refused.exception)
                # ccid's refusal and remedy, kept:
                self.assertIn("bench flock held by another session (bolty-rs / "
                              "micronuts / ccid)", msg)
                self.assertIn(str(lock), msg)
                # ...and now the holder, from the stock's note on the file:
                self.assertIn(f"pid {holder.pid}", msg)
                self.assertIn("project ccid-firmware-rs", msg)
                self.assertIsNone(holder.poll(), "the refusal left the holder be")
            finally:
                _finish(holder)
            # The holder exited: its stale file (with its stale note) stays,
            # and must not block — flocks die with the holder.
            self.assertTrue(lock.exists())
            t0 = time.monotonic()
            with bench.bench_lock():
                pass
            self.assertLess(time.monotonic() - t0, 1.0)

    def test_a_waiter_takes_the_lock_once_the_holder_exits(self):
        with tempfile.TemporaryDirectory() as td, _redirect(td) as lock:
            holder = _start(_HOLDER, LABGRID_DIR, lock, 1.5)
            try:
                t0 = time.monotonic()
                with bench.bench_lock(timeout_s=20):
                    self.assertGreaterEqual(time.monotonic() - t0, 1.0,
                                            "waited for the holder, not around it")
            finally:
                _finish(holder)

    def test_an_empty_note_still_excludes_the_flock_is_the_truth(self):
        # A holder that wrote nothing (no session, no pid) is still a holder.
        with tempfile.TemporaryDirectory() as td, _redirect(td) as lock:
            holder = _start(_BARE_HOLDER, lock, 1.5)
            try:
                self.assertEqual(lock.read_text(), "", "the note is empty")
                with self.assertRaises(bench.BenchLockHeld) as refused:
                    with bench.bench_lock():
                        self.fail("entered on an empty note")
                self.assertIn("bench flock held by another session", str(refused.exception))
            finally:
                _finish(holder)
            with bench.bench_lock():
                pass  # and acquires once that holder is gone


class TimeoutAndCleanup(unittest.TestCase):

    def test_timeout_refuses_and_holds_nothing_afterwards(self):
        with tempfile.TemporaryDirectory() as td, _redirect(td) as lock:
            holder = _start(_HOLDER, LABGRID_DIR, lock, 2.5)
            try:
                fds = _fd_count()
                t0 = time.monotonic()
                with self.assertRaises(bench.BenchLockHeld):
                    with bench.bench_lock(timeout_s=0.7):
                        self.fail("entered without the lock")
                waited = time.monotonic() - t0
                self.assertGreaterEqual(waited, 0.7, "waited out its timeout")
                self.assertLess(waited, 2.0, "gave up while the holder still held")
                self.assertEqual(_fd_count(), fds,
                                 "the refused attempt left no descriptor open")
                self.assertIsNone(holder.poll())
            finally:
                _finish(holder)
            t0 = time.monotonic()
            with bench.bench_lock():
                pass
            self.assertLess(time.monotonic() - t0, 1.0,
                            "nothing of ours was left holding the file")

    def test_released_when_the_body_raises(self):
        with tempfile.TemporaryDirectory() as td, _redirect(td) as lock:
            with self.assertRaises(RuntimeError):
                with bench.bench_lock():
                    self.assertTrue(_is_locked_by_someone_else(lock))
                    raise RuntimeError("a leg blew up under the lock")
            self.assertFalse(_is_locked_by_someone_else(lock),
                             "the exception released the lock")
            with bench.bench_lock():
                pass

    def test_released_when_pytest_closes_the_fixture(self):
        # conftest.py's shape: a generator fixture holds the lock across a
        # yield; pytest closes that generator at teardown (GeneratorExit).
        def fixture():
            with bench.bench_lock():
                yield True

        with tempfile.TemporaryDirectory() as td, _redirect(td) as lock:
            gen = fixture()
            self.assertIs(next(gen), True)
            self.assertTrue(_is_locked_by_someone_else(lock))
            gen.close()
            self.assertFalse(_is_locked_by_someone_else(lock))
            with bench.bench_lock():
                pass


class PermissionFallback(unittest.TestCase):
    """The 0o444 case is in test_bench_coordination.py; this is the other
    half of 2026-12-20 — a file that is not ours to chmod either."""

    def test_a_file_this_user_can_neither_write_nor_chmod_is_still_locked(self):
        with tempfile.TemporaryDirectory() as td, _redirect(td) as lock:
            foreign = "session: root@bench\npid: 1\nproject: bolty-rs\n"
            lock.write_text(foreign)
            lock.chmod(0o600)  # its owner's mode; not ours to change
            real_open = os.open

            def no_writable_open(path, flags, *args, **kwargs):
                if (os.fspath(path) == os.fspath(lock)
                        and flags & os.O_ACCMODE == os.O_RDWR):
                    raise PermissionError(13, "Permission denied (simulated)")
                return real_open(path, flags, *args, **kwargs)

            os.open = no_writable_open
            try:
                with bench.bench_lock() as held:
                    self.assertEqual(held.holder, {}, "read-only: no note of ours")
                    self.assertTrue(_is_locked_by_someone_else(lock))
            finally:
                os.open = real_open
            self.assertEqual(lock.read_text(), foreign,
                             "the note on the file is left as its owner wrote it")
            self.assertEqual(stat.S_IMODE(lock.stat().st_mode), 0o600,
                             "and its mode as its owner set it")


class FailClosed(unittest.TestCase):

    def test_an_unusable_policy_path_refuses_before_touching_any_file(self):
        for bad in (Path(""), Path("relative.lock"), Path("/tmp/no-suffix-here")):
            with _at(bad):
                with self.assertRaises(bench.BenchLockUnavailable) as refused:
                    with bench.bench_lock():
                        self.fail("locked on an unusable path")
                self.assertIn("no lock, no run", str(refused.exception))
        for stray in ("/tmp/relative.lock", "/tmp/no-suffix-here.lock"):
            self.assertFalse(Path(stray).exists(), stray)

    def test_without_the_stock_it_refuses_with_the_remedy_and_locks_nothing(self):
        with tempfile.TemporaryDirectory() as td, _redirect(td) as lock:
            r = subprocess.run(
                [sys.executable, "-c", _NO_STOCK, str(LABGRID_DIR), str(lock)],
                capture_output=True, text=True, timeout=120, cwd=td)
            self.assertEqual(r.returncode, 0, r.stderr[-600:])
            self.assertTrue(r.stdout.startswith("REFUSED BenchLockUnavailable:"),
                             f"a run without the stock must refuse, got: {r.stdout!r}")
            self.assertIn("tools/hil/requirements-bench.txt", r.stdout)
            self.assertNotIn("ENTERED", r.stdout)
            self.assertFalse(lock.exists(), "no lock file was made")


if __name__ == "__main__":
    unittest.main()
