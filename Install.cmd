@echo off
setlocal
pushd "%~dp0" || exit /b 1
where py >nul 2>nul && goto py
python -I -B scripts/launch.py %*
goto done
:py
py -3 -I -B scripts/launch.py %*
:done
set "rc=%errorlevel%"
popd
if "%~1"=="" pause
exit /b %rc%
