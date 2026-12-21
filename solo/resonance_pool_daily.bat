@echo off
REM ============================================================
REM   资讯 + 技术面「共振观察池」（纸上验证，不下单）
REM   Windows 任务计划程序 周一至周五 22:45 调用（等晚间栏目稿发完）
REM   读当日财联社栏目稿 + ai_signals → tushare 日线技术确认
REM   输出 resonance_out\RESONANCE_YYYYMMDD.md/.json
REM ============================================================
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
setlocal
cd /d "%~dp0"

set LOG_DIR=D:\mystock\solo\logs
if not exist "%LOG_DIR%" mkdir "%LOG_DIR%"
for /f %%i in ('powershell -Command "Get-Date -Format yyyyMMdd"') do set TODAY=%%i
set LOG_FILE=%LOG_DIR%\resonance_pool_%TODAY%.log

echo ========== [%date% %time%] resonance pool start ========== >> "%LOG_FILE%"
"C:\Users\kongx\AppData\Local\Python\bin\python.exe" "news_resonance_pool.py" >> "%LOG_FILE%" 2>&1
echo ========== [%date% %time%] resonance pool end, exit=%errorlevel% ========== >> "%LOG_FILE%"

endlocal
