@echo off
rem Double-clic : lance Visuel-Cerveau et ouvre le site dans le navigateur.
cd /d "%~dp0"
where python >nul 2>nul && (python serveur.py %*) || (py serveur.py %*)
pause
