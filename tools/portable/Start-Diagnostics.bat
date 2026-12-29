@echo off
setlocal
cd /d "%~dp0.."
set "PYTHONUTF8=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "PYTHONNOUSERSITE=1"
set "VWA_ROOT=%CD%"
if exist "%VWA_ROOT%\layout.json" set "VWA_ROOT=%CD%\app"
if not exist "%CD%\layout.json" if not exist "%VWA_ROOT%\src\launch.py" if exist "%CD%\current\src\launch.py" set "VWA_ROOT=%CD%\current"
if not exist "%VWA_ROOT%\src\launch.py" if exist "%CD%\app\src\launch.py" set "VWA_ROOT=%CD%\app"
set "VWA_LOG_ROOT=%VWA_ROOT%"
if exist "%VWA_ROOT%\..\Update.exe" set "VWA_LOG_ROOT=%LOCALAPPDATA%\VWA-Data"
if exist "%VWA_ROOT%\..\Update.exe" if exist "%VWA_ROOT%\..\.portable" set "VWA_LOG_ROOT=%VWA_ROOT%\..\data"
if exist "%VWA_ROOT%\..\layout.json" (
    "%VWA_ROOT%\dependencies\vocal2midi\python\python.exe" -B -c "import os,sys; sys.path.insert(0,os.path.join(os.environ['VWA_ROOT'],'src')); import vwa"
    if errorlevel 1 exit /b 1
    set "VWA_LOG_ROOT=%VWA_ROOT%\..\data"
)
if defined BVWA_DATA_DIR set "VWA_LOG_ROOT=%BVWA_DATA_DIR"
if defined VWA_DATA_DIR set "VWA_LOG_ROOT=%VWA_DATA_DIR"
if not exist "%VWA_LOG_ROOT%" mkdir "%VWA_LOG_ROOT%"
set "VWA_PYTHON=%VWA_ROOT%\dependencies\vocal2midi\python\python.exe"
set "VWA_DIAGNOSTICS=%VWA_LOG_ROOT%\diagnostics.log"
if not exist "%VWA_PYTHON%" goto failed
if exist "%VWA_LOG_ROOT%\cache\runtime-install-in-progress" goto failed
"%VWA_PYTHON%" -B -u "%VWA_ROOT%\src\launch.py" %* > "%VWA_DIAGNOSTICS%" 2>&1
set "VWA_EXIT=%ERRORLEVEL%"
if "%VWA_EXIT%"=="0" exit /b 0
type "%VWA_DIAGNOSTICS%"
echo Startup failed. See diagnostics.log for details.
pause
exit /b %VWA_EXIT%
:failed
echo Python or the processing runtime is missing. Use a complete Qt Quick portable package.
pause
exit /b 1
