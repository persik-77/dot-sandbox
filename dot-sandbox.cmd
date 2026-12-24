@echo off
setlocal
set "HERE=%~dp0"
rem Labels, not blocks: cmd expands ERRORLEVEL in a block before Python runs.
where py >nul 2>nul && goto launcher
where python >nul 2>nul && goto python
echo Python 3.11+ is required.
exit /b 127
:launcher
py -3 -I -B "%HERE%windows\cli.py" %*
exit /b %ERRORLEVEL%
:python
python -I -B "%HERE%windows\cli.py" %*
exit /b %ERRORLEVEL%
