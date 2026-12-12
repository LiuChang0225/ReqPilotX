@echo off
setlocal EnableExtensions DisableDelayedExpansion
chcp 65001 >nul
set "PYTHONUTF8=1"
pushd "%~dp0" || exit /b 1
set "V3_PY="
for %%V in (3.13 3.12 3.11) do (
    py -%%V -c "import sys; sys.exit(sys.maxsize < 2**32)" >nul 2>&1
    if not errorlevel 1 (
        set "V3_PY=py -%%V"
        goto run
    )
)
for %%P in (python python3) do (
    %%P -c "import sys; sys.exit(not ((3,11) <= sys.version_info[:2] <= (3,13) and sys.maxsize > 2**32))" >nul 2>&1
    if not errorlevel 1 (
        set "V3_PY=%%P"
        goto run
    )
)
echo 请安装 64 位 Python 3.11 到 3.13，安装时勾选 Add Python to PATH 或保留 py 启动器。
set "RESULT=1"
goto finish
:run
%V3_PY% "scripts\start_program.py" --bootstrap %*
set "RESULT=%ERRORLEVEL%"
:finish
popd
if not "%RESULT%"=="0" if "%~1"=="" pause
exit /b %RESULT%
