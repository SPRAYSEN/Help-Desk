@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"

echo ============================================================
echo   Установка системы "Учёт материалов ЗИП"
echo ============================================================
echo.

rem --- 1. Python 3.10 или новее
set "PYCMD="
py -3 --version >nul 2>nul
if not errorlevel 1 set "PYCMD=py -3"
if defined PYCMD goto py_found
python --version >nul 2>nul
if not errorlevel 1 set "PYCMD=python"
:py_found
if not defined PYCMD goto no_python
%PYCMD% -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if errorlevel 1 goto old_python
for /f "delims=" %%v in ('%PYCMD% --version') do echo [OK] Найден %%v
goto check_docker

:no_python
echo [ОШИБКА] Python не найден.
echo   Установите Python 3.12 с https://www.python.org/downloads/windows/
echo   При установке отметьте галочку "Add python.exe to PATH", затем запустите этот файл снова.
goto fail

:old_python
echo [ОШИБКА] Версия Python слишком старая (нужна 3.10 или новее, рекомендуется 3.12).
echo   Установите актуальную версию с https://www.python.org/downloads/windows/
goto fail

rem --- 2. Docker Desktop
:check_docker
where docker >nul 2>nul
if errorlevel 1 goto no_docker
docker info >nul 2>nul
if errorlevel 1 goto docker_off
echo [OK] Docker Desktop установлен и запущен
goto make_venv

:no_docker
echo [ОШИБКА] Docker не найден. Установите Docker Desktop: https://www.docker.com/products/docker-desktop/
echo   После установки перезагрузите компьютер, запустите Docker Desktop и повторите установку.
goto fail

:docker_off
echo [ОШИБКА] Docker Desktop установлен, но не запущен.
echo   Запустите Docker Desktop, дождитесь значка "Docker is running" и повторите установку.
goto fail

rem --- 3. Виртуальное окружение и зависимости интерфейса
:make_venv
if exist ".venv\Scripts\python.exe" goto have_venv
echo Создаю виртуальное окружение .venv ...
%PYCMD% -m venv .venv
if errorlevel 1 goto venv_fail
:have_venv
echo Устанавливаю зависимости интерфейса (это может занять несколько минут) ...
".venv\Scripts\python.exe" -m pip install --upgrade pip >nul 2>nul
".venv\Scripts\python.exe" -m pip install -r requirements-desktop.txt
if errorlevel 1 goto pip_fail

echo.
echo ============================================================
echo   Установка завершена успешно.
echo   Запуск системы:         start_windows.bat
echo   Демонстрационный стенд: start_demo_windows.bat
echo   Остановка:              stop_windows.bat
echo ============================================================
pause
exit /b 0

:venv_fail
echo [ОШИБКА] Не удалось создать виртуальное окружение. Проверьте, что в папке проекта можно создавать файлы.
goto fail
:pip_fail
echo [ОШИБКА] Не удалось установить зависимости. Проверьте подключение к интернету и повторите установку.
goto fail

:fail
echo.
pause
exit /b 1
