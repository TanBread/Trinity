@echo off
rem Trinity GUI - launches the window, connects to headless Trinity.
rem No console, no startup, no background: open it, look, close it.
start "" "%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe" "%~dp0gui.py"
