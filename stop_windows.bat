@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"

echo ============================================================
echo   Остановка системы "Учёт материалов ЗИП"
echo   Данные PostgreSQL СОХРАНЯЮТСЯ (тома Docker не удаляются)
echo ============================================================
where docker >nul 2>nul
if errorlevel 1 goto no_docker
docker info >nul 2>nul
if errorlevel 1 goto docker_off
set "DC=docker compose"
docker compose version >nul 2>nul
if errorlevel 1 set "DC=docker-compose"

echo Останавливаю рабочую систему ...
%DC% stop
echo Останавливаю демонстрационный стенд (если запущен) ...
%DC% -f docker-compose.demo.yml -p zipdemo stop
echo.
echo [OK] Готово. Для повторного запуска используйте start_windows.bat
timeout /t 4 >nul
exit /b 0

:no_docker
echo [ОШИБКА] Docker не найден - останавливать нечего.
goto fail
:docker_off
echo Docker Desktop не запущен - контейнеры уже остановлены.
timeout /t 4 >nul
exit /b 0
:fail
pause
exit /b 1
