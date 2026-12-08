"""Shared helpers for the ATSAME51J20A bootloader scripts.

Both command-line scripts in this folder import this module, so keep the files together.

All addresses and bit positions below come from the Microchip SAME51_DFP device pack
(atdf/ATSAME51J20A.atdf):

* NVM User Page (the "fuses"): 512 bytes at 0x00804000
    - word 0 bits 29:26  NVMCTRL_BOOTPROT  (0xF = no protection, 0xD = 16 KB)
    - word 2 bits 31:0   NVMCTRL_REGION_LOCKS (1 = region unlocked, 32 regions of 32 KB)
* NVMCTRL (base 0x41004000)
    - STATUS  @ +0x12 (16 bit), bits 11:8 = BOOTPROT value currently in effect
    - RUNLOCK @ +0x18 (32 bit), region lock bits currently in effect
"""

from __future__ import annotations

import argparse
import logging
import struct
import sys
import time
import traceback
from pathlib import Path
from typing import Callable, List, Optional

try:
    from pyocd.core import exceptions as pyocd_exceptions
    from pyocd.core.helpers import ConnectHelper
    from pyocd.core.session import Session
    from pyocd.core.target import Target
    from pyocd.flash.eraser import FlashEraser
    from pyocd.flash.loader import MemoryLoader
    from pyocd.utility.cmdline import convert_frequency
except ImportError:  # pragma: no cover - depends on the user's environment
    sys.exit("error: pyOCD is not installed. Run .\\install_pykit_tools.bat (Windows) or "
             "./install_pykit_tools.sh (macOS/Linux) from the project folder.")


# --------------------------------------------------------------------------------------------
# MPLAB Snap (CMSIS-DAP v2 firmware) workaround
# --------------------------------------------------------------------------------------------
# The Snap reports a 512-byte DAP packet size. pyOCD fills block reads so that each response is
# exactly 512 bytes. Tested with pyOCD 0.44.1: one such response works, but two in a row (any
# read of 1016 bytes or more) fails - pyOCD receives an empty response ("bytearray index out
# of range") and the probe can stop responding until it is unplugged. Telling pyOCD the packet
# size is 4 bytes smaller (508) keeps every response below a full USB packet; reads of 1016 B,
# 16 KB and 1 MB then all succeed. Applies only to this process, not to the pyOCD install.
#
# The patch depends on pyOCD internals. If a pyOCD version changes them, the patch cannot be
# installed: PACKET_WORKAROUND_ERROR then says why, and require_packet_workaround() stops the
# script before the Snap or the target is touched (unless --allow-unpatched-pyocd is given).
PACKET_WORKAROUND_ERROR: Optional[str] = None
_packet_size_hook_called = False


def _install_packet_size_workaround() -> Optional[str]:
    """Install the patch. Returns None on success, or the reason it could not be installed."""
    global _packet_size_hook_called
    try:
        import inspect
        from pyocd.probe.pydapaccess.dap_access_cmsis_dap import DAPAccessCMSISDAP
    except ImportError as e:
        return f"pyOCD's CMSIS-DAP module could not be imported ({e})"
    # Look in the class itself: its base class DAPAccessIntf has an identify() stub that does nothing.
    original = DAPAccessCMSISDAP.__dict__.get("identify")
    if not callable(original):
        return "pyOCD's DAPAccessCMSISDAP class has no identify() method any more"
    max_packet_size = getattr(getattr(DAPAccessCMSISDAP, "ID", None), "MAX_PACKET_SIZE", None)
    if max_packet_size is None:
        return "pyOCD no longer defines DAPAccessCMSISDAP.ID.MAX_PACKET_SIZE"
    try:
        source = inspect.getsource(DAPAccessCMSISDAP)
    except (OSError, TypeError) as e:
        return f"pyOCD's source could not be inspected to confirm the patch point ({e})"
    if "self.identify(self.ID.MAX_PACKET_SIZE)" not in source:
        return "pyOCD no longer reads the probe's packet size through identify(MAX_PACKET_SIZE)"
    if getattr(original, "_same51_patched", False):
        return None

    def identify(self, item):
        global _packet_size_hook_called
        value = original(self, item)
        if item == max_packet_size:
            _packet_size_hook_called = True
            if isinstance(value, int) and value >= 128 and value % 64 == 0:
                return value - 4
        return value

    identify._same51_patched = True
    DAPAccessCMSISDAP.identify = identify
    return None


PACKET_WORKAROUND_ERROR = _install_packet_size_workaround()


def _unpatched_message(reason: str) -> str:
    return (f"the MPLAB Snap packet-size workaround could not be installed: {reason}.\n"
            "    Without it the Snap fails on reads of about 1 KB or more (pyOCD gets an empty "
            "response and the Snap\n    stops responding until it is unplugged). This usually "
            "means an untested pyOCD version is installed\n    - run .\\install_pykit_tools.bat (Windows) "
            "or ./install_pykit_tools.sh (macOS/Linux) to install the tested version.\n"
            "    Experts can continue anyway with --allow-unpatched-pyocd.")


def require_packet_workaround(args: argparse.Namespace) -> None:
    """Stop (or warn with --allow-unpatched-pyocd) if the workaround is not installed.

    Call before the Snap or the target is touched."""
    if PACKET_WORKAROUND_ERROR is None:
        return
    if not args.allow_unpatched_pyocd:
        raise ScriptError(_unpatched_message(PACKET_WORKAROUND_ERROR))
    info("WARNING: " + _unpatched_message(PACKET_WORKAROUND_ERROR).splitlines()[0])
    info("WARNING: continuing anyway (--allow-unpatched-pyocd) - the Snap may hang on large reads.")


def require_packet_workaround_applied(args: argparse.Namespace) -> None:
    """After a session has connected: check pyOCD really asked for the packet size through the
    patched method. Call before reading or writing the target."""
    if PACKET_WORKAROUND_ERROR is not None or _packet_size_hook_called:
        return
    reason = "pyOCD connected without reading the packet size through the patched method"
    if not args.allow_unpatched_pyocd:
        raise ScriptError(_unpatched_message(reason))
    info("WARNING: " + reason + "; continuing anyway (--allow-unpatched-pyocd).")

# --------------------------------------------------------------------------------------------
# Device constants (ATSAME51J20A)
# --------------------------------------------------------------------------------------------
TARGET = "atsame51j20a"

FLASH_START = 0x00000000
FLASH_SIZE = 0x00100000            # 1 MB main flash

SRAM_START = 0x20000000
SRAM_SIZE = 0x00040000             # 256 KB

BOOTLOADER_ADDR = 0x00000000
BOOTLOADER_SIZE = 0x4000           # 16 KB

USER_PAGE_ADDR = 0x00804000
USER_PAGE_SIZE = 512

BOOTPROT_POS = 26
BOOTPROT_MASK = 0xF << BOOTPROT_POS        # 0x3C000000, in user page word 0
BOOTPROT_NONE = 0xF                        # 0 KB protected
BOOTPROT_16KB = 0xD                        # 16 KB protected
REGION_LOCKS_OFFSET = 8                    # user page word 2
REGION_LOCKS_ALL_UNLOCKED = 0xFFFFFFFF

NVMCTRL_CTRLA = 0x41004000
NVMCTRL_CTRLA_WMODE_MASK = 0x0030          # 0 = MAN (manual write)
NVMCTRL_CTRLB = 0x41004004
NVMCTRL_CTRLB_CMDEX_KEY = 0xA5 << 8
NVMCTRL_CMD_EP = 0x00                      # erase page (user / aux page only)
NVMCTRL_CMD_WQW = 0x04                     # write quad word (128 bit)
NVMCTRL_CMD_PBC = 0x15                     # page buffer clear
NVMCTRL_INTFLAG = 0x41004010
NVMCTRL_INTFLAG_ERRORS = {"ADDRE (address error)": 0x02, "PROGE (programming error)": 0x04,
                          "LOCKE (lock error)": 0x08, "NVME (NVM error)": 0x40}
NVMCTRL_ADDR = 0x41004014
NVMCTRL_STATUS = 0x41004012
NVMCTRL_STATUS_READY = 0x0001
NVMCTRL_STATUS_BOOTPROT_POS = 8
NVMCTRL_STATUS_BOOTPROT_MASK = 0xF << NVMCTRL_STATUS_BOOTPROT_POS
NVMCTRL_RUNLOCK = 0x41004018

DSU_STATUSA = 0x41002001
DSU_STATUSA_CRSTEXT = 0x02                 # CPU reset extension; write 1 to release the CPU

DHCSR = 0xE000EDF0                         # Cortex-M debug halting control and status
DHCSR_DBGKEY = 0xA05F0000
DHCSR_C_DEBUGEN = 0x1
DHCSR_C_HALT = 0x2
DHCSR_S_HALT = 1 << 17
DEMCR = 0xE000EDFC
DEMCR_VC_CORERESET = 0x1                   # halt at the reset vector when the core leaves reset

HALT_WAIT_S = 1.0                          # after a reset / halt request, wait this long to see HALTED

DEFAULT_BOOTLOADER_FILE = "bootloader_backup.bin"

LOG = logging.getLogger("same51_nvm")
_verbosity = 0


class ScriptError(Exception):
    """A failure that should stop the script with a clear message and a non-zero exit code."""


# --------------------------------------------------------------------------------------------
# Small utilities
# --------------------------------------------------------------------------------------------
def bootprot_kb(value: int) -> int:
    """Size in KB protected by a BOOTPROT field value (0xF -> 0 KB, 0xD -> 16 KB, ...)."""
    return (15 - value) * 8


def step(msg: str) -> None:
    print(f"\n==> {msg}", flush=True)


def info(msg: str) -> None:
    print(f"    {msg}", flush=True)


def userpage_path_for(bootloader_path: Path) -> Path:
    """bootloader_backup.bin -> bootloader_backup.userpage.bin (same folder)."""
    stem = bootloader_path.name[:-4] if bootloader_path.suffix.lower() == ".bin" else bootloader_path.name
    return bootloader_path.with_name(stem + ".userpage.bin")


def confirm(question: str, assume_yes: bool) -> None:
    """Ask y/N. Raises ScriptError if the user does not answer yes."""
    if assume_yes:
        info(f"{question} -> yes (--yes given)")
        return
    if not sys.stdin.isatty():
        raise ScriptError("cannot ask for confirmation (no interactive terminal). "
                          "Re-run with --yes to proceed without a prompt.")
    try:
        answer = input(f"\n{question} [y/N]: ").strip().lower()
    except EOFError:
        raise ScriptError("no answer could be read (input is not an interactive terminal). "
                          "Re-run with --yes to proceed without a prompt. No changes were made "
                          "to the target in this step.") from None
    if answer not in ("y", "yes"):
        raise ScriptError("aborted by user - no changes were made to the target in this step.")


def vector_table_problems(image: bytes) -> List[str]:
    """Sanity-check the Cortex-M vector table at the start of a bootloader image.

    Returns a list of human-readable problems (empty list = looks valid).
    """
    problems = []
    if all(b == 0xFF for b in image):
        return ["image is blank (all 0xFF)"]
    if all(b == 0x00 for b in image):
        return ["image is all 0x00"]
    if len(image) < 8:
        return ["image is shorter than 8 bytes"]

    initial_sp, reset_vector = struct.unpack_from("<II", image, 0)
    if not (SRAM_START < initial_sp <= SRAM_START + SRAM_SIZE) or initial_sp % 4:
        problems.append(f"initial stack pointer 0x{initial_sp:08X} is not a word-aligned address "
                        f"in SRAM (0x{SRAM_START:08X}-0x{SRAM_START + SRAM_SIZE:08X})")
    if not reset_vector & 1:
        problems.append(f"reset vector 0x{reset_vector:08X} does not have the Thumb bit (bit 0) set")
    if not (BOOTLOADER_ADDR <= (reset_vector & ~1) < BOOTLOADER_ADDR + BOOTLOADER_SIZE):
        problems.append(f"reset vector 0x{reset_vector:08X} is outside the bootloader region "
                        f"(0x{BOOTLOADER_ADDR:08X}-0x{BOOTLOADER_ADDR + BOOTLOADER_SIZE - 1:08X})")
    return problems


def first_difference(a: bytes, b: bytes) -> Optional[int]:
    for i, (x, y) in enumerate(zip(a, b)):
        if x != y:
            return i
    return None if len(a) == len(b) else min(len(a), len(b))


# --------------------------------------------------------------------------------------------
# Command line / session
# --------------------------------------------------------------------------------------------
def add_common_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--probe", metavar="UID",
                        help="unique ID (or part of it) of the debug probe to use, e.g. BUR212681170. "
                             "Required only when more than one probe is connected.")
    parser.add_argument("--frequency", "-f", metavar="FREQ", default="1M",
                        help="SWD clock frequency, e.g. 500k, 1M, 4M (default: 1M)")
    parser.add_argument("--yes", "-y", action="store_true",
                        help="do not ask for confirmation before erasing / writing")
    parser.add_argument("--verbose", "-v", action="count", default=0,
                        help="show pyOCD log messages (-v = info, -vv = debug)")
    parser.add_argument("--allow-unpatched-pyocd", action="store_true",
                        help="continue even if the MPLAB Snap packet-size workaround cannot be "
                             "installed in this pyOCD version (the Snap may hang on large reads)")


def configure_logging(verbosity: int) -> None:
    global _verbosity
    _verbosity = verbosity
    level = logging.WARNING if verbosity == 0 else logging.INFO if verbosity == 1 else logging.DEBUG
    logging.basicConfig(level=level, format="    [%(levelname)s] %(message)s")
    if verbosity == 0:
        # The Microchip pack has overlapping memory regions for other SAME51 parts; pyOCD warns
        # about it on every run. It is harmless for this device, so hide it unless -v is given.
        logging.getLogger("pyocd.target.pack.cmsis_pack").setLevel(logging.ERROR)
        # pyOCD probes AP#0..#4 while connecting; the SAME51 only implements the first ones, so
        # "Error probing AP#2/3/4 ... FAULT ACK" is expected and harmless.
        logging.getLogger("pyocd.coresight.discovery").setLevel(logging.CRITICAL)


def open_session(args: argparse.Namespace) -> Session:
    """Select the probe and return an (unopened) pyOCD session for the ATSAME51J20A."""
    try:
        frequency = convert_frequency(args.frequency)
    except Exception:
        raise ScriptError(f"invalid --frequency value '{args.frequency}' (examples: 500k, 1M, 4M)")

    probes = ConnectHelper.get_all_connected_probes(blocking=False, unique_id=args.probe)
    if not probes:
        if args.probe:
            raise ScriptError(f"no connected debug probe matches --probe '{args.probe}'.")
        raise ScriptError("no debug probe found. Check the USB cable and that the probe has "
                          f"CMSIS-DAP firmware (run '\"{sys.executable}\" -m pyocd list').")
    if len(probes) > 1:
        listing = "\n".join(f"      {p.unique_id.strip()}  {p.description}" for p in probes)
        raise ScriptError("more than one debug probe is connected; choose one with --probe UID:\n"
                          + listing)

    probe = probes[0]
    info(f"probe:  {probe.description}  (UID {probe.unique_id.strip()})")
    info(f"target: {TARGET} at {frequency / 1e6:g} MHz SWD")
    return Session(probe, target_override=TARGET, frequency=frequency,
                   connect_mode="halt", resume_on_disconnect=True)


def run(main: Callable[[], None]) -> None:
    """Run a script's main() and turn failures into clean messages and exit codes."""
    try:
        main()
    except ScriptError as e:
        print(f"\nERROR: {e}", file=sys.stderr)
        sys.exit(1)
    except pyocd_exceptions.Error as e:
        print(f"\nERROR (pyOCD): {e.__class__.__name__}: {e}", file=sys.stderr)
        print("    Check that the target is powered and the probe cable is connected; "
              "try a lower --frequency.", file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        print("\nInterrupted - the target may be in a partially erased/programmed state.",
              file=sys.stderr)
        sys.exit(130)
    except Exception as e:  # unexpected failures, usually a USB/probe communication problem
        print(f"\nERROR (unexpected): {e.__class__.__name__}: {e}", file=sys.stderr)
        print("    This is usually a USB / debug-probe communication failure. Unplug and replug "
              "the probe's USB cable, then run the script again.", file=sys.stderr)
        if _verbosity:
            traceback.print_exc()
        else:
            print("    Run with -v to see the full traceback.", file=sys.stderr)
        sys.exit(1)


# --------------------------------------------------------------------------------------------
# Target operations
# --------------------------------------------------------------------------------------------
def read_memory(session: Session, addr: int, size: int) -> bytes:
    return bytes(session.target.read_memory_block8(addr, size))


def read_user_page(session: Session) -> bytearray:
    return bytearray(read_memory(session, USER_PAGE_ADDR, USER_PAGE_SIZE))


def describe_user_page(page: bytes) -> None:
    w0, w1, w2 = struct.unpack_from("<III", page, 0)
    bp = (w0 & BOOTPROT_MASK) >> BOOTPROT_POS
    info(f"user page word0=0x{w0:08X} word1=0x{w1:08X} word2=0x{w2:08X}")
    info(f"  BOOTPROT     = 0x{bp:X} ({bootprot_kb(bp)} KB protected)")
    info(f"  REGION_LOCKS = 0x{w2:08X}"
         + ("  (all unlocked)" if w2 == REGION_LOCKS_ALL_UNLOCKED else "  (some regions LOCKED)"))


def modified_user_page(page: bytes, bootprot: int, unlock_all: bool) -> bytearray:
    """Return a copy of the user page with BOOTPROT (and optionally the lock bits) changed.

    Every other bit, including reserved factory bits, is preserved.
    """
    new = bytearray(page)
    w0 = struct.unpack_from("<I", new, 0)[0]
    w0 = (w0 & ~BOOTPROT_MASK & 0xFFFFFFFF) | ((bootprot & 0xF) << BOOTPROT_POS)
    struct.pack_into("<I", new, 0, w0)
    if unlock_all:
        struct.pack_into("<I", new, REGION_LOCKS_OFFSET, REGION_LOCKS_ALL_UNLOCKED)
    return new


def _nvm_wait_ready(target, what: str, timeout_s: float = 2.0) -> None:
    deadline = time.monotonic() + timeout_s
    while not target.read16(NVMCTRL_STATUS) & NVMCTRL_STATUS_READY:
        if time.monotonic() > deadline:
            raise ScriptError(f"NVMCTRL did not become ready during {what}")


def _nvm_command(target, cmd: int, addr: int, what: str) -> None:
    """Run one NVMCTRL command on addr, wait for it and check the error flags."""
    _nvm_wait_ready(target, what)
    target.write16(NVMCTRL_INTFLAG, 0xFFFF)                  # clear all flags (write 1 to clear)
    target.write32(NVMCTRL_ADDR, addr)
    target.write16(NVMCTRL_CTRLB, NVMCTRL_CTRLB_CMDEX_KEY | cmd)
    _nvm_wait_ready(target, what)
    flags = target.read16(NVMCTRL_INTFLAG)
    errors = {name: bit for name, bit in NVMCTRL_INTFLAG_ERRORS.items() if flags & bit}
    if errors:
        raise ScriptError(f"NVMCTRL reported {', '.join(errors)} during {what} "
                          f"(INTFLAG=0x{flags:04X})")


def write_user_page(session: Session, page: bytes) -> None:
    """Erase + rewrite the whole 512-byte user page and verify it by reading it back.

    This drives NVMCTRL directly from the debugger instead of using the pack's
    ATSAME51_USER_ROW.FLM flash algorithm: with pyOCD 0.44.1 that algorithm reports success for
    the erase but leaves the page unchanged, so bits can never be set back to 1 (e.g. BOOTPROT
    0xD -> 0xF). Sequence: EP (erase page), check blank, PBC (clear page buffer), then load and
    write the page 16 bytes at a time with WQW (write quad word). WP (write page) is not
    supported for the user page.
    """
    if len(page) != USER_PAGE_SIZE:
        raise ScriptError(f"internal error: user page image must be {USER_PAGE_SIZE} bytes")
    target = session.target
    # A plain halt() does nothing while the DSU holds the CPU in reset, and a user page write
    # done in that state stores zeros (seen on hardware: quad word 0 read back as all 0x00).
    ensure_halted(session)
    if not core_really_halted(target):
        raise ScriptError("the core is not halted, so the fuses (user page) were NOT changed. "
                          "Unplug the board's USB-C cable, plug it back in and run the script again.")

    ctrla = target.read16(NVMCTRL_CTRLA)
    target.write16(NVMCTRL_CTRLA, ctrla & ~NVMCTRL_CTRLA_WMODE_MASK)      # WMODE = MAN (manual)
    try:
        _nvm_command(target, NVMCTRL_CMD_EP, USER_PAGE_ADDR, "user page erase")
        erased = read_user_page(session)
        if erased.count(0xFF) != USER_PAGE_SIZE:
            offset = next(i for i, b in enumerate(erased) if b != 0xFF)
            raise ScriptError(f"user page erase did not take effect (0x{USER_PAGE_ADDR + offset:08X} "
                              f"= 0x{erased[offset]:02X}). The page was not written.")

        _nvm_command(target, NVMCTRL_CMD_PBC, USER_PAGE_ADDR, "page buffer clear")
        for offset in range(0, USER_PAGE_SIZE, 16):
            quad = page[offset:offset + 16]
            if quad == b"\xFF" * 16:
                continue                         # already erased - nothing to write
            addr = USER_PAGE_ADDR + offset
            for i in range(0, 16, 4):            # load the page buffer for this quad word
                target.write32(addr + i, struct.unpack_from("<I", quad, i)[0])
            _nvm_command(target, NVMCTRL_CMD_WQW, addr, f"user page write at 0x{addr:08X}")
    finally:
        target.write16(NVMCTRL_CTRLA, ctrla)                             # restore write mode

    readback = read_user_page(session)
    diff = first_difference(page, readback)
    if diff is not None:
        raise ScriptError(f"user page verify FAILED at 0x{USER_PAGE_ADDR + diff:08X} "
                          f"(wrote 0x{page[diff]:02X}, read 0x{readback[diff]:02X}).\n"
                          "    The chip's fuses (user page) are now WRONG. Do NOT unplug the board or "
                          "press RESET:\n    the wrong values take effect at the next reset. Keep the "
                          "fuse backup (.userpage.bin) safe\n    and get help to write it back (README: "
                          "'Restoring the original fuses by hand').")
    info("user page written and verified")


def effective_protection(session: Session):
    """Return (BOOTPROT, RUNLOCK) currently in effect, as reported by NVMCTRL."""
    status = session.target.read16(NVMCTRL_STATUS)
    runlock = session.target.read32(NVMCTRL_RUNLOCK)
    return (status & NVMCTRL_STATUS_BOOTPROT_MASK) >> NVMCTRL_STATUS_BOOTPROT_POS, runlock


def check_effective_protection(session: Session, want_bootprot: int,
                               want_runlock: Optional[int]) -> None:
    bootprot, runlock = effective_protection(session)
    info(f"NVMCTRL in effect: BOOTPROT=0x{bootprot:X} ({bootprot_kb(bootprot)} KB), "
         f"RUNLOCK=0x{runlock:08X}")
    if bootprot != want_bootprot:
        raise ScriptError(f"NVMCTRL reports BOOTPROT=0x{bootprot:X} but 0x{want_bootprot:X} was "
                          "written. The new fuse value has not taken effect - power-cycle the "
                          "board and run the script again.")
    if want_runlock is not None and runlock != want_runlock:
        raise ScriptError(f"NVMCTRL reports RUNLOCK=0x{runlock:08X} (expected 0x{want_runlock:08X}). "
                          "Power-cycle the board and run the script again.")


def _wait_halted(target, timeout_s: float = HALT_WAIT_S) -> bool:
    deadline = time.monotonic() + timeout_s
    while True:
        if target.get_state() == Target.State.HALTED:
            return True
        if time.monotonic() > deadline:
            return False
        time.sleep(0.02)


def core_really_halted(target) -> bool:
    """True if the core is halted and NOT held in reset by the DSU (read from the hardware)."""
    if target.read8(DSU_STATUSA) & DSU_STATUSA_CRSTEXT:
        return False
    return bool(target.read32(DHCSR) & DHCSR_S_HALT)


def ensure_halted(session: Session) -> None:
    """Make sure the core is halted: pyOCD's flash algorithms only run on a halted core, and
    NVMCTRL writes from the debugger (the user page) store zeros while the CPU is held in reset.

    On a SAM D5x/E5x the DSU can hold the CPU in reset ("CPU reset extension",
    DSU.STATUSA.CRSTEXT), e.g. right after pyOCD connects. pyOCD then reports the state as RESET
    and its halt() has no effect. Here the halt request and a reset vector catch are set first,
    then CRSTEXT is released, so the core stops at the reset vector without running any code.
    """
    target = session.target
    if core_really_halted(target):
        return
    if target.read8(DSU_STATUSA) & DSU_STATUSA_CRSTEXT:
        info("core held in reset by the DSU (CPU reset extension) - halting it at the reset vector")
        demcr = target.read32(DEMCR)
        target.write32(DEMCR, demcr | DEMCR_VC_CORERESET)
        target.write32(DHCSR, DHCSR_DBGKEY | DHCSR_C_DEBUGEN | DHCSR_C_HALT)
        target.write8(DSU_STATUSA, DSU_STATUSA_CRSTEXT)
        deadline = time.monotonic() + HALT_WAIT_S
        while not core_really_halted(target) and time.monotonic() < deadline:
            time.sleep(0.01)
        target.write32(DEMCR, demcr)
    if not core_really_halted(target):
        target.halt()
    if not _wait_halted(target) or not core_really_halted(target):
        raise ScriptError(f"the core did not halt (state: {target.get_state().name}). Nothing was "
                          "erased or programmed in this step. Unplug the board's USB-C cable to "
                          "power-cycle it, plug it back in and run the script again.")


def reset_and_halt(session: Session) -> None:
    """Reset the target and leave the core halted, retrying the reset once if needed."""
    target = session.target
    for attempt in (1, 2):
        target.reset_and_halt()
        if _wait_halted(target):
            return
        info(f"core did not halt after reset (state: {target.get_state().name}) - "
             + ("trying to halt it" if attempt == 1 else "last attempt"))
        try:
            ensure_halted(session)
            return
        except ScriptError:
            if attempt == 2:
                raise
            info("resetting again")


def clear_protection(session: Session) -> None:
    """Make sure BOOTPROT=0xF and all regions are unlocked, both in the user page and in effect."""
    page = read_user_page(session)
    new = modified_user_page(page, BOOTPROT_NONE, unlock_all=True)
    if new == page:
        info("user page already has BOOTPROT=0xF and all regions unlocked - no fuse write needed")
    else:
        info("writing user page with BOOTPROT=0xF (0 KB) and all regions unlocked "
             "(all other fuse bits preserved)")
        write_user_page(session, new)
    info("resetting target so NVMCTRL reloads the fuses")
    reset_and_halt(session)
    check_effective_protection(session, BOOTPROT_NONE, REGION_LOCKS_ALL_UNLOCKED)


def erase_main_flash_and_verify(session: Session) -> None:
    info(f"erasing main flash 0x{FLASH_START:08X}-0x{FLASH_START + FLASH_SIZE - 1:08X} "
         "(user page / fuses are NOT touched)")
    ensure_halted(session)
    FlashEraser(session, FlashEraser.Mode.SECTOR).erase([(FLASH_START, FLASH_START + FLASH_SIZE)])
    info("blank-checking all 1 MB (this takes a few seconds)...")
    chunk = 0x10000
    for addr in range(FLASH_START, FLASH_START + FLASH_SIZE, chunk):
        data = read_memory(session, addr, chunk)
        if data.count(0xFF) != len(data):
            offset = next(i for i, b in enumerate(data) if b != 0xFF)
            raise ScriptError(f"blank check FAILED: 0x{addr + offset:08X} = 0x{data[offset]:02X} "
                              "after erase")
    info("main flash erased and verified blank")


def program_and_verify(session: Session, addr: int, data: bytes) -> None:
    ensure_halted(session)
    loader = MemoryLoader(session, chip_erase="sector", smart_flash=False, trust_crc=False)
    loader.add_data(addr, data)
    loader.commit()
    readback = read_memory(session, addr, len(data))
    diff = first_difference(data, readback)
    if diff is not None:
        raise ScriptError(f"verify FAILED at 0x{addr + diff:08X} "
                          f"(expected 0x{data[diff]:02X}, read 0x{readback[diff]:02X})")
    info(f"{len(data)} bytes at 0x{addr:08X} programmed and verified")
