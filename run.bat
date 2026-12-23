@echo off
setlocal
cd /d "%~dp0"

where py >nul 2>nul
if %errorlevel%==0 (
    for %%V in (3.14 3.13 3.12 3.11 3.10) do (
        py -%%V -c "import PIL, rapidocr_onnxruntime" >nul 2>nul
        if not errorlevel 1 (
            where pyw >nul 2>nul
            if not errorlevel 1 (
                start "" pyw -%%V "%~dp0main.py"
                exit /b 0
            )
            py -%%V "%~dp0main.py"
            exit /b %errorlevel%
        )
    )
)

where pyw >nul 2>nul
if %errorlevel%==0 (
    start "" pyw -3 "%~dp0main.py"
    if %errorlevel%==0 exit /b 0
)

where py >nul 2>nul
if %errorlevel%==0 (
    py -3 "%~dp0main.py"
    if %errorlevel%==0 exit /b 0
)

where python >nul 2>nul
if %errorlevel%==0 (
    python "%~dp0main.py"
    if %errorlevel%==0 exit /b 0
)

echo.
echo [ERROR] Could not find a Python 3.10-3.14 environment with Pillow + RapidOCR.
echo Install dependencies with: py -3.14 -m pip install pillow rapidocr-onnxruntime
echo.
pause
exit /b 1
