@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================
echo   Сборка MediaVault (нужен интернет, 1 раз)
echo ============================================
echo.

set "PY="
python --version >nul 2>nul && set "PY=python"
if not defined PY (
  py -3 --version >nul 2>nul && set "PY=py -3"
)
if not defined PY (
  echo ОШИБКА: Python не найден.
  echo Установи Python 3.12 с сайта python.org и обязательно поставь галочку
  echo "Add python.exe to PATH" на первом экране установщика. Потом запусти этот файл снова.
  pause
  exit /b 1
)

echo [1/4] Создаю рабочую среду...
%PY% -m venv .venv
if errorlevel 1 goto :fail
call .venv\Scripts\activate.bat

echo [2/4] Скачиваю нужные библиотеки (несколько минут)...
python -m pip install --upgrade pip
pip install PySide6 imageio-ffmpeg pyinstaller
if errorlevel 1 goto :fail

echo [3/4] Собираю программу...
pyinstaller --noconfirm --clean --onedir --windowed --name MediaVault --collect-all imageio_ffmpeg main.py
if errorlevel 1 goto :fail

echo [4/4] Создаю папку library для твоих файлов...
if not exist "dist\MediaVault\library" mkdir "dist\MediaVault\library"

echo.
echo ============================================
echo   ГОТОВО!
echo   Программа лежит тут: %cd%\dist\MediaVault
echo   Скопируй папку MediaVault целиком на флешку.
echo ============================================
pause
exit /b 0

:fail
echo.
echo Что-то пошло не так. Выдели и скопируй текст ошибки выше и пришли мне.
pause
exit /b 1
