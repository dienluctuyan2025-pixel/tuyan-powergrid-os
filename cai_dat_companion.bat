@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================================
echo   CAI DAT POWERGRID COMPANION AGENT (TU DONG HOA DA MAY)
echo ============================================================
echo.
set "PYW_PATH="
for /f "delims=" %%i in ('where pythonw 2^>nul') do if not defined PYW_PATH set "PYW_PATH=%%i"
if not defined PYW_PATH (
    for /f "delims=" %%i in ('where python 2^>nul') do if not defined PYW_PATH set "PYW_PATH=%%i"
)
if not defined PYW_PATH (
    echo Khong tim thay Python tren may!
    pause
    exit /b 1
)

set "AGENT_PY=%~dp0companion_agent.py"
schtasks /create /tn "PowerGridOS_Companion" /tr "\"%PYW_PATH%\" \"%AGENT_PY%\"" /sc ONLOGON /rl HIGHEST /f >nul 2>&1
if errorlevel 1 (
    schtasks /create /tn "PowerGridOS_Companion" /tr "\"%PYW_PATH%\" \"%AGENT_PY%\"" /sc ONLOGON /f >nul 2>&1
)

start "" "%PYW_PATH%" "%AGENT_PY%"
echo [OK] Da cai dat PowerGridOS_Companion tu dong chay khi mo may
echo      va khoi dong cau noi http://127.0.0.1:18120 thanh cong!
echo.
echo Bay gio ban co the mo https://tuyan-powergrid-os.vercel.app/
echo de dang nhap TTHT va dong bo Doxa2/TTHT truc tiep muot ma!
pause
