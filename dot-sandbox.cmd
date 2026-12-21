@echo off
setlocal
set "HERE=%~dp0"
where py >nul 2>nul && (
  py -3 -I -B "%HERE%windows\cli.py" %*
  exit /b %ERRORLEVEL%
)
where python >nul 2>nul && (
  python -I -B "%HERE%windows\cli.py" %*
  exit /b %ERRORLEVEL%
)
echo Python 3.11+ is required.
exit /b 127
