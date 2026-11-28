@echo off
chcp 65001 >nul
title A股“国家队”资金全景监控与历史对比系统 (端口 8788)
cd /d "%~dp0"

echo ============================================================================
echo   🛡️ A股“国家队”资金全景监控与历史数据对比系统 (National Team Radar)
echo   - 架构模式: 先采集校验入库 -> 页面 100%% 只读本地 SQLite WAL 数据库
echo   - 访问地址: http://localhost:8788
echo ============================================================================

start "" "http://localhost:8788"

:loop
python server.py
echo [%date% %time%] 服务进程意外退出，3秒后自动守护重启...
timeout /t 3 >nul
goto loop
