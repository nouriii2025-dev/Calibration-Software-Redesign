@echo off

cd /d C:\Projects\Calibration_Software_new\labsystem

echo ======================================== >> C:\Projects\Calibration_Software_new\labsystem\startup_log.txt
echo Started: %date% %time% >> C:\Projects\Calibration_Software_new\labsystem\startup_log.txt

set PLAYWRIGHT_BROWSERS_PATH=C:\Projects\ms-playwright

C:\Projects\Calibration_Software_new\labsystem\venv\Scripts\python.exe -m waitress --listen=0.0.0.0:8010 labsystem.wsgi:application >> C:\Projects\Calibration_Software_new\labsystem\startup_log.txt 2>&1

echo Exit code: %ERRORLEVEL% >> C:\Projects\Calibration_Software_new\labsystem\startup_log.txt