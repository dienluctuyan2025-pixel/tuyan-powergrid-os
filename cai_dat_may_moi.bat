@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================================
echo   PowerGrid Operating System - Cai dat 1 cham cho May Moi
echo ============================================================
echo.

echo [1/4] Kiem tra Python...
where python >nul 2>nul
if errorlevel 1 (
    echo   Dang tu dong cai Python 3.12 qua winget...
    winget install --id Python.Python.3.12 -e --accept-package-agreements --accept-source-agreements
)

echo [2/4] Dang cai cac thu vien Python can thiet...
python -m pip install --upgrade pip >nul 2>nul
python -m pip install -r requirements-full.txt
if errorlevel 1 (
    echo Loi khi cai thu vien Python! Kiem tra lai ket noi mang.
    pause
    exit /b 1
)

echo [3/4] Kiem tra GitHub CLI (gh) & dang nhap...
set GH_CMD=gh
if exist "C:\Program Files\GitHub CLI\gh.exe" set GH_CMD="C:\Program Files\GitHub CLI\gh.exe"
where %GH_CMD% >nul 2>nul
if errorlevel 1 (
    echo   Dang tu dong cai GitHub CLI qua winget...
    winget install --id GitHub.cli -e --accept-package-agreements --accept-source-agreements
    if exist "C:\Program Files\GitHub CLI\gh.exe" set GH_CMD="C:\Program Files\GitHub CLI\gh.exe"
)
%GH_CMD% auth status >nul 2>nul
if errorlevel 1 (
    echo   Trinh duyet se mo ra de ban bam Authorize GitHub 1 lan duy nhat...
    %GH_CMD% auth login --hostname github.com --git-protocol https --web
)

echo [4/4] Dang ky tac vu tu dong dong bo hang ngay & Companion Bridge...
call setup_autosync_task.bat
call cai_dat_companion.bat
