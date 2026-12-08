"""Environment checks for the pyOCD scripts in this folder (standard library only).

Imported first by remove-bootloader_clear-bootprot_erase-chip.py and
erase-chip_program-bootloader_set-bootprot.py, before anything that needs pyOCD:

  ensure_ready()  1. If the script is not running from this folder's .venv, re-run it with
                     .venv's Python (or stop with "run install_pykit_tools first" if there is no .venv).
                  2. Check Python >= 3.10 and that the installed pyOCD and pycmsisdapswitcher
                     versions match requirements.txt; stop with a precise message if not.

Run directly (install_pykit_tools does this):
  python env_check.py --path-check   Windows: stop if this folder's path is too long for .venv
  python env_check.py --check        print versions, check them and the Snap pyOCD workaround
  python env_check.py --udev-rules   print Linux udev rules for the MPLAB Snap

Keep this file compatible with old Pythons (3.6+): it must be able to print a clear message
even when started with an interpreter that is too old for the rest of the scripts.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent
VENV_DIR = REPO_DIR / ".venv"
REQUIREMENTS = REPO_DIR / "requirements.txt"
MIN_PYTHON = (3, 10)
RELAUNCH_ENV = "PYKIT_TOOLS_VENV_RELAUNCH"


def _install_command() -> str:
    return ".\\install_pykit_tools.bat" if os.name == "nt" else "./install_pykit_tools.sh"


def _fail(message: str) -> None:
    print("\nERROR: " + message, file=sys.stderr)
    sys.exit(1)


def venv_python() -> Path:
    if os.name == "nt":
        return VENV_DIR / "Scripts" / "python.exe"
    return VENV_DIR / "bin" / "python"


def running_in_venv() -> bool:
    try:
        return Path(sys.prefix).resolve() == VENV_DIR.resolve()
    except OSError:
        return False


# --------------------------------------------------------------------------------------------
# Version checks
# --------------------------------------------------------------------------------------------
def _version_tuple(text: str):
    """'2.0.2.19' -> (2, 0, 2, 19); '0.45.0rc1' -> (0, 45, 0). Numeric parts only."""
    parts = []
    for piece in text.split("."):
        m = re.match(r"\d+", piece)
        if not m:
            break
        parts.append(int(m.group(0)))
    return tuple(parts)


def _compare(a, b) -> int:
    n = max(len(a), len(b))
    a = a + (0,) * (n - len(a))
    b = b + (0,) * (n - len(b))
    return (a > b) - (a < b)


_OPS = {
    ">=": lambda c: c >= 0, ">": lambda c: c > 0, "<=": lambda c: c <= 0,
    "<": lambda c: c < 0, "==": lambda c: c == 0, "!=": lambda c: c != 0,
}


def read_requirements():
    """Return [(package name, specifier string, [(op, version tuple), ...])] from requirements.txt."""
    reqs = []
    try:
        lines = REQUIREMENTS.read_text(encoding="utf-8").splitlines()
    except OSError:
        _fail("'{}' is missing - re-download the project.".format(REQUIREMENTS))
    for line in lines:
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        m = re.match(r"^([A-Za-z0-9_.\-]+)\s*(.*)$", line)
        name, spec = m.group(1), m.group(2).replace(" ", "")
        clauses = []
        for clause in filter(None, spec.split(",")):
            cm = re.match(r"^(>=|<=|==|!=|>|<)(.+)$", clause)
            if not cm:
                _fail("cannot understand '{}' in {}".format(line, REQUIREMENTS.name))
            clauses.append((cm.group(1), _version_tuple(cm.group(2))))
        reqs.append((name, spec, clauses))
    return reqs


def installed_version(name: str):
    try:
        from importlib import metadata
    except ImportError:  # Python < 3.8
        return None
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


def check_versions() -> list:
    """Return a list of problems (empty = everything matches requirements.txt)."""
    problems = []
    if sys.version_info[:2] < MIN_PYTHON:
        problems.append("Python {}.{} is running ({}); these scripts need Python {}.{} or newer."
                        .format(sys.version_info[0], sys.version_info[1], sys.executable,
                                *MIN_PYTHON))
        return problems
    for name, spec, clauses in read_requirements():
        version = installed_version(name)
        if version is None:
            problems.append("{} is not installed (needs {}).".format(name, spec))
            continue
        vt = _version_tuple(version)
        if not all(_OPS[op](_compare(vt, want)) for op, want in clauses):
            problems.append("{} {} is installed; these scripts need {}.".format(name, version, spec))
    return problems


# --------------------------------------------------------------------------------------------
# Start-up entry point used by the scripts
# --------------------------------------------------------------------------------------------
def _relaunch_in_venv() -> None:
    py = venv_python()
    if not py.exists():
        _fail("the tools are not installed yet (no '{}' folder).\n"
              "    Run this once from the project folder:  {}".format(VENV_DIR.name, _install_command()))
    if os.environ.get(RELAUNCH_ENV) == "1":
        _fail("could not start the script with '{}'. Re-run  {} --clean".format(py, _install_command()))
    env = dict(os.environ)
    env[RELAUNCH_ENV] = "1"
    proc = subprocess.Popen([str(py), str(Path(sys.argv[0]).resolve())] + sys.argv[1:], env=env)
    while True:
        try:
            sys.exit(proc.wait())
        except KeyboardInterrupt:
            pass  # Ctrl+C also reaches the child; wait for it to finish cleaning up


def ensure_ready() -> None:
    if not running_in_venv():
        _relaunch_in_venv()
    problems = check_versions()
    if problems:
        _fail("\n    ".join(problems)
              + "\n    Fix it by running:  {}".format(_install_command())
              + "\n    (if that does not help:  {} --clean)".format(_install_command()))


# --------------------------------------------------------------------------------------------
# Command-line use (install_pykit_tools)
# --------------------------------------------------------------------------------------------
# Windows refuses paths of 260 characters or more unless long paths are enabled. The deepest file
# pip installs into .venv (a pyOCD __pycache__ file) is ~130 characters below the project folder
# (".venv\Lib\site-packages\" + 103), so a longer folder path makes the install fail half-way with
# "[Errno 2] No such file or directory". Keep some margin for future package versions.
WINDOWS_MAX_PATH = 260
MAX_PROJECT_PATH = 120


def _windows_long_paths_enabled() -> bool:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SYSTEM\CurrentControlSet\Control\FileSystem") as key:
            return winreg.QueryValueEx(key, "LongPathsEnabled")[0] == 1
    except OSError:
        return False


def _path_check() -> int:
    """Installer pre-check: is the project folder path short enough for .venv on Windows?"""
    if os.name != "nt" or _windows_long_paths_enabled():
        return 0
    length = len(str(REPO_DIR))
    if length <= MAX_PROJECT_PATH:
        return 0
    print("\nERROR: the project folder's path is too long for Windows ({} characters; the most "
          "is {}):\n    {}\n"
          "    Windows can't create files whose full path is {} characters or more, and some "
          "files the\n    installer puts in .venv are about 130 characters deeper than this folder.\n"
          "    Move the folder somewhere with a short path, for example  C:\\PyKit , then run\n"
          "    .\\install_pykit_tools.bat --clean  from there."
          .format(length, MAX_PROJECT_PATH, REPO_DIR, WINDOWS_MAX_PATH), file=sys.stderr)
    return 1


def _udev_rules() -> str:
    from pycmsisdapswitcher import targets_info  # installed in .venv by install_pykit_tools
    pids = targets_info.TARGETS_INFO["snap"].pids
    vid = targets_info.VIDs["MCHP"]
    lines = ["# MPLAB Snap (MPLAB, bootloader and CMSIS-DAP v2 firmware) - written by install_pykit_tools.sh",
             "# Lets pyOCD and pycmsisdapswitcher use the Snap without root."]
    for field in ("mplab_app_pid", "mplab_boot_pid", "cmsis_v2_app_pid"):
        value = getattr(pids, field, None)
        for pid in (value if isinstance(value, tuple) else (value,)):
            if pid is not None:
                lines.append('SUBSYSTEM=="usb", ATTR{{idVendor}}=="{:04x}", ATTR{{idProduct}}=="{:04x}", '
                             'MODE="0666", TAG+="uaccess"'.format(vid, pid))
    return "\n".join(lines) + "\n"


def _self_check() -> int:
    print("    Python              {} ({})".format(sys.version.split()[0], sys.executable))
    for name, spec, _ in read_requirements():
        print("    {:<20}{} (needs {})".format(name, installed_version(name) or "NOT INSTALLED", spec))
    problems = check_versions()
    if problems:
        for p in problems:
            print("    PROBLEM: " + p)
        return 1
    sys.path.insert(0, str(REPO_DIR))
    import same51_nvm  # installs the Snap packet-size workaround on import
    if same51_nvm.PACKET_WORKAROUND_ERROR:
        print("    PROBLEM: Snap packet-size workaround not installed: "
              + same51_nvm.PACKET_WORKAROUND_ERROR)
        return 1
    print("    Snap packet-size workaround: OK")
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--check"]:
        sys.exit(_self_check())
    if sys.argv[1:] == ["--udev-rules"]:
        sys.stdout.write(_udev_rules())
        sys.exit(0)
    if sys.argv[1:] == ["--path-check"]:
        sys.exit(_path_check())
    print("usage: python env_check.py --check | --udev-rules | --path-check", file=sys.stderr)
    sys.exit(2)
