@echo off
chcp 936 >nul
setlocal
cd /d "%~dp0"

echo ============================================
echo   GitHub直连 - 打包为 exe
echo ============================================

python -m PyInstaller build\GitHubDirect.spec --noconfirm --clean
if errorlevel 1 (
    echo.
    echo [失败] 打包出错。请确认已执行: pip install -r requirements.txt
    pause
    exit /b 1
)

echo.
echo [完成] 产物: dist\GitHubDirect\GitHubDirect.exe
pause
