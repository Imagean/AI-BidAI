@echo off
chcp 65001 >nul
title 智标 BidAI - 一键启动
cd /d "%~dp0"

set "PY=C:\ProgramData\anaconda3\python.exe"
if not exist "%PY%" set "PY=python"

echo.
echo   ============================================
echo      智标 BidAI - 项目一键启动器
echo   ============================================
echo.
echo    [1] 启动全部服务（推荐）
echo    [2] 查看服务状态
echo    [3] 停止全部服务
echo    [4] 重启全部服务
echo    [5] 启动全部（含本地大模型，吃约5GB显存）
echo    [6] 退出
echo.

if not "%~1"=="" (
  if /i "%~1"=="start" goto start
  if /i "%~1"=="status" goto status
  if /i "%~1"=="stop" goto stop
  if /i "%~1"=="restart" goto restart
  if /i "%~1"=="llm" goto startllm
)

set /p choice=  请输入选项 (1-6):

if "%choice%"=="1" goto start
if "%choice%"=="2" goto status
if "%choice%"=="3" goto stop
if "%choice%"=="4" goto restart
if "%choice%"=="5" goto startllm
if "%choice%"=="6" goto end
echo   无效选项，默认启动。
goto start

:start
echo.
echo   正在启动全部服务...
"%PY%" scripts\start_all.py
goto done

:startllm
echo.
echo   正在启动全部服务（含本地大模型）...
"%PY%" scripts\start_all.py --with-llm
goto done

:status
echo.
"%PY%" scripts\start_all.py --status
goto done

:stop
echo.
"%PY%" scripts\start_all.py --stop
goto done

:restart
echo.
"%PY%" scripts\start_all.py --restart
goto done

:done
echo.
echo   --------------------------------------------
echo   完成后访问： http://localhost:5173
echo   --------------------------------------------
echo.
if not "%~1"=="" goto end
pause
goto end

:end
