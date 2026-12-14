@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"

echo ============================================================
echo   ДЕМОНСТРАЦИОННЫЙ стенд "Учёт материалов ЗИП"
echo   (отдельная база данных, порт 8001; рабочая система не затрагивается)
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

echo Запускаю демонстрационный сервер (при первом запуске - до 2 минут) ...
%DC% -f docker-compose.demo.yml -p zipdemo up -d
if errorlevel 1 goto compose_fail

echo Жду готовности сервера ...
set /a tries=0
:wait_api
".venv\Scripts\python.exe" -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8001/health', timeout=2)" >nul 2>nul
if not errorlevel 1 goto api_ready
set /a tries+=1
if %tries% GEQ 60 goto api_fail
<nul set /p "=."
timeout /t 2 /nobreak >nul
goto wait_api

:api_ready
echo.
echo [OK] Сервер готов. Заполняю демонстрационными данными (повторный запуск дубликатов не создаёт) ...
".venv\Scripts\python.exe" scripts\seed_demo.py --api http://127.0.0.1:8001 --confirm-demo
if errorlevel 1 goto seed_fail
set "ZIP_API=http://127.0.0.1:8001"
start "" ".venv\Scripts\pythonw.exe" desktop.py
echo.
echo Вход: логин admin, пароль demo-admin-2026
echo Другие роли (пароль Demo-Pass-2026): demo_keeper, demo_requester, demo_accountant
timeout /t 8 >nul
exit /b 0

:no_docker
echo [ОШИБКА] Docker не найден. Выполните install_windows.bat и следуйте подсказкам.
goto fail
:docker_off
echo [ОШИБКА] Docker Desktop не запущен. Запустите его, дождитесь готовности и повторите запуск.
goto fail
:compose_fail
echo [ОШИБКА] Не удалось запустить демонстрационные контейнеры. Проверьте, что порт 8001 не занят.
goto fail
:api_fail
echo.
echo [ОШИБКА] Демонстрационный сервер не запустился. Последние сообщения:
%DC% -f docker-compose.demo.yml -p zipdemo logs --tail 30 api
goto fail
:seed_fail
echo [ОШИБКА] Не удалось заполнить демонстрационные данные. Причина указана выше.
goto fail
:fail
echo.
pause
exit /b 1
