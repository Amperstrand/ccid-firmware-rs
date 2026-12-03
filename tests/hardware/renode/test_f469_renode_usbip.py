#!/usr/bin/env python3
"""The real STM32F469 firmware against the production host driver (Renode + USB/IP).

Two tiers in one file (README.md next to it):

  * pure unit tests - stdlib only, run everywhere. `python-collect` must be
    able to collect this file WITHOUT pyscard: the runner keeps pyscard
    behind a lazy import, so importing it here touches no hardware;
  * ONE gated test that runs the rig for real on the bench. It is skipped
    unless RENODE_F469_USBIP=1; when set, it FAILS on any non-zero exit and
    on a skip - the runner has no skip state, and the test refuses one.

GREAT EXPECTATION: the 30-byte feature table below is the bench evidence of
2026-12-03 (Renode 1.17.1 + opendm40 97a5c6c5 + system pcscd/libccid). It is
derived here from the firmware's own descriptor; if the derivation and the
bytes ever disagree, re-verify against the citations before touching either.
"""

from __future__ import annotations

import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import run_f469_usbip as rig  # noqa: E402  (stdlib-only module; pyscard is imported lazily)

RUNNER = HERE / "run_f469_usbip.py"

# Bench evidence 2026-12-03: GET_FEATURE_REQUEST through the system pcscd.
PROBE_FEATURE_TABLE = bytes.fromhex("06 04 42 33 00 06 07 04 42 33 00 07 0A 04 42 33 00 0A"
                                    " 12 04 42 33 00 12 13 04 42 00 00 01")
PROBE_USBIP_LIST = """Exportable USB devices
======================
 - 127.0.0.1
        1-0: CHERRY : SmartTerminal ST-2xxx (046a:003e)
           : /renode/virtual/1-0
           : (Defined at Interface level) (00/00/00)
           :  0 - Vendor Specific Class / unknown subclass / unknown protocol (ff/00/00)

"""
PROBE_USBIP_PORT = """Imported USB devices
====================
Port 00: <Port in Use> at Full Speed(12Mbps)
       CHERRY : SmartTerminal ST-2xxx (046a:003e)
      3-1 -> usbip://127.0.0.1:3240/1-0
           -> remote bus/dev 001/000

"""
PROBE_LSUSB = """
Bus 003 Device 007: ID 046a:003e Cherry SmartTerminal ST-2xxx
Device Descriptor:
  bLength                18
  bDescriptorType         1
  bcdUSB               2.10
  bMaxPacketSize0         8
  idVendor           0x046a CHERRY
  idProduct          0x003e SmartTerminal ST-2xxx
  bcdDevice            0.10
  iManufacturer           1 Cherry GmbH
  iProduct                2 SmartTerminal ST-2xxx
  iSerial                 3 ST2XXX-001
  Configuration Descriptor:
    Interface Descriptor:
      bInterfaceClass      255 Vendor Specific Class
      Endpoint Descriptor:
        bEndpointAddress     0x82  EP 2 IN
      Endpoint Descriptor:
        bEndpointAddress     0x01  EP 1 OUT
      Endpoint Descriptor:
        bEndpointAddress     0x81  EP 1 IN
"""


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ------------------------------------------------------------ ports
def test_pick_free_port_returns_the_preferred_port_when_free():
    port = _free_port()
    assert rig.pick_free_port(port) == port


def test_pick_free_port_skips_a_live_listener():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        busy = s.getsockname()[1]
        picked = rig.pick_free_port(busy)
    assert picked > busy
    assert rig.port_is_free(picked)


def test_port_is_free_ignores_time_wait_like_the_server_does():
    """opendm40's USB/IP listener sets ReuseAddress (DWC2_OTG_USBIP.cs:91):
    a closed connection's TIME_WAIT must not make the port look busy."""
    a = socket.socket()
    a.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    a.bind(("127.0.0.1", 0))
    a.listen(1)
    port = a.getsockname()[1]
    c = socket.create_connection(a.getsockname())
    conn, _ = a.accept()
    conn.close()            # server side closes first: its socket ends in TIME_WAIT (~60 s)
    c.close()
    a.close()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not rig.port_is_free(port):
        time.sleep(0.05)
    assert rig.port_is_free(port)


# --------------------------------------------------------- rendering
def _render(tmp_path: Path, trace: bool = False, port: int = 3240) -> dict[str, Path]:
    elf = tmp_path / "elf" / "ccid-firmware"
    elf.parent.mkdir()
    elf.write_bytes(b"\x7fELF")
    return rig.render_rig(tmp_path / "work", renode_dir=Path("/opt/renode"), elf=elf,
                          usbip_port=port, trace=trace)


def test_render_repl_uses_the_stock_platform_plus_the_dwc2_model(tmp_path):
    files = _render(tmp_path)
    repl = files["repl"].read_text()
    assert 'using "/opt/renode/platforms/cpus/stm32f4.repl"' in repl
    assert "usb1: USB.DWC2_OTG @ sysbus 0x50000000" in repl
    assert "IRQ -> nvic@67" in repl


def test_render_resc_default_rig_has_no_debug_hooks(tmp_path):
    files = _render(tmp_path)
    resc = files["resc"].read_text()
    lines = resc.splitlines()
    assert "include @" + str(files["model"]) in lines
    assert "machine LoadPlatformDescription @" + str(files["repl"]) in lines
    assert lines.index("include @" + str(files["model"])) < lines.index("machine LoadPlatformDescription @" + str(files["repl"]))
    assert 'sysbus.usb1 AddAfterReadDoubleWordHook 0x3C "value = 0x1200"' in resc
    assert 'emulation RunFor "0.3"' in resc
    assert "sysbus.usb1 StartUSBIPServer 3240" in resc
    assert resc.rstrip().endswith("start")
    assert "USBTRACE" not in resc and "logLevel" not in resc
    assert "AddAfterWriteDoubleWordHook" not in resc
    assert not (tmp_path / "work" / "trace-hooks.resc").exists()
    for token in ("{{", "}}"):
        assert token not in resc and token not in files["repl"].read_text()


def test_render_resc_trace_mode_adds_the_register_hooks(tmp_path):
    files = _render(tmp_path, trace=True, port=3241)
    resc = files["resc"].read_text()
    hooks = (tmp_path / "work" / "trace-hooks.resc").read_text()
    lines = resc.splitlines()
    trace = lines.index("include @" + str(tmp_path / "work" / "trace-hooks.resc"))
    assert lines[trace + 1:trace + 3] == ["runMacro $USBTRACE", "logLevel 2 sysbus.usb1"]
    assert len([l for l in hooks.splitlines() if "AddAfterWriteDoubleWordHook" in l]) == 36
    assert "sysbus.usb1 StartUSBIPServer 3241" in lines
    assert lines.index('sysbus.usb1 AddAfterReadDoubleWordHook 0x3C "value = 0x1200"') < trace


def test_render_refuses_unknown_and_leftover_tokens():
    with pytest.raises(rig.RigError, match="no value was given"):
        rig.render("path {{ELF}}", MODEL="x")
    with pytest.raises(rig.RigError, match="unresolved"):
        rig.render("a {{A}}", A="{{B}}")


# ------------------------------------------------------------- merge
def _fake_sources() -> list[tuple[str, str]]:
    a = "using System;\nusing Antmicro.Renode.Core;\n\nnamespace N {\n public partial class C : Object {}\n}\n"
    b = "using System;\nusing System.Net;\n\nnamespace N {\n public partial class C { void M() {} }\n}\n"
    return [("DWC2_OTG.cs", a), ("DWC2_OTG_USBIP.cs", b)]


def test_merge_models_hoists_usings_and_keeps_pinned_order():
    text = rig.merge_models(_fake_sources(), commit="0" * 40)
    head, rest = text.split("\n\n", 1)[1].split("// ---- DWC2_OTG.cs ----")
    assert head.split() == ["using", "System;", "using", "Antmicro.Renode.Core;", "using", "System.Net;"]
    assert rest.count("using ") == 0
    assert text.index("// ---- DWC2_OTG.cs ----") < text.index("// ---- DWC2_OTG_USBIP.cs ----")
    assert text.rstrip().endswith("}")
    assert "opendm40 @ " + "0" * 40 + " (MIT License)" in text


def test_merge_models_refuses_a_using_directive_it_cannot_hoist():
    bad = [("DWC2_OTG.cs", "using static System.Math;\nnamespace N {}\n")]
    with pytest.raises(rig.RigError, match="cannot be hoisted"):
        rig.merge_models(bad)


def test_load_model_sources_names_the_missing_pinned_files(tmp_path):
    (tmp_path / "DWC2_OTG.cs").write_text("namespace N {}\n")
    with pytest.raises(rig.PrerequisiteError) as e:
        rig.load_model_sources(tmp_path)
    assert "DWC2_OTG_Endpoint.cs" in str(e.value)
    assert len(rig.DWC2_MODEL_FILES) == 5


# ------------------------------------------------------------ parsers
def test_parse_usbip_list_finds_the_exported_reader():
    devs = rig.parse_usbip_list(PROBE_USBIP_LIST)
    assert [(d["busid"], d["vidpid"], d["name"]) for d in devs] == [("1-0", "046a:003e", "CHERRY : SmartTerminal ST-2xxx")]
    assert devs[0]["interfaces"] == ["0: Vendor Specific Class / unknown subclass / unknown protocol (ff/00/00)"]


def test_parse_vhci_status_separates_idle_from_imported_ports():
    idle = "hub port sta spd dev      sockfd local_busid\nhs  0000 004 000 00000000 000000 0-0\nss  0008 004 000 00000000 000000 0-0\n"
    assert rig.imported_vhci_ports(idle) == {}
    live = idle + "hs  0000 005 002 00010000 000012 3-1\nhs  0001 004 000 00000000 000000 0-0\n"
    rows = rig.imported_vhci_ports(live)
    assert list(rows) == [0]
    assert rows[0]["devid"] == 0x00010000 and rows[0]["sockfd"] == 12 and rows[0]["busid"] == "3-1"


def test_parse_usbip_port_records_the_remote_endpoint():
    recs = rig.parse_usbip_port(PROBE_USBIP_PORT)
    assert recs == [{"port": 0, "status": "Port in Use", "remote": "127.0.0.1:3240/1-0"}]
    assert rig.parse_usbip_port("Imported USB devices\n====================\n") == []


def test_parse_lsusb_strips_string_indices_and_counts_endpoints():
    devs = rig.parse_lsusb(PROBE_LSUSB)
    d = devs[(3, 7)]
    assert d["iManufacturer"] == "Cherry GmbH" and d["iSerial"] == "ST2XXX-001"
    assert d["iProduct"] == "SmartTerminal ST-2xxx" and d["bcdUSB"] == "2.10"
    assert d["_endpoints"] == 3 and d["_iface_classes"] == ["255"]


# ------------------------------------------------- feature table (GREAT EXPECTATION)
def test_expected_tags_follow_bpin_support():
    assert rig.expected_feature_tags(0) == [0x12, 0x13]
    assert rig.expected_feature_tags(0x01) == [0x06, 0x0A, 0x12, 0x13]
    assert rig.expected_feature_tags(0x02) == [0x07, 0x0A, 0x12, 0x13]
    assert rig.expected_feature_tags(0x03) == [0x06, 0x07, 0x0A, 0x12, 0x13]


def test_cherry_profile_feature_table_matches_the_bench_evidence():
    """firmware/ccid-firmware/src/device_profile.rs:448 (bPINSupport 0x03) -> the
    exact 30 bytes libccid answered on the bench (2026-12-03)."""
    pin = rig.firmware_pin_support(rig.REPO_ROOT / rig.FIRMWARE_PROFILE_RS)
    assert pin == 0x03
    assert rig.expected_feature_tlvs(rig.expected_feature_tags(pin)) == PROBE_FEATURE_TABLE
    tlvs = rig.parse_feature_tlvs(PROBE_FEATURE_TABLE)
    assert [t[0] for t in tlvs] == [0x06, 0x07, 0x0A, 0x12, 0x13]
    assert all(t[1] == 4 for t in tlvs)
    assert tlvs[-1][2] == rig.scard_ctl_code(1) == 0x42000001      # FEATURE_CCID_ESC_COMMAND
    assert tlvs[-2][2] == rig.scard_ctl_code(0x12 + 0x330000)      # FEATURE_GET_TLV_PROPERTIES


def test_parse_feature_tlvs_rejects_a_truncated_table():
    with pytest.raises(rig.RigError, match="multiple of 6"):
        rig.parse_feature_tlvs(PROBE_FEATURE_TABLE[:-1])


def test_firmware_profile_lookup_reports_a_drifted_source(tmp_path):
    src = tmp_path / "device_profile.rs"
    src.write_text("pub const PROFILE_CHERRY_SMARTTERMINAL_ST2XXX: DeviceProfile = DeviceProfile {\n pin_support: MYSTERY,\n};\n")
    with pytest.raises(rig.RigError, match="MYSTERY"):
        rig.firmware_pin_support(src)
    src.write_text("pub const SOMETHING_ELSE: u8 = 1;\n")
    with pytest.raises(rig.RigError, match="PROFILE_CHERRY_SMARTTERMINAL_ST2XXX"):
        rig.firmware_pin_support(src)


# ------------------------------------------------------ safety-rule locks
FORBIDDEN = ("systemctl", "modprobe", "rmmod", "pkill", "killall", "apt-get", "apt install",
             "pip install", "udevadm")


def test_runner_code_never_touches_the_host_itself():
    """The bench rules, as a test: no service control, no module loads, no
    package installs, no name-pattern kills anywhere in the runner's code
    lines (comments excluded)."""
    code = "\n".join(line.split("#", 1)[0] for line in RUNNER.read_text().splitlines())
    hits = [tok for tok in FORBIDDEN if tok in code]
    assert hits == [], f"forbidden host-touching commands in the runner: {hits}"
    assert rig.MAX_ATTACH_SECONDS == 600
    assert rig.OPENDM40_COMMIT.startswith("97a5c6c5") and len(rig.OPENDM40_COMMIT) == 40
    assert rig.PLACE == "stm32-ccid" and rig.SYSTEM_PCSCD_SOCK == "/run/pcscd/pcscd.comm"
    assert rig.DIAGNOSTICS_SIZE == 28


def test_exit_codes_are_distinct():
    assert (rig.EXIT_OK, rig.EXIT_FAIL, rig.EXIT_PREREQ, rig.EXIT_BUSY) == (0, 1, 2, 3)


# ------------------------------------------------------ the gated rig
@pytest.mark.skipif(os.environ.get("RENODE_F469_USBIP") != "1",
                    reason="real-firmware Renode/USB/IP rig: set RENODE_F469_USBIP=1 on the bench "
                           "(attaches a virtual Cherry to the system pcscd for < 1 min)")
def test_real_f469_firmware_enumerates_with_the_production_libccid():
    """Runs tests/hardware/renode/run_f469_usbip.py end to end. No silent
    pass: any non-zero exit, any FAIL row, or a skip fails here."""
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    proc = subprocess.run([sys.executable, str(RUNNER)], capture_output=True, text=True,
                          errors="replace", timeout=900, env=env, check=False)
    out = proc.stdout + proc.stderr
    print(out)
    assert proc.returncode == 0, f"rig exit {proc.returncode}\n{out[-6000:]}"
    assert "RESULT: PASS (exit 0)" in out
    assert not re.search(r"^(FAIL|SKIP)\b", out, re.M), out[-6000:]
    assert len(re.findall(r"^PASS  ", out, re.M)) == 4, "expected exactly four check rows, all PASS"
    for marker in ("PASS `lsusb -d 046a:003e`", "PASS `usbip port`", "PASS `labgrid-client -p stm32-ccid who`",
                   "PASS renode pid", "PASS pcscd readers vs baseline", "DETACHED", "STOPPED", "RELEASED"):
        assert marker in out, f"cleanup evidence missing: {marker}"
