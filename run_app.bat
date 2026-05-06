@echo off
REM ----------------------------------------------------------------
REM  Engineering Utilization Forecasting -- Windows launcher
REM ----------------------------------------------------------------
REM  Activates a venv if present, otherwise uses the system Python.
REM  Installs requirements on first run, then launches Streamlit.
REM ----------------------------------------------------------------

cd /d "%~dp0"

if exist ".venv\Scripts\activate.bat" (
    call ".venv\Scripts\activate.bat"
) else (
    echo No .venv found -- using system Python.
)

REM Install requirements if streamlit isn't importable.
python -c "import streamlit" 2>nul
if errorlevel 1 (
    echo Installing requirements...
    python -m pip install -r requirements.txt
)

python -m streamlit run app.py
pause
