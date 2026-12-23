@echo off
setlocal
rem ================================================================
rem  Company enrichment benchmark - Windows launcher
rem  Double-click: opens the control panel in your browser (keys, runs, hand-check, results).
rem  With arguments it passes them on, e.g.:  run_benchmark.bat check   /   run_benchmark.bat run
rem ================================================================
cd /d "%~dp0"

set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && set "PY=python"
if not defined PY goto nopython

if not exist ".venv\Scripts\python.exe" (
    echo Setting up a private Python environment for the benchmark - first time only...
    %PY% -m venv .venv || goto nopython
)

rem install packages only when requirements.txt changed since the last install
fc /b requirements.txt ".venv\requirements.installed" >nul 2>nul
if errorlevel 1 (
    echo Installing required packages...
    ".venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check -r requirements.txt || goto piperror
    copy /y requirements.txt ".venv\requirements.installed" >nul
)

if not exist ".env" copy ".env.example" ".env" >nul

if "%~1"=="" (
    echo Opening the control panel in your browser. Keep this window open while you use it.
    ".venv\Scripts\python.exe" benchmark.py app
    echo.
    pause
) else (
    ".venv\Scripts\python.exe" benchmark.py %*
)
exit /b %errorlevel%

:nopython
echo.
echo Python 3.9 or newer was not found.
echo Install it from https://www.python.org/downloads/  - tick "Add python.exe to PATH" - then run this again.
pause
exit /b 1

:piperror
echo.
echo Installing packages failed. Check your internet connection and run this again.
pause
exit /b 1
