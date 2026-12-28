@echo off
python -m pip install -r requirements-build.txt
pyinstaller --noconfirm --clean --name LiberatedAndroidDev --windowed --onefile main.py
pyinstaller --noconfirm --clean --name android-dev --console --onefile cli_entry.py
echo Built files are in dist. Run on Windows to create Windows executables.
pause
