@echo off
setlocal
cd /d "%~dp0"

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
set "VWA_QT6=%VWA_ROOT%\runtime\qt6"
set "VWA_QUICK_LOG=%VWA_LOG_ROOT%\quick-launch.log"
set "PYTHONUTF8=1"
set "PYTHONPYCACHEPREFIX=%VWA_LOG_ROOT%\cache\pycache"
set "PYTHONNOUSERSITE=1"

if not exist "%VWA_PYTHON%" goto missing_python
if not exist "%VWA_ROOT%\src\launch.py" goto missing_launch
if not exist "%VWA_QT6%\PySide6\plugins\platforms\qwindows.dll" goto missing_qt

set "PATH=%VWA_QT6%\PySide6;%VWA_ROOT%\dependencies\vocal2midi\python;%PATH%"
set "PYTHONPATH=%VWA_QT6%"
set "QT_PLUGIN_PATH=%VWA_QT6%\PySide6\plugins"
set "QT_QPA_PLATFORM_PLUGIN_PATH=%VWA_QT6%\PySide6\plugins\platforms"
set "QML2_IMPORT_PATH=%VWA_QT6%\PySide6\qml"
set "QML_IMPORT_PATH=%VWA_QT6%\PySide6\qml"

"%VWA_PYTHON%" -u -X "pycache_prefix=%PYTHONPYCACHEPREFIX%" "%VWA_ROOT%\src\launch.py" %* > "%VWA_QUICK_LOG%" 2>&1
set "VWA_EXIT=%ERRORLEVEL%"
if "%VWA_EXIT%"=="0" exit /b 0

type "%VWA_QUICK_LOG%"
echo.
echo Quick component candidate failed. See quick-launch.log for details.
pause
exit /b %VWA_EXIT%

:missing_python
echo Embedded Python is missing: %VWA_PYTHON%
pause
exit /b 1

:missing_launch
echo Real launch.py is missing: %VWA_ROOT%\src\launch.py
pause
exit /b 1

:missing_qt
echo Qt 6 runtime is missing or incomplete: %VWA_QT6%
pause
exit /b 1
