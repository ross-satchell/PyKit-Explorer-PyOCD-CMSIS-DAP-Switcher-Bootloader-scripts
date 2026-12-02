"""Copy a CircuitPython UF2 file to the PyKit Explorer's PYKITBOOT drive and verify it.

Used by copy-uf2_to_pykitboot.py and by erase-chip_program-bootloader_set-bootprot.py --copy-uf2.
Python standard library only (no pyOCD needed). Supports Windows, macOS and Linux.

How it works:
  1. Check the UF2 file: every 512-byte block has valid UF2 magic numbers, the blocks are
     numbered 0..N-1 with no gaps, and every block writes 256 bytes inside the application
     area 0x00004000-0x000FFFFF (never into the 16 KB bootloader). The CircuitPython version
     line (as written to boot_out.txt) is read from the firmware image inside the UF2.
  2. Find the drive: a volume labelled PYKITBOOT whose INFO_UF2.TXT contains
     "Board-ID: SAME51J20A-PyKitExplorer-v0".
  3. Copy the file. The UF2 bootloader writes it to flash and resets.
  4. Wait for PYKITBOOT to disappear, then for a new CIRCUITPY drive to appear, and check the
     first line of its boot_out.txt equals the version line from the UF2.
"""

from __future__ import annotations

import os
import re
import struct
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional

# --------------------------------------------------------------------------------------------
# Constants
# --------------------------------------------------------------------------------------------
UF2_PATH = Path(__file__).resolve().parent / "firmware" / "firmware.uf2"

BOOT_LABEL = "PYKITBOOT"
CIRCUITPY_LABEL = "CIRCUITPY"
BOARD_ID = "SAME51J20A-PyKitExplorer-v0"

APP_START = 0x00004000          # first address after the 16 KB bootloader
FLASH_END = 0x00100000          # 1 MB flash

UF2_BLOCK_SIZE = 512
UF2_MAGIC_START0 = 0x0A324655
UF2_MAGIC_START1 = 0x9E5D5157
UF2_MAGIC_END = 0x0AB16F30
UF2_PAYLOAD_SIZE = 256
UF2_FLAG_NOT_MAIN_FLASH = 0x00000001
UF2_FLAG_FILE_CONTAINER = 0x00001000
UF2_FLAG_FAMILY_ID = 0x00002000
UF2_FAMILY_SAMD51 = 0x55114460

DEFAULT_TIMEOUT_S = 30.0
POLL_S = 0.5


class UF2Error(Exception):
    """A failure that should stop the tool with a clear message and a non-zero exit code."""


def step(msg: str) -> None:
    print(f"\n==> {msg}", flush=True)


def info(msg: str) -> None:
    print(f"    {msg}", flush=True)


def confirm(question: str, assume_yes: bool) -> None:
    if assume_yes:
        info(f"{question} -> yes (--yes given)")
        return
    if not sys.stdin.isatty():
        raise UF2Error("cannot ask for confirmation (no interactive terminal). "
                       "Re-run with --yes to proceed without a prompt.")
    try:
        answer = input(f"\n{question} [y/N]: ").strip().lower()
    except EOFError:
        raise UF2Error("no answer could be read (input is not an interactive terminal). "
                       "Re-run with --yes to proceed without a prompt.") from None
    if answer not in ("y", "yes"):
        raise UF2Error("aborted by user - nothing was copied.")


# --------------------------------------------------------------------------------------------
# UF2 file
# --------------------------------------------------------------------------------------------
@dataclass
class UF2Image:
    path: Path
    data: bytes
    blocks: int
    start: int
    end: int                     # exclusive
    version_line: str            # e.g. "Adafruit CircuitPython 10.1.0-... on 2025-10-27; ..."


def load_uf2(path: Path = UF2_PATH) -> UF2Image:
    """Read and fully check a UF2 file. Raises UF2Error describing the first problem found."""
    if not path.is_file():
        raise UF2Error(f"UF2 file '{path}' not found")
    data = path.read_bytes()
    if not data or len(data) % UF2_BLOCK_SIZE:
        raise UF2Error(f"'{path}' is {len(data)} bytes - a UF2 file is a non-empty multiple of "
                       f"{UF2_BLOCK_SIZE} bytes")

    n = len(data) // UF2_BLOCK_SIZE
    seen_blocks = set()
    seen_addrs = set()
    image: Dict[int, bytes] = {}
    for i in range(n):
        off = i * UF2_BLOCK_SIZE
        (m0, m1, flags, addr, size, block_no, num_blocks, family) = struct.unpack_from("<8I", data, off)
        (m_end,) = struct.unpack_from("<I", data, off + UF2_BLOCK_SIZE - 4)
        where = f"block {i} (file offset 0x{off:X})"
        if m0 != UF2_MAGIC_START0 or m1 != UF2_MAGIC_START1 or m_end != UF2_MAGIC_END:
            raise UF2Error(f"{where}: bad UF2 magic numbers - not a valid UF2 file")
        if flags & (UF2_FLAG_NOT_MAIN_FLASH | UF2_FLAG_FILE_CONTAINER):
            raise UF2Error(f"{where}: flags 0x{flags:08X} mark it as not-for-main-flash / a file "
                           "container - not a firmware image for this board")
        if flags & UF2_FLAG_FAMILY_ID and family != UF2_FAMILY_SAMD51:
            raise UF2Error(f"{where}: family ID 0x{family:08X} is not SAMD51/SAME5x "
                           f"(0x{UF2_FAMILY_SAMD51:08X})")
        if num_blocks != n:
            raise UF2Error(f"{where}: says the file has {num_blocks} blocks, but it has {n}")
        if block_no in seen_blocks or block_no >= n:
            raise UF2Error(f"{where}: block number {block_no} is duplicated or out of range")
        seen_blocks.add(block_no)
        if size != UF2_PAYLOAD_SIZE or addr % UF2_PAYLOAD_SIZE:
            raise UF2Error(f"{where}: payload {size} bytes at 0x{addr:08X} - the PyKit Explorer "
                           f"bootloader only accepts {UF2_PAYLOAD_SIZE}-byte, "
                           f"{UF2_PAYLOAD_SIZE}-byte-aligned blocks")
        if addr < APP_START or addr + size > FLASH_END:
            raise UF2Error(f"{where}: writes 0x{addr:08X}-0x{addr + size - 1:08X}, outside the "
                           f"application area 0x{APP_START:08X}-0x{FLASH_END - 1:08X} "
                           "(it would overlap the bootloader or run past the end of flash)")
        if addr in seen_addrs:
            raise UF2Error(f"{where}: address 0x{addr:08X} is written by more than one block")
        seen_addrs.add(addr)
        image[addr] = data[off + 32: off + 32 + size]
    if len(seen_blocks) != n:
        raise UF2Error("block numbers are not complete (0..N-1)")

    start = min(image)
    end = max(image) + UF2_PAYLOAD_SIZE
    flat = bytearray(b"\xFF" * (end - start))
    for addr, payload in image.items():
        flat[addr - start: addr - start + UF2_PAYLOAD_SIZE] = payload

    match = re.search(rb"Adafruit CircuitPython [^\x00\r\n]{1,200}", flat)
    if not match:
        raise UF2Error(f"'{path}' does not contain a CircuitPython version string - is it a "
                       "CircuitPython build?")
    version_line = match.group(0).decode("ascii", errors="replace")
    return UF2Image(path, data, n, start, end, version_line)


# --------------------------------------------------------------------------------------------
# Drive discovery (Windows / macOS / Linux)
# --------------------------------------------------------------------------------------------
def _label_pattern(label: str) -> "re.Pattern[str]":
    # macOS names a second volume with the same label "LABEL 1"; Linux automounters use "LABEL1".
    return re.compile(rf"^{re.escape(label)}( ?\d+)?$")


def _windows_volumes() -> Dict[str, str]:
    """Return {root path: volume label} for all mounted drive letters."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetLogicalDrives.restype = wintypes.DWORD
    kernel32.GetVolumeInformationW.argtypes = [
        wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD), wintypes.LPWSTR,
        wintypes.DWORD]
    kernel32.GetVolumeInformationW.restype = wintypes.BOOL
    # Don't pop up "There is no disk in the drive" dialogs for empty card readers.
    SEM_FAILCRITICALERRORS, SEM_NOOPENFILEERRORBOX = 0x0001, 0x8000
    old_mode = kernel32.SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOOPENFILEERRORBOX)
    try:
        volumes = {}
        mask = kernel32.GetLogicalDrives()
        for i in range(26):
            if mask & (1 << i):
                root = f"{chr(ord('A') + i)}:\\"
                buf = ctypes.create_unicode_buffer(261)
                if kernel32.GetVolumeInformationW(root, buf, len(buf), None, None, None, None, 0):
                    volumes[root] = buf.value
        return volumes
    finally:
        kernel32.SetErrorMode(old_mode)


def _linux_mounts() -> List[tuple]:
    """Return [(device, mount point)] from /proc/mounts."""
    def unescape(s: str) -> str:
        return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), s)
    mounts = []
    try:
        with open("/proc/mounts", encoding="utf-8", errors="replace") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 2:
                    mounts.append((unescape(parts[0]), unescape(parts[1])))
    except OSError:
        pass
    return mounts


def find_drives_with_label(label: str) -> List[Path]:
    """Return the root paths of all mounted volumes with this label."""
    pattern = _label_pattern(label)
    if sys.platform == "win32":
        return [Path(root) for root, lab in _windows_volumes().items() if lab.upper() == label]
    if sys.platform == "darwin":
        base = Path("/Volumes")
        try:
            return [p for p in sorted(base.iterdir()) if pattern.match(p.name) and p.is_dir()]
        except OSError:
            return []
    if sys.platform.startswith("linux"):
        by_label = Path("/dev/disk/by-label") / label
        label_dev = os.path.realpath(by_label) if by_label.exists() else None
        found = []
        for dev, mnt in _linux_mounts():
            if (label_dev and os.path.realpath(dev) == label_dev) or pattern.match(os.path.basename(mnt)):
                if Path(mnt) not in found:
                    found.append(Path(mnt))
        return found
    raise UF2Error(f"unsupported operating system '{sys.platform}' (Windows, macOS and Linux "
                   "are supported)")


def read_board_id(root: Path) -> Optional[str]:
    try:
        text = (root / "INFO_UF2.TXT").read_text(encoding="ascii", errors="replace")
    except OSError:
        return None
    m = re.search(r"^Board-ID:\s*(\S+)\s*$", text, re.MULTILINE)
    return m.group(1) if m else None


def _same_path(a: Path, b: Path) -> bool:
    return os.path.normcase(os.path.abspath(str(a))) == os.path.normcase(os.path.abspath(str(b)))


def _normalise_drive_arg(drive: str) -> Path:
    if sys.platform == "win32" and re.fullmatch(r"[A-Za-z]:?[\\/]?", drive):
        return Path(f"{drive[0].upper()}:\\")
    return Path(drive)


def find_boot_drive(drive: Optional[str]) -> Path:
    """Return the one PYKITBOOT drive to use (or raise UF2Error)."""
    labelled = find_drives_with_label(BOOT_LABEL)
    matching, rejected = [], []
    for root in labelled:
        board_id = read_board_id(root)
        (matching if board_id == BOARD_ID else rejected).append((root, board_id))

    for root, board_id in rejected:
        info(f"ignoring {root}: labelled {BOOT_LABEL} but Board-ID is {board_id or 'missing'}")

    if drive is not None:
        wanted = _normalise_drive_arg(drive)
        for root, _ in matching:
            if _same_path(root, wanted):
                return root
        raise UF2Error(f"--drive {drive}: not a {BOOT_LABEL} drive with Board-ID {BOARD_ID}. "
                       f"Found: {', '.join(str(r) for r, _ in matching) or 'none'}")
    if not matching:
        raise UF2Error(f"no {BOOT_LABEL} drive with Board-ID {BOARD_ID} found. Connect the board's "
                       "USB port and start the bootloader (double-tap RESET, or run "
                       "erase-chip_program-bootloader_set-bootprot.py).")
    if len(matching) > 1:
        raise UF2Error(f"{len(matching)} {BOOT_LABEL} drives found ("
                       + ", ".join(str(r) for r, _ in matching)
                       + "). Choose one with --drive.")
    return matching[0][0]


def _wait(condition: Callable[[], object], timeout_s: float, what: str):
    deadline = time.monotonic() + timeout_s
    while True:
        result = condition()
        if result:
            return result
        if time.monotonic() > deadline:
            raise UF2Error(f"timed out after {timeout_s:g} s waiting for {what}")
        time.sleep(POLL_S)


def _boot_drive_present(root: Path) -> bool:
    return any(_same_path(r, root) and read_board_id(r) == BOARD_ID
               for r in find_drives_with_label(BOOT_LABEL))


def _read_boot_out_first_line(root: Path) -> Optional[str]:
    try:
        text = (root / "boot_out.txt").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    lines = text.splitlines()
    return lines[0].strip() if lines and lines[0].strip() else None


# --------------------------------------------------------------------------------------------
# Main operation
# --------------------------------------------------------------------------------------------
def describe_uf2(uf2: UF2Image) -> None:
    info(f"UF2 file: {uf2.path}")
    info(f"  {len(uf2.data)} bytes, {uf2.blocks} blocks, writes 0x{uf2.start:08X}-0x{uf2.end - 1:08X}")
    info(f"  {uf2.version_line}")


def copy_and_verify(uf2: UF2Image, drive: Optional[str], timeout_s: float, assume_yes: bool,
                    wait_for_drive_s: float = 0.0) -> Path:
    """Find the PYKITBOOT drive, copy the UF2 and verify CircuitPython starts with that build.

    wait_for_drive_s > 0 waits that long for PYKITBOOT to appear (used after script 2 resets the
    board); 0 fails immediately if it is not there. Returns the CIRCUITPY root path.
    """
    step(f"Looking for the {BOOT_LABEL} drive (Board-ID {BOARD_ID})")
    if wait_for_drive_s > 0:
        info(f"waiting up to {wait_for_drive_s:g} s for {BOOT_LABEL} to appear...")
        deadline = time.monotonic() + wait_for_drive_s
        while True:
            try:
                boot = find_boot_drive(drive)
                break
            except UF2Error:
                if time.monotonic() > deadline:
                    raise
                time.sleep(POLL_S)
    else:
        boot = find_boot_drive(drive)
    info(f"found {boot}")

    confirm(f"Copy {uf2.path.name} ({uf2.version_line.split(';')[0]}) to {boot}?", assume_yes)

    existing_circuitpy = find_drives_with_label(CIRCUITPY_LABEL)
    dest = boot / uf2.path.name
    step(f"Copying {uf2.path.name} to {boot}")
    try:
        with open(dest, "wb") as f:
            f.write(uf2.data)
            f.flush()
            os.fsync(f.fileno())
        info(f"wrote {len(uf2.data)} bytes")
    except OSError as e:
        # The bootloader resets as soon as it has received the last block, so the drive can
        # vanish while the OS is still closing the file. Only treat this as fatal if the drive
        # is still there; otherwise the checks below decide whether the flash worked.
        if _boot_drive_present(boot):
            raise UF2Error(f"copy to {dest} failed: {e}") from None
        info(f"drive disappeared during the copy ({e.__class__.__name__}) - checking the result")

    step(f"Waiting for {boot} ({BOOT_LABEL}) to disappear (the bootloader writes flash, then resets)")
    _wait(lambda: not _boot_drive_present(boot), timeout_s, f"{BOOT_LABEL} to disappear")
    info(f"{BOOT_LABEL} gone")

    step(f"Waiting for a new {CIRCUITPY_LABEL} drive and checking boot_out.txt")

    def new_circuitpy_with_boot_out():
        for root in find_drives_with_label(CIRCUITPY_LABEL):
            if any(_same_path(root, old) for old in existing_circuitpy):
                continue
            line = _read_boot_out_first_line(root)
            if line:
                return root, line
        return None

    root, line = _wait(new_circuitpy_with_boot_out, timeout_s,
                       f"a new {CIRCUITPY_LABEL} drive with boot_out.txt")
    info(f"{CIRCUITPY_LABEL} at {root}")
    info(f"boot_out.txt: {line}")
    if line != uf2.version_line:
        raise UF2Error(f"boot_out.txt version does not match the UF2.\n"
                       f"    expected: {uf2.version_line}\n"
                       f"    found:    {line}")
    info("version matches the UF2")
    return root


def run(main: Callable[[], None]) -> None:
    """Run main() and turn failures into clean messages and exit codes."""
    try:
        main()
    except UF2Error as e:
        print(f"\nERROR: {e}", file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        sys.exit(130)
