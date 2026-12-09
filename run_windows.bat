@echo off
REM One-click launcher for DataSentinel AI on Windows. Double-click this file.
REM Needs Python 3.11+ on PATH (python.org installer, tick "Add Python to PATH").
cd /d "%~dp0"

python --version >nul 2>&1 || (echo Python was not found. Install Python 3.11+ from python.org and tick "Add Python to PATH". & pause & exit /b 1)

if not exist .venv (
  echo Creating virtual environment...
  python -m venv .venv || (pause & exit /b 1)
)
call .venv\Scripts\activate

if not exist .venv\.deps_installed (
  echo Installing dependencies - this takes a few minutes the first time...
  python -m pip install --upgrade pip >nul
  pip install -r requirements.txt || (echo Install failed. Copy the error above and send it to me. & pause & exit /b 1)
  echo done > .venv\.deps_installed
)

if not exist .env (
  copy .env.example .env >nul
  for /f %%k in ('python -c "import secrets;print(secrets.token_urlsafe(48))"') do set GENKEY=%%k
  python -c "import re,os;p='.env';t=open(p).read();t=re.sub(r'(?m)^SECRET_KEY=.*$','SECRET_KEY='+os.environ['GENKEY'],t);open(p,'w').write(t)"
)

python -m scripts.initialize_db
echo.
echo Starting DataSentinel AI on http://localhost:8000  (close this window to stop it)
start "" cmd /c "timeout /t 6 >nul & start chrome http://localhost:8000 || start http://localhost:8000"
uvicorn backend.main:app --host 127.0.0.1 --port 8000
pause
