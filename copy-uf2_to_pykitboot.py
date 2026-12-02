#!/usr/bin/env python3
"""Copy the CircuitPython UF2 in firmware/ to the PyKit Explorer's PYKITBOOT drive.

Steps:
  1. Check firmware/firmware.uf2 (UF2 structure, addresses inside 0x00004000-0x000FFFFF) and read
     the CircuitPython version line from the firmware image.
  2. Find the PYKITBOOT drive whose INFO_UF2.TXT has Board-ID SAME51J20A-PyKitExplorer-v0.
     Fails immediately if there is none, or if there are several and --drive is not given.
  3. Ask for confirmation (skip with --yes), then copy the file.
  4. Wait for PYKITBOOT to disappear and a new CIRCUITPY drive to appear, and check the first
     line of boot_out.txt matches the UF2's version line.

Python standard library only - pyOCD and the debug probe are not needed.
"""

import argparse

import pykitboot_uf2 as uf2tool
from pykitboot_uf2 import step


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=f"Copy {uf2tool.UF2_PATH.parent.name}/{uf2tool.UF2_PATH.name} to the PyKit "
                    f"Explorer's {uf2tool.BOOT_LABEL} drive and check CircuitPython starts with "
                    "that build.")
    parser.add_argument("--drive", metavar="PATH",
                        help=f"{uf2tool.BOOT_LABEL} drive to use (e.g. F: on Windows, "
                             f"/Volumes/{uf2tool.BOOT_LABEL} on macOS, /media/<user>/"
                             f"{uf2tool.BOOT_LABEL} on Linux). Required only when more than one "
                             "is connected.")
    parser.add_argument("--timeout", metavar="SECONDS", type=float,
                        default=uf2tool.DEFAULT_TIMEOUT_S,
                        help=f"how long to wait for {uf2tool.BOOT_LABEL} to disappear, and then "
                             f"for {uf2tool.CIRCUITPY_LABEL} to appear (each; default "
                             f"{uf2tool.DEFAULT_TIMEOUT_S:g})")
    parser.add_argument("--yes", "-y", action="store_true",
                        help="do not ask for confirmation before copying")
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout must be greater than 0")
    return args


def main() -> None:
    args = parse_args()

    step("Checking UF2 file")
    uf2 = uf2tool.load_uf2(uf2tool.UF2_PATH)
    uf2tool.describe_uf2(uf2)

    circuitpy = uf2tool.copy_and_verify(uf2, drive=args.drive, timeout_s=args.timeout,
                                        assume_yes=args.yes)

    step("Done")
    uf2tool.info(f"CircuitPython is running from {circuitpy}: {uf2.version_line}")


if __name__ == "__main__":
    uf2tool.run(main)
