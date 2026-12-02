#!/usr/bin/env python3
"""Erase the ATSAME51J20A, program a saved 16 KB bootloader and set BOOTPROT to 16 KB.

Steps:
  1. Check the bootloader file is exactly 16384 bytes with a sane stack pointer / reset vector.
  2. Set BOOTPROT=0xF and unlock all NVM regions (preserving all other fuse bits) so the whole
     flash can be erased, then reset and confirm NVMCTRL reports the new values.
  3. Erase all 1 MB of main flash and blank-check it.
  4. Program the bootloader at 0x00000000 and verify it by reading it back.
  5. Set BOOTPROT=0xD (16 KB protected) in the user page and verify it.
  6. Reset the target and let it run; confirm NVMCTRL reports BOOTPROT=0xD.

The bootloader file is normally the one saved by remove-bootloader_clear-bootprot_erase-chip.py.
"""

import argparse
import struct
from pathlib import Path

import same51_nvm as nvm
from same51_nvm import ScriptError, info, step


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Erase the ATSAME51J20A 1 MB main flash, program a 16 KB bootloader at "
                    "0x00000000 and set the BOOTPROT fuse to protect 16 KB.")
    parser.add_argument("-i", "--input", metavar="PATH", default=nvm.DEFAULT_BOOTLOADER_FILE,
                        help=f"bootloader .bin file to program (default: {nvm.DEFAULT_BOOTLOADER_FILE}). "
                             f"Must be exactly {nvm.BOOTLOADER_SIZE} bytes.")
    nvm.add_common_arguments(parser)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    nvm.configure_logging(args.verbose)

    step("Checking bootloader file")
    bl_path = Path(args.input)
    if not bl_path.is_file():
        raise ScriptError(f"bootloader file '{bl_path}' not found")
    bootloader = bl_path.read_bytes()
    info(f"file: {bl_path.resolve()} ({len(bootloader)} bytes)")
    if len(bootloader) != nvm.BOOTLOADER_SIZE:
        raise ScriptError(f"'{bl_path}' is {len(bootloader)} bytes; it must be exactly "
                          f"{nvm.BOOTLOADER_SIZE} bytes (16 KB). Nothing was changed.")
    problems = nvm.vector_table_problems(bootloader)
    if problems:
        for p in problems:
            info(f"problem: {p}")
        raise ScriptError(f"'{bl_path}' does not look like a valid bootloader image. "
                          "Nothing was changed.")
    sp, rv = struct.unpack_from("<II", bootloader, 0)
    info(f"vector table OK: initial SP=0x{sp:08X}, reset vector=0x{rv:08X}")

    step("Connecting")
    session = nvm.open_session(args)
    with session:
        step("Reading fuses (NVM User Page)")
        nvm.describe_user_page(nvm.read_user_page(session))

        nvm.confirm("ERASE all 1 MB of flash, program the bootloader and set BOOTPROT to 16 KB?",
                    args.yes)

        step("Clearing BOOTPROT and region locks so the whole flash can be erased")
        nvm.clear_protection(session)

        step("Erasing chip")
        nvm.erase_main_flash_and_verify(session)

        step(f"Programming bootloader at 0x{nvm.BOOTLOADER_ADDR:08X}")
        nvm.program_and_verify(session, nvm.BOOTLOADER_ADDR, bootloader)

        step(f"Setting BOOTPROT=0x{nvm.BOOTPROT_16KB:X} ({nvm.bootprot_kb(nvm.BOOTPROT_16KB)} KB)")
        page = nvm.read_user_page(session)
        nvm.write_user_page(session, nvm.modified_user_page(page, nvm.BOOTPROT_16KB, unlock_all=False))
        nvm.describe_user_page(nvm.read_user_page(session))

        step("Resetting target and letting it run")
        session.target.reset()
        nvm.check_effective_protection(session, nvm.BOOTPROT_16KB, None)

    step("Done")
    info(f"bootloader from {bl_path} programmed and verified; BOOTPROT=0xD (16 KB) in effect; "
         "target running.")


if __name__ == "__main__":
    nvm.run(main)
