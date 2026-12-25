"""Tests for the vjavacard bridge: a REAL virtual JavaCard behind vpcd.

#261 tier (b). jcardsim (Java Card 2.2.2 simulator, host JVM) executes
actual applet code behind a vpcd listener — pcscd sees a reader whose
card runs Java: SELECT dispatches by AID inside the card runtime, the
applet's process() builds responses, 6A82 for unknown AIDs.

Host setup (one-time, bench host only — no board, no physical card):

    cp libifdvpcd-amperstrand.so libifdvpcd-amperstrand-vjc.so
    /etc/reader.conf.d/vjavacard:
        FRIENDLYNAME "vJavaCard sim"
        DEVICENAME /dev/null:0x8C85
        LIBPATH .../libifdvpcd-amperstrand-vjc.so
        CHANNELID 0x8C85
    systemctl restart pcscd.socket pcscd

    cd tests/hardware/host/vjavacard && mvn -q package -DskipTests
    # unsigned copy: the shipped jar is signed, which rejects the shadow
    # javacard.security classes compiled into target/classes
    cp ~/.m2/repository/com/licel/jcardsim/2.2.2/jcardsim-2.2.2.jar \
       ~/.m2/repository/com/licel/jcardsim/2.2.2/jcardsim-2.2.2-unsigned.jar
    zip -d ~/.m2/.../jcardsim-2.2.2-unsigned.jar 'META-INF/*.SF' 'META-INF/*.RSA'
    # target/classes FIRST (shadows), then the unsigned jar
    java -cp target/classes:~/.m2/.../jcardsim-2.2.2-unsigned.jar \
        org.amperstrand.VpcdBridge 127.0.0.1 35973
    # real-applet mode (SmartPGP from the pinned CAP artifact; the .cap is an
    # ant-javacard JAR — APPLET-INF/classes holds the compiled applet):
    unzip -o <SmartPGP.cap> 'APPLET-INF/classes/*' -d smartpgp-classes/
    java -cp target/classes:...-unsigned.jar:smartpgp-classes \
        org.amperstrand.VpcdBridge 127.0.0.1 35973 \
        --applet fr.anssi.smartpgp.SmartPGPApplet D276000124010304AFAF000000000000
    # card manager with a package it may execute (INSTALL [for install] needs the
    # applet's class; without a bundle the LOAD of a package is refused, 6A81):
    java -cp target/classes:...-unsigned.jar \
        org.amperstrand.VpcdBridge 127.0.0.1 35973 \
        --gp bundle=B00B5111CB=<MemoryCardApplet.cap>

    OPERATIONAL: after any pcscd restart the vpcd slot answers the ATR probe
    immediately but C-APDU transmits can stay empty for ~2 minutes — do not
    fail-fast on a freshly restarted pcscd. Root cause + bridge-side
    mitigation: vjavacard/TRANSMIT_DEAD_WINDOW.md (also: the 0x8C85 slot is
    single-client — never TCP-probe the vpcd port while a bridge owns it).

Wire facts (same as the firmware client and the tier-a table card):
2-byte big-endian length + payload; OFF/ON controls get NO reply (an
empty ack de-syncs the driver's next ATR probe); ATR/RESET answer the
ATR; jcardsim 2.2.2 does not auto-dispatch SELECT — the bridge calls
sim.selectApplet(AID) itself.
"""

import importlib
import os
import shutil
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

# Collection-safe import (#403 follow-up): CI runners do not carry pyscard
# — module-level `from smartcard...` broke pytest collection on main
# (Interrupted: 1 error during collection). Guard + skipif keeps the
# collect gate green everywhere; the tests themselves only ever run on
# the bench host where pyscard is installed.
try:
    from smartcard.Exceptions import (
        CardConnectionException,
        ListReadersException,
        NoCardException,
    )
    from smartcard.System import readers

    _HAS_SMARTCARD = True
except ImportError:  # pragma: no cover — CI runners
    _HAS_SMARTCARD = False
    CardConnectionException = ListReadersException = NoCardException = (
        readers
    ) = None

pytestmark = pytest.mark.skipif(
    not _HAS_SMARTCARD,
    reason="pyscard not installed — vjavacard tests drive pcscd (bench host only)",
)

BRIDGE_JAR = Path(__file__).parent / "vjavacard" / "target" / "vjavacard-0.1.0.jar"
READER_SUBSTR = "vJavaCard sim 00 00"
BRIDGE_PORT = 35973
ECHO_AID = "A00000015145434F01"


def _estab_on_port(port: int, tcp_text: str, tcp6_text: str = "") -> bool:
    """True if an ESTABLISHED socket exists on `port` in /proc/net/tcp[6].

    Parsing the proc tables (pure python, no ss, no connect) is the
    ONLY non-destructive ownership check for a vpcd slot: the driver
    listener is backlog-1, so a TCP connect probe — even one that
    closes immediately — displaces the bridge's reconnect and leaves a
    CLOSE-WAIT stub on the slot (bench-observed 2026-11-14: the old
    connect-based readiness probe produced exactly that CLOSE-WAIT and
    a silent all-skip run). See the virtual-smartcard-harness wire
    rules: ownership check = ESTAB pair, never a connect.
    """
    def scan(text: str) -> bool:
        # columns: sl local_address rem_address st ...; st 01 = ESTABLISHED
        hexport = f"{port:04X}"
        for line in text.splitlines()[1:]:
            parts = line.split()
            if len(parts) < 4:
                continue
            local, st = parts[1], parts[3]
            if local.split(":")[1] == hexport and st == "01":
                return True
        return False

    return scan(tcp_text) or scan(tcp6_text)


def _bridge_ready() -> bool:
    """Bridge built AND attached to the vpcd slot (ESTAB pair visible).

    Zero network side effects: reads /proc/net/tcp[6] only — a connect
    probe here would sabotage the very bridge it certifies (backlog-1
    accept queue, see _estab_on_port docstring). If the bridge is not
    attached, the honest answer is False: the suite skips.
    """
    if not BRIDGE_JAR.exists():
        return False
    # pcscd auto-exits (~60 s) with no IPC client; a first failed probe
    # can be a freshly-dead pcscd — any smartcard IPC touch makes
    # systemd respawn it (socket activation), the driver re-opens the
    # vpcd listener and the bridge (reconnect loop) re-attaches. Retry.
    import time

    for _ in range(15):
        try:
            tcp = open("/proc/net/tcp", encoding="ascii").read()
            tcp6 = open("/proc/net/tcp6", encoding="ascii").read()
        except OSError:
            return False
        if _estab_on_port(BRIDGE_PORT, tcp, tcp6):
            return True
        try:
            readers()  # IPC poke: wakes pcscd via systemd activation
        except Exception:
            pass
        time.sleep(1)
    return False


# Evaluated ONCE per pytest session (module import) and shared with
# test_vjavacard_soak — a second independent probe at collection time
# can exhaust its own retry budget during pcscd churn and falsely skip
# the soak while the suite's gate had just succeeded (run 39864504834).
BRIDGE_READY = _bridge_ready()

pytestmark = pytest.mark.skipif(
    not BRIDGE_READY, reason="vjavacard bridge not built/running (host setup)"
)


def _connect():
    rs = [r for r in readers() if READER_SUBSTR in str(r)]
    if not rs:
        pytest.skip("vJavaCard reader slot not configured on this host")
    for _ in range(15):
        try:
            conn = rs[0].createConnection()
            conn.connect()
            return conn
        except (CardConnectionException, NoCardException, ListReadersException):
            time.sleep(0.4)
    pytest.fail("vJavaCard reader never became present")


def test_atr_is_j3r180_shape():
    conn = _connect()
    try:
        atr = bytes(conn.getATR()).hex()
        assert atr.upper() == "3B858131FE458073C8211084"
    finally:
        conn.disconnect()


def test_select_returns_self_marked_fci():
    if _select_sw(ECHO_AID) == (0x6A, 0x82):
        pytest.skip("bridge not in echo mode (launched with --applet)")
    conn = _connect()
    try:
        aid = bytes.fromhex(ECHO_AID)
        data, s1, s2 = conn.transmit([0x00, 0xA4, 0x04, 0x00, len(aid)] + list(aid))
        assert (s1, s2) == (0x90, 0x00)
        # the vpcd driver folds the status word into the response buffer
        assert bytes(data).hex().upper().endswith("564A415641434152449000")  # marker+SW
        assert ECHO_AID in bytes(data).hex().upper()
    finally:
        conn.disconnect()


def test_applet_code_executes_echo():
    if _select_sw(ECHO_AID) == (0x6A, 0x82):
        pytest.skip("bridge not in echo mode (launched with --applet)")
    conn = _connect()
    try:
        aid = bytes.fromhex(ECHO_AID)
        conn.transmit([0x00, 0xA4, 0x04, 0x00, len(aid)] + list(aid))
        payload = [0xDE, 0xAD, 0xBE, 0xEF]
        data, s1, s2 = conn.transmit([0x80, 0xAA, 0x00, 0x00, 0x04] + payload)
        assert (s1, s2) == (0x90, 0x00)
        assert list(data) == payload + [0x90, 0x00]  # echo + SW (driver folds SW)
    finally:
        conn.disconnect()


def test_unknown_aid_rejected():
    conn = _connect()
    try:
        data, s1, s2 = conn.transmit([0x00, 0xA4, 0x04, 0x00, 0x04, 0xA0, 0x00, 0x00, 0x02])
        assert (s1, s2) == (0x6A, 0x82)
    finally:
        conn.disconnect()


def test_no_select_yet_is_6d00():
    conn = _connect()
    try:
        data, s1, s2 = conn.transmit([0x80, 0xAA, 0x00, 0x00, 0x00])
        assert (s1, s2) == (0x6D, 0x00)
    finally:
        conn.disconnect()


def test_select_answers_fci_template_jcre_style():
    """JCRE-style SELECT answering (2026-10-22 follow-up): a SELECT of an
    INSTALLED applet always answers 9000 + an FCI template (6F ... with the
    selected AID in TLV 84), regardless of whether the applet itself
    implements the SELECT INS.

    Echo mode: the applet answers its self-marked FCI. Real-applet mode:
    SmartPGP answers 6D00 to the re-delivered SELECT INS — the bridge then
    answers for it like a JCRE would (a physical J3R180 returns FCI + 9000),
    which is what `gp -c` and FCI-checking wallet clients expect.
    Unknown/unregistered AIDs still answer 6A82.
    """
    answered = 0
    for aid_hex in (ECHO_AID, SMARTPGP_AID):
        conn = _connect()
        try:
            aid = bytes.fromhex(aid_hex)
            data, s1, s2 = conn.transmit(
                [0x00, 0xA4, 0x04, 0x00, len(aid)] + list(aid)
            )
            if (s1, s2) == (0x6A, 0x82):
                continue  # this AID's applet is not installed in this bridge mode
            assert (s1, s2) == (0x90, 0x00)
            raw = bytes(data)  # vpcd driver folds the SW into the buffer
            assert raw[0] == 0x6F, raw.hex()  # FCI template
            assert raw[2] == 0x84, raw.hex()  # DF name TLV
            assert raw[3] == len(aid), raw.hex()
            assert raw[4 : 4 + len(aid)] == aid, raw.hex()
            answered += 1
        finally:
            conn.disconnect()
    assert answered >= 1, "no installed applet answered its SELECT"


# keep flake quiet about the import we intentionally re-export for callers
_ = shutil.which("java")


# ---------------------------------------------------------------------------
# GP-surface semantics (2026-12-24, ops#233): the bridge carries a
# GlobalPlatform card manager (ISD A000000151000000, SCP02 keys 0x11, SCP03
# keys 0x21, three tries). Pinned over PC/SC: the plain wall, and the two
# clients the charter named — GlobalPlatformPro's `gp` and specter-diy's own
# keystore.javacard.gp — each skipped when the tool is not on this host.
# ---------------------------------------------------------------------------

SMARTPGP_AID = "D276000124010304AFAF000000000000"
CARD_MANAGER_ISD = "A000000151000000"
GP = shutil.which("gp")
GP_SCP02_KEYS = (
    "--key-ver", "17",
    "--key-enc", "101112131415161718191A1B1C1D1E1F",
    "--key-mac", "202122232425262728292A2B2C2D2E2F",
    "--key-dek", "404142434445464748494A4B4C4D4E4F",
)
SPECTER_DIY_GP = os.environ.get("SPECTER_DIY_GP", "")  # <specter-diy>/src/keystore/javacard/gp
CAP_IMAGE = os.environ.get("VJAVACARD_CAPIMAGE", "")  # a load image, as tools/gp/capimage.py writes it


def _run_gp(*args):
    return subprocess.run(
        ["gp", "-r", READER_SUBSTR, *args], capture_output=True, text=True, timeout=60
    )


def _select_sw(aid_hex):
    """SELECT aid on a fresh connection, return (sw1, sw2)."""
    conn = _connect()
    try:
        aid = bytes.fromhex(aid_hex)
        _, s1, s2 = conn.transmit([0x00, 0xA4, 0x04, 0x00, len(aid)] + list(aid))
        return s1, s2
    finally:
        conn.disconnect()


def test_gp_lists_the_card_manager():
    """gp -l: SELECT ISD, INITIALIZE UPDATE, EXTERNAL AUTHENTICATE over SCP02,
    then the MAC'd GET STATUS — with the oracle's own card-cryptogram check."""
    if GP is None:
        pytest.skip("gp (GlobalPlatformPro) not installed")
    p = _run_gp("-l", "-v", "-d", *GP_SCP02_KEYS)
    out = p.stdout + p.stderr
    assert p.returncode == 0, out
    assert "ISD: " + CARD_MANAGER_ISD in p.stdout
    assert "Verified card cryptogram" in out


def test_plain_install_needs_a_secure_channel():
    """A plain INSTALL [for load] to the selected card manager: 69 82."""
    conn = _connect()
    try:
        isd = bytes.fromhex(CARD_MANAGER_ISD)
        data, s1, s2 = conn.transmit([0x00, 0xA4, 0x04, 0x00, len(isd)] + list(isd) + [0x00])
        assert (s1, s2) == (0x90, 0x00)
        assert bytes(data).startswith(b"\x6f")  # the card manager's FCI
        body = bytes([5]) + bytes.fromhex("A000000001") + bytes([8]) + isd + bytes(3)
        _, s1, s2 = conn.transmit([0x80, 0xE6, 0x02, 0x00, len(body)] + list(body) + [0x00])
        assert (s1, s2) == (0x69, 0x82)
    finally:
        conn.disconnect()


def _firmware_manager():
    """The firmware's gp package alone: its package __init__ pulls in hardware."""
    from Crypto.Cipher import AES

    gp_dir = Path(SPECTER_DIY_GP)
    for name, path in (
        ("keystore", gp_dir.parents[1]),
        ("keystore.javacard", gp_dir.parent),
        ("keystore.javacard.gp", gp_dir),
    ):
        mod = sys.modules.get(name)
        if mod is None:
            mod = types.ModuleType(name)
            sys.modules[name] = mod
        mod.__path__ = [str(path)]

    class BlockCipher:
        def __init__(self, key, mode, iv=None):
            self._c = AES.new(key, AES.MODE_ECB) if mode == 1 else AES.new(key, AES.MODE_CBC, iv)

        def encrypt(self, data):
            return self._c.encrypt(data)

    if "ucryptolib" not in sys.modules:
        ucryptolib = types.ModuleType("ucryptolib")
        ucryptolib.aes = BlockCipher
        sys.modules["ucryptolib"] = ucryptolib
    return importlib.import_module("keystore.javacard.gp.manager")


def test_firmware_client_installs_and_deletes():
    """The firmware's client (specter-diy keystore.javacard.gp, unmodified):
    its own SCP03 session, then one package installed, listed, deleted."""
    if not (SPECTER_DIY_GP and CAP_IMAGE):
        pytest.skip("SPECTER_DIY_GP and VJAVACARD_CAPIMAGE not set")
    pytest.importorskip("Crypto.Cipher.AES")  # pycryptodome, behind the firmware's ucryptolib.aes
    manager = _firmware_manager()

    class Conn:
        def __init__(self, conn):
            self._conn = conn

        def transmit(self, data):
            return self._conn.transmit(list(data))

    conn = _connect()
    try:
        m = manager.GPManager(Conn(conn), challenge_bytes=os.urandom)
        card = m.open({
            "registry_key": "53494D30/3031",
            "scp": 3,
            "key_version": 0x21,
            "keys": {
                "enc": bytes.fromhex("000102030405060708090A0B0C0D0E0F"),
                "mac": bytes.fromhex("101112131415161718191A1B1C1D1E1F"),
            },
        })
        try:
            result = card.install(Path(CAP_IMAGE).read_bytes(), sd_aid=manager.ISD_AID)
        except importlib.import_module("keystore.javacard.gp.errors").CardError as e:
            # the bridge executes a package only when it was launched with it
            # (--gp bundle=<package AID>=<file.cap>); without that the LOAD of the
            # package is refused, 6A81, and the bridge says why on its stdout.
            if "SW=6A81" in str(e):
                pytest.skip("bridge has no executable registered for the package "
                            "(launch it with --gp bundle=<package AID>=<file.cap>)")
            raise
        instance = bytes.fromhex(result["instance_aid"])
        assert [e["aid"] for e in card.status()["apps"]] == [instance]
        assert card.delete(bytes.fromhex(result["package_aid"]), related=True)
        assert card.status()["apps"] == []
        assert card.status()["load_files"] == []
    finally:
        conn.disconnect()


# ---------------------------------------------------------------------------
# SmartPGP real-applet mode (--applet fr.anssi.smartpgp.SmartPGPApplet): the
# pinned CAP artifact is an ant-javacard JAR whose APPLET-INF/classes carry
# the compiled applet; the bridge loads it via the jcardsim loadApplet path.
# Only runs when the bridge was launched in SmartPGP mode (see handoff).
# ---------------------------------------------------------------------------


def _smartpgp_mode() -> bool:
    try:
        return _select_sw(SMARTPGP_AID) != (0x6A, 0x82)
    except Exception:
        return False


def test_smartpgp_get_data_answers():
    """REAL SmartPGP code executing behind the vpcd slot: OpenPGP GET DATA."""
    if not _smartpgp_mode():
        pytest.skip("bridge not in SmartPGP mode (launch with --applet)")
    conn = _connect()
    try:
        aid = bytes.fromhex(SMARTPGP_AID)
        conn.transmit([0x00, 0xA4, 0x04, 0x00, len(aid)] + list(aid))
        data, s1, s2 = conn.transmit([0x00, 0xCA, 0x00, 0x4F])  # AID DO
        assert (s1, s2) == (0x90, 0x00)
        assert bytes(data).hex().upper().startswith("D27600012401")
        data, s1, s2 = conn.transmit([0x00, 0xCA, 0x00, 0x6E])  # AppRelatedData
        assert (s1, s2) == (0x90, 0x00)
        assert len(data) > 100
    finally:
        conn.disconnect()


def test_smartpgp_wrong_pin_6982():
    """Applet-level security logic: VERIFY PW1 without prior status -> 6982."""
    if not _smartpgp_mode():
        pytest.skip("bridge not in SmartPGP mode (launch with --applet)")
    conn = _connect()
    try:
        aid = bytes.fromhex(SMARTPGP_AID)
        conn.transmit([0x00, 0xA4, 0x04, 0x00, len(aid)] + list(aid))
        data, s1, s2 = conn.transmit(
            [0x00, 0x20, 0x00, 0x82, 0x08] + [0x30] * 8
        )
        assert (s1, s2) == (0x69, 0x82)
    finally:
        conn.disconnect()


class TestEstabProbe:
    """Offline unit tests for the non-destructive ESTAB parser."""

    TCP_FIXTURE = (
        "  sl  local_address rem_address   st tx_queue\n"
        "   0: 0100007F:8C85 0100007F:43106 01 00000000\n"   # ESTAB, our port
        "   1: 0100007F:8C85 0100007F:46794 08 00000001\n"   # CLOSE-WAIT — NOT ready
        "   2: 0100007F:8C74 00000000:0000 0A 00000000\n"   # LISTEN other port
    )

    def test_estab_on_our_port_is_true(self):
        from tests.hardware.host.test_vjavacard import _estab_on_port
        assert _estab_on_port(35973, self.TCP_FIXTURE) is True

    def test_close_wait_only_is_false(self):
        from tests.hardware.host.test_vjavacard import _estab_on_port
        no_estab = self.TCP_FIXTURE.replace("01 00000000", "06 00000000")
        assert _estab_on_port(35973, no_estab) is False

    def test_other_port_is_false(self):
        from tests.hardware.host.test_vjavacard import _estab_on_port
        assert _estab_on_port(35974, self.TCP_FIXTURE) is False

    def test_tcp6_fallback(self):
        from tests.hardware.host.test_vjavacard import _estab_on_port
        tcp6 = ("  sl  local_address rem_address   st tx_queue\n"
                "   0: FFFF0100007F:8C85 FFFF0100007F:43106 01 0\n")
        assert _estab_on_port(35973, "", tcp6) is True
