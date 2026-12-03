"""build.sh's esp-idf-sys cache-contamination guard, against a scratch tree.

The guard removes esp-idf-sys build dirs whose CMake cache belongs to
ANOTHER checkout (shared cargo target dir on the bench). Until 2026-12-03
it did the opposite of its promise: `CARGO_WORKSPACE_DIR` was
uncanonicalised (`.../firmware/esp32-ccid/../..`) while the cache records a
canonical path, so this checkout's OWN cache was flagged as foreign — and
the removal went four `dirname`s up from `.../build/esp-idf-sys-*/out/build`,
i.e. the whole profile directory, not the esp-idf-sys dir its warning names.
"""
import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
BUILD_SH = REPO / "firmware" / "esp32-ccid" / "build.sh"
TRIPLE = "xtensa-esp32-espidf"


def _cache(root: Path, hash_: str, idf_source: Path) -> Path:
    out = root / TRIPLE / "debug" / "build" / f"esp-idf-sys-{hash_}" / "out" / "build"
    (out / "CMakeFiles").mkdir(parents=True)
    (out / "CMakeCache.txt").write_text(
        f"esp-idf_SOURCE_DIR:STATIC={idf_source}\n")
    (out / "CMakeFiles" / "a.cmake").write_text(f'set(IDF_PATH "{idf_source}")\n')
    return out


@pytest.fixture(scope="module")
def fake_home(tmp_path_factory):
    """A throwaway HOME holding only a no-op `export-esp.sh`. build.sh
    sources `~/export-esp.sh` before it reaches the guard; the real one
    exists only where espup ran (the bench). GitHub runners must run this
    test too, so the script gets a HOME whose toolchain env is a no-op —
    nothing after that point runs: the seam exits right after the guard."""
    home = tmp_path_factory.mktemp("home")
    (home / "export-esp.sh").write_text("# no-op toolchain env (test double)\n")
    return home


@pytest.fixture
def tree(tmp_path):
    """A scratch target dir with our OWN cache, a FOREIGN one, and an
    unrelated artifact that must survive."""
    own = _cache(tmp_path, "aaa", REPO / ".embuild" / "espressif" / "esp-idf" / "v5.5.5")
    foreign = _cache(tmp_path, "bbb", Path("/elsewhere/other-checkout/.embuild/espressif/esp-idf/v5.5.5"))
    keeper = tmp_path / TRIPLE / "debug" / "keep-me.elf"
    keeper.parent.mkdir(parents=True, exist_ok=True)
    keeper.write_bytes(b"\x7fELF")
    release = tmp_path / TRIPLE / "release" / "app.bin"
    release.parent.mkdir(parents=True, exist_ok=True)
    release.write_bytes(b"app")
    return tmp_path, own, foreign, keeper, release


def _purge(script: Path, target_dir: Path, home: Path) -> subprocess.CompletedProcess:
    env = dict(os.environ, HOME=str(home), CARGO_TARGET_DIR=str(target_dir),
               BUILD_SH_PURGE_ONLY="1")
    return subprocess.run(["bash", str(script), "m5stick"], cwd=script.parent,
                          env=env, capture_output=True, text=True, timeout=120)


def test_guard_removes_only_the_foreign_espidf_dir(tree, fake_home):
    target_dir, own, foreign, keeper, release = tree
    r = _purge(BUILD_SH, target_dir, fake_home)
    assert r.returncode == 0, r.stdout[-500:] + r.stderr[-500:]
    assert own.is_dir(), "our own cache was removed (or flagged):\n" + r.stdout[-500:]
    assert foreign.parent.is_dir() is False, "the foreign esp-idf-sys dir survived"
    assert keeper.read_bytes() == b"\x7fELF", "the removal escaped the esp-idf-sys dir"
    assert release.read_bytes() == b"app"
    assert "esp-idf-sys-aaa" not in r.stdout, "our own cache was reported as stale"
    assert "esp-idf-sys-bbb" in r.stdout, "the foreign cache was not reported"


def test_old_guard_would_have_failed_this(tree, fake_home, tmp_path_factory):
    """The mutation check, kept as a test: the pre-fix guard must get it
    wrong on the same tree (own cache flagged; whole profile dir removed).
    The pre-fix script is named by OLD_BUILD_SH (bench: `git show
    <pre-fix rev>:firmware/esp32-ccid/build.sh`); it gets the SAME exit
    seam grafted in after its guard, so only the guard logic runs — never
    the build (the seam is what stops the script before a real build)."""
    raw = Path(os.environ.get("OLD_BUILD_SH", ""))
    if not raw.is_file():
        pytest.skip("pre-fix build.sh not provided (bench-only mutation check; set OLD_BUILD_SH)")
    text = raw.read_text()
    anchor = "# #527: embuild silently ignores a RELATIVE ESP_IDF_SDKCONFIG"
    assert text.count(anchor) == 1 and "BUILD_SH_PURGE_ONLY" not in text
    seam = 'if [ "${BUILD_SH_PURGE_ONLY:-0}" = "1" ]; then\n    exit 0\nfi\n\n'
    # The script derives every path from its own location, so the pre-fix
    # copy must live in the real script's directory (untracked, removed
    # in finally) or it dies before reaching its guard.
    old = BUILD_SH.parent / ".build.sh.pre-fix-under-test"
    assert not old.exists()
    old.write_text(text.replace(anchor, seam + anchor, 1))
    try:
        target_dir, own, foreign, keeper, release = tree
        r = _purge(old, target_dir, fake_home)
    finally:
        old.unlink()
    assert r.returncode == 0 and "Compiling" not in r.stdout, r.stdout[-400:] + r.stderr[-400:]
    assert "esp-idf-sys-aaa" in r.stdout, "pre-fix script did not flag our own cache?"
    assert not keeper.exists(), "pre-fix script did not remove the whole profile dir?"
