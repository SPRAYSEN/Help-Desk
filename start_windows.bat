@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"

echo ============================================================
echo   Запуск системы "Учёт материалов ЗИП"
echo ============================================================

rem --- проверки
if not exist ".venv\Scripts\python.exe" (
    echo Программа ещё не установлена. Запускаю установку ...
    call install_windows.bat
    if errorlevel 1 exit /b 1
)
where docker >nul 2>nul
if errorlevel 1 goto no_docker
docker info >nul 2>nul
if errorlevel 1 goto docker_off
set "DC=docker compose"
docker compose version >nul 2>nul
if errorlevel 1 set "DC=docker-compose"

echo Запускаю сервер и базу данных (при первом запуске - до 2 минут) ...
%DC% up -d
if errorlevel 1 goto compose_fail

echo Жду готовности сервера ...
set /a tries=0
:wait_api
".venv\Scripts\python.exe" -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2)" >nul 2>nul
if not errorlevel 1 goto api_ready
set /a tries+=1
if %tries% GEQ 60 goto api_fail
<nul set /p "=."
timeout /t 2 /nobreak >nul
goto wait_api

:api_ready
echo.
echo [OK] Сервер готов. Открываю программу ...
set "ZIP_API=http://127.0.0.1:8000"
start "" ".venv\Scripts\pythonw.exe" desktop.py
echo.
echo Первый вход: логин admin, пароль admin123 (система попросит сменить пароль).
timeout /t 5 >nul
exit /b 0

:no_docker
echo [ОШИБКА] Docker не найден. Выполните install_windows.bat и следуйте подсказкам.
goto fail
:docker_off
echo [ОШИБКА] Docker Desktop не запущен. Запустите его, дождитесь готовности и повторите запуск.
goto fail
:compose_fail
echo [ОШИБКА] Не удалось запустить контейнеры. Подробности выше. Проверьте, что порт 8000 не занят другой программой.
goto fail
:api_fail
echo.
echo [ОШИБКА] Сервер не запустился за отведённое время. Последние сообщения сервера:
echo ------------------------------------------------------------
%DC% logs --tail 30 api
echo ------------------------------------------------------------
echo Возможные причины: нет интернета при первом запуске (загрузка зависимостей), порт 8000 занят.
goto fail
:fail
echo.
pause
exit /b 1
