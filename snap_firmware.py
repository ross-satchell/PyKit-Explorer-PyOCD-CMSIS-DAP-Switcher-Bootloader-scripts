"""Switch the MPLAB Snap between its two application firmwares.

  MPLAB firmware        needed by MPLAB X and MPLAB for VS Code to program and debug
  CMSIS-DAP v2 firmware needed by pyOCD, and so by the scripts in this folder

The scripts wrap their pyOCD work in cmsis_dap_firmware(): the Snap is switched to CMSIS-DAP v2
before the target is touched and back to MPLAB firmware afterwards (also after an error or a
"no" at the confirmation prompt), so it is always left ready for the MPLAB tools.

pycmsisdapswitcher does the switching. Where the firmware files come from:

  MPLAB firmware        from the newest Snap tool pack MPLAB has installed
                        (~/.mchp_packs/Microchip/Snap_TP/<version>/firmware/snap_app.hex), so the
                        Snap gets exactly the version MPLAB expects. pycmsisdapswitcher's own copy
                        can be older (e.g. 02.04.82 when MPLAB wanted 02.04.87); MPLAB then failed
                        with "Transmission on endpoint 2 failed" until the Snap was replugged.
                        Without an installed pack, pycmsisdapswitcher's copy is used (below).
  CMSIS-DAP firmware    from pycmsisdapswitcher's cache (~/cmsis_switcher_cache); a file that is
                        not cached yet is downloaded from Microchip's pack server once and cached
                        from then on. This is the build the Snap packet-size workaround was tested
                        with, so it is not taken from the (possibly newer) MPLAB pack.

Written against pycmsisdapswitcher 2.0.2.19 (public switch() function plus its target table).
"""

from __future__ import annotations

import argparse
import contextlib
import logging
import sys
import time
from pathlib import Path
from typing import Iterator, List, Optional, Tuple

from same51_nvm import ScriptError, info, step

MPLAB = "mplab"
CMSIS = "cmsis"
_LABEL = {MPLAB: "MPLAB", CMSIS: "CMSIS-DAP v2", "bootloader": "bootloader (recovery)"}

SWITCH_SETTLE_TIMEOUT_S = 30.0  # wait for the Snap to re-enumerate with the new firmware
PYOCD_PROBE_TIMEOUT_S = 15.0    # then, for CMSIS-DAP, wait for pyOCD to list it

# Run pycmsisdapswitcher as "python -m ..." with the Python the scripts run on (.venv's), not a
# bare "pycmsisdapswitcher": its Scripts/bin folder is often not on PATH, and another Python on
# the PC may have an old pycmsisdapswitcher installed.
SWITCHER_CMD = f'"{sys.executable}" -m pycmsisdapswitcher'
MANUAL_FIX = f"{SWITCHER_CMD} --fwtype mplab"

# MPLAB for VS Code and MPLAB X download Snap tool packs here (one folder per pack version).
MPLAB_SNAP_PACKS_DIR = Path.home() / ".mchp_packs" / "Microchip" / "Snap_TP"


def mplab_pack_firmware(packs_dir: Path = MPLAB_SNAP_PACKS_DIR) -> Optional[Tuple[str, Path]]:
    """(pack version, path) of the MPLAB firmware in the newest installed Snap pack, or None."""
    best = None
    try:
        folders = list(packs_dir.iterdir())
    except OSError:
        return None
    for folder in folders:
        hex_path = folder / "firmware" / "snap_app.hex"
        try:
            version = tuple(int(part) for part in folder.name.split("."))
        except ValueError:
            continue  # not a version folder
        if hex_path.is_file() and (best is None or version > best[0]):
            best = (version, folder.name, hex_path)
    return None if best is None else (best[1], best[2])


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--no-snap-switch", action="store_true",
                        help="do not change the Snap's firmware: it must already run CMSIS-DAP v2 "
                             "firmware, and it is left that way afterwards")


def _imports():
    """Import pycmsisdapswitcher (and the pyusb it installs) only when a switch is needed."""
    try:
        import libusb_package
        import usb.backend.libusb1
        import usb.core
        import usb.util
        from pycmsisdapswitcher import errors, switcher_main, targets_info
    except ImportError as e:
        # env_check has already confirmed the version, so this is a broken installation.
        raise ScriptError(f"pycmsisdapswitcher could not be imported ({e}). Re-run "
                          + (".\\install_pykit_tools.bat --clean" if sys.platform == "win32"
                             else "./install_pykit_tools.sh --clean")
                          + "\n    (or run with --no-snap-switch if the Snap already has "
                          "CMSIS-DAP firmware)") from None
    return libusb_package, usb, errors, switcher_main, targets_info


def snap_modes() -> List[str]:
    """Firmware of every Snap on USB: a list of 'mplab', 'cmsis' or 'bootloader' entries."""
    libusb_package, usb, _, _, targets_info = _imports()
    backend = usb.backend.libusb1.get_backend(find_library=libusb_package.find_library)
    if backend is None:
        raise ScriptError("no libusb backend found (is pycmsisdapswitcher installed correctly?)")

    # Full scan first, as pycmsisdapswitcher does: avoids stale enumeration on Windows.
    usb.core.find(find_all=True, backend=backend)

    pids = targets_info.TARGETS_INFO["snap"].pids
    vid = targets_info.VIDs["MCHP"]
    modes: List[str] = []
    for mode, pid_list in ((MPLAB, pids.mplab_app_pid),
                           (CMSIS, pids.cmsis_v2_app_pid),
                           ("bootloader", pids.mplab_boot_pid)):
        if pid_list is None:
            continue
        if not isinstance(pid_list, tuple):
            pid_list = (pid_list,)
        for pid in pid_list:
            for dev in usb.core.find(idVendor=vid, idProduct=pid, find_all=True, backend=backend):
                modes.append(mode)
                usb.util.dispose_resources(dev)
    return modes


def _current_mode() -> str:
    modes = snap_modes()
    if not modes:
        raise ScriptError("no MPLAB Snap found on USB. Check the Snap's USB cable.")
    if len(modes) > 1:
        raise ScriptError(f"{len(modes)} MPLAB Snaps are connected; unplug all but one.")
    if modes[0] == "bootloader":
        raise ScriptError("the Snap is in its bootloader (recovery) mode. Recover it with:  "
                          f"{SWITCHER_CMD} --action recover --target snap")
    return modes[0]


def _wait_for(fw: str) -> None:
    deadline = time.monotonic() + SWITCH_SETTLE_TIMEOUT_S
    while snap_modes() != [fw]:
        if time.monotonic() > deadline:
            raise ScriptError(f"the Snap did not come back with {_LABEL[fw]} firmware within "
                              f"{SWITCH_SETTLE_TIMEOUT_S:g} s. Unplug and replug its USB cable.")
        time.sleep(0.5)

    if fw == CMSIS:
        from pyocd.core.helpers import ConnectHelper
        deadline = time.monotonic() + PYOCD_PROBE_TIMEOUT_S
        while not any("snap" in p.description.lower()
                      for p in ConnectHelper.get_all_connected_probes(blocking=False)):
            if time.monotonic() > deadline:
                raise ScriptError("the Snap switched to CMSIS-DAP v2 firmware but pyOCD does not "
                                  "see it yet. Unplug and replug its USB cable, then re-run.")
            time.sleep(0.5)


def switch_to(fw: str) -> None:
    """Put the Snap on 'mplab' or 'cmsis' firmware. Does nothing if it is already there."""
    _, _, errors, switcher_main, _ = _imports()

    current = _current_mode()
    if current == fw:
        info(f"Snap already running {_LABEL[fw]} firmware")
        return

    info(f"Snap is running {_LABEL[current]} firmware; switching to {_LABEL[fw]}. "
         "Do not unplug the Snap.")
    pack = mplab_pack_firmware() if fw == MPLAB else None
    try:
        if pack:
            info(f"using the MPLAB firmware from MPLAB's Snap tool pack {pack[0]} "
                 "(the version MPLAB expects)")
            switcher_main.switch(fw_source=str(pack[1]), fw_type=fw)
        else:
            if fw == MPLAB:
                info(f"no MPLAB Snap tool pack found in {MPLAB_SNAP_PACKS_DIR}; using "
                     "pycmsisdapswitcher's copy (MPLAB may update the Snap firmware on first use)")
            _switch_from_cache_or_server(switcher_main, errors, fw)
    except errors.PyCmsisDapSwitcherError as e:
        raise ScriptError(f"switching the Snap to {_LABEL[fw]} firmware failed: {e}") from None

    _wait_for(fw)
    info(f"Snap now running {_LABEL[fw]} firmware")


def _switch_from_cache_or_server(switcher_main, errors, fw: str) -> None:
    """Switch using pycmsisdapswitcher's cached file, downloading it the first time."""
    try:
        # The cache is checked before anything is written to the Snap. A cache miss is
        # handled below, so hide pycmsisdapswitcher's "not found in cache" error line.
        cache_log = logging.getLogger("pycmsisdapswitcher.cache_manager")
        old_level = cache_log.level
        cache_log.setLevel(logging.CRITICAL)
        try:
            switcher_main.switch(fw_source="cache", fw_type=fw)
        finally:
            cache_log.setLevel(old_level)
    except errors.CacheAccessError:
        info(f"{_LABEL[fw]} firmware not cached yet; downloading it from Microchip's pack "
             "server (needs internet, first time only)")
        switcher_main.switch(fw_source="server", fw_type=fw)


@contextlib.contextmanager
def cmsis_dap_firmware(args: argparse.Namespace) -> Iterator[None]:
    """Run the body with the Snap on CMSIS-DAP v2 firmware, then put it back on MPLAB firmware."""
    if args.no_snap_switch:
        yield
        return

    step("Switching the Snap to CMSIS-DAP v2 firmware (for pyOCD)")
    switch_to(CMSIS)

    try:
        yield
    except KeyboardInterrupt:
        # A second Ctrl+C during a firmware switch could leave the Snap half-programmed.
        print(f"\nThe Snap was left on CMSIS-DAP v2 firmware. For MPLAB tools, run:  {MANUAL_FIX}",
              file=sys.stderr)
        raise
    except Exception:
        step("Switching the Snap back to MPLAB firmware")
        try:
            switch_to(MPLAB)
        except Exception as e:  # keep the original error; just tell the user how to fix the Snap
            info(f"WARNING: could not switch the Snap back ({e}). Run:  {MANUAL_FIX}")
        raise

    step("Switching the Snap back to MPLAB firmware (for MPLAB X / MPLAB for VS Code)")
    try:
        switch_to(MPLAB)
    except ScriptError as e:
        raise ScriptError(f"the target operations above succeeded, but {e}\n"
                          f"    Switch the Snap manually with:  {MANUAL_FIX}") from None
