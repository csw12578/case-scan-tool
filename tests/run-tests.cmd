@echo off
setlocal
cd /d "%~dp0.."

set "PY=%CASE_SCAN_TEST_PYTHON%"
if not defined PY set "PY=%USERPROFILE%\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe"
if not exist "%PY%" (
  echo [Self-test] Python not found. Install Python 3.12 + Pillow or set CASE_SCAN_TEST_PYTHON.
  exit /b 1
)
set "PYTHONIOENCODING=utf-8"
echo [Self-test] Running rule unit tests (unified direction)...
"%PY%" "tests\test_rules.py"
if errorlevel 1 (
  echo [Self-test] FAILED.
  exit /b 1
)
echo [Self-test] Running synthetic scan, manual review, restore and purge in a real window...
"%PY%" "tests\smoke_ui.py"
if errorlevel 1 (
  echo [Self-test] FAILED.
  exit /b 1
)
echo [Self-test] PASSED.
exit /b 0
