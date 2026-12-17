@echo off
cd /d "%~dp0app"

rem Find a working Python. The Windows Store "python" shortcut exists on PCs without Python but fails when run.
set "PY="
py -3 -c "import sys" >nul 2>&1 && set "PY=py -3"
if not defined PY python -c "import sys" >nul 2>&1 && set "PY=python"
if not defined PY goto nopython

%PY% -c "import tkinter" >nul 2>&1
if errorlevel 1 goto notk

%PY% -c "import PIL" >nul 2>&1
if errorlevel 1 %PY% -m pip install --quiet -r requirements.txt
%PY% -c "import PIL" >nul 2>&1
if errorlevel 1 goto nopip

if "%PY%"=="py -3" (
    start "" pyw -3 collector.pyw
    goto :eof
)
where pythonw >nul 2>&1
if errorlevel 1 (
    python collector.pyw
    if errorlevel 1 pause
) else (
    start "" pythonw collector.pyw
)
goto :eof

:nopython
echo.
echo  Media Collector needs Python, and it was not found on this PC.
echo.
echo    1. Go to https://www.python.org/downloads/ and install Python 3.
echo    2. On the first installer screen, tick "Add python.exe to PATH".
echo    3. Run this file again.
echo.
echo  If you already installed Python: Windows Settings ^> Apps ^> Advanced app settings
echo  ^> App execution aliases, switch OFF the two "python" entries, then run this again.
echo.
pause
goto :eof

:notk
echo.
echo  This Python was installed without Tk, which Media Collector needs for its window.
echo  Re-run the Python installer, choose Modify, and make sure "tcl/tk and IDLE" is ticked.
echo.
pause
goto :eof

:nopip
echo.
echo  Could not install the helper package (Pillow). Check your internet connection,
echo  then run this file again. Or open a command prompt in the "app" folder and run:
echo      python -m pip install -r requirements.txt
echo.
pause
goto :eof
