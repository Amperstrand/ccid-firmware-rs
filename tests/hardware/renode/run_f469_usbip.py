#!/usr/bin/env python3
"""run_f469_usbip.py - the REAL STM32F469 firmware ELF against the production
host driver, under Renode. One command (prerequisites + safety rules:
README.md next to this file).

What it does, in order:
  1. locates or builds the F469/Cherry ELF (`cargo build --release --target
     thumbv7em-none-eabihf -p ccid-firmware-rs`);
  2. prepares opendm40's USB.DWC2_OTG model (MIT, pinned commit): the five
     partial-class files merged into ONE C# compile unit, the same procedure
     as opendm40 emu/run.py merge_models();
  3. renders the platform (.repl) and script (.resc) with absolute paths;
  4. starts Renode headless in its own process group (pid + logs in the work
     dir) and waits for the USB/IP export (busid 1-0, 046a:003e);
  5. takes the bench flock and the `stm32-ccid` labgrid place, then attaches
     the device exactly ONCE (`usbip attach -r 127.0.0.1 -b 1-0`);
  6. waits for the SYSTEM pcscd to hotplug the reader and runs the checks;
  7. ALWAYS detaches, stops its own Renode by PID, releases the place and
     VERIFIES the cleanup before deciding the exit code.

A PASS proves: the unmodified firmware enumerates on this host's kernel over
Renode's USB/IP at full speed, the running pcscd's libccid serves it as
`Cherry GmbH SmartTerminal ST-2xxx (ST2XXX-001) 00 00`, card-less status is a
clean "no card", GET_FEATURE_REQUEST advertises what the firmware's
descriptor promises (FEATURE_CCID_ESC_COMMAND included), and Escape 0xD0
returns the 28-byte diagnostics struct.

`--card` (card-present mode) puts a virtual ISO 7816-3 contact card in the
slot: iso7816_card.py, a second process of this rig, plays the card (ATR
after "VCC on + RST released", PPS echo, T=1 card role, a small answer
table). The platform gains the Cortex-M DWT cycle counter and a GPIO sink
on PWR/RST, USART2 is traced, and the card bridges the wire both ways over
the Renode monitor (firmware->card through the log, card->firmware through
`sysbus.usart2 WriteChar`: ~0.1 s PER BYTE, README). pcscd's own first
power-up reads the ATR; the "card-less status" check is replaced by the
rig's pyscard client: shared connect -> T=1, the ATR, SELECT by AID -> 9000,
GET DATA CPLC -> the card's fixed bytes + 9000.

NOT covered: T=0, chained/long T=1 blocks, ORE under bursts (card mode), and
interrupt-IN slot-change notifications (both modes).

SAFETY (shared bench host; encoded below, locked by the unit tests):
  * never touches pcscd, kernel modules, system config or packages - a
    missing prerequisite is a clear error and exit 2, nothing more;
  * at most ONE attached device, for at most MAX_ATTACH_SECONDS (a
    wall-clock watchdog detaches and fails the run when exceeded); the
    `stm32-ccid` place and the bench flock are held for the whole attached
    window;
  * kills only the Renode (and, in card mode, the card process) it started,
    by PID - never a name pattern.

Exit codes: 0 all checks PASS and cleanup verified; 1 a check failed, the
wall-clock cap tripped, or cleanup could not be verified; 2 prerequisite
missing / run refused; 3 bench busy (flock or labgrid place held).
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import importlib.util
import json
import os
import plistlib
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]

EXIT_OK, EXIT_FAIL, EXIT_PREREQ, EXIT_BUSY, EXIT_INTR = 0, 1, 2, 3, 130

RENODE_VERSION_MIN = (1, 17, 1)
DEFAULT_RENODE_DIR = Path("/root/src/tools/renode")
STM32F4_REPL = "platforms/cpus/stm32f4.repl"

OPENDM40_URL = "https://github.com/opendm40/opendm40"
OPENDM40_COMMIT = "97a5c6c5ce216f4ad22666d0efd82ab86395a382"
OPENDM40_PERIPHERALS = Path("emu") / "peripherals"
DWC2_MODEL_FILES = (
    "DWC2_OTG.cs",
    "DWC2_OTG_Endpoint.cs",
    "DWC2_OTG_EndpointIn.cs",
    "DWC2_OTG_EndpointOut.cs",
    "DWC2_OTG_USBIP.cs",
)

VID_PID = "046a:003e"
USB_BUSID = "1-0"
READER_MARKERS = ("Cherry", "ST2XXX-001")
PLACE = "stm32-ccid"
BENCH_LOCK = Path("/tmp/amperstrand-bench.lock")
SYSTEM_PCSCD_SOCK = "/run/pcscd/pcscd.comm"
VHCI_SYSFS = Path("/sys/devices/platform/vhci_hcd.0")
LIBCCID_INFO_PLIST = Path("/usr/lib/pcsc/drivers/ifd-ccid.bundle/Contents/Info.plist")
FIRMWARE_PROFILE_RS = Path("firmware/ccid-firmware/src/device_profile.rs")
ELF_MUST_CONTAIN = (b"Cherry GmbH", b"SmartTerminal ST-2xxx")

DEFAULT_USBIP_PORT = 3240
DEFAULT_TELNET_PORT = 4567
MAX_ATTACH_SECONDS = 600
# Card-less, the reader lists as soon as pcscd opened it. In card mode pcscd
# lists it only after its first power-up read the card's ATR (pcsc-lite 2.0.3
# readerfactory.c RFWaitForReaderInit), ~0.1 s per ATR byte on this wire.
READER_TIMEOUT_S = 30
READER_TIMEOUT_CARD_S = 90
# One SCardListReaders may legitimately wait for a reader's first power-up
# (the ATR costs ~1.5 s on the card-mode wire); beyond this the daemon is stuck.
READER_LIST_CALL_BOUND_S = 60

# --card: the card process and the Renode pieces it needs (README.md).
CARD_SCRIPT = HERE / "iso7816_card.py"
CARD_PINS_CS = HERE / "card_pins.cs"
CARD_REPL_TMPL = HERE / "stm32f469-card.repl.tmpl"
CARD_HOOKS_TMPL = HERE / "card-hooks.resc.tmpl"
CARD_READY_MARKER = "CARD READY"
CARD_READY_TIMEOUT_S = 30.0

# PC/SC v2 part 10 vocabulary. reference/pcsc-lite/src/PCSC/reader.h:
#   :118 SCARD_CTL_CODE(code) = 0x42000000 + code
#   :123 CM_IOCTL_GET_FEATURE_REQUEST = SCARD_CTL_CODE(3400)
#   :130 FEATURE_VERIFY_PIN_DIRECT 0x06, :131 FEATURE_MODIFY_PIN_DIRECT 0x07
#   :133 FEATURE_IFD_PIN_PROPERTIES 0x0A
#   :142 FEATURE_GET_TLV_PROPERTIES 0x12
#   :143 FEATURE_CCID_ESC_COMMAND 0x13   <- the ESCAPE feature is 0x13, not 0x12
# reference/CCID/src/ccid_ifdhandler.h:
#   :23  IOCTL_SMARTCARD_VENDOR_IFD_EXCHANGE = SCARD_CTL_CODE(1)
#   :25  CLASS2_IOCTL_MAGIC 0x330000 (class-2 features are SCARD_CTL_CODE(tag + magic))
#   :37  DRIVER_OPTION_CCID_EXCHANGE_AUTHORIZED 1 (ifdDriverOptions bit 0)
FEATURE_VERIFY_PIN_DIRECT = 0x06
FEATURE_MODIFY_PIN_DIRECT = 0x07
FEATURE_IFD_PIN_PROPERTIES = 0x0A
FEATURE_GET_TLV_PROPERTIES = 0x12
FEATURE_CCID_ESC_COMMAND = 0x13
CLASS2_IOCTL_MAGIC = 0x330000
CM_IOCTL_GET_FEATURE_REQUEST = 3400
VENDOR_IFD_EXCHANGE = 1
# reference/pcsc-lite/src/PCSC/pcsclite.h.in:
#   :131 SCARD_E_NO_SMARTCARD 0x8010000C, :129 SCARD_E_SHARING_VIOLATION 0x8010000B
#   :139 SCARD_E_PROTO_MISMATCH 0x8010000F, :153 SCARD_E_READER_UNAVAILABLE 0x80100017
#   :151 SCARD_E_NOT_TRANSACTED 0x80100016, :204 SCARD_E_COMM_DATA_LOST 0x8010002F
#   :217 SCARD_W_RESET_CARD 0x80100068, :219 SCARD_W_REMOVED_CARD 0x80100069
#   :243 SCARD_PROTOCOL_T1 0x0002, :250 SCARD_SHARE_SHARED 0x0002
#   :253 SCARD_LEAVE_CARD 0x0000, :254 SCARD_RESET_CARD 0x0001
#   :54 PCSCLITE_LOCK_POLL_RATE 100000 us (pcscd.h.in): a SCardBeginTransaction
#   against a lock another client holds answers SHARING_VIOLATION only after
#   that nap (readerfactory.c RFLockSharing) - so a bounded retry loop works.
SCARD_E_NO_SMARTCARD = 0x8010000C
SCARD_E_SHARING_VIOLATION = 0x8010000B
SCARD_E_PROTO_MISMATCH = 0x8010000F
SCARD_E_READER_UNAVAILABLE = 0x80100017
SCARD_E_NOT_TRANSACTED = 0x80100016
SCARD_E_COMM_DATA_LOST = 0x8010002F
SCARD_W_RESET_CARD = 0x80100068
SCARD_W_REMOVED_CARD = 0x80100069
SCARD_PROTOCOL_T1 = 0x0002
SCARD_SHARE_SHARED = 0x0002
SCARD_LEAVE_CARD = 0x0000
SCARD_RESET_CARD = 0x0001
# A connect is retried while one of these comes back: pcscd is still
# power-cycling the card, another client (the host's card detectors probe
# every new card) holds the reader for a moment, or the protocol was reset.
CONNECT_RETRY = (SCARD_E_NO_SMARTCARD, SCARD_E_READER_UNAVAILABLE, SCARD_E_SHARING_VIOLATION,
                 SCARD_W_REMOVED_CARD, SCARD_E_PROTO_MISMATCH)
# A transmit that fails this way is retried after a reconnect (the card was
# reset or powered down underneath the handle - pcscd's idle power-off,
# another client's reset).
TRANSMIT_RETRY = (SCARD_W_RESET_CARD, SCARD_W_REMOVED_CARD, SCARD_E_NOT_TRANSACTED,
                  SCARD_E_READER_UNAVAILABLE, SCARD_E_COMM_DATA_LOST, SCARD_E_NO_SMARTCARD)
# How long the connect (and the transaction wait) may keep retrying while the
# host's own card detectors are busy with the freshly inserted card.
CARD_SESSION_BUDGET_S = 90.0
# ... unless every connect keeps answering SCARD_E_READER_UNAVAILABLE for this
# long: pcscd sets a reader SCARD_UNKNOWN when its event thread gets an error
# from a presence poll (eventhandler.c EHStatusHandlerThread) and that thread
# then exits, so the reader cannot come back before it is re-attached.
DEAD_READER_AFTER_S = 10.0
# crates/ccid-core/src/diagnostics.rs:48 SERIALIZED_SIZE = 28 (7 fields x 4 bytes, LE)
DIAGNOSTICS_SIZE = 28


class RigError(Exception):
    """Something went wrong that is not a check result."""


class PrerequisiteError(RigError):
    """A prerequisite is missing or the run must be refused (exit 2)."""


class BenchBusy(RigError):
    """Another session holds the bench (exit 3)."""


class CapExceeded(RigError):
    """The attached window exceeded MAX_ATTACH_SECONDS."""


class Interrupted(RigError):
    """SIGTERM arrived; the finally block still cleans up."""


def scard_ctl_code(code: int) -> int:
    """POSIX SCARD_CTL_CODE (reader.h:118)."""
    return 0x42000000 + code


def hexs(data) -> str:
    return " ".join("%02X" % b for b in (data or []))


def tail(text: str, n: int = 12) -> str:
    return "\n".join((text or "").strip().splitlines()[-n:])


def oneline(text: str) -> str:
    return " | ".join((text or "").strip().splitlines())


def unwrap(result):
    """pyscard returns [rv, ...] lists for most calls but a bare rv for others."""
    if isinstance(result, (tuple, list)):
        return result[0], list(result[1:])
    return result, []


def run(cmd: list[str], timeout: float | None = 60, **kw) -> subprocess.CompletedProcess:
    """capture_output runner that never raises on a non-zero rc."""
    try:
        return subprocess.run(cmd, capture_output=True, text=True, errors="replace",
                              timeout=timeout, check=False, **kw)
    except FileNotFoundError as e:
        raise PrerequisiteError(f"{cmd[0]}: not found in PATH") from e
    except subprocess.TimeoutExpired as e:
        out = e.stdout if isinstance(e.stdout, str) else (e.stdout or b"").decode("utf-8", "replace")
        err = e.stderr if isinstance(e.stderr, str) else (e.stderr or b"").decode("utf-8", "replace")
        raise RigError(f"{' '.join(cmd)}: timed out after {timeout}s\n{tail(out + err, 8)}") from e


def require(program: str, hint: str) -> str:
    path = shutil.which(program)
    if not path:
        raise PrerequisiteError(f"`{program}` is not in PATH - {hint} (the rig installs nothing)")
    return path


def pcsc():
    """pyscard's low-level API, imported lazily (stdlib-only until the checks run)."""
    try:
        from smartcard import scard  # noqa: PLC0415
    except ImportError as e:
        raise PrerequisiteError(f"pyscard is not importable ({e}) - the rig installs nothing") from e
    return scard


_CARD_MODULE = None


def card_module():
    """iso7816_card.py (stdlib only), loaded lazily: the card's ATR, the
    APDUs and the fixed answers the card checks assert - ONE place to be right."""
    global _CARD_MODULE  # noqa: PLW0603 - a module cache, nothing else
    if _CARD_MODULE is None:
        mod = sys.modules.get("iso7816_card")
        if mod is None:
            spec = importlib.util.spec_from_file_location("iso7816_card", CARD_SCRIPT)
            mod = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = mod
            spec.loader.exec_module(mod)
        _CARD_MODULE = mod
    return _CARD_MODULE


def list_readers() -> list[str]:
    """Reader names of the pcscd named by PCSCLITE_CSOCK_NAME (forced in main)."""
    s = pcsc()
    rv, rest = unwrap(s.SCardEstablishContext(s.SCARD_SCOPE_USER))
    if rv != 0:
        raise RigError(f"SCardEstablishContext failed: 0x{rv & 0xFFFFFFFF:08X} (is the pcscd serving?)")
    ctx = rest[0]
    try:
        rv, rest = unwrap(s.SCardListReaders(ctx, []))
        if rv != 0:
            raise RigError(f"SCardListReaders failed: 0x{rv & 0xFFFFFFFF:08X}")
        return [str(r) for r in (rest[0] if rest else []) or []]
    finally:
        s.SCardReleaseContext(ctx)


def list_readers_within(seconds: float) -> list[str]:
    """list_readers() with a time bound. pcscd answers a reader list only
    once every reader finished its first power-up (pcsc-lite 2.0.3
    readerfactory.c RFWaitForReaderInit), so a slow card delays the answer
    by design - but a daemon that never answers must not stall the rig."""
    box: dict = {}

    def work() -> None:
        try:
            box["readers"] = list_readers()
        except Exception as e:  # noqa: BLE001 - re-raised on the calling thread
            box["error"] = e

    worker = threading.Thread(target=work, daemon=True)
    worker.start()
    worker.join(seconds)
    if worker.is_alive():
        raise RigError(f"SCardListReaders did not answer within {seconds:.0f}s - pcscd's reader list is "
                       "stuck (a reader is stuck in its first power-up)")
    if "error" in box:
        raise box["error"]
    return box["readers"]


def place_holder(place: str = PLACE) -> str | None:
    """Current holder of a labgrid place ('' = free, None = coordinator error).

    `labgrid-client who` prints the GLOBAL table (the -p filter does not
    apply to the output): match rows by the Place column, as
    tests/hardware/labgrid/bench.py does.
    """
    try:
        r = run(["labgrid-client", "-p", place, "who"], timeout=60)
    except RigError:
        return None
    if r.returncode != 0:
        return None
    for line in r.stdout.strip().splitlines()[1:]:
        f = line.split()
        if len(f) >= 4 and f[2] == place:
            return f"{f[0]}@{f[1]}"
    return ""


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        with open(f"/proc/{pid}/stat") as fh:
            return fh.read().rsplit(")", 1)[-1].split()[0] != "Z"
    except (OSError, IndexError):
        return False


def pid_is_renode(pid: int, launcher: str) -> bool:
    """True when `pid` is a live process running THIS Renode install: its
    executable is the launcher, or its command line names the install dir
    (the launcher may exec a runtime binary)."""
    launcher = os.path.realpath(launcher)
    install = os.path.dirname(launcher)
    try:
        if os.path.realpath(f"/proc/{pid}/exe") == launcher:
            return True
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return False
    return install.encode() in cmdline


def pid_runs_script(pid: int, script: str) -> bool:
    """True when `pid` is a live process whose command line names `script`
    (the card process of a run this rig recorded)."""
    try:
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return False
    return str(script).encode() in cmdline


def kill_pid(pid: int) -> None:
    """TERM, wait up to 10 s, KILL - for pids THIS rig recorded, never a name."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            return
        for _ in range(40):
            if not pid_alive(pid):
                return
            time.sleep(0.25)


# ---------------------------------------------------------------- pure parts


def port_is_free(port: int, host: str = "127.0.0.1") -> bool:
    """True when a listener can bind host:port right now (SO_REUSEADDR
    semantics, the same as the servers: opendm40's USB/IP listener sets
    ReuseAddress, DWC2_OTG_USBIP.cs:91). A live listener still blocks the
    bind; sockets in TIME_WAIT from an earlier run do not."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind((host, port))
            return True
    except OSError:
        return False


def pick_free_port(preferred: int, scan: int = 32) -> int:
    """First free TCP port at or above `preferred` (bind test on 127.0.0.1)."""
    for port in range(preferred, preferred + scan):
        if port_is_free(port):
            return port
    raise PrerequisiteError(f"no free TCP port in {preferred}..{preferred + scan - 1}")


MERGE_HEADER = """\
// Merged by tests/hardware/renode/run_f469_usbip.py - DO NOT EDIT.
// Source: https://github.com/opendm40/opendm40 @ {commit} (MIT License).
// Renode compiles every `include` as its own compile unit and partial
// classes cannot span units, so the {count} DWC2_OTG model files are merged
// into ONE: `using` lines hoisted + de-duplicated at the top, file bodies
// concatenated in the pinned order (same procedure as opendm40's
// emu/run.py merge_models()).

"""

USING_LINE = re.compile(r"^using [A-Za-z0-9_.]+;\s*$")


def merge_models(sources: list[tuple[str, str]], commit: str = OPENDM40_COMMIT) -> str:
    """[(file name, text)] -> one C# compile unit (opendm40 emu/run.py procedure).

    Plain `using X;` lines are hoisted and de-duplicated in first-seen
    order; everything else is kept in file order under a `// ---- name ----`
    separator. Any other using directive (alias, static) is refused loudly:
    it would land mid-file and break the compile.
    """
    usings: list[str] = []
    bodies: list[str] = []
    for name, text in sources:
        body: list[str] = []
        for line in text.splitlines():
            if USING_LINE.match(line):
                if line not in usings:
                    usings.append(line)
                continue
            if re.match(r"^\s*using\s", line):
                raise RigError(f"{name}: unsupported using directive cannot be hoisted: {line.strip()}")
            body.append(line)
        bodies.append("// ---- %s ----\n%s" % (name, "\n".join(body)))
    header = MERGE_HEADER.format(commit=commit, count=len(sources))
    return header + "\n".join(usings) + "\n" + "\n".join(bodies) + "\n"


def load_model_sources(peripherals: Path, names=DWC2_MODEL_FILES) -> list[tuple[str, str]]:
    """The pinned model files as (name, text); a missing one is a prerequisite error."""
    missing = [n for n in names if not (peripherals / n).is_file()]
    if missing:
        raise PrerequisiteError(f"{peripherals} lacks pinned model file(s): {', '.join(missing)}")
    return [(n, (peripherals / n).read_text(encoding="utf-8")) for n in names]


TOKEN = re.compile(r"\{\{([A-Z0-9_]+)\}\}")


def render(template: str, **values) -> str:
    """Replace {{NAME}} tokens; an unknown token or a leftover is an error."""
    def sub(m):
        key = m.group(1)
        if key not in values:
            raise RigError(f"template wants {{{{{key}}}}} but no value was given")
        return str(values[key])

    out = TOKEN.sub(sub, template)
    leftover = TOKEN.search(out)
    if leftover:
        raise RigError(f"unresolved template token {leftover.group(0)} after rendering")
    return out


def insert_lines(text: str, anchor: str, new: str, before: bool = False) -> str:
    """Insert the whole lines of `new` right before/after the ONE line that
    equals `anchor` (exact match) - how card mode extends the card-less rig."""
    lines = text.split("\n")
    hits = [i for i, line in enumerate(lines) if line == anchor]
    if len(hits) != 1:
        raise RigError(f"anchor {anchor!r} found {len(hits)} times, want exactly 1")
    at = hits[0] if before else hits[0] + 1
    lines[at:at] = new.rstrip("\n").split("\n") if new.strip() else []
    return "\n".join(lines)


def render_rig(workdir: Path, *, renode_dir: Path, elf: Path, usbip_port: int, trace: bool,
               card: bool = False) -> dict[str, Path]:
    """Write the rendered .repl/.resc (+ trace hooks, + card pieces) into
    `workdir`; absolute paths. Card-less output is exactly the card-less rig:
    card mode appends to the .repl and inserts into the .resc (insert_lines)."""
    workdir.mkdir(parents=True, exist_ok=True)
    paths = {
        "model": workdir / "dwc2-models.cs",
        "repl": workdir / "stm32f469-ccid.repl",
        "resc": workdir / "f469-usbip.resc",
    }
    trace_block = ""
    if trace:
        hooks = workdir / "trace-hooks.resc"
        hooks.write_text((HERE / "trace-hooks.resc.tmpl").read_text(encoding="utf-8"))
        trace_block = f"include @{hooks}\nrunMacro $USBTRACE\nlogLevel 2 sysbus.usb1"
    repl = render(
        (HERE / "stm32f469-ccid.repl.tmpl").read_text(encoding="utf-8"),
        STM32F4_REPL=renode_dir / STM32F4_REPL)
    resc = render(
        (HERE / "f469-usbip.resc.tmpl").read_text(encoding="utf-8"),
        RENODE_LOG=workdir / "renode.log",
        TRACE=trace_block,
        MODEL=paths["model"],
        REPL=paths["repl"],
        ELF=elf,
        USBIP_PORT=usbip_port)
    if card:
        # The GPIO sink is a C# model: included, like the DWC2 model, BEFORE
        # the platform is loaded. The hooks only need the peripherals to
        # exist (they are monitor commands), so they sit right before the
        # boot window, after the ELF is loaded like the card-less hooks.
        paths["pins"] = workdir / "card_pins.cs"
        paths["pins"].write_text(CARD_PINS_CS.read_text(encoding="utf-8"), encoding="utf-8")
        repl = repl.rstrip("\n") + "\n\n" + render(CARD_REPL_TMPL.read_text(encoding="utf-8"))
        resc = insert_lines(resc, f"include @{paths['model']}", f"include @{paths['pins']}")
        resc = insert_lines(resc, 'emulation RunFor "0.3"',
                            render(CARD_HOOKS_TMPL.read_text(encoding="utf-8")), before=True)
    paths["repl"].write_text(repl, encoding="utf-8")
    paths["resc"].write_text(resc, encoding="utf-8")
    return paths


def parse_usbip_list(text: str) -> list[dict]:
    """`usbip list -r <host>` output -> devices (busid, name, vidpid, interfaces)."""
    devs: list[dict] = []
    cur = None
    for line in text.splitlines():
        m = re.match(r"^\s*(\S+): (.*?) \(([0-9a-fA-F]{4}:[0-9a-fA-F]{4})\)\s*$", line)
        if m:
            cur = {"busid": m.group(1), "name": m.group(2), "vidpid": m.group(3).lower(), "interfaces": []}
            devs.append(cur)
            continue
        if cur is not None:
            m = re.match(r"^\s*:\s+(\d+) - (\S.*)$", line)
            if m:
                cur["interfaces"].append(f"{m.group(1)}: {m.group(2)}")
    return devs


def parse_vhci_status(text: str) -> list[dict]:
    """`/sys/devices/platform/vhci_hcd.0/status` rows: `hub port sta spd dev sockfd busid`.

    Column order is the kernel's status_show format; the header line is
    skipped exactly as usbip's own parser does (vhci_driver.c parse_status).
    """
    rows = []
    for line in text.splitlines()[1:]:
        f = line.split()
        if len(f) < 7:
            continue
        rows.append({
            "hub": f[0], "port": int(f[1]), "state": int(f[2]), "speed": int(f[3]),
            "devid": int(f[4], 16), "sockfd": int(f[5]), "busid": f[6],
        })
    return rows


def imported_vhci_ports(status_text: str) -> dict[int, dict]:
    """Live imports: ports with a kernel device id or socket (idle rows are all zero)."""
    rows = parse_vhci_status(status_text)
    return {r["port"]: r for r in rows if r["devid"] != 0 or r["sockfd"] != 0}


def local_device(busid: str) -> tuple[int, int] | None:
    """(bus, devnum) of an imported device from the kernel tree: vhci_hcd.0/usb<hub>/<busid>."""
    hub = busid.split("-")[0]
    try:
        return int(hub), int((VHCI_SYSFS / f"usb{hub}" / busid / "devnum").read_text().strip())
    except (OSError, ValueError, IndexError):
        return None


def parse_usbip_port(text: str) -> list[dict]:
    """`usbip port` output -> [{port, status, remote}] (the user-space view)."""
    records: list[dict] = []
    cur = None
    for line in text.splitlines():
        m = re.match(r"^Port (\d+): <([^>]*)>", line)
        if m:
            cur = {"port": int(m.group(1)), "status": m.group(2), "remote": ""}
            records.append(cur)
            continue
        if cur is not None:
            m = re.search(r"usbip://(\S+)", line)
            if m:
                cur["remote"] = m.group(1)
    return records


def parse_lsusb(text: str) -> dict[tuple[int, int], dict]:
    """`lsusb -v` output -> {(bus, dev): {attribute: value, _iface_classes, _endpoints}}."""
    devs: dict[tuple[int, int], dict] = {}
    cur = None
    for line in text.splitlines():
        m = re.match(r"^Bus (\d{3}) Device (\d{3}): ID ([0-9a-f]{4}:[0-9a-f]{4})", line)
        if m:
            cur = {"_iface_classes": [], "_endpoints": 0}
            devs[(int(m.group(1)), int(m.group(2)))] = cur
            continue
        if cur is None:
            continue
        m = re.match(r"^  (\w+)\s+(.*?)\s*$", line)
        if m:
            key, val = m.group(1), m.group(2)
            idx = re.match(r"^(\d+)\s+(.*)$", val)
            cur[key] = idx.group(2) if key.startswith("i") and idx else val
        elif re.match(r"^\s+bEndpointAddress\s+", line):
            cur["_endpoints"] += 1
        m = re.match(r"^\s+bInterfaceClass\s+(\d+)", line)
        if m:
            cur["_iface_classes"].append(m.group(1))
    return devs


def parse_feature_tlvs(data: bytes) -> list[tuple[int, int, int]]:
    """PCSC_TLV_STRUCTURE list: (tag, length, big-endian ioctl code) triplets."""
    if len(data) % 6:
        raise RigError(f"feature table is {len(data)} bytes, not a multiple of 6")
    return [(data[i], data[i + 1], int.from_bytes(data[i + 2:i + 6], "big")) for i in range(0, len(data), 6)]


def expected_feature_tags(pin_support: int) -> list[int]:
    """Feature tags libccid advertises for a descriptor with this bPINSupport.

    Derived from the firmware's descriptor and the driver's table walk
    (reference/CCID/src/ifdhandler.c, IFDHControl CM_IOCTL_GET_FEATURE_REQUEST):
      :1610 VERIFY_PIN_DIRECT iff bPINSupport bit 0
      :1621 MODIFY_PIN_DIRECT iff bPINSupport bit 1
      :1633 IFD_PIN_PROPERTIES iff bPINSupport != 0
      :1656 GET_TLV_PROPERTIES unconditional
      :1663 CCID_ESC_COMMAND iff ifdDriverOptions bit 0 (the bench sets it, AGENTS.md)
    """
    tags = []
    if pin_support & 0x01:
        tags.append(FEATURE_VERIFY_PIN_DIRECT)
    if pin_support & 0x02:
        tags.append(FEATURE_MODIFY_PIN_DIRECT)
    if pin_support:
        tags.append(FEATURE_IFD_PIN_PROPERTIES)
    tags.append(FEATURE_GET_TLV_PROPERTIES)
    tags.append(FEATURE_CCID_ESC_COMMAND)
    return tags


def expected_feature_tlvs(tags: list[int]) -> bytes:
    """The wire bytes those tags must produce (reference/CCID/src/ccid_ifdhandler.h:23-36)."""
    out = bytearray()
    for tag in tags:
        code = scard_ctl_code(VENDOR_IFD_EXCHANGE) if tag == FEATURE_CCID_ESC_COMMAND \
            else scard_ctl_code(tag + CLASS2_IOCTL_MAGIC)
        out += bytes((tag, 4)) + code.to_bytes(4, "big")
    return bytes(out)


def firmware_pin_support(profile_rs: Path) -> int:
    """bPINSupport of the Cherry profile straight from the firmware source.

    firmware/ccid-firmware/src/device_profile.rs: PROFILE_CHERRY_SMARTTERMINAL_ST2XXX
    (:448) carries `pin_support: PIN_VERIFY_MODIFY`; PIN_VERIFY 0x01 (:117),
    PIN_MODIFY 0x02 (:119), PIN_VERIFY_MODIFY 0x03 (:121).
    """
    text = profile_rs.read_text(encoding="utf-8")
    m = re.search(r"pub const PROFILE_CHERRY_SMARTTERMINAL_ST2XXX: DeviceProfile = DeviceProfile \{(.*?)\n\};", text, re.S)
    if not m:
        raise RigError(f"{profile_rs}: PROFILE_CHERRY_SMARTTERMINAL_ST2XXX not found")
    pin = re.search(r"pin_support:\s*([A-Za-z_0-9]+)", m.group(1))
    if not pin:
        raise RigError(f"{profile_rs}: Cherry profile has no pin_support field")
    names = dict(re.findall(r"pub const (PIN_[A-Z_]+): u8 = (0x[0-9A-Fa-f]+)", text))
    try:
        return int(names[pin.group(1)], 16)
    except KeyError as e:
        raise RigError(f"{profile_rs}: unknown pin_support value {pin.group(1)}") from e


def cargo_target_dir(repo_root: Path) -> Path | None:
    """`cargo metadata` is the authority for the target dir (None when cargo is absent)."""
    cargo = shutil.which("cargo")
    if not cargo:
        return None
    try:
        r = subprocess.run([cargo, "metadata", "--format-version", "1", "--no-deps"],
                           cwd=repo_root, capture_output=True, text=True, errors="replace",
                           timeout=300, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    try:
        return Path(json.loads(r.stdout)["target_directory"])
    except (ValueError, KeyError, TypeError):
        return None


def pcsc_status_fields(rest) -> tuple:
    """SCardStatus payload after the rv -> (state, protocol, atr bytes).
    pyscard 2.x puts the reader NAME first ([name, state, protocol, atr]);
    older builds return [state, protocol, atr]. Keyed on the type of the
    first field - with the name-first layout a fixed [2] is the protocol."""
    fields = [f for f in rest]
    if fields and isinstance(fields[0], str):
        fields = fields[1:]
    return fields[0], fields[1], bytes(fields[2] or [])


TRANSMIT_TRIES = 3


def pcsc_card_session(reader: str, budget_s: float = CARD_SESSION_BUDGET_S) -> tuple[list[str], bool]:
    """The rig's own pyscard client for card mode -> (evidence rows, ok):
    shared connect -> protocol T=1; the ATR equals the card's ATR; SELECT by
    AID -> 9000; GET DATA CPLC -> the card's fixed bytes + 9000.

    Robust to the host's own card detectors (they connect to every new
    reader and probe the card): the connect is retried for `budget_s`
    while pcscd is busy with the card or another client holds the reader
    (CONNECT_RETRY); the ATR and both APDUs then run inside ONE pcsc-lite
    transaction (SCardBeginTransaction, bounded retries while another
    client holds it), so no foreign reset can land between the two APDUs;
    a transmit that fails because the card was reset or powered down
    underneath the handle is retried after a reconnect (TRANSMIT_RETRY).
    Both APDUs are idempotent reads."""
    s = pcsc()
    card = card_module()
    rows: list[str] = []
    deadline = time.monotonic() + budget_s

    def note(good: bool, line: str) -> None:
        rows.append(("PASS " if good else "FAIL ") + line)

    rv, rest = unwrap(s.SCardEstablishContext(s.SCARD_SCOPE_USER))
    if rv != 0:
        raise RigError(f"SCardEstablishContext failed: 0x{rv & 0xFFFFFFFF:08X}")
    ctx = rest[0]
    handle = None
    locked = False

    def lock() -> str:
        """SCardBeginTransaction, retried while another client holds it.
        'ok' | 'reset' (the card was reset since our connect: reconnect) | 'fail'."""
        nonlocal locked
        tries = []
        while True:
            t0 = time.monotonic()
            rv, _ = unwrap(s.SCardBeginTransaction(handle))
            tries.append(f"0x{rv & 0xFFFFFFFF:08X} ({(time.monotonic() - t0) * 1000:.0f} ms)")
            if rv == 0:
                locked = True
                if len(tries) > 1:
                    rows.append(f"NOTE SCardBeginTransaction waited for another client's transaction: "
                                f"{' '.join(tries)}")
                return "ok"
            if rv == SCARD_W_RESET_CARD:
                rows.append("NOTE the card was reset since the connect: SCardReconnect(RESET), then again")
                return "reset"
            if rv not in CONNECT_RETRY:
                note(False, "SCardBeginTransaction -> tries " + " ".join(tries))
                return "fail"
            if time.monotonic() > deadline:
                note(False, "SCardBeginTransaction -> another client kept the transaction for "
                            f"{budget_s:.0f}s: {' '.join(tries[-3:])} (of {len(tries)})")
                return "fail"
            time.sleep(0.1)

    def unlock() -> None:
        nonlocal locked
        if locked:
            locked = False
            s.SCardEndTransaction(handle, s.SCARD_LEAVE_CARD)

    try:
        tries = []
        unavailable_since = None
        while True:
            t0 = time.monotonic()
            rv, rest = unwrap(s.SCardConnect(ctx, reader, s.SCARD_SHARE_SHARED,
                                             s.SCARD_PROTOCOL_T0 | s.SCARD_PROTOCOL_T1))
            tries.append(f"0x{rv & 0xFFFFFFFF:08X} ({(time.monotonic() - t0) * 1000:.0f} ms)")
            if rv == 0:
                break
            unavailable_since = (unavailable_since or time.monotonic()) if rv == SCARD_E_READER_UNAVAILABLE else None
            dead = unavailable_since is not None and time.monotonic() - unavailable_since >= DEAD_READER_AFTER_S
            if rv not in CONNECT_RETRY or time.monotonic() > deadline or dead:
                note(False, f"SCardConnect(shared, T0|T1) -> {len(tries)} tries in "
                            f"{time.monotonic() - (deadline - budget_s):.1f}s: " + " ".join(tries[-6:]))
                if dead:
                    rows.append(f"NOTE every try answered SCARD_E_READER_UNAVAILABLE for {DEAD_READER_AFTER_S:.0f}s: "
                                "pcscd's event thread gave up on this reader (EHStatusHandlerThread 'Error "
                                "communicating to' -> SCARD_UNKNOWN) and it stays so until the reader is "
                                "re-attached - a card exchange did not answer within libccid's read timeout; "
                                "see the card log.")
                return rows, False
            time.sleep(0.5)
        handle, protocol = rest[0], rest[1]
        note(protocol == SCARD_PROTOCOL_T1,
             f"SCardConnect(shared, T0|T1) -> rv=0x{rv & 0xFFFFFFFF:08X} active protocol={protocol} "
             f"({'T=1' if protocol == SCARD_PROTOCOL_T1 else 'NOT T=1'}); tries {' '.join(tries)}")

        steps = (("SELECT AID", card.SELECT_AID, card.SW_OK),
                 ("GET DATA CPLC", card.GET_DATA_CPLC, card.CPLC_DATA + card.SW_OK))
        attempt = 1
        while True:
            lock_state = lock()
            if lock_state == "fail":
                return rows, False
            retryable = lock_state == "reset"
            if lock_state == "ok":
                try:
                    if attempt == 1:
                        t0 = time.monotonic()
                        rv, rest = unwrap(s.SCardStatus(handle))
                        card_state, _, atr = pcsc_status_fields(rest) if rv == 0 else (0, 0, b"")
                        note(rv == 0 and atr == card.ATR,
                             f"SCardStatus -> rv=0x{rv & 0xFFFFFFFF:08X} state=0x{card_state:X} "
                             f"ATR={hexs(atr)} ({len(atr)} bytes; the card's ATR is {hexs(card.ATR)}) "
                             f"{(time.monotonic() - t0) * 1000:.0f} ms")
                        rv, rest = unwrap(s.SCardGetAttrib(handle, s.SCARD_ATTR_ATR_STRING))
                        note(rv == 0 and bytes(rest[0] or []) == card.ATR,
                             f"SCardGetAttrib(SCARD_ATTR_ATR_STRING) -> rv=0x{rv & 0xFFFFFFFF:08X} "
                             f"ATR={hexs(bytes(rest[0] or []) if rest else b'')}")
                    for name, apdu, want in steps:
                        t0 = time.monotonic()
                        rv, rest = unwrap(s.SCardTransmit(handle, s.SCARD_PCI_T1, list(apdu)))
                        resp = bytes(rest[0] if rest and rest[0] is not None else [])
                        ms = (time.monotonic() - t0) * 1000
                        if rv == 0:
                            note(resp == want,
                                 f"SCardTransmit({name} {hexs(apdu)}) -> rv=0x{rv & 0xFFFFFFFF:08X} {ms:.0f} ms "
                                 f"response={hexs(resp)} (SW {hexs(resp[-2:])}); want {hexs(want)}")
                            continue
                        note(False, f"SCardTransmit({name} {hexs(apdu)}) -> rv=0x{rv & 0xFFFFFFFF:08X} "
                                    f"{ms:.0f} ms response={hexs(resp)} (try {attempt})")
                        retryable = rv in TRANSMIT_RETRY
                        break
                finally:
                    unlock()
            if not retryable or attempt >= TRANSMIT_TRIES or time.monotonic() > deadline:
                break
            # the card was reset or powered down underneath the handle: a
            # clean reset, then the pair again inside a fresh transaction
            t0 = time.monotonic()
            rv2, rest2 = unwrap(s.SCardReconnect(handle, s.SCARD_SHARE_SHARED,
                                                 s.SCARD_PROTOCOL_T0 | s.SCARD_PROTOCOL_T1,
                                                 s.SCARD_RESET_CARD))
            if rv2 == 0 and rows[-1].startswith("FAIL SCardTransmit"):
                rows[-1] = rows[-1].replace("FAIL SCardTransmit", "NOTE (transient) SCardTransmit", 1)
            rows.append(f"NOTE SCardReconnect(RESET) rv=0x{rv2 & 0xFFFFFFFF:08X} "
                        f"{(time.monotonic() - t0) * 1000:.0f} ms; attempt {attempt + 1} follows")
            attempt += 1
    finally:
        unlock()
        if handle is not None:
            s.SCardDisconnect(handle, s.SCARD_LEAVE_CARD)
        s.SCardReleaseContext(ctx)
    return rows, not any(r.startswith("FAIL ") for r in rows) and any(r.startswith("PASS ") for r in rows)


@dataclass
class Check:
    name: str
    ok: bool
    evidence: str


@dataclass
class Rig:
    renode_dir: Path
    opendm40_dir: Path
    workdir: Path
    usbip_port: int
    telnet_port: int
    elf: Path | None
    build: bool
    trace: bool
    lock_wait: float
    hold: float = 0.0
    card: bool = False
    t0: float = field(default_factory=time.monotonic)
    proc: subprocess.Popen | None = None
    renode_pid: int | None = None
    card_proc: subprocess.Popen | None = None
    card_pid: int | None = None
    elf_resolved: Path | None = None
    files: dict = field(default_factory=dict)
    checks: list = field(default_factory=list)
    cleanup_lines: list = field(default_factory=list)
    verified: bool = False
    lock_fd: int | None = None
    place_acquired: bool = False
    rhport: int | None = None
    devid: int | None = None
    local_busid: str | None = None
    vhci_before: dict = field(default_factory=dict)
    usb_before: list = field(default_factory=list)
    readers_before: list = field(default_factory=list)
    reader: str | None = None
    attach_t0: float | None = None
    hold_until: float = 0.0
    detached: bool = False
    cap_exceeded: bool = False
    _detach_lock: threading.Lock = field(default_factory=threading.Lock)
    _wd_stop: threading.Event = field(default_factory=threading.Event)

    # ------------------------------------------------------------- plumbing
    def log(self, msg: str) -> None:
        line = f"[T+{time.monotonic() - self.t0:6.1f}s] {msg}"
        print(line, flush=True)
        with open(self.workdir / "runner.log", "a", encoding="utf-8") as fh:
            fh.write(line + "\n")

    def renode(self) -> Path:
        return self.renode_dir / "renode"

    def remote(self) -> str:
        return f"127.0.0.1:{self.usbip_port}"

    def usbip(self, *args: str) -> list[str]:
        """`usbip` command prefix; the client has no host:port syntax, a
        non-default USB/IP port goes through its global --tcp-port option."""
        cmd = ["usbip"]
        if self.usbip_port != DEFAULT_USBIP_PORT:
            cmd += ["--tcp-port", str(self.usbip_port)]
        return [*cmd, *args]

    def remote_url(self) -> str:
        return f"127.0.0.1:{self.usbip_port}/{USB_BUSID}"

    def save_state(self) -> None:
        state = {
            "rhport": self.rhport, "devid": self.devid, "local_busid": self.local_busid,
            "renode_pid": self.renode_pid,
            "renode_exe": str(self.renode()), "usbip_port": self.usbip_port,
            "place_acquired": self.place_acquired,
            "card_pid": self.card_pid, "card_script": str(CARD_SCRIPT),
        }
        (self.workdir / "state.json").write_text(json.dumps(state, indent=1))

    # ----------------------------------------------------------- preflight
    def preflight(self) -> None:
        self.workdir.mkdir(parents=True, exist_ok=True)
        for name in ("renode.out", "renode.log", "renode.pid", "runner.log", "state.json",
                     "card.out", "card.log"):
            (self.workdir / name).unlink(missing_ok=True)
        os.environ["PCSCLITE_CSOCK_NAME"] = SYSTEM_PCSCD_SOCK
        self.log(f"system pcscd socket: {SYSTEM_PCSCD_SOCK} (forced; pcscd itself is never touched)")
        if not os.access(VHCI_SYSFS / "attach", os.W_OK):
            raise PrerequisiteError(f"no write access to {VHCI_SYSFS / 'attach'} - usbip attach needs root "
                                    "(the rig never changes permissions)")
        require("usbip", "usbip client (linux-tools)")
        require("labgrid-client", "bench coordination")
        require("lsusb", "usbutils")
        require("git", "opendm40 checkout verification")
        if not Path(SYSTEM_PCSCD_SOCK).exists():
            raise PrerequisiteError(f"{SYSTEM_PCSCD_SOCK} does not exist - the system pcscd is not serving "
                                    "(the rig never starts or restarts it)")
        if importlib.util.find_spec("smartcard") is None:
            raise PrerequisiteError("pyscard is not importable (the rig installs nothing)")
        if self.card:
            missing = [str(p) for p in (CARD_SCRIPT, CARD_PINS_CS, CARD_REPL_TMPL, CARD_HOOKS_TMPL)
                       if not p.is_file()]
            if missing:
                raise PrerequisiteError(f"card mode lacks {', '.join(missing)}")
            self.log(f"card mode: virtual contact card {CARD_SCRIPT.name} (ATR {hexs(card_module().ATR)}, "
                     "T=1; bytes bridged over the Renode monitor, ~0.1 s per byte)")
        exe = self.renode()
        if not os.access(exe, os.X_OK):
            raise PrerequisiteError(f"Renode not found at {exe} (set $RENODE; needs >= "
                                    f"{'.'.join(map(str, RENODE_VERSION_MIN))})")
        if not (self.renode_dir / STM32F4_REPL).is_file():
            raise PrerequisiteError(f"{self.renode_dir / STM32F4_REPL} missing - is {self.renode_dir} a Renode install?")
        r = run([str(exe), "--version"], timeout=60)
        m = re.search(r"Renode v(\d+)\.(\d+)\.(\d+)", r.stdout + r.stderr)
        if not m:
            raise PrerequisiteError(f"cannot parse `renode --version`: {oneline(r.stdout + r.stderr)}")
        ver = tuple(int(x) for x in m.groups())
        self.log(f"renode: {exe} v{'.'.join(map(str, ver))}")
        if ver < RENODE_VERSION_MIN:
            raise PrerequisiteError(f"Renode {ver} is older than the required {RENODE_VERSION_MIN}")
        pin = firmware_pin_support(REPO_ROOT / FIRMWARE_PROFILE_RS)
        self.log(f"firmware descriptor: Cherry profile bPINSupport=0x{pin:02X} ({FIRMWARE_PROFILE_RS}) -> "
                 "expected feature tags " + " ".join("%02X" % t for t in expected_feature_tags(pin)))
        if LIBCCID_INFO_PLIST.is_file():
            try:
                opts = plistlib.loads(LIBCCID_INFO_PLIST.read_bytes()).get("ifdDriverOptions")
            except Exception:  # noqa: BLE001 - evidence only
                opts = None
            self.log(f"libccid ifdDriverOptions={opts!r} ({LIBCCID_INFO_PLIST}); "
                     "FEATURE_CCID_ESC_COMMAND needs bit 0 (0x0001)")
        try:
            self.readers_before = list_readers()
        except RigError as e:
            raise PrerequisiteError(f"system pcscd not reachable at {SYSTEM_PCSCD_SOCK}: {e}") from e
        self.usb_before = [l for l in run(["lsusb", "-d", VID_PID], timeout=20).stdout.splitlines() if l.strip()]
        self.vhci_before = self.imported_now()
        self.log(f"baseline: pcscd readers={self.readers_before}; {VID_PID} on usb={self.usb_before or 'none'}; "
                 f"vhci imports={sorted(self.vhci_before) or 'none'}")

    # --------------------------------------------------------------- ELF
    def default_elf(self) -> Path | None:
        target = cargo_target_dir(REPO_ROOT)
        return (target / "thumbv7em-none-eabihf" / "release" / "ccid-firmware") if target else None

    def prepare_elf(self) -> Path:
        elf = Path(self.elf) if self.elf else self.default_elf()
        if elf is None:
            raise PrerequisiteError("cargo is not available to resolve the target dir - pass --elf PATH")
        if self.elf and not self.build and not elf.is_file():
            raise PrerequisiteError(f"--elf {elf}: no such file")
        if self.build or not elf.is_file():
            cargo = require("cargo", "building the firmware")
            cmd = [cargo, "build", "--release", "--target", "thumbv7em-none-eabihf", "-p", "ccid-firmware-rs"]
            self.log("building the ELF: " + " ".join(cmd) + f" (cwd {REPO_ROOT})")
            r = run(cmd, timeout=1800, cwd=REPO_ROOT)
            out = r.stdout + r.stderr
            if r.returncode != 0 or not elf.is_file():
                raise PrerequisiteError("cargo build failed:\n" + tail(out, 30))
            self.log("cargo: " + oneline(tail(out, 2)))
        elf = elf.resolve()
        data = elf.read_bytes()
        missing = [s.decode() for s in ELF_MUST_CONTAIN if s not in data]
        if missing:
            raise PrerequisiteError(f"{elf} does not embed {missing} - not the F469 Cherry build (default features)")
        if any(ch.isspace() for ch in str(elf)):
            raise PrerequisiteError(f"ELF path contains whitespace (Renode tokenizer): {elf}")
        st = elf.stat()
        self.log(f"ELF: {elf} ({st.st_size} bytes, mtime {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(st.st_mtime))}, "
                 f"sha256 {hashlib.sha256(data).hexdigest()[:16]})")
        return elf

    # ------------------------------------------------------------ opendm40
    def prepare_model(self) -> Path:
        src = self.opendm40_dir
        git = require("git", "opendm40 checkout verification")
        if not (src / ".git").exists():
            if src.exists() and any(src.iterdir()):
                raise PrerequisiteError(f"{src} exists but is not a git checkout (set OPENDM40_DIR)")
            self.log(f"cloning {OPENDM40_URL} -> {src}")
            r = run([git, "clone", "--no-checkout", OPENDM40_URL, str(src)], timeout=900)
            if r.returncode != 0:
                raise PrerequisiteError(f"git clone of opendm40 failed:\n{tail(r.stdout + r.stderr, 8)}")
        head = run([git, "-C", str(src), "rev-parse", "HEAD"], timeout=60).stdout.strip()
        if head != OPENDM40_COMMIT:
            co = run([git, "-C", str(src), "checkout", "--detach", OPENDM40_COMMIT], timeout=300)
            if co.returncode != 0:
                fe = run([git, "-C", str(src), "fetch", "origin", OPENDM40_COMMIT], timeout=900)
                if fe.returncode != 0:
                    raise PrerequisiteError(f"cannot fetch opendm40 {OPENDM40_COMMIT}:\n{tail(fe.stdout + fe.stderr, 8)}")
                co = run([git, "-C", str(src), "checkout", "--detach", OPENDM40_COMMIT], timeout=300)
            if co.returncode != 0:
                raise PrerequisiteError(f"cannot check out opendm40 {OPENDM40_COMMIT}:\n{tail(co.stdout + co.stderr, 8)}")
        head = run([git, "-C", str(src), "rev-parse", "HEAD"], timeout=60).stdout.strip()
        if head != OPENDM40_COMMIT:
            raise PrerequisiteError(f"{src} is at {head or 'no commit'}, the rig pins {OPENDM40_COMMIT}")
        sources = load_model_sources(src / OPENDM40_PERIPHERALS)
        text = merge_models(sources)
        self.files = render_rig(self.workdir, renode_dir=self.renode_dir, elf=self.elf_resolved,
                                usbip_port=self.usbip_port, trace=self.trace, card=self.card)
        self.files["model"].write_text(text, encoding="utf-8")
        for p in self.files.values():
            if any(ch.isspace() for ch in str(p)):
                raise PrerequisiteError(f"path contains whitespace (Renode tokenizer): {p}")
        self.log(f"opendm40 @ {head[:8]} (MIT): merged {len(sources)} files -> {self.files['model']} "
                 f"({text.count(chr(10))} lines, sha256 {hashlib.sha256(text.encode()).hexdigest()[:16]})")
        return self.files["model"]

    # -------------------------------------------------------------- Renode
    def start_renode(self) -> None:
        pid_path = self.workdir / "renode.pid"
        cmd = [str(self.renode()), "--disable-gui", "-P", str(self.telnet_port),
               "--pid-file", str(pid_path), "-e", f"include @{self.files['resc']}"]
        self.log("starting renode (own process group): " + " ".join(cmd))
        with open(self.workdir / "renode.out", "ab") as out:
            self.proc = subprocess.Popen(cmd, cwd=self.workdir, stdin=subprocess.DEVNULL,
                                         stdout=out, stderr=subprocess.STDOUT, start_new_session=True)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if pid_path.exists() and pid_path.read_text().strip().isdigit():
                self.renode_pid = int(pid_path.read_text().strip())
                self.log(f"renode pid {self.renode_pid} (its own pid file; popen pid {self.proc.pid}), "
                         f"monitor telnet {self.telnet_port}")
                return
            if self.proc.poll() is not None:
                raise RigError(f"renode exited early (rc {self.proc.returncode}):\n{self.renode_tail()}")
            time.sleep(0.1)
        raise RigError(f"renode wrote no pid file within 30 s:\n{self.renode_tail()}")

    def renode_tail(self, n: int = 25) -> str:
        try:
            return tail((self.workdir / "renode.out").read_text(encoding="utf-8", errors="replace"), n)
        except OSError:
            return "(no renode.out)"

    def wait_export(self, timeout: float = 60) -> None:
        deadline = time.monotonic() + timeout
        last = ""
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RigError(f"renode died while waiting for the export:\n{self.renode_tail()}")
            r = run(["timeout", "30", *self.usbip("list", "-r", "127.0.0.1")], timeout=35)
            last = oneline(r.stdout + r.stderr)
            if re.search(r"invalid option|usage:|Name or service not known", r.stderr):
                raise PrerequisiteError(f"the installed usbip client rejected the request: {last}")
            hit = [d for d in parse_usbip_list(r.stdout) if d["busid"] == USB_BUSID and d["vidpid"] == VID_PID]
            if hit:
                d = hit[0]
                self.log(f"usbip export: busid {d['busid']} {d['vidpid']} '{d['name']}' at {self.remote()}; "
                         f"interfaces: {'; '.join(d['interfaces'])}")
                return
            time.sleep(1.0)
        raise RigError(f"`usbip list -r 127.0.0.1` (tcp port {self.usbip_port}) never showed busid {USB_BUSID} {VID_PID} within "
                       f"{timeout:.0f}s; last: {last}\n{self.renode_tail(15)}")

    def renode_alive(self) -> bool:
        if self.proc is not None and self.proc.poll() is None:
            return True
        return self.renode_pid is not None and pid_alive(self.renode_pid)

    def stop_renode(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=10)
        if self.renode_pid is not None and (self.proc is None or self.renode_pid != self.proc.pid):
            # A pid-file pid (Renode's launcher forks) is ours only while
            # it still runs OUR Renode: one that died early frees the
            # number for any process on this host.
            if pid_is_renode(self.renode_pid, str(self.renode())):
                kill_pid(self.renode_pid)
            else:
                self.cleanup_lines.append(
                    f"FAIL pid {self.renode_pid} is not our Renode - left alone")
        self.cleanup_lines.append(f"STOPPED   renode pid {self.renode_pid} (gone={not self.renode_alive()})")

    # ---------------------------------------------------------------- card
    def start_card(self) -> None:
        """The card process (card mode): started BEFORE the attach, so it is
        tailing renode.out when pcscd's first power-up arrives. Own process
        group; READY = tailing + monitor connected."""
        cmd = [sys.executable, str(CARD_SCRIPT), "--monitor-port", str(self.telnet_port),
               "--renode-out", str(self.workdir / "renode.out"), "--log", str(self.workdir / "card.log")]
        self.log("starting card (own process group): " + " ".join(cmd))
        with open(self.workdir / "card.out", "ab") as out:
            self.card_proc = subprocess.Popen(cmd, cwd=self.workdir, stdin=subprocess.DEVNULL,
                                              stdout=out, stderr=subprocess.STDOUT, start_new_session=True,
                                              env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
        self.card_pid = self.card_proc.pid
        self.save_state()
        deadline = time.monotonic() + CARD_READY_TIMEOUT_S
        while time.monotonic() < deadline:
            if self.card_proc.poll() is not None:
                raise RigError("card process exited early "
                               f"(rc {self.card_proc.returncode}):\n{self.card_tail()}")
            if CARD_READY_MARKER in self.card_log_text():
                self.log(f"card pid {self.card_pid} READY (tailing renode.out, monitor connected)")
                return
            time.sleep(0.1)
        raise RigError(f"card pid {self.card_pid} reported no {CARD_READY_MARKER} within "
                       f"{CARD_READY_TIMEOUT_S:.0f}s:\n{self.card_tail()}")

    def card_log_text(self) -> str:
        try:
            return (self.workdir / "card.log").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def card_tail(self, n: int = 12) -> str:
        """card.out = the card's stdout+stderr (log lines and tracebacks)."""
        try:
            return tail((self.workdir / "card.out").read_text(encoding="utf-8", errors="replace"), n)
        except OSError:
            return "(no card.out)"

    def card_alive(self) -> bool:
        return self.card_pid is not None and pid_alive(self.card_pid)

    def stop_card(self) -> None:
        """TERM, wait up to 5 s, KILL - for the card process THIS rig started
        (its own Popen), by PID."""
        if self.card_proc is None:
            return
        for sig in (signal.SIGTERM, signal.SIGKILL):
            if self.card_proc.poll() is None:
                try:
                    self.card_proc.send_signal(sig)
                    self.card_proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    continue
            break
        self.cleanup_lines.append(f"STOPPED   card pid {self.card_pid} (gone={not self.card_alive()})")

    # ------------------------------------------------------------ lifecycle
    def prepare(self) -> None:
        """Everything before Renode starts: preflight, ELF, ports, model + files."""
        self.preflight()
        self.elf_resolved = self.prepare_elf()
        self.usbip_port = pick_free_port(self.usbip_port)
        self.telnet_port = pick_free_port(self.telnet_port)
        self.prepare_model()
        self.log(f"ports: usbip {self.usbip_port}, monitor {self.telnet_port}")

    def bring_up(self) -> None:
        """prepare(), Renode, [card], bench flock + place, the ONE attach,
        then the pcscd reader - what main() and the gated card test share."""
        self.prepare()
        self.start_renode()
        self.wait_export()
        if self.card:
            self.start_card()
        self.take_lock()
        self.acquire_place()
        self.attach()
        self.wait_reader(timeout=READER_TIMEOUT_CARD_S if self.card else READER_TIMEOUT_S)

    # --------------------------------------------------------------- bench
    def take_lock(self) -> None:
        """Cross-project bench flock (tests/hardware/labgrid/bench.py order: flock, then place).

        Opened WITHOUT O_CREAT first: the bench lock file is shared with the
        ubuntu-run CI jobs and fs.protected_regular=2 makes an O_CREAT open
        of somebody else's file in /tmp fail even for root. When this rig
        is the creator the file gets mode 0666, so every bench user can
        hold it afterwards (bench.py opens it O_RDWR).
        """
        try:
            fd = os.open(BENCH_LOCK, os.O_RDWR)
        except FileNotFoundError:
            fd = os.open(BENCH_LOCK, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o666)
            os.fchmod(fd, 0o666)
            self.log(f"created {BENCH_LOCK} (0666)")
        except OSError as e:
            raise BenchBusy(f"cannot open the bench flock {BENCH_LOCK}: {e}") from e
        deadline = time.monotonic() + self.lock_wait
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    os.close(fd)
                    raise BenchBusy(f"bench flock {BENCH_LOCK} is held by another session (waited {self.lock_wait:.0f}s)")
                time.sleep(1.0)
        self.lock_fd = fd
        self.log(f"bench flock taken: {BENCH_LOCK}")

    def release_lock(self) -> None:
        if self.lock_fd is not None:
            try:
                fcntl.flock(self.lock_fd, fcntl.LOCK_UN)
            finally:
                os.close(self.lock_fd)
                self.lock_fd = None
            self.cleanup_lines.append("RELEASED  bench flock")

    def acquire_place(self) -> None:
        holder = place_holder()
        if holder is None:
            raise PrerequisiteError("labgrid coordinator unreachable (`labgrid-client who` failed)")
        try:
            r = run(["labgrid-client", "-p", PLACE, "acquire"], timeout=90)
        except RigError as e:
            raise PrerequisiteError(f"labgrid acquire failed: {e}") from e
        if r.returncode != 0:
            raise BenchBusy(f"labgrid place {PLACE} is held by {holder or 'another session'} "
                            f"{oneline(r.stdout + r.stderr)}".strip())
        self.place_acquired = True
        self.log(f"labgrid place acquired: {PLACE}")

    def release_place(self) -> None:
        if not self.place_acquired:
            return
        try:
            rc = run(["labgrid-client", "-p", PLACE, "release"], timeout=90).returncode
        except RigError as e:
            rc = str(e)
        self.cleanup_lines.append(f"RELEASED  place {PLACE} (rc={rc})")

    # -------------------------------------------------------------- attach
    def vhci_status(self) -> str:
        try:
            return (VHCI_SYSFS / "status").read_text()
        except OSError as e:
            raise PrerequisiteError(f"cannot read {VHCI_SYSFS / 'status'} (vhci_hcd loaded?): {e}") from e

    def imported_now(self) -> dict[int, dict]:
        return imported_vhci_ports(self.vhci_status())

    def attach(self) -> None:
        """The ONLY attach of a run; the cap watchdog starts here."""
        if self.rhport is not None or self.attach_t0 is not None:
            raise RigError("refusing a second attach: at most one device per run")
        self.vhci_before = self.imported_now()
        r = run(["timeout", "20", *self.usbip("attach", "-r", "127.0.0.1", "-b", USB_BUSID)], timeout=25)
        self.attach_t0 = time.monotonic()
        self.log(f"usbip attach: rc={r.returncode} {oneline(r.stdout + r.stderr)}")
        if r.returncode != 0:
            raise RigError(f"usbip attach failed (rc {r.returncode}): {oneline(r.stdout + r.stderr)}")
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            new = {p: row for p, row in self.imported_now().items() if p not in self.vhci_before}
            if len(new) == 1:
                self.rhport, row = next(iter(new.items()))
                self.devid = row["devid"]
                self.local_busid = row["busid"]
                break
            time.sleep(0.2)
        else:
            raise RigError(f"cannot identify the imported vhci port; status now:\n{self.vhci_status()}")
        self.save_state()
        threading.Thread(target=self._watchdog, name="attach-cap", daemon=True).start()
        self.log(f"ATTACHED vhci rhport {self.rhport} (local usb busid {self.local_busid}; the status row's devid "
                 f"{self.devid >> 16}/{self.devid & 0xFFFF} is the REMOTE server bus/dev); "
                 f"hard cap {MAX_ATTACH_SECONDS}s; `usbip port` now: {oneline(run(['usbip', 'port'], timeout=20).stdout)}")

    def _watchdog(self) -> None:
        deadline = self.attach_t0 + MAX_ATTACH_SECONDS
        while not self._wd_stop.wait(0.5):
            if time.monotonic() >= deadline:
                self.cap_exceeded = True
                self.log(f"!! wall-clock cap: attached for {MAX_ATTACH_SECONDS}s - detaching and failing")
                self.detach("wall-clock cap")
                return

    def detach(self, reason: str) -> None:
        """Detach OUR port only (idempotent, watchdog-safe); foreign imports are never touched."""
        with self._detach_lock:
            if self.detached:
                return
            self.detached = True
            self._wd_stop.set()
            port = self.rhport
            if port is None:
                self.cleanup_lines.append(f"DETACHED  nothing was attached ({reason})")
                return
            for attempt in (1, 2):
                if port not in self.imported_now():
                    self.cleanup_lines.append(f"DETACHED  vhci port {port} gone ({reason})")
                    return
                r = run(["timeout", "20", "usbip", "detach", "-p", str(port)], timeout=25)
                self.cleanup_lines.append(f"DETACHED  vhci port {port} via `usbip detach -p {port}` "
                                          f"({reason}, try {attempt}; rc={r.returncode} {oneline(r.stdout + r.stderr)})")
                time.sleep(0.5)

    # -------------------------------------------------------------- checks
    def wait_reader(self, timeout: float = READER_TIMEOUT_S) -> str:
        deadline = time.monotonic() + timeout
        started = time.monotonic()
        seen, names = [], []
        while time.monotonic() < deadline:
            if self.cap_exceeded:
                raise CapExceeded(f"attached longer than {MAX_ATTACH_SECONDS}s while waiting for the reader")
            names = list_readers_within(READER_LIST_CALL_BOUND_S)
            mine = [r for r in names if r not in self.readers_before]
            hit = [r for r in mine if all(k in r for k in READER_MARKERS)]
            if len(hit) == 1:
                self.reader = hit[0]
                self.log(f"pcscd hotplugged the reader: {self.reader} "
                         f"({time.monotonic() - started:.1f}s after the attach)")
                return self.reader
            seen = mine
            if self.card and int(time.monotonic() - started) % 10 < 1:
                self.log(f"waiting for the reader: {time.monotonic() - started:.0f}s; pcscd readers: {names}")
            time.sleep(0.5)
        detail = (f"no new {'+'.join(READER_MARKERS)} reader in the system pcscd within "
                  f"{timeout:.0f}s; new readers seen: {seen or 'none'}; all: {names}")
        self.checks.append(Check("reader identity (pcscd + USB descriptor)", False, detail))
        if self.card:
            detail += "\n" + self.card_tail(8)
        raise RigError("the system pcscd never hotplugged the virtual reader: " + oneline(detail))

    def local_dev(self) -> tuple[int, int]:
        """The virtual device's LOCAL (bus, devnum); it must exist by check time."""
        dev = local_device(self.local_busid) if self.local_busid else None
        if dev is None:
            raise RigError(f"virtual device {self.local_busid} not found under {VHCI_SYSFS}")
        return dev

    def usb_detail(self) -> tuple[bool, str]:
        bus, dev = self.local_dev()
        devs = parse_lsusb(run(["lsusb", "-d", VID_PID, "-v"], timeout=30).stdout)
        d = devs.get((bus, dev))
        if not d:
            return False, f"lsusb: device bus {bus} dev {dev} not found; devices={sorted(devs)}"
        ok = d.get("iSerial") == READER_MARKERS[1]
        return ok, (f"bus {bus} dev {dev}: iManufacturer={d.get('iManufacturer', '?')} "
                    f"iProduct={d.get('iProduct', '?')} iSerial={d.get('iSerial', '?')} bcdUSB={d.get('bcdUSB', '?')} "
                    f"bMaxPacketSize0={d.get('bMaxPacketSize0', '?')} bInterfaceClass={'/'.join(d['_iface_classes']) or '?'} "
                    f"endpoints={d['_endpoints']}")

    def _cap_guard(self) -> None:
        if self.cap_exceeded:
            raise CapExceeded(f"attached longer than {MAX_ATTACH_SECONDS}s")

    def run_checks(self) -> None:
        # Card mode swaps the "no card" proof for the card session; the
        # three card-independent checks run in both modes.
        second = self.check_card_atr_apdu if self.card else self.check_cardless
        for check in (self.check_identity, second, self.check_features, self.check_escape_d0):
            self._cap_guard()
            self.checks.append(check())

    def check_identity(self) -> Check:
        usb_ok, detail = self.usb_detail()
        ok = all(k in (self.reader or "") for k in READER_MARKERS) and usb_ok
        return Check("reader identity (pcscd + USB descriptor)", ok, f"pcscd: {self.reader}\nusb:   {detail}")

    def _direct(self):
        s = pcsc()
        rv, rest = unwrap(s.SCardEstablishContext(s.SCARD_SCOPE_USER))
        if rv != 0:
            raise RigError(f"SCardEstablishContext failed: 0x{rv & 0xFFFFFFFF:08X}")
        ctx = rest[0]
        rv, rest = unwrap(s.SCardConnect(ctx, self.reader, s.SCARD_SHARE_DIRECT, s.SCARD_PROTOCOL_RAW))
        if rv != 0:
            s.SCardReleaseContext(ctx)
            raise RigError(f"SCardConnect(direct) on {self.reader} failed: 0x{rv & 0xFFFFFFFF:08X}")
        return s, ctx, rest[0]

    def _release(self, s, ctx, h) -> None:
        s.SCardDisconnect(h, s.SCARD_LEAVE_CARD)
        s.SCardReleaseContext(ctx)

    def check_cardless(self) -> Check:
        s, ctx, h = self._direct()
        lines, ok = [], True
        try:
            rv, rest = unwrap(s.SCardGetAttrib(h, s.SCARD_ATTR_CHANNEL_ID))
            channel = "n/a"
            if rv == 0 and rest and len(rest[0]) == 4:
                v = int.from_bytes(bytes(rest[0]), "little")
                channel = f"bus {(v >> 8) & 0xFF} dev {v & 0xFF}"
                if ((v >> 8) & 0xFF, v & 0xFF) != self.local_dev():
                    ok = False
                    channel += " != the virtual device (WRONG READER?)"
            lines.append(f"direct connect OK (SCARD_SHARE_DIRECT/RAW); pcscd channel id: {channel}")
            rv, rest = unwrap(s.SCardConnect(ctx, self.reader, s.SCARD_SHARE_SHARED,
                                             s.SCARD_PROTOCOL_T0 | s.SCARD_PROTOCOL_T1))
            if rv == SCARD_E_NO_SMARTCARD:
                lines.append("shared connect -> SCARD_E_NO_SMARTCARD (0x8010000C): clean 'no card'")
            elif rv == 0:
                rv2, st = unwrap(s.SCardStatus(rest[0]))
                atr = pcsc_status_fields(st)[2]
                s.SCardDisconnect(rest[0], s.SCARD_LEAVE_CARD)
                if rv2 == 0 and len(atr) == 0:
                    lines.append("shared connect OK with EMPTY ATR (SCardStatus): clean 'no card'")
                else:
                    ok = False
                    lines.append(f"shared connect OK but SCardStatus is not card-less: rv=0x{rv2 & 0xFFFFFFFF:08X} "
                                 f"ATR={len(atr)} bytes {hexs(atr)}")
            else:
                ok = False
                lines.append(f"shared connect failed: rv=0x{rv & 0xFFFFFFFF:08X}")
        finally:
            self._release(s, ctx, h)
        return Check("card-less status", ok, "\n".join(lines))

    def check_card_atr_apdu(self) -> Check:
        """Card mode: the rig's own client against the virtual card, plus the
        card side's view of the wire (card.log tail) as evidence."""
        try:
            rows, ok = pcsc_card_session(self.reader, CARD_SESSION_BUDGET_S)
        except RigError as e:
            rows, ok = [str(e)], False
        wire = self.card_log_text().strip().splitlines()
        rows.append(f"card.log ({len(wire)} lines), tail:")
        rows.extend("    " + line for line in wire[-24:])
        return Check("card present: ATR + T=1 APDUs through the system pcscd", ok, "\n".join(rows))

    def check_features(self) -> Check:
        try:
            s, ctx, h = self._direct()
        except RigError as e:       # e.g. pcscd gave up on the reader: report, do not abort the run
            return Check("GET_FEATURE_REQUEST (PC/SC v2 part 10 table)", False, str(e))
        try:
            rv, rest = unwrap(s.SCardControl(h, s.SCARD_CTL_CODE(CM_IOCTL_GET_FEATURE_REQUEST), []))
        finally:
            self._release(s, ctx, h)
        if rv != 0:
            return Check("GET_FEATURE_REQUEST (PC/SC v2 part 10 table)", False,
                         f"SCardControl rv=0x{rv & 0xFFFFFFFF:08X}")
        data = bytes(rest[0] if rest else [])
        want = expected_feature_tags(firmware_pin_support(REPO_ROOT / FIRMWARE_PROFILE_RS))
        want_bytes = expected_feature_tlvs(want)
        try:
            tlvs = parse_feature_tlvs(data)
        except RigError as e:
            return Check("GET_FEATURE_REQUEST (PC/SC v2 part 10 table)", False, f"{e}; raw {hexs(data)}")
        tags = [t[0] for t in tlvs]
        esc = [t for t in tlvs if t[0] == FEATURE_CCID_ESC_COMMAND]
        esc_ok = len(esc) == 1 and esc[0][1] == 4 and esc[0][2] == s.SCARD_CTL_CODE(VENDOR_IFD_EXCHANGE)
        ok = bool(tlvs) and esc_ok and data == want_bytes
        lines = [
            f"raw ({len(data)} bytes): {hexs(data)}",
            "TLVs: " + " ".join(f"{t[0]:02X}->0x{t[2]:08X}" for t in tlvs),
            f"expected tags {' '.join('%02X' % t for t in want)} from {FIRMWARE_PROFILE_RS} (bPINSupport) "
            f"+ reference/CCID/src/ifdhandler.c:1610-1672; match={data == want_bytes}",
            f"FEATURE_CCID_ESC_COMMAND (tag 0x13, reader.h:143) present={len(esc) == 1}, "
            f"ioctl==SCARD_CTL_CODE(1) (ccid_ifdhandler.h:23): {esc_ok}; tags seen: {' '.join('%02X' % t for t in tags)}",
        ]
        if data != want_bytes:
            lines.append(f"expected raw: {hexs(want_bytes)}")
        return Check("GET_FEATURE_REQUEST (PC/SC v2 part 10 table)", ok, "\n".join(lines))

    def check_escape_d0(self) -> Check:
        try:
            s, ctx, h = self._direct()
        except RigError as e:
            return Check("Escape 0xD0 -> diagnostics struct", False, str(e))
        try:
            t0 = time.monotonic()
            rv, rest = unwrap(s.SCardControl(h, s.SCARD_CTL_CODE(VENDOR_IFD_EXCHANGE), [0xD0]))
            ms = (time.monotonic() - t0) * 1000
        finally:
            self._release(s, ctx, h)
        data = bytes(rest[0] if rest else [])
        ok = rv == 0 and len(data) == DIAGNOSTICS_SIZE
        return Check("Escape 0xD0 -> diagnostics struct", ok,
                     f"SCardControl(SCARD_CTL_CODE(1), [D0]) rv=0x{rv & 0xFFFFFFFF:08X} {ms:.1f} ms "
                     f"dwLength={len(data)} (want {DIAGNOSTICS_SIZE}, crates/ccid-core/src/diagnostics.rs:48)\n"
                     f"hex: {hexs(data)}")

    # ------------------------------------------------------------- cleanup
    def verify_cleanup(self, timeout: float = 20) -> bool:
        deadline = time.monotonic() + timeout
        while True:
            usb_now = [l for l in run(["lsusb", "-d", VID_PID], timeout=20).stdout.splitlines() if l.strip()]
            leftover = {p: r for p, r in self.imported_now().items() if p not in self.vhci_before}
            port_text = run(["usbip", "port"], timeout=20).stdout
            ours = [r for r in parse_usbip_port(port_text) if r["remote"] == self.remote_url()]
            holder = place_holder()
            try:
                readers = [r for r in list_readers() if r not in self.readers_before]
            except RigError:
                readers = ["<pcscd unreachable>"]
            alive = self.renode_alive()
            card = self.card_alive()
            rows = [
                f"`lsusb -d {VID_PID}`: {'back to baseline' if usb_now == self.usb_before else 'UNEXPECTED ' + str(usb_now)}"
                f" {self.usb_before or '(none)'}",
                f"vhci imported ports: {'back to baseline' if not leftover else 'LEFTOVER ' + str(leftover)}",
                f"`usbip port`: {'no Port in Use' if 'Port in Use' not in port_text else 'Port in Use present'}; "
                f"records for {self.remote_url()}: {len(ours)}",
                f"`labgrid-client -p {PLACE} who`: "
                f"{'free' if holder == '' else holder if holder is not None else 'coordinator unreachable'}",
                f"renode pid {self.renode_pid}: {'gone' if not alive else 'ALIVE'}",
                f"pcscd readers vs baseline: {'no new readers' if not readers else 'LEFTOVER ' + str(readers)}",
            ]
            if self.card_pid is not None:
                rows.append(f"card pid {self.card_pid}: {'gone' if not card else 'ALIVE'}")
            ok = (usb_now == self.usb_before and not leftover and not ours and holder == ""
                  and not alive and not card and not readers)
            if ok or time.monotonic() >= deadline:
                self.cleanup_lines = [l for l in self.cleanup_lines if not l.startswith(("PASS ", "FAIL "))]
                self.cleanup_lines.extend(("PASS " if ok else "FAIL ") + l for l in rows)
                if ok:
                    (self.workdir / "state.json").unlink(missing_ok=True)
                return ok
            time.sleep(0.5)

    def cleanup(self) -> None:
        old_int = signal.signal(signal.SIGINT, signal.SIG_IGN)
        old_term = signal.signal(signal.SIGTERM, signal.SIG_IGN)
        try:
            touched = self.attach_t0 is not None
            if touched:
                self.detach("cleanup")
            else:
                self.cleanup_lines.append("DETACHED  nothing was attached (the run ended before the attach)")
            if self.card_proc is not None:
                self.stop_card()
            if self.proc is not None or self.renode_pid is not None:
                self.stop_renode()
            self.release_place()
            if self.lock_fd is not None:
                self.release_lock()
            if touched or self.place_acquired:
                self.verified = self.verify_cleanup()
            else:
                self.verified = True
                self.cleanup_lines.append("PASS nothing was attached and no place was held - bench untouched")
        except Exception as e:  # noqa: BLE001 - cleanup must never raise
            self.verified = False
            self.cleanup_lines.append(f"FAIL cleanup error: {type(e).__name__}: {e}")
            self.log(traceback.format_exc())
        finally:
            signal.signal(signal.SIGINT, old_int)
            signal.signal(signal.SIGTERM, old_term)

    # --------------------------------------------------------------- report
    def ok(self) -> bool:
        return len(self.checks) == 4 and all(c.ok for c in self.checks) and self.verified and not self.cap_exceeded

    def report(self, rc: int, why: str) -> None:
        verdict = "PASS" if rc == EXIT_OK else "FAIL"
        lines = ["", "=" * 78, "CHECKS", "-" * 78]
        for c in self.checks:
            lines.append(f"{'PASS' if c.ok else 'FAIL'}  {c.name}")
            lines.extend(f"        {l}" for l in c.evidence.splitlines())
        lines += ["-" * 78, "CLEANUP", "-" * 78, *self.cleanup_lines,
                  "-" * 78, f"RESULT: {verdict} (exit {rc}) {why}".rstrip(), f"work dir: {self.workdir}"]
        text = "\n".join(lines)
        print(text, flush=True)
        with open(self.workdir / "runner.log", "a", encoding="utf-8") as fh:
            fh.write(text + "\n")
        (self.workdir / "result.json").write_text(json.dumps({
            "exit": rc, "why": why, "verdict": verdict, "reader": self.reader, "elf": str(self.elf_resolved),
            "usbip_port": self.usbip_port, "telnet_port": self.telnet_port, "rhport": self.rhport,
            "card": self.card, "card_pid": self.card_pid,
            "checks": [{"name": c.name, "ok": c.ok, "evidence": c.evidence} for c in self.checks],
            "cleanup": self.cleanup_lines, "cleanup_verified": self.verified,
        }, indent=1))


def recover(workdir: Path) -> int:
    """Undo a run whose cleanup never happened (SIGKILL) - by recorded ids only."""
    state_path = workdir / "state.json"
    if not state_path.is_file():
        print(f"{workdir}: no state.json - the run ended before its attach (nothing to recover)")
        return EXIT_OK
    st = json.loads(state_path.read_text())
    lines = []
    rhport, devid, busid = st.get("rhport"), st.get("devid"), st.get("local_busid")
    try:
        now = imported_vhci_ports((VHCI_SYSFS / "status").read_text())
    except OSError as e:
        now = {}
        lines.append(f"FAIL cannot read the vhci status: {e}")
    if rhport is None:
        lines.append("DETACHED  nothing was attached")
    elif rhport not in now:
        lines.append(f"DETACHED  vhci port {rhport} already gone")
    elif now[rhport]["devid"] != devid or now[rhport]["busid"] != busid:
        lines.append(f"FAIL vhci port {rhport} now carries another device - left alone")
    else:
        r = run(["timeout", "20", "usbip", "detach", "-p", str(rhport)], timeout=25)
        lines.append(f"DETACHED  vhci port {rhport}: rc={r.returncode} {oneline(r.stdout + r.stderr)}")
    pid, exe = st.get("renode_pid"), st.get("renode_exe")
    if pid and pid_alive(pid):
        try:
            same = os.path.realpath(f"/proc/{pid}/exe") == os.path.realpath(exe)
        except OSError:
            same = False
        if same:
            kill_pid(pid)
            lines.append(f"STOPPED   renode pid {pid}")
        else:
            lines.append(f"FAIL pid {pid} is not {exe} - left alone")
    else:
        lines.append(f"STOPPED   renode pid {pid} already gone")
    card_pid, card_script = st.get("card_pid"), st.get("card_script")
    if not card_pid:
        pass
    elif not pid_alive(card_pid):
        lines.append(f"STOPPED   card pid {card_pid} already gone")
    elif card_script and pid_runs_script(card_pid, card_script):
        kill_pid(card_pid)
        lines.append(f"STOPPED   card pid {card_pid}" if not pid_alive(card_pid)
                     else f"FAIL card pid {card_pid} still alive")
    else:
        lines.append(f"FAIL pid {card_pid} is not our card process - left alone")
    if st.get("place_acquired"):
        r = run(["labgrid-client", "-p", PLACE, "release"], timeout=90)
        lines.append(f"RELEASED  place {PLACE} (rc={r.returncode})")
    usb_now = [l for l in run(["lsusb", "-d", VID_PID], timeout=20).stdout.splitlines() if l.strip()]
    holder = place_holder()
    rows = [f"`lsusb -d {VID_PID}`: {usb_now or 'none'}",
            f"`labgrid-client -p {PLACE} who`: "
            f"{'free' if holder == '' else holder if holder is not None else 'coordinator unreachable'}"]
    ok = not usb_now and holder == "" and not any(l.startswith("FAIL") for l in lines)
    if ok:
        state_path.unlink()
    print("\n".join(lines + [("PASS " if ok else "FAIL ") + r for r in rows]
                  + [f"RESULT: {'PASS' if ok else 'FAIL'} (recover {workdir})"]))
    return EXIT_OK if ok else EXIT_FAIL


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--elf", type=Path, help="firmware ELF to run (default: <cargo target dir>/"
                    "thumbv7em-none-eabihf/release/ccid-firmware, built when missing)")
    ap.add_argument("--build", action="store_true", help="run cargo build first (default: build only when missing)")
    ap.add_argument("--port", type=int, default=DEFAULT_USBIP_PORT,
                    help=f"preferred Renode USB/IP port (default {DEFAULT_USBIP_PORT}; first free port at or above)")
    ap.add_argument("--telnet-port", type=int, default=DEFAULT_TELNET_PORT,
                    help=f"preferred Renode monitor port (default {DEFAULT_TELNET_PORT}; first free at or above)")
    ap.add_argument("--trace", action="store_true",
                    help="add the USB register-write hooks + model log level 2 to the .resc")
    ap.add_argument("--hold", type=float, default=0.0,
                    help="keep the virtual reader attached for N seconds before the checks (interactive "
                         "probing; place + flock stay held, the wall-clock cap still applies)")
    ap.add_argument("--work-root", type=Path,
                    default=Path(os.environ.get("RENODE_RIG_WORK_ROOT") or REPO_ROOT / ".omo" / "renode-runs"),
                    help="work dirs go under <work-root>/<timestamp> (default <repo>/.omo/renode-runs, "
                         "or $RENODE_RIG_WORK_ROOT)")
    ap.add_argument("--renode", type=Path, default=Path(os.environ.get("RENODE") or DEFAULT_RENODE_DIR),
                    help="Renode install dir or its `renode` executable (default $RENODE or /root/src/tools/renode)")
    ap.add_argument("--opendm40-dir", type=Path,
                    default=Path(os.environ.get("OPENDM40_DIR") or "/root/src/tools/opendm40"),
                    help="opendm40 cache checkout (default $OPENDM40_DIR or /root/src/tools/opendm40; cloned on demand)")
    ap.add_argument("--lock-wait", type=float, default=60.0, help="seconds to wait for the bench flock (default 60)")
    ap.add_argument("--render-only", action="store_true",
                    help="prepare + render into the work dir, then stop (no Renode, nothing on the bench)")
    ap.add_argument("--card", action="store_true",
                    help="card-present mode: a virtual ISO 7816-3 contact card (iso7816_card.py, a second "
                         "process of this rig) sits in the slot; the card-less check becomes the card "
                         "session (ATR + T=1 APDUs through the system pcscd). The wire is bridged over "
                         "the Renode monitor at ~0.1 s per byte (README)")
    ap.add_argument("--recover", type=Path, metavar="WORKDIR",
                    help="undo a run whose cleanup never ran (recorded ids only), then verify")
    return ap.parse_args(argv)


def new_workdir(work_root: Path) -> Path:
    """<work-root>/<timestamp>, suffixed -2, -3, ... when that name is taken."""
    stamp = time.strftime("%Y%m%dT%H%M%S")
    workdir = work_root / stamp
    n = 1
    while workdir.exists():
        n += 1
        workdir = work_root / f"{stamp}-{n}"
    return workdir


def build_rig(args: argparse.Namespace, workdir: Path) -> Rig:
    """The Rig behind parsed CLI args - main() and the gated card test."""
    renode = args.renode.resolve()
    return Rig(renode_dir=renode.parent if renode.is_file() else renode,
               opendm40_dir=args.opendm40_dir.resolve(), workdir=workdir,
               usbip_port=args.port, telnet_port=args.telnet_port,
               elf=args.elf.resolve() if args.elf else None,
               build=args.build, trace=args.trace, lock_wait=args.lock_wait, hold=args.hold,
               card=args.card)


def main(argv=None) -> int:
    args = parse_args(argv)
    if args.recover:
        try:
            return recover(args.recover)
        except (RigError, OSError, ValueError) as e:
            print(f"FAIL recover: {type(e).__name__}: {e}")
            return EXIT_FAIL
    rig = build_rig(args, new_workdir(args.work_root.resolve()))
    if not 0 <= rig.hold <= MAX_ATTACH_SECONDS - 60:
        print(f"--hold must be 0..{MAX_ATTACH_SECONDS - 60} (the {MAX_ATTACH_SECONDS}s attached cap is a bench rule)")
        return EXIT_PREREQ
    rc, why = EXIT_FAIL, ""
    raised = False
    old_term = signal.getsignal(signal.SIGTERM)

    def on_term(signum, frame):
        raise Interrupted(f"signal {signum} received")

    signal.signal(signal.SIGTERM, on_term)
    try:
        if args.render_only:
            rig.prepare()
            rig.log("render-only: wrote " + ", ".join(str(p) for p in rig.files.values()))
            why = "(render-only)"
        else:
            rig.bring_up()
            if rig.hold:
                rig.log(f"HOLD: keeping the virtual reader attached for {rig.hold:.0f}s (interactive probing; "
                        f"still under the {MAX_ATTACH_SECONDS}s cap, place + flock held)")
                rig.hold_until = time.monotonic() + rig.hold
                while time.monotonic() < rig.hold_until:
                    rig._cap_guard()
                    time.sleep(0.25)
            rig.run_checks()
            if rig.cap_exceeded:
                raise CapExceeded(f"attached longer than {MAX_ATTACH_SECONDS}s")
            why = ""
    except PrerequisiteError as e:
        raised = True
        rc, why = EXIT_PREREQ, f"prerequisite: {oneline(str(e))}"
        rig.log(f"PREREQUISITE: {e}")
    except BenchBusy as e:
        raised = True
        rc, why = EXIT_BUSY, f"bench busy: {oneline(str(e))}"
        rig.log(f"BENCH BUSY: {e}")
    except CapExceeded as e:
        raised = True
        rc, why = EXIT_FAIL, f"wall-clock cap: {e}"
        rig.log(f"CAP: {e}")
    except Interrupted as e:
        raised = True
        rc, why = EXIT_INTR, f"interrupted: {e}"
        rig.log(f"INTERRUPTED: {e}")
    except KeyboardInterrupt:
        raised = True
        rc, why = EXIT_INTR, "interrupted (SIGINT)"
        rig.log("INTERRUPTED: SIGINT")
    except Exception as e:  # noqa: BLE001 - every path still cleans up
        raised = True
        rc, why = EXIT_FAIL, f"{type(e).__name__}: {oneline(str(e))}"
        rig.log(traceback.format_exc())
    finally:
        signal.signal(signal.SIGTERM, old_term)
        rig.cleanup()
        ok = not raised and (rig.verified if args.render_only else rig.ok())
        if ok:
            rc = EXIT_OK
    rig.report(rc, why)
    return rc


if __name__ == "__main__":
    sys.exit(main())
