@echo off
chcp 65001 >nul
title BidAI Launcher
cd /d "%~dp0"

set "PY=C:\ProgramData\anaconda3\python.exe"
if not exist "%PY%" set "PY=python"

echo.
echo   ============================================
echo      BidAI - One-Key Launcher
echo   ============================================
echo.
echo    [1] Start all services (recommended)
echo    [2] Show service status
echo    [3] Stop all services
echo    [4] Restart all services
echo    [5] Start all with local LLM (~5GB VRAM)
echo    [6] Exit
echo.

if not "%~1"=="" (
  if /i "%~1"=="start" goto start
  if /i "%~1"=="status" goto status
  if /i "%~1"=="stop" goto stop
  if /i "%~1"=="restart" goto restart
  if /i "%~1"=="llm" goto startllm
)

set /p choice=  Select (1-6): 

if "%choice%"=="1" goto start
if "%choice%"=="2" goto status
if "%choice%"=="3" goto stop
if "%choice%"=="4" goto restart
if "%choice%"=="5" goto startllm
if "%choice%"=="6" goto end
echo   Invalid selection, starting all.
goto start

:start
echo.
echo   Starting all services...
"%PY%" scripts\start_all.py
goto done

:startllm
echo.
echo   Starting all services (with local LLM)...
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
echo   Open: http://localhost:5173
echo   --------------------------------------------
echo.
if not "%~1"=="" goto end
pause
goto end

:end
