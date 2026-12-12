@echo off
cd /d "%~dp0"
if not exist .v3-env\Scripts\python.exe (
  py -3 -m venv .v3-env || goto failed
)
if not exist .v3-env\ready (
  .v3-env\Scripts\python.exe -m pip install --disable-pip-version-check -r apps\server\requirements-program.txt .\packages\engine || goto failed
  echo OK > .v3-env\ready
)
.v3-env\Scripts\python.exe scripts\start_program.py
:failed
pause
