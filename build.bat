@echo off
setlocal
cd /d "%~dp0"

set "PY_CMD="
where py >nul 2>nul
if %errorlevel%==0 (
    for %%V in (3.14 3.13 3.12 3.11 3.10) do (
        py -%%V -c "import PIL, rapidocr_onnxruntime" >nul 2>nul
        if not errorlevel 1 (
            set "PY_CMD=py -%%V"
            goto :found_py
        )
    )
    py -3 --version >nul 2>nul
    if not errorlevel 1 set "PY_CMD=py -3"
)

:found_py
if "%PY_CMD%"=="" (
    where python >nul 2>nul
    if %errorlevel%==0 (
        python --version >nul 2>nul
        if not errorlevel 1 set "PY_CMD=python"
    )
)

if "%PY_CMD%"=="" (
    echo [ERROR] Python 3 was not found on your PATH.
    echo Please install Python 3.10 - 3.14 from https://www.python.org/downloads/
    pause
    exit /b 1
)

echo Using Python: %PY_CMD%
%PY_CMD% -m PyInstaller --version >nul 2>nul
if not %errorlevel%==0 (
    echo.
    echo [ERROR] PyInstaller is not installed for this Python environment.
    echo Install it with:
    echo     %PY_CMD% -m pip install pyinstaller pillow rapidocr-onnxruntime
    echo.
    pause
    exit /b 1
)

echo Building slim WoWChatTranslate.exe via WoWChatTranslate.spec...
%PY_CMD% -m PyInstaller --noconfirm --clean WoWChatTranslate.spec
if not %errorlevel%==0 (
    echo.
    echo [ERROR] PyInstaller build failed.
    pause
    exit /b 1
)

if not exist "dist\WoWChatTranslate.exe" (
    echo [ERROR] Build completed but dist\WoWChatTranslate.exe was not found.
    pause
    exit /b 1
)

echo Computing SHA-256 checksum...
powershell -NoProfile -Command "$h = (Get-FileHash -Algorithm SHA256 'dist\WoWChatTranslate.exe').Hash; Set-Content -Path 'dist\SHA256SUMS.txt' -Value ($h + '  WoWChatTranslate.exe') -Encoding ASCII"
if not %errorlevel%==0 (
    certutil -hashfile "dist\WoWChatTranslate.exe" SHA256 > "dist\SHA256SUMS.txt"
)

echo.
echo [DONE] Built: dist\WoWChatTranslate.exe
echo [DONE] Checksum written to: dist\SHA256SUMS.txt
type "dist\SHA256SUMS.txt"
echo.
pause
exit /b 0
