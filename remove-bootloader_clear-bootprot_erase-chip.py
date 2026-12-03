#!/usr/bin/env python3
"""Back up the ATSAME51J20A bootloader, clear BOOTPROT, then erase the chip.

Steps:
  0. Switch the MPLAB Snap to CMSIS-DAP v2 firmware for pyOCD (skipped if it already runs it).
  1. Read the first 16 KB of flash (the bootloader) twice and check both reads match.
  2. Check the image looks like a valid bootloader (not blank, sane stack pointer / reset vector).
  3. Save the bootloader to a .bin file, and the 512-byte NVM User Page (all fuses) to a
     .userpage.bin file next to it (an undo copy for manual recovery).
  4. Set BOOTPROT=0xF (no boot protection) and unlock all NVM regions in the user page,
     preserving every other fuse bit, then reset and confirm NVMCTRL reports the new values.
  5. Erase all 1 MB of main flash and blank-check it.
  6. Switch the Snap back to MPLAB firmware, ready for MPLAB for VS Code / MPLAB X
     (also done if a step fails or the prompt is answered "no"; skip both switches with
     --no-snap-switch).

Use erase-chip_program-bootloader_set-bootprot.py to write the saved bootloader back.
"""

import argparse
import struct
from pathlib import Path

import env_check

env_check.ensure_ready()  # re-run with .venv's Python and check package versions first

import same51_nvm as nvm  # noqa: E402  (needs pyOCD, so only after the check above)
import snap_firmware as snap  # noqa: E402
from same51_nvm import ScriptError, info, step  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Save the ATSAME51J20A bootloader (first 16 KB) and fuses to files, "
                    "clear BOOTPROT, unlock all regions and erase the 1 MB main flash.")
    parser.add_argument("-o", "--output", metavar="PATH", default=nvm.DEFAULT_BOOTLOADER_FILE,
                        help=f"bootloader backup file to create (default: {nvm.DEFAULT_BOOTLOADER_FILE}). "
                             "The fuse backup is written next to it as <name>.userpage.bin")
    parser.add_argument("--force", action="store_true",
                        help="overwrite the backup files if they already exist")
    parser.add_argument("--allow-blank", action="store_true",
                        help="continue even if the bootloader area is blank or does not look like a "
                             "valid vector table")
    nvm.add_common_arguments(parser)
    snap.add_arguments(parser)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    nvm.configure_logging(args.verbose)
    nvm.require_packet_workaround(args)

    bl_path = Path(args.output)
    up_path = nvm.userpage_path_for(bl_path)

    step("Checking output files")
    for p in (bl_path, up_path):
        if p.exists() and not args.force:
            raise ScriptError(f"'{p}' already exists. Use --force to overwrite it, or -o to choose "
                              "another name.")
        if p.exists():
            info(f"'{p}' exists and will be overwritten (--force)")
    if not bl_path.resolve().parent.is_dir():
        raise ScriptError(f"folder '{bl_path.resolve().parent}' does not exist")
    info(f"bootloader backup: {bl_path.resolve()}")
    info(f"fuse backup:       {up_path.resolve()}")

    with snap.cmsis_dap_firmware(args):
        step("Connecting")
        session = nvm.open_session(args)
        with session:
            nvm.require_packet_workaround_applied(args)
            step(f"Reading bootloader (0x{nvm.BOOTLOADER_ADDR:08X}, {nvm.BOOTLOADER_SIZE // 1024} KB) twice")
            first = nvm.read_memory(session, nvm.BOOTLOADER_ADDR, nvm.BOOTLOADER_SIZE)
            second = nvm.read_memory(session, nvm.BOOTLOADER_ADDR, nvm.BOOTLOADER_SIZE)
            diff = nvm.first_difference(first, second)
            if diff is not None:
                raise ScriptError(f"the two reads differ at 0x{nvm.BOOTLOADER_ADDR + diff:08X} - "
                                  "unreliable connection, try a lower --frequency. Nothing was changed.")
            info("both reads match")
            bootloader = first

            problems = nvm.vector_table_problems(bootloader)
            if problems:
                for p in problems:
                    info(f"WARNING: {p}")
                if not args.allow_blank:
                    raise ScriptError("the bootloader area does not look like a valid bootloader. "
                                      "Nothing was saved or changed. Use --allow-blank to back it up "
                                      "and erase anyway.")
                info("continuing anyway (--allow-blank)")
            else:
                sp, rv = struct.unpack_from("<II", bootloader, 0)
                info(f"vector table OK: initial SP=0x{sp:08X}, reset vector=0x{rv:08X}")

            step("Reading fuses (NVM User Page)")
            userpage = bytes(nvm.read_user_page(session))
            nvm.describe_user_page(userpage)

            nvm.confirm("Save the backups, then CLEAR BOOTPROT, UNLOCK all regions and ERASE all "
                        "1 MB of flash?", args.yes)

            step("Saving backup files")
            for path, data in ((bl_path, bootloader), (up_path, userpage)):
                path.write_bytes(data)
                if path.read_bytes() != data:
                    raise ScriptError(f"'{path}' did not read back correctly - target NOT changed.")
                info(f"saved and verified {len(data)} bytes -> {path}")

            step("Clearing BOOTPROT and region locks")
            nvm.clear_protection(session)

            step("Erasing chip")
            nvm.erase_main_flash_and_verify(session)

    step("Done")
    info(f"bootloader saved to {bl_path}")
    info(f"fuses saved to      {up_path}")
    info("BOOTPROT=0xF, all regions unlocked, main flash erased.")
    if not args.no_snap_switch:
        info("Snap is on MPLAB firmware: program the board from MPLAB for VS Code / MPLAB X.")


if __name__ == "__main__":
    nvm.run(main)
