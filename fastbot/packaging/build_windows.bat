@echo off
rem =======================================================================
rem  FASTBOT Windows build: produces dist\fastbot\fastbot.exe (+ bundled
rem  Chromium) and, if Inno Setup 6 is installed, FASTBOT-Setup.exe.
rem  Run this on Windows with Python 3.11+ on PATH. Takes a few minutes;
rem  the Chromium download (~170 MB) happens once and is cached.
rem =======================================================================
setlocal EnableDelayedExpansion
cd /d "%~dp0.."
echo [FASTBOT] building in %CD%

if not exist ".venv\Scripts\python.exe" (
    echo [FASTBOT] creating virtual environment...
    python -m venv .venv || goto :fail
)
call ".venv\Scripts\activate.bat" || goto :fail

echo [FASTBOT] installing runtime + build dependencies...
python -m pip install --upgrade pip || goto :fail
python -m pip install -r packaging\requirements-build.txt || goto :fail

echo [FASTBOT] downloading bundled Chromium (one time)...
set "PLAYWRIGHT_BROWSERS_PATH=%CD%\packaging\ms-playwright"
if not exist "%PLAYWRIGHT_BROWSERS_PATH%" (
    python -m playwright install chromium || goto :fail
) else (
    echo [FASTBOT] Chromium already staged, skipping download.
)

echo [FASTBOT] running PyInstaller...
python -m PyInstaller packaging\fastbot.spec --noconfirm || goto :fail

echo.
echo [FASTBOT] app build OK: dist\fastbot\fastbot.exe
echo [FASTBOT] you can zip dist\fastbot and ship it, or build the installer:

set "ISCC="
if exist "C:\Program Files (x86)\Inno Setup 6\ISCC.exe" set "ISCC=C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
if exist "C:\Program Files\Inno Setup 6\ISCC.exe" set "ISCC=C:\Program Files\Inno Setup 6\ISCC.exe"
if defined ISCC (
    echo [FASTBOT] building installer with Inno Setup...
    "!ISCC!" packaging\fastbot.iss || goto :fail
    echo [FASTBOT] installer OK: dist\FASTBOT-Setup.exe
) else (
    echo [FASTBOT] Inno Setup 6 not found - skipping the single-file installer.
    echo [FASTBOT] install it from https://jrsoftware.org/isdl.php to get FASTBOT-Setup.exe
)
goto :done

:fail
echo.
echo [FASTBOT] BUILD FAILED (errorlevel %ERRORLEVEL%). See output above.
exit /b 1

:done
echo.
echo [FASTBOT] done.
endlocal
