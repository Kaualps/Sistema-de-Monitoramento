@echo off
cd /d "%~dp0"
rem Rode DEPOIS do iniciar.bat, em outra janela.
rem Abra http://127.0.0.1:5001/dashboard
python\python.exe historico_externo.py
pause
