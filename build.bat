@echo off
setlocal enabledelayedexpansion

cd /d "%~dp0"

set "SKIP_TESTS=0"
set "BUILD_MODE=standalone"

:parse_args
if "%~1"=="" goto :args_done
if /I "%~1"=="--skip-tests" set "SKIP_TESTS=1"
if /I "%~1"=="--onefile" set "BUILD_MODE=onefile"
shift
goto :parse_args
:args_done

echo ============================================================
echo  ZipOpener Build Script (%BUILD_MODE%)
echo ============================================================

echo [1/5] Syncing refactored backend modules into backend\...
if not exist "backend" mkdir "backend"
copy /Y "downloader_refactored.py" "backend\downloader.py" >nul
if errorlevel 1 (
    echo ERROR: Failed to copy downloader_refactored.py to backend\downloader.py
    exit /b 1
)
copy /Y "zip_utils_refactored.py" "backend\zip_reader.py" >nul
if errorlevel 1 (
    echo ERROR: Failed to copy zip_utils_refactored.py to backend\zip_reader.py
    exit /b 1
)

set "PYTHON_EXE=python"
set "DEPLOY_EXE=pyside6-deploy"
if exist ".venv\Scripts\python.exe" (
    set "PYTHON_EXE=.venv\Scripts\python.exe"
)
if exist ".venv\Scripts\pyside6-deploy.exe" (
    set "DEPLOY_EXE=.venv\Scripts\pyside6-deploy.exe"
)

echo [2/5] Checking environment (%PYTHON_EXE%)...
"%PYTHON_EXE%" -c "import PySide6, nuitka, requests, zstandard" >nul 2>&1
if errorlevel 1 (
    echo ERROR: Missing required build dependencies: PySide6, nuitka, requests, zstandard.
    echo Install them in .venv or active Python before running build.bat.
    exit /b 1
)

if "%SKIP_TESTS%"=="0" (
    echo [3/5] Running test suite...
    "%PYTHON_EXE%" -m pytest -v tests/
    if errorlevel 1 (
        echo ERROR: Tests failed. Fix failures or pass --skip-tests to bypass.
        exit /b 1
    )
) else (
    echo [3/5] Skipping tests.
)

echo [4/5] Building %BUILD_MODE% package via pyside6-deploy...
if not exist "dist" mkdir "dist"
if /I "%BUILD_MODE%"=="onefile" (
    "%DEPLOY_EXE%" -c pysidedeploy.spec --mode onefile --no-install --no-warn -f
) else (
    "%DEPLOY_EXE%" -c pysidedeploy.spec --no-install --no-warn -f
)
if errorlevel 1 (
    echo ERROR: pyside6-deploy build failed.
    exit /b 1
)

if /I "%BUILD_MODE%"=="onefile" (
    echo Build complete: dist\ZipOpener.exe
    exit /b 0
)

if not exist "dist\ZipOpener.dist\ZipOpener.exe" (
    echo ERROR: Expected dist\ZipOpener.dist\ZipOpener.exe was not found.
    exit /b 1
)

echo [5/5] Creating portable ZIP archive...
set "STAGE_DIR=dist\ZipOpener-Portable"
set "ZIP_OUT=dist\ZipOpener-Windows-x64-Portable.zip"
if exist "%STAGE_DIR%" rmdir /S /Q "%STAGE_DIR%"
if exist "%ZIP_OUT%" del /F /Q "%ZIP_OUT%"

xcopy /E /I /Y /Q "dist\ZipOpener.dist" "%STAGE_DIR%" >nul
if errorlevel 1 (
    echo ERROR: Failed to stage portable folder.
    exit /b 1
)

powershell -NoProfile -ExecutionPolicy Bypass -Command "Compress-Archive -Path '%STAGE_DIR%' -DestinationPath '%ZIP_OUT%' -CompressionLevel Optimal"
if errorlevel 1 (
    echo ERROR: Failed to create %ZIP_OUT%.
    exit /b 1
)

rmdir /S /Q "%STAGE_DIR%"
echo ============================================================
echo  SUCCESS!
echo  Standalone folder : dist\ZipOpener.dist\
echo  Portable ZIP      : %ZIP_OUT%
echo ============================================================
exit /b 0
