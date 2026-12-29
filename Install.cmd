@echo off
setlocal
pushd "%~dp0" || exit /b 1
where py >nul 2>nul && goto py
python -I -B launch111.py
goto done
:py
py -3 -I -B launch111.py
:done
set "rc=%errorlevel%"
popd
pause
exit /b %rc%
