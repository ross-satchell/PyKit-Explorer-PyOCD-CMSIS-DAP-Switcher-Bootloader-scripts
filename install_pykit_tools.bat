@echo off
rem ===========================================================================================
rem install_pykit_tools.bat - set up the PyKit Explorer bootloader tools on Windows.
rem
rem   1. Finds Python 3.12 (or the newest Python 3.10+). If there is none, offers to install
rem      Python 3.12 for the current user with winget (no admin rights needed).
rem   2. Creates (or reuses) the virtual environment .venv in this folder.
rem   3. Installs the tested package versions into it:
rem        python -m pip install --upgrade -r requirements.txt
rem   4. Installs the SAME51 device pack for pyOCD (skipped if already installed).
rem   5. Checks the result (package versions and the MPLAB Snap pyOCD workaround).
rem
rem Usage:  .\install_pykit_tools.bat [--yes] [--clean]
rem   --yes    do not ask before installing Python
rem   --clean  delete .venv and create it again
rem Safe to run again at any time, e.g. after updating the project.
rem ===========================================================================================
setlocal EnableExtensions
cd /d "%~dp0"

set "YES=0"
set "CLEAN=0"
:parse_args
if "%~1"=="" goto args_done
if /i "%~1"=="--yes"   (set "YES=1"   & shift & goto parse_args)
if /i "%~1"=="-y"      (set "YES=1"   & shift & goto parse_args)
if /i "%~1"=="--clean" (set "CLEAN=1" & shift & goto parse_args)
if /i "%~1"=="--help"  goto usage
if /i "%~1"=="-h"      goto usage
echo ERROR: unknown option "%~1"
goto usage_error
:args_done

set "VPY=.venv\Scripts\python.exe"
set "PY_VERSION_OK=import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)"

rem --- 1. Python -------------------------------------------------------------------------------
echo.
echo ==^> Looking for Python 3.10 or newer (3.12 preferred)
call :find_python
if defined PY goto have_python

echo     Python 3.10 or newer was not found.
where winget >nul 2>&1
if errorlevel 1 (
    set "FAIL_MSG=winget is not available on this PC, so Python cannot be installed automatically. Install Python 3.12 from https://www.python.org/downloads/windows/ - tick 'Add python.exe to PATH' - then run .\install_pykit_tools.bat again."
    goto fail
)
if "%YES%"=="1" goto install_python
choice /c YN /n /m "    Install Python 3.12 now with winget (for this user only, no admin rights needed)? [Y/N] "
if errorlevel 2 (
    set "FAIL_MSG=Python was not installed. Install Python 3.12 from https://www.python.org/downloads/windows/ and run .\install_pykit_tools.bat again."
    goto fail
)
:install_python
echo.
echo ==^> Installing Python 3.12 with winget
winget install --id Python.Python.3.12 --exact --scope user --silent --accept-package-agreements --accept-source-agreements
rem winget returns non-zero for some harmless cases (e.g. already installed), so just look again.
call :find_python
if not defined PY (
    set "FAIL_MSG=Python 3.12 was installed but cannot be found yet. Open a NEW command prompt and run .\install_pykit_tools.bat again."
    goto fail
)

:have_python
%PY% -c "import sys; print('    using Python', sys.version.split()[0], 'at', sys.executable)"

rem Windows can't create files with paths of 260+ characters (unless long paths are enabled), and
rem pyOCD puts files ~130 characters deep inside .venv. Stop now, not half-way through pip.
%PY% env_check.py --path-check
if errorlevel 1 exit /b 1

rem --- 2. Virtual environment ------------------------------------------------------------------
echo.
echo ==^> Virtual environment .venv
if "%CLEAN%"=="1" if exist ".venv" (
    echo     removing .venv ^(--clean^)
    rmdir /s /q ".venv"
)
if exist ".venv" if not exist "%VPY%" (
    set "FAIL_MSG=.venv exists but has no Scripts\python.exe. Close any program using it and run:  .\install_pykit_tools.bat --clean"
    goto fail
)
if exist "%VPY%" (
    echo     reusing existing .venv
) else (
    echo     creating .venv
    %PY% -m venv .venv
    if errorlevel 1 (
        set "FAIL_MSG=could not create .venv with %PY%"
        goto fail
    )
)
"%VPY%" -c "%PY_VERSION_OK%" >nul 2>&1
if errorlevel 1 (
    set "FAIL_MSG=.venv is broken or uses Python older than 3.10. Run:  .\install_pykit_tools.bat --clean"
    goto fail
)

rem --- 3. Packages -----------------------------------------------------------------------------
echo.
echo ==^> Installing the tested package versions into .venv (requirements.txt)
"%VPY%" -m pip install --quiet --disable-pip-version-check --upgrade pip
if errorlevel 1 (
    set "FAIL_MSG=could not update pip in .venv - check the internet connection"
    goto fail
)
"%VPY%" -m pip install --disable-pip-version-check --upgrade -r requirements.txt
if errorlevel 1 (
    set "FAIL_MSG=installing requirements.txt failed - see the messages above. Usual causes: no internet connection, or - if it says 'No such file or directory' - a project folder path that is too long. Move the folder to e.g. C:\PyKit and run .\install_pykit_tools.bat --clean there"
    goto fail
)

rem --- 4. Device pack --------------------------------------------------------------------------
echo.
echo ==^> SAME51 device pack for pyOCD
"%VPY%" -m pyocd pack find ATSAME51J20A 2>nul | findstr /r /c:"ATSAME51J20A .* True" >nul
if not errorlevel 1 (
    echo     already installed
    goto pack_done
)
"%VPY%" -m pyocd pack install ATSAME51J20A
if errorlevel 1 (
    set "FAIL_MSG=installing the ATSAME51J20A device pack failed - check the internet connection"
    goto fail
)
:pack_done

rem --- 5. Self-check ---------------------------------------------------------------------------
echo.
echo ==^> Checking the installation
"%VPY%" env_check.py --check
if errorlevel 1 (
    set "FAIL_MSG=the installation check failed (see PROBLEM above). Try:  .\install_pykit_tools.bat --clean"
    goto fail
)

echo.
echo ==^> Done. Run the scripts from this folder, for example:
echo     python remove-bootloader_clear-bootprot_erase-chip.py
echo     python erase-chip_program-bootloader_set-bootprot.py
echo     They switch to .venv automatically. If 'python' is not found, use .venv\Scripts\python instead.
exit /b 0

rem --- Subroutines -----------------------------------------------------------------------------
:find_python
rem Sets PY to the first suitable interpreter: 3.12 first, then the newest 3.10+.
set "PY="
for %%V in (3.12 3.14 3.13 3.11 3.10) do if not defined PY call :try_python py -%%V
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" call :try_python "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if not defined PY if exist "%ProgramFiles%\Python312\python.exe" call :try_python "%ProgramFiles%\Python312\python.exe"
rem Also tries PATH. The Windows Store "python" placeholder fails the version check and is skipped.
if not defined PY call :try_python python
if not defined PY call :try_python python3
exit /b 0

:try_python
%* -c "%PY_VERSION_OK%" >nul 2>&1
if errorlevel 1 exit /b 0
set "PY=%*"
exit /b 0

:usage
echo Usage: .\install_pykit_tools.bat [--yes] [--clean]
echo   --yes    do not ask before installing Python
echo   --clean  delete .venv and create it again
exit /b 0

:usage_error
echo Usage: .\install_pykit_tools.bat [--yes] [--clean]
exit /b 2

:fail
echo.
echo ERROR: %FAIL_MSG%
exit /b 1
