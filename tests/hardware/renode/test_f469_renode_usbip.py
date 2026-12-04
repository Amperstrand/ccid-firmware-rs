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
import threading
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


# ------------------------------------------------- rendering: card mode
def _render_card(tmp_path: Path, trace: bool = False) -> tuple[dict[str, str], dict[str, str]]:
    """(card-less text, card-mode text) of the .repl/.resc, work-dir paths normalised to W."""
    (tmp_path / "a").mkdir()
    _render(tmp_path / "a", trace=trace)                       # card-less, rendered into a/work
    files = rig.render_rig(tmp_path / "b", renode_dir=Path("/opt/renode"),
                           elf=tmp_path / "a" / "elf" / "ccid-firmware", usbip_port=3240, trace=trace, card=True)

    def same(text: str) -> str:
        return text.replace(str(tmp_path / "a" / "work"), "W").replace(str(tmp_path / "b"), "W")

    base = {k: same((tmp_path / "a" / "work" / n).read_text())
            for k, n in (("repl", "stm32f469-ccid.repl"), ("resc", "f469-usbip.resc"))}
    return base, {k: same(p.read_text()) for k, p in files.items() if p.suffix != ".cs"}


def test_render_card_mode_is_the_card_less_rig_plus_inserted_lines(tmp_path):
    """Card mode never rewrites the card-less files: the .repl is the
    card-less .repl plus an appended block, the .resc is the card-less
    .resc with the sink include and the monitor hooks inserted."""
    base, card = _render_card(tmp_path)
    assert (tmp_path / "b" / "card_pins.cs").read_text() == (HERE / "card_pins.cs").read_text()
    assert card["repl"].startswith(base["repl"].rstrip("\n") + "\n\n")
    tail = card["repl"][len(base["repl"].rstrip("\n")) + 2:]
    assert "dwt: Miscellaneous.DWT @ sysbus 0xE0001000\n    frequency: 168000000" in tail
    assert "cardpins: Miscellaneous.CardPins @ gpioPortG 10" in tail
    assert "gpioPortC:\n    5 -> cardpins@0" in tail and "gpioPortG:\n    10 -> cardpins@1" in tail
    base_lines, card_lines = base["resc"].splitlines(), card["resc"].splitlines()
    extra = [l for l in card_lines if l not in base_lines]
    assert len(card_lines) == len(base_lines) + len(extra)          # insertions only
    assert "include @W/card_pins.cs" in extra
    for line in extra:
        card_lines.remove(line)
    assert card_lines == base_lines                                 # the base survives, in order
    lines = card["resc"].splitlines()
    i_model = lines.index("include @W/dwc2-models.cs")
    assert lines[i_model + 1] == "include @W/card_pins.cs"               # the sink rides with the model
    i_load = lines.index("machine LoadPlatformDescription @W/stm32f469-ccid.repl")
    assert i_model < i_load
    i_run = lines.index('emulation RunFor "0.3"')
    hook = ('sysbus.usart2 AddAfterWriteDoubleWordHook 0x04 "self.InfoLog(\'CARDUART TX 0x{:X2}\'.format(value)); '
            'self.InfoLog(\'CARDUART SEP\')"')
    assert i_load < lines.index("sysbus.gpioPortC OnGPIO 2 true") < lines.index(hook) < i_run
    assert lines.index(hook) < lines.index('sysbus.usart2 CharacterReceptionDelay "00:00:00.002"') < i_run
    resc = card["resc"]
    assert resc.rstrip().endswith("start") and "USBTRACE" not in resc
    for token in ("{{", "}}"):
        assert token not in resc and token not in card["repl"]


def test_render_card_mode_trace_combines(tmp_path):
    _, card = _render_card(tmp_path, trace=True)
    resc = card["resc"]
    assert "runMacro $USBTRACE" in resc and "logLevel 2 sysbus.usb1" in resc
    assert resc.index("runMacro $USBTRACE") < resc.index('emulation RunFor "0.3"')


def test_render_card_less_has_no_card_pieces(tmp_path):
    files = _render(tmp_path)
    assert "pins" not in files
    for text in (files["repl"].read_text(), files["resc"].read_text()):
        for marker in ("Miscellaneous.DWT", "cardpins", "CARDUART", "OnGPIO", "usart2"):
            assert marker not in text, marker


def test_insert_lines_before_after_and_refuses_a_non_unique_anchor():
    text = "a\nb\nc\n"
    assert rig.insert_lines(text, "b", "x\ny") == "a\nb\nx\ny\nc\n"
    assert rig.insert_lines(text, "b", "x", before=True) == "a\nx\nb\nc\n"
    assert rig.insert_lines(text, "c", "") == text                      # nothing to insert
    assert rig.insert_lines(text, "c", "x\n") == "a\nb\nc\nx\n"          # the trailing newline survives
    with pytest.raises(rig.RigError, match="0 times"):
        rig.insert_lines(text, "zz", "x")
    with pytest.raises(rig.RigError, match="2 times"):
        rig.insert_lines("a\na\n", "a", "x")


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


# ------------------------------------------- card: the virtual contact card (iso7816_card.py)
# stdlib-only module: safe to import here (python-collect has no pyscard).
import iso7816_card as card  # noqa: E402

# Bench evidence 2026-12-03 (card probe run 11, renode.out + card.log): the
# unmodified firmware's own S(IFS request) and a SELECT, as the card saw them.
PROBE_IFS_REQUEST = bytes.fromhex("00 C1 01 FE 3E")
PROBE_IFS_RESPONSE = bytes.fromhex("00 E1 01 FE 1E")
PROBE_SELECT_BLOCK = bytes.fromhex("00 00 0C 00 A4 04 00 07 62 76 01 FF 00 00 00 41")
PROBE_SELECT_ANSWER = bytes.fromhex("00 10 02 90 00 82")

# Bench evidence 2026-12-04 (PR #640, .omo/renode-runs/20261204T011830): the
# rig's own SELECT AID (SELECT_AID, LRC 08) as a collapsible hook logged it -
# Renode wrote the third of three 0x00 as " (2)" and the card saw 15 bytes.
RIG_SELECT_BLOCK = bytes.fromhex("00 00 0C 00 A4 04 00 07 A0 00 00 00 03 10 10 08")
R_EDC = bytes.fromhex("00 81 00 81")            # R(N(R)=0, EDC error): the endpoint's bad-block answer
AGGREGATED_SELECT_LINES = """\
[01:18:44.5732] [INFO] usart2: CARDUART TX 0x00
[01:18:44.5732] [INFO] usart2: CARDUART TX 0x00
[01:18:44.5733] [INFO] usart2: CARDUART TX 0x0C
[01:18:44.5734] [INFO] usart2: CARDUART TX 0x00
[01:18:44.5734] [INFO] usart2: CARDUART TX 0xA4
[01:18:44.5735] [INFO] usart2: CARDUART TX 0x04
[01:18:44.5735] [INFO] usart2: CARDUART TX 0x00
[01:18:44.5736] [INFO] usart2: CARDUART TX 0x07
[01:18:44.5736] [INFO] usart2: CARDUART TX 0xA0
[01:18:44.5736] [INFO] usart2: CARDUART TX 0x00
[01:18:44.5736] [INFO] usart2: CARDUART TX 0x00 (2)
[01:18:44.5738] [INFO] usart2: CARDUART TX 0x03
[01:18:44.5738] [INFO] usart2: CARDUART TX 0x10
[01:18:44.5738] [INFO] usart2: CARDUART TX 0x10
[01:18:44.5739] [INFO] usart2: CARDUART TX 0x08
"""


def test_card_atr_is_the_bench_card_atr_and_valid():
    """GREAT EXPECTATION: tests/hardware/host/gempc_sim.py DEFAULT_ATR (the
    #551 bench card). TCK checks (ISO 7816-3 8.1); T0=85: no TA1/TB1/TC1, so
    the reader sends no PPS; TD1=81 and TD2=31 both say T=1; TA3 IFSC=254,
    TB3 BWI=4 CWI=5."""
    assert card.ATR.hex().upper() == "3B858131FE458073C8211084"
    assert card.atr_tck(card.ATR) == 0
    assert card.atr_tck(card.ATR[:-1] + b"\x00") != 0
    assert card.ATR[2] == 0x81 and card.ATR[3] == 0x31          # TD1 / TD2: T=1 both
    assert card.ATR[4] == 0xFE and card.ATR[5] == 0x45          # TA3 IFSC / TB3 BWI,CWI
    assert rig.card_module() is card                            # the runner asserts against THIS module


def test_card_answer_table():
    sel = card.SELECT_AID
    assert sel == bytes.fromhex("00A4040007A0000000031010")              # SELECT AID, GlobalPlatform ISD
    assert card.answer(sel) == b"\x90\x00"                              # case 3 (no Le)
    assert card.answer(sel + b"\x00") == b"\x90\x00"                    # case 4 (Le = 00)
    assert card.answer(bytes.fromhex("00A4040C06D276000124010300")) == b"\x90\x00"   # any AID, any P2
    cplc = card.CPLC_DATA + b"\x90\x00"
    assert card.GET_DATA_CPLC == bytes.fromhex("80CA9F7F00")
    assert card.answer(card.GET_DATA_CPLC) == cplc                     # 80 CA 9F 7F 00
    assert card.answer(bytes.fromhex("80CA9F7F2A")) == cplc            # another Le
    assert card.answer(bytes.fromhex("80CA9F7F")) == cplc              # header match, Le absent
    assert card.CPLC_DATA == bytes(range(4))                           # the fixed 4-byte ramp: 10 wire bytes
    for other in (bytes.fromhex("80CA004F00"),                          # another GET DATA tag
                  bytes.fromhex("00A40000023F00"),                      # SELECT by path (P1 != 04)
                  bytes.fromhex("00CA9F7F00"),                          # GET DATA, CLA 00
                  bytes.fromhex("8050010000"),                          # SC-class (INITIALIZE UPDATE): 6D00,
                  bytes.fromhex("0000"), b""):                          # there is no card manager here
        assert card.answer(other) == b"\x6D\x00", other


def test_card_parse_log_line_matches_renode_shapes():
    pin = "[01:36:14.6103] [INFO] gpioPortG.cardpins: CARDPIN 1 = 0 #1"
    assert card.parse_log_line(pin) == ("pin", 1, 0)
    assert card.parse_log_line("[23:36:20.5492] [INFO] gpioPortG.cardpins: CARDPIN 1 = 1") == ("pin", 1, 1)
    assert card.parse_log_line("[23:36:23.5028] [INFO] usart2: CARDUART TX 0xc1") == ("tx", 0xC1, 1)
    assert card.parse_log_line("[23:36:23.5028] [INFO] usart2: CARDUART TX 0x00") == ("tx", 0, 1)
    assert card.parse_log_line("[..] usart2: CARDUART TX 0x00 (2)") == ("tx", 0, 2)    # Renode's aggregation
    assert card.parse_log_line("[..] usart2: CARDUART TX 0xFF (10)") == ("tx", 0xFF, 10)
    for noise in ("", "[23:36:14.0639] [INFO] System bus created.",
                  "[23:36:20.6008] [INFO] usart2: CARDUART RX 0x3B",       # no read hook in this rig
                  "[23:36:20.6008] [INFO] usart2: CARDUART SEP",           # the hook's separator entry
                  "[23:36:20.6008] [INFO] usart2: CARDPIN X = 1"):
        assert card.parse_log_line(noise) is None


def test_card_parser_rebuilds_a_block_from_an_aggregated_log():
    """The exact renode.out lines of the failing bench run (15 lines for 16
    bytes) rebuild the complete block - and so does the collapse-proof hook
    (a TX entry and a SEP entry per byte)."""
    events = [card.parse_log_line(l) for l in AGGREGATED_SELECT_LINES.splitlines()]
    assert len(events) == 15 and all(e[0] == "tx" for e in events)
    rebuilt = b"".join(bytes([e[1]]) * e[2] for e in events)
    assert rebuilt == RIG_SELECT_BLOCK
    hook_lines = [f"usart2: CARDUART {tag}" for b in RIG_SELECT_BLOCK for tag in ("TX 0x%02X" % b, "SEP")]
    flat = [card.parse_log_line(l) for l in hook_lines]
    assert [e for e in flat if e] == [("tx", b, 1) for b in RIG_SELECT_BLOCK]
    assert len([e for e in flat if e is None]) == len(RIG_SELECT_BLOCK)


def test_card_brain_starts_exactly_one_atr_per_activation():
    """Firmware sequences (smartcard.rs power_on :463-487, power_off :625),
    from the reset state PWR high (off) + RST high (released)."""
    b = card.CardBrain()
    assert (b.pwr, b.rst) == (False, True)
    assert b.on_pin(card.PIN_RST, 0) is False            # RST low
    assert b.on_pin(card.PIN_PWR, 0) is False            # VCC on (RST still low)
    assert b.on_pin(card.PIN_RST, 1) is True             # RST released -> ATR #1
    first = b.ep
    assert first is not None and b.atrs_sent == 1
    assert b.on_pin(card.PIN_RST, 1) is False            # no edge: nothing
    assert b.on_pin(card.PIN_RST, 0) is False            # power_off: RST low
    assert b.on_pin(card.PIN_PWR, 1) is False            # power_off: VCC off
    assert b.on_pin(card.PIN_PWR, 0) is False            # next power_on: VCC on, RST low
    assert b.on_pin(card.PIN_RST, 1) is True             # RST released -> ATR #2, fresh T=1 state
    assert b.atrs_sent == 2 and b.ep is not first
    warm = card.CardBrain()                              # VCC applied while RST is already high
    assert warm.on_pin(card.PIN_PWR, 0) is True and warm.atrs_sent == 1
    assert warm.on_pin(card.PIN_PWR, 1) is False         # VCC off: the next VCC on is a new ATR
    assert warm.on_pin(card.PIN_PWR, 0) is True and warm.atrs_sent == 2
    assert card.CardBrain().on_pin(7, 1) is False        # not one of our pins
    b.on_pin(card.PIN_RST, 0)                             # power_off again: the card is silent
    assert b.on_block(PROBE_IFS_REQUEST) == [] and b.on_block(b"\xff\x10") == []
    b.on_pin(card.PIN_PWR, 0)                             # VCC on, RST still low
    assert b.on_block(PROBE_IFS_REQUEST) == []


def test_card_brain_t1_role_matches_the_probe_evidence():
    t1 = card.load_t1_sim()
    b = card.CardBrain()
    assert b.on_block(PROBE_IFS_REQUEST) == []            # before any activation: dropped
    assert b.on_block(b"\x00\x01\x02") == []
    b.on_pin(card.PIN_RST, 0)
    b.on_pin(card.PIN_PWR, 0)
    b.on_pin(card.PIN_RST, 1)
    assert b.on_block(PROBE_IFS_REQUEST) == [(PROBE_IFS_RESPONSE, "T1 ctrl")]
    # the rig's own SELECT, complete - three 0x00 in a row:
    assert b.on_block(RIG_SELECT_BLOCK) == [(PROBE_SELECT_ANSWER, "T1 I-block")]
    cplc = b.on_block(t1.block(t1.i_pcb(1, False, 0), card.GET_DATA_CPLC))
    assert cplc == [(t1.block(t1.i_pcb(1, False, 0), card.CPLC_DATA + b"\x90\x00"), "T1 I-block")]
    assert cplc[0][0][:3] == b"\x00\x40\x06" and len(cplc[0][0]) == 10      # LEN 6: 4 data + SW
    assert b.on_block(b"\xff\x10") == [(b"\xff\x10", "PPS-RSP")]     # PPS echo (ISO 7816-3 9)
    dup = b.on_block(t1.block(t1.i_pcb(1, False, 0), card.GET_DATA_CPLC))
    assert dup[0][0] == cplc[0][0]                                    # #101: duplicate final block -> cached replay
    assert b.on_block(t1.block(t1.i_pcb(0, True, 0), b"\x01\x02")) == [(t1.block(t1.r_pcb(1, 0)), "T1 ctrl")]


def test_card_brain_never_goes_silent_on_a_damaged_block():
    """The failing bench run (2026-12-04): the rig's SELECT reached the card
    with one 0x00 of three missing. Silence stalled the firmware for the
    rest of the attach; the endpoint's own answer is R(EDC error), after
    which the host's retransmission is answered normally."""
    b = card.CardBrain()
    b.on_pin(card.PIN_RST, 0)
    b.on_pin(card.PIN_PWR, 0)
    b.on_pin(card.PIN_RST, 1)
    truncated = bytes.fromhex("00 00 0C 00 A4 04 00 07 A0 00 00 03 10 10 08")   # card.log of the run
    assert len(truncated) == 15 and len(RIG_SELECT_BLOCK) == 16
    assert b.on_block(truncated) == [(R_EDC, "T1 ctrl")]
    assert b.on_block(bytes.fromhex("00 00 03 90 00 00")) == [(R_EDC, "T1 ctrl")]   # LEN/LRC mismatch
    assert b.on_block(b"\x00\x01") == [(R_EDC, "T1 ctrl")]                          # not even a header
    assert b.ep.host_ns == 0 and b.ep.ns == 0                           # a bad block changes nothing
    assert b.on_block(RIG_SELECT_BLOCK) == [(PROBE_SELECT_ANSWER, "T1 I-block")]
    b.on_pin(card.PIN_RST, 0)                                           # powered down: silent again
    assert b.on_block(RIG_SELECT_BLOCK) == []


def test_reader_blocks_frame_on_the_silence_gap():
    fr = card.ReaderBlocks(0.05)
    assert fr.poll(0.0) is None                           # nothing buffered
    for i, byte in enumerate(PROBE_IFS_REQUEST):
        fr.feed(byte, i * 0.001)
        assert fr.poll(i * 0.001) is None                 # back-to-back bytes: not yet a block
    assert fr.poll(0.05) is None                           # 46 ms after the last byte
    assert fr.poll(0.075) == PROBE_IFS_REQUEST              # the gap elapsed
    assert fr.poll(1.0) is None                           # delivered once
    fr.feed(0xAB, 2.0)
    assert fr.poll(2.03) is None and fr.poll(2.06) == b"\xab"


def test_card_monitor_has_no_receive_timeout():
    """The card idles for as long as the reader is unpowered: the connect
    timeout must not leak into recv() (bench 2026-12-04: a 5 s socket
    timeout killed the card 5 s after its last command)."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    mon = card.Monitor(srv.getsockname()[1], timeout=3)
    try:
        assert mon.sock.gettimeout() is None
        conn, _ = srv.accept()
        time.sleep(0.3)
        assert not mon.closed.is_set()
        mon.write_char(0x3B)
        conn.settimeout(1)
        assert conn.recv(64) == b"sysbus.usart2 WriteChar 0x3B\n"
        conn.close()                                    # Renode gone: the card ends by itself
        deadline = time.monotonic() + 2
        while not mon.closed.is_set() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert mon.closed.is_set()
    finally:
        srv.close()


def test_card_loop_answers_from_the_renode_log(tmp_path):
    """The card's I/O loop end to end, in process: synthetic renode.out
    lines in (pin levels, firmware bytes), `sysbus.usart2 WriteChar`
    commands out on the monitor socket, and a clean exit when the monitor
    goes away. The same lines the bench produced on 2026-12-03/04."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    out, log = tmp_path / "renode.out", tmp_path / "card.log"
    out.write_text("")
    args = card.argparse.Namespace(monitor_port=srv.getsockname()[1], renode_out=out, log=log,
                                   atr_delay_ms=1, gap_ms=20, rsp_delay_ms=1)
    worker = threading.Thread(target=card.run, args=(args,), daemon=True)
    worker.start()
    deadline_ready = time.monotonic() + 5
    conn, _ = srv.accept()                       # the card's monitor connection
    conn.settimeout(5)
    got = bytearray()

    def feed(lines):
        """What Renode's stdout would have logged."""
        with open(out, "a", encoding="utf-8") as fh:
            fh.writelines("[00:31:24.9841] [INFO] " + l + "\n" for l in lines)

    def hook_lines(block: bytes) -> list[str]:
        """The collapse-proof hook's output for a firmware block (card-hooks.resc.tmpl)."""
        return [l for b in block for l in (f"usart2: CARDUART TX 0x{b:02X}", "usart2: CARDUART SEP")]

    def expect(want: bytes):
        deadline = time.monotonic() + 5
        while bytes(want) not in bytes(got) and time.monotonic() < deadline:
            got.extend(conn.recv(4096))
        assert bytes(got).endswith(want), (bytes(got)[-120:], want)

    def commands(*data: bytes) -> bytes:
        return b"".join(b"sysbus.usart2 WriteChar 0x%02X\n" % b for d in data for b in d)

    while "CARD READY" not in log.read_text() and time.monotonic() < deadline_ready:
        time.sleep(0.02)
    feed(["gpioPortG.cardpins: CARDPIN 1 = 0 #1", "gpioPortG.cardpins: CARDPIN 0 = 0 #2"])
    time.sleep(0.1)                               # VCC on with RST low: no ATR yet
    assert got == b""
    feed(["gpioPortG.cardpins: CARDPIN 1 = 1 #3"])
    expect(commands(card.ATR))                    # RST released -> the ATR, one monitor command per byte
    got.clear()
    feed(hook_lines(PROBE_IFS_REQUEST))
    expect(commands(PROBE_IFS_RESPONSE))          # the firmware's own S(IFS request)
    got.clear()
    feed(hook_lines(RIG_SELECT_BLOCK))            # three 0x00 in a row: every byte arrives
    expect(commands(PROBE_SELECT_ANSWER))         # a T=1 I-block -> 9000 in an I-block
    got.clear()
    feed(AGGREGATED_SELECT_LINES.splitlines())        # the 2026-12-04 run's real (aggregated) log:
    expect(commands(PROBE_SELECT_ANSWER))            #  rebuilt into the complete block (replayed answer)
    got.clear()
    feed(hook_lines(bytes.fromhex("00 00 03 90 00 00")))   # a damaged block: never silence,
    expect(commands(bytes.fromhex("00 91 00 91")))         # R(N(R)=1, EDC error)
    conn.close()
    srv.close()                                   # Renode gone: the card ends by itself
    worker.join(5)
    assert not worker.is_alive()
    text = log.read_text()
    assert "ATR #1" in text and "-> ATR #1" in text and text.rstrip().endswith("CARD STOP: monitor connection closed")


def test_pcsc_status_fields_handle_both_pyscard_layouts():
    atr = [0x3B, 0x85]
    assert rig.pcsc_status_fields(["Cherry ... 00 00", 0x34, 0x02, atr]) == (0x34, 0x02, bytes(atr))
    assert rig.pcsc_status_fields([0x34, 0x02, atr]) == (0x34, 0x02, bytes(atr))
    assert rig.pcsc_status_fields(["name", 0x34, 0x02, None]) == (0x34, 0x02, b"")


def test_list_readers_within_bounds_a_stuck_daemon(monkeypatch):
    """pcscd answers the reader list only after every reader's first
    power-up: slow is fine, a daemon that never answers is an error."""
    monkeypatch.setattr(rig, "list_readers", lambda: ["a"])
    assert rig.list_readers_within(1) == ["a"]

    def stuck():
        time.sleep(5)
        return ["late"]

    monkeypatch.setattr(rig, "list_readers", stuck)
    t0 = time.monotonic()
    with pytest.raises(rig.RigError, match="did not answer within 2s"):
        rig.list_readers_within(2)
    assert 1.5 < time.monotonic() - t0 < 3

    def unreachable():
        raise rig.RigError("pcscd unreachable")

    monkeypatch.setattr(rig, "list_readers", unreachable)
    with pytest.raises(rig.RigError, match="unreachable"):
        rig.list_readers_within(1)


# ------------------------------------------------------ safety-rule locks
FORBIDDEN = ("systemctl", "modprobe", "rmmod", "pkill", "killall", "apt-get", "apt install",
             "pip install", "udevadm")


def test_runner_code_never_touches_the_host_itself():
    """The bench rules, as a test: no service control, no module loads, no
    package installs, no name-pattern kills anywhere in the runner's code
    lines (comments excluded) - nor in the card process it starts."""
    code = "\n".join(line.split("#", 1)[0] for path in (RUNNER, HERE / "iso7816_card.py")
                     for line in path.read_text().splitlines())
    hits = [tok for tok in FORBIDDEN if tok in code]
    assert hits == [], f"forbidden host-touching commands in the runner: {hits}"
    assert rig.MAX_ATTACH_SECONDS == 600
    assert rig.OPENDM40_COMMIT.startswith("97a5c6c5") and len(rig.OPENDM40_COMMIT) == 40
    assert rig.PLACE == "stm32-ccid" and rig.SYSTEM_PCSCD_SOCK == "/run/pcscd/pcscd.comm"
    assert rig.DIAGNOSTICS_SIZE == 28
    assert rig.READER_TIMEOUT_CARD_S == 90 and rig.READER_TIMEOUT_S == 30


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


# --------------------------------------------- the gated rig, card mode
def own_pcsc_client(reader_name: str, budget_s: float = 120.0) -> list[tuple[str, str, int, str]]:
    """This test's OWN client - pyscard's high-level API, independent of the
    runner's low-level one. One row per call: (call, PASS/FAIL/NOTE, ms,
    raw result); NOTE is evidence without a verdict. Robust to the host's own card detectors, which connect to every
    new reader and probe the card: the connect is retried while the card is
    not ready or another client holds the reader; the ATR and both APDUs run
    inside ONE pcsc-lite transaction (so no foreign reset lands between them,
    bounded wait while another client holds it); a transmit that fails because
    the card was reset underneath the handle is retried after a reconnect.
    Both APDUs are idempotent reads (AGENTS.md card-handling table)."""
    from smartcard import Exceptions, scard  # noqa: PLC0415 - hardware import, gated test only
    from smartcard.CardConnection import CardConnection  # noqa: PLC0415
    from smartcard.System import readers  # noqa: PLC0415
    from smartcard.scard import SCARD_LEAVE_CARD, SCARD_RESET_CARD, SCARD_SHARE_SHARED  # noqa: PLC0415
    from smartcard.util import toHexString  # noqa: PLC0415

    card = rig.card_module()
    rows: list[tuple[str, str, int, str]] = []
    deadline = time.monotonic() + budget_s
    protos = CardConnection.T0_protocol | CardConnection.T1_protocol     # pyscard's API: an int mask
    conn = None
    held = False

    def row(call: str, good: bool, raw, t0: float) -> None:
        rows.append((call, "PASS" if good else "FAIL", round((time.monotonic() - t0) * 1000), str(raw)))

    def hexs(data) -> str:
        return toHexString(list(data or [])).replace(" ", "")

    def why(e: Exception) -> str:
        return f"{type(e).__name__}: {e}"

    def hold(seconds: float) -> bool:
        """SCardBeginTransaction, retried while another client holds it
        (pcscd answers SHARING_VIOLATION after a 100 ms nap)."""
        nonlocal held
        until = min(deadline, time.monotonic() + seconds)
        tries = 0
        first = time.monotonic()
        while True:
            t0 = time.monotonic()
            rv, _ = rig.unwrap(scard.SCardBeginTransaction(low.hcard))
            tries += 1
            if rv == 0:
                held = True
                row("beginTransaction" + (f" (try {tries})" if tries > 1 else ""), True,
                    f"waited {(time.monotonic() - first) * 1000:.0f} ms", t0)
                return True
            if rv not in rig.CONNECT_RETRY or time.monotonic() > until:
                row("beginTransaction", False, f"rv=0x{rv & 0xFFFFFFFF:08X} after {tries} tries", t0)
                return False
            time.sleep(0.1)

    def release() -> None:
        nonlocal held
        if held:
            held = False
            t0 = time.monotonic()
            rv, _ = rig.unwrap(scard.SCardEndTransaction(low.hcard, SCARD_LEAVE_CARD))
            row("endTransaction(LEAVE_CARD)", rv == 0, f"rv=0x{rv & 0xFFFFFFFF:08X}", t0)

    try:
        t0 = time.monotonic()
        names = [str(r) for r in readers()]
        row("System.readers()", reader_name in names, names, t0)
        if reader_name not in names:
            return rows
        conn = readers()[names.index(reader_name)].createConnection()
        # pyscard's factory returns a CardConnectionDecorator; the PC/SC
        # handle lives on the wrapped PCSCCardConnection.
        low = getattr(conn, "component", conn)
        tries = []
        while True:
            t0 = time.monotonic()
            try:
                conn.connect(protocol=protos, mode=SCARD_SHARE_SHARED, disposition=SCARD_LEAVE_CARD)
                active = conn.getProtocol()
                row("connect(shared, T0|T1)", active == CardConnection.T1_protocol,
                    f"getProtocol()={active} ({'T=1' if active == CardConnection.T1_protocol else 'NOT T=1'})"
                    f"{' after ' + '; '.join(tries) if tries else ''}", t0)
                break
            except Exceptions.SmartcardException as e:
                tries.append(why(e))
                if time.monotonic() > deadline:
                    row("connect(shared, T0|T1)", False, "; ".join(tries), t0)
                    return rows
                time.sleep(0.5)
        steps = (("SELECT AID", card.SELECT_AID, card.SW_OK),
                 ("GET DATA CPLC", card.GET_DATA_CPLC, card.CPLC_DATA + card.SW_OK))
        attempt = 1
        while True:
            if not hold(rig.CARD_SESSION_BUDGET_S):
                return rows
            retry = False
            try:
                if attempt == 1:
                    t0 = time.monotonic()
                    try:
                        atr = bytes(conn.getATR())
                        row("getATR()", atr == card.ATR,
                            f"{hexs(atr)} (the card's ATR is {hexs(card.ATR)})", t0)
                    except Exceptions.SmartcardException as e:
                        row("getATR()", False, why(e), t0)
                for name, apdu, want in steps:
                    t0 = time.monotonic()
                    try:
                        data, sw1, sw2 = conn.transmit(list(apdu))
                    except Exceptions.SmartcardException as e:
                        row(f"transmit({name}) {hexs(apdu)}", False, why(e) + f" (try {attempt})", t0)
                        retry = True
                        break
                    resp = bytes(data) + bytes([sw1, sw2])
                    row(f"transmit({name}) {hexs(apdu)}", resp == want,
                        f"{hexs(resp)} (SW {hexs(resp[-2:])}; want {hexs(want)})", t0)
            finally:
                release()
            if not retry or attempt == rig.TRANSMIT_TRIES or time.monotonic() > deadline:
                break
            t0 = time.monotonic()
            try:
                conn.reconnect(protocol=protos, mode=SCARD_SHARE_SHARED, disposition=SCARD_RESET_CARD)
                for i in range(len(rows) - 1, -1, -1):     # the transmit that just failed
                    if rows[i][0].startswith("transmit("):
                        if rows[i][1] == "FAIL":            # recovered: keep the evidence, drop the verdict
                            rows[i] = ("recovered " + rows[i][0], "NOTE", rows[i][2], rows[i][3])
                        break
                row(f"reconnect(RESET) -> try {attempt + 1}", True, f"getProtocol()={conn.getProtocol()}", t0)
            except Exceptions.SmartcardException as e:
                row(f"reconnect(RESET) -> try {attempt + 1}", False, why(e), t0)
            attempt += 1
    finally:
        if conn is not None:
            release()
            t0 = time.monotonic()
            try:
                conn.disconnect()
                row("disconnect(LEAVE_CARD)", True, "ok", t0)
            except Exceptions.SmartcardException as e:
                row("disconnect(LEAVE_CARD)", False, why(e), t0)
    return rows


@pytest.mark.skipif(os.environ.get("RENODE_F469_USBIP") != "1",
                    reason="real-firmware Renode/USB/IP rig in card mode: set RENODE_F469_USBIP=1 on the "
                           "bench (attaches a virtual Cherry WITH a virtual contact card to the system "
                           "pcscd for ~1 min)")
def test_card_present_atr_and_apdu_through_pcscd():
    """Card mode, driven in-process so this test's OWN pyscard client can
    talk to the virtual card while the rig holds the attach; then the rig's
    own four checks, then the verified cleanup (card process included).
    No silent pass: any FAIL row - here or in the rig - fails the test."""
    target = rig.cargo_target_dir(rig.REPO_ROOT)
    elf = (target / "thumbv7em-none-eabihf" / "release" / "ccid-firmware") if target else None
    if not elf or not elf.is_file():
        pytest.fail(f"{elf}: the F469 Cherry ELF is missing - build it once with "
                    "`cargo build --release --target thumbv7em-none-eabihf` (this test never builds)")
    args = rig.parse_args(["--card", "--elf", str(elf), "--lock-wait", "30"])
    r = rig.build_rig(args, rig.new_workdir(args.work_root.resolve()))
    assert r.card and not r.build
    own: list[tuple[str, str, int, str]] = []
    try:
        r.bring_up()
        own = own_pcsc_client(r.reader)
        r.run_checks()
    finally:
        r.cleanup()
        r.report(rig.EXIT_OK if r.ok() else rig.EXIT_FAIL, "(card-mode gated test)")
        (r.workdir / "own_client.txt").write_text(
            "\n".join("%-34s %-4s %6d ms  %s" % row for row in own) + "\n", encoding="utf-8")
    print("\nown pyscard client (high-level API):")
    for row in own:
        print("%-34s %-4s %6d ms  %s" % row)
    assert [row for row in own if row[1] == "FAIL"] == [], own
    assert sum(row[0] == f"transmit(GET DATA CPLC) {card.GET_DATA_CPLC.hex().upper()}" for row in own) == 1, own
    calls = [row[0] for row in own]
    assert calls[0] == "System.readers()" and calls[1].startswith("connect("), calls
    assert "getATR()" in calls and calls[-1] == "disconnect(LEAVE_CARD)", calls
    assert sum(c.startswith("transmit(") for c in calls) == 2, calls      # reconnects may add NOTE rows
    assert r.verified and len(r.checks) == 4 and all(c.ok for c in r.checks)
    assert not r.cap_exceeded and not r.card_alive() and not r.renode_alive()
    cleanup = "\n".join(r.cleanup_lines)
    for marker in ("DETACHED", "STOPPED   renode pid", "STOPPED   card pid", "RELEASED", "PASS card pid"):
        assert marker in cleanup, f"cleanup evidence missing: {marker}\n{cleanup}"
