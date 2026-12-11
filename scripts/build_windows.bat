@echo off
setlocal
python -m venv .venv_build
call .venv_build\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements.txt pyinstaller
pyinstaller --clean --noconfirm EEG32Host.spec
echo.
echo Built standalone Windows executable: dist\EEG32Host.exe
endlocal
