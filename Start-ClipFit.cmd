@echo off
setlocal
cd /d "%~dp0"
where py.exe >nul 2>&1
if errorlevel 1 goto no_python
py -3 -c "import sys, tkinter; assert sys.version_info >= (3, 10)" >nul 2>&1
if errorlevel 1 goto no_python
py -3 -c "from PIL import ImageTk, ImageFont, ImageDraw" >nul 2>&1
if errorlevel 1 goto no_pillow
if not exist "bin\ffmpeg.exe" (
  where ffmpeg.exe >nul 2>&1
  if errorlevel 1 goto no_ffmpeg
)
if not exist "bin\ffprobe.exe" (
  where ffprobe.exe >nul 2>&1
  if errorlevel 1 goto no_ffmpeg
)
py -3 launcher.py %*
if errorlevel 1 pause
exit /b
:no_python
echo Install Python 3.12 for Windows with Tcl/Tk and the py launcher, then reopen this file.
pause
exit /b 1
:no_pillow
echo Install Pillow and drag-and-drop support with the command below.
echo py -3 -m pip install Pillow==12.2.0 tkinterdnd2==0.4.3
pause
exit /b 1
:no_ffmpeg
echo Install FFmpeg with ffprobe, or place both executables in the bin folder beside this script.
echo See README.md for source setup.
pause
exit /b 1
