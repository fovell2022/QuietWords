@echo off
rem QuietWords - build the single-file exe and refresh the release archives.
rem Needs PyInstaller once:  python -m pip install pyinstaller
setlocal
cd /d "%~dp0"

echo [0/5] checking Python and PyInstaller ...
for /f "delims=" %%i in ('python -c "import sys;print(sys.executable)" 2^>nul') do set PYEXE=%%i
if defined PYEXE echo        python: %PYEXE%
python -c "import PyInstaller" >nul 2>&1
if not errorlevel 1 goto have_pi

echo        PyInstaller not found - installing it once ...
python -m pip install --disable-pip-version-check --quiet pyinstaller
python -c "import PyInstaller" >nul 2>&1
if not errorlevel 1 goto have_pi
python -m pip install --user --disable-pip-version-check --quiet pyinstaller
python -c "import PyInstaller" >nul 2>&1
if errorlevel 1 goto no_pi

:have_pi
echo [1/5] building QuietWords.exe ...
python -m PyInstaller --noconfirm --clean --distpath "%CD%\dist" ^
  --workpath "%CD%\build\work" "%CD%\build\QuietWords.spec"
if errorlevel 1 goto fail

rem If the source folder sits in a sandboxed / low-integrity location, the exe
rem inherits that label and Windows refuses to let it unpack to %TEMP%.
echo [2/5] restoring the exe's normal integrity level ...
icacls "%CD%\dist\QuietWords.exe" /setintegritylevel M >nul 2>&1
if errorlevel 1 echo        warning: could not reset the exe integrity level

echo [3/5] smoke test (runs the exe, checks it creates data\ itself) ...
python build\make_release.py smoke
if errorlevel 1 goto fail

echo [4/5] assembling release folder ...
python build\make_release.py assemble
if errorlevel 1 goto fail
icacls "%CD%\release" /setintegritylevel "(OI)(CI)M" /T /C >nul 2>&1
if errorlevel 1 echo        warning: could not reset the release integrity level

echo [5/5] packing zip ...
python build\make_release.py pack
if errorlevel 1 goto fail

echo.
echo Done. Send: release\QuietWords-1.1.2-win64.zip
echo Optional portable build: python build\make_portable.py
pause
exit /b 0

:no_pi
echo.
echo PyInstaller is required to build the exe (it is not needed to run it).
echo Install it once, then run this script again:
echo.
echo     python -m pip install pyinstaller
echo.
echo If the machine has no internet, copy a pyinstaller wheel over and run:
echo     python -m pip install pyinstaller-6.*.whl
echo.
pause
exit /b 1

:fail
echo.
echo Build failed - read the messages above.
pause
exit /b 1
