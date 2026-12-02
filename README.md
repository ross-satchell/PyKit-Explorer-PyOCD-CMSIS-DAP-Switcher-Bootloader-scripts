# ATSAME51J20A bootloader backup / restore scripts

Two command-line scripts that use [pyOCD](https://pyocd.io) and an **MPLAB Snap running CMSIS-DAP v2
firmware** to save, erase and restore the 16 KB bootloader of an **ATSAME51J20A** and manage its
**BOOTPROT** fuse.

| Script | What it does |
|---|---|
| `remove-bootloader_clear-bootprot_erase-chip.py` | Saves the bootloader (first 16 KB) and the fuses to files, sets BOOTPROT to 0 KB, unlocks all flash regions, erases all 1 MB of flash |
| `erase-chip_program-bootloader_set-bootprot.py` | Erases all 1 MB of flash, programs a saved 16 KB bootloader at `0x00000000`, sets BOOTPROT to 16 KB, resets the chip and lets it run |

`same51_nvm.py` holds the code both scripts share. **Keep all three `.py` files in the same folder.**

---

## Requirements

1. **Python 3.8 or newer**, with pyOCD (tested with pyOCD 0.44.1):
   ```bash
   python -m pip install pyocd
   ```
2. **The SAME51 device pack for pyOCD** (once per PC):
   ```bash
   pyocd pack install ATSAME51J20A
   ```
3. **An MPLAB Snap with CMSIS-DAP v2 firmware.** Switch the Snap's firmware with
   [pycmsisdapswitcher](https://pypi.org/project/pycmsisdapswitcher/):
   ```bash
   python -m pip install pycmsisdapswitcher
   pycmsisdapswitcher --target snap
   ```
   `pyocd list` should then show `Snap CMSIS-DAP`.
   pycmsisdapswitcher only finds the Snap while it is running MPLAB firmware. If it says
   *"no target found"* because the Snap was switched to AVR mode by Microchip Studio, connect to
   the Snap once in MPLAB X (this reinstalls the MPLAB firmware), or use
   `pycmsisdapswitcher --action recover --target snap --showhowto`.
4. **Wiring**: Snap SWD pins to the target's SWD header (SWDIO = PA31, SWCLK = PA30, plus RESET,
   GND and VTG), and **the target board powered**. The Snap does not power the target.
   Close any terminal using the Snap's virtual COM port, because that port shares a pin with SWDIO.

---

## Script 1: save the bootloader, clear BOOTPROT, erase the chip

```bash
python remove-bootloader_clear-bootprot_erase-chip.py [-o PATH] [--force] [--allow-blank]
                                                      [--probe UID] [-f FREQ] [-y] [-v]
```

What it does, in order (it stops at the first failure):

1. Refuses to start if the backup files already exist (use `--force` to overwrite them).
2. Reads the first 16 KB of flash **twice** and checks the two reads are identical.
3. Checks the image looks like a bootloader: not blank, initial stack pointer inside SRAM,
   reset vector inside the first 16 KB with the Thumb bit set. If not, it **stops without saving
   or changing anything** (use `--allow-blank` to continue anyway).
4. Shows the current fuses and asks for confirmation (skip the question with `--yes`).
5. Saves two files and checks each one by reading it back:
   * `bootloader_backup.bin`: the 16 KB bootloader
   * `bootloader_backup.userpage.bin`: the whole 512-byte NVM User Page (all fuses), kept as an
     undo copy. No script writes this file back automatically.
6. Rewrites the User Page with **BOOTPROT = 0xF (0 KB)** and **all 32 flash regions unlocked**,
   keeping every other fuse bit (BOD33, WDT, SmartEEPROM, reserved factory bits) unchanged.
   It then reads the page back to check it, resets the chip, and confirms the NVM controller
   reports the new values. The write is skipped if the fuses already have these values.
7. Erases all 1 MB of main flash (`0x00000000`-`0x000FFFFF`) and checks every byte is `0xFF`.
   The User Page / fuses are not erased.

| Option | Meaning |
|---|---|
| `-o`, `--output PATH` | Bootloader backup file (default `bootloader_backup.bin` in the current folder). The fuse backup is saved next to it as `<name>.userpage.bin` |
| `--force` | Overwrite the backup files if they already exist |
| `--allow-blank` | Continue even if the bootloader area is blank or doesn't look like a valid vector table |

## Script 2: erase the chip, program the bootloader, set BOOTPROT to 16 KB

```bash
python erase-chip_program-bootloader_set-bootprot.py [-i PATH] [--probe UID] [-f FREQ] [-y] [-v]
```

What it does, in order (it stops at the first failure):

1. Checks the bootloader file is **exactly 16384 bytes** and passes the same vector-table check
   as script 1. If not, it stops before connecting to the chip.
2. Shows the current fuses and asks for confirmation (skip the question with `--yes`).
3. Sets BOOTPROT = 0xF and unlocks all regions, the same way as script 1 step 6. This is needed
   because a bootloader protected by an earlier run can't be erased.
4. Erases all 1 MB of main flash and checks every byte is `0xFF`.
5. Programs the bootloader at `0x00000000` and checks it by reading it back.
6. Sets **BOOTPROT = 0xD (16 KB)** in the User Page (all other bits unchanged) and reads it back to check.
7. Resets the chip and lets it run, then confirms the NVM controller reports BOOTPROT = 0xD.

| Option | Meaning |
|---|---|
| `-i`, `--input PATH` | Bootloader file to program (default `bootloader_backup.bin` in the current folder) |

If your bootloader `.bin` is smaller than 16 KB, pad it with `0xFF` to exactly 16384 bytes first:
```bash
python -c "import sys; d=open(sys.argv[1],'rb').read(); assert len(d)<=16384; open(sys.argv[2],'wb').write(d+b'\xff'*(16384-len(d)))" my_bootloader.bin bootloader_padded.bin
```

## Options common to both scripts

| Option | Meaning |
|---|---|
| `--probe UID` | Debug probe to use (unique ID or part of it, from `pyocd list`, e.g. `BUR212681170`). Only needed when more than one probe is connected |
| `-f`, `--frequency FREQ` | SWD clock, e.g. `500k`, `1M` (default), `4M` |
| `-y`, `--yes` | Don't ask for confirmation (for automation) |
| `-v`, `--verbose` | Show pyOCD log messages and full tracebacks (`-vv` for debug) |

Exit code: `0` = success, `1` = error or aborted, `2` = bad command-line arguments, `130` = Ctrl-C.

## Typical use

```bash
# Save the bootloader and fuses, then wipe the chip
python remove-bootloader_clear-bootprot_erase-chip.py

# ... develop / flash other code without the bootloader in the way ...

# Put the bootloader back and protect it
python erase-chip_program-bootloader_set-bootprot.py
```

---

## Notes

### BOOTPROT and the User Page
The SAME51 "fuses" are the first words of the 512-byte NVM User Page at `0x00804000`
(from the Microchip SAME51_DFP pack, `ATSAME51J20A.atdf`):

| Word | Bits | Field |
|---|---|---|
| 0 (`0x00804000`) | 29:26 | `NVMCTRL_BOOTPROT`: protected size = (15 − value) × 8 KB. `0xF` = 0 KB, `0xD` = 16 KB |
| 2 (`0x00804008`) | 31:0 | `NVMCTRL_REGION_LOCKS`: 1 bit per 32 KB region, 1 = unlocked |

The page is always erased and rewritten as a whole, so the scripts always read the page, change
only the bits above, and write all 512 bytes back. New fuse values take effect after a reset. The
scripts reset the chip and then read NVMCTRL `STATUS` (`0x41004012`) and `RUNLOCK`
(`0x41004018`) to confirm the new values are in effect.

### How the User Page is written
The scripts don't use the pack's `ATSAME51_USER_ROW.FLM` flash algorithm (the one `pyocd flash`
would use for `0x00804000`). In testing with pyOCD 0.44.1 its erase reported success but left the
page unchanged. Writes that only clear bits (e.g. BOOTPROT 0xF → 0xD) still worked, but setting
bits back (0xD → 0xF) silently failed. The scripts instead drive NVMCTRL directly over SWD:

1. `EP` (erase page), then check the page reads all `0xFF`. If it doesn't, stop without writing.
2. `PBC` (clear the page buffer).
3. For each 16 bytes: load the page buffer, then `WQW` (write quad word). `WP` (write page)
   isn't supported for the user page.
4. Read the whole page back and compare.

After each command the NVMCTRL error flags (`ADDRE`, `PROGE`, `LOCKE`, `NVME`) are checked.

### Don't use `pyocd erase --chip` on this device
pyOCD's chip erase erases **every** flash region it knows about, and for this pack that includes
the User Page. It would reset all fuses, including reserved factory bits, to `0xFF`. The scripts
erase only the 1 MB main flash.

### MPLAB Snap packet-size workaround
With pyOCD 0.44.1 the Snap (CMSIS-DAP v2 firmware) fails on any read of about 1 KB or more: pyOCD
gets an empty response (`IndexError: bytearray index out of range`) and the Snap may stop
responding until it is unplugged. The Snap reports a 512-byte packet size, and two full-size
512-byte responses in a row trigger the failure. `same51_nvm.py` makes pyOCD use 508-byte
packets instead, which avoids it. This only affects the scripts while they run, not your pyOCD
install.

**The plain `pyocd` command line does not have this workaround**, so large `pyocd savemem` /
`pyocd flash` operations with the Snap may fail the same way.

### Restoring the original fuses by hand
`bootloader_backup.userpage.bin` holds the User Page as it was before script 1 changed it.
Don't use `pyocd flash` to write it back: that uses the `USER_ROW.FLM` algorithm described
above, which can't set bits back to 1. Use the scripts' own routine instead:
```bash
python -c "import argparse,same51_nvm as n; n.configure_logging(0); s=n.open_session(argparse.Namespace(probe=None,frequency='1M')); s.open(); n.write_user_page(s, open('bootloader_backup.userpage.bin','rb').read()); s.target.reset(); s.close()"
```
Run it from this folder. Never write a User Page image that wasn't read from this same chip.

---

## Troubleshooting

| Message | Cause / fix |
|---|---|
| `no debug probe found` | The Snap isn't connected, or doesn't have CMSIS-DAP firmware (check with `pyocd list`) |
| `more than one debug probe is connected` | Add `--probe <UID>` |
| `SWD/JTAG communication failure (No ACK)` | Target not powered, SWD cable not connected or wired wrongly, or a terminal is open on the Snap's COM port. Try `-f 500k` |
| `ERROR (unexpected) ... USB / debug-probe communication failure` | Unplug and replug the Snap's USB cable, then run the script again |
| `NVMCTRL reports BOOTPROT=... has not taken effect` | Power-cycle the target board and run the script again |
| `blank check FAILED` / `verify FAILED` | Run again. If it keeps failing, use a lower `-f` and check the wiring |
| Lines like `Error probing AP#2 ... FAULT ACK` (only with `-v`) | Harmless: pyOCD checks for debug ports the SAME51 doesn't have |
