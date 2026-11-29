@echo off
setlocal
rem Dev launcher only: default DJANGO_DEBUG to true so local development
rem (including the .secret_key dev fallback) works as before. Production
rem entry points set DJANGO_DEBUG=false explicitly.
if not defined DJANGO_DEBUG set "DJANGO_DEBUG=true"
set "ROOT=%~dp0.."
set "BACKEND=%~dp0"
call "%BACKEND%ensure_venv.bat"
if errorlevel 1 exit /b 1
call "%BACKEND%first_run_setup.bat"
if errorlevel 1 exit /b 1
cd /d "%BACKEND%"
"%BACKEND_PYTHON%" manage.py %*
endlocal
