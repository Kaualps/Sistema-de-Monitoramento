@echo off
title Sistema de Monitoramento
cd /d "%~dp0"
set PLAYWRIGHT_BROWSERS_PATH=%~dp0navegador

echo ==========================================
echo             MONITORAMENTO
echo ==========================================
echo.

rem Webhooks do Teams (um por canal). Canal sem webhook = sem alerta.
rem Se a URL tiver o caractere %, escreva %% (dobrado).
set "TEAMS_WEBHOOK_SESDF=https://default42cb5c2368ef405cb2d6e268013254.a8.environment.api.powerplatform.com:443/powerautomate/automations/direct/cu/01/workflows/59ec902d418341b1acf22749f9aae4c0/triggers/manual/paths/invoke?api-version=1&sp=%%2Ftriggers%%2Fmanual%%2Frun&sv=1.0&sig=97HQxNASId_6pI2J0KTU7wu1MRXr9n50MSqZLek8nUg"
set "TEAMS_WEBHOOK_PRODESP=https://default42cb5c2368ef405cb2d6e268013254.a8.environment.api.powerplatform.com:443/powerautomate/automations/direct/cu/08/workflows/5aa0e4bb3a614b5a9439f4c16d95e14c/triggers/manual/paths/invoke?api-version=1&sp=%%2Ftriggers%%2Fmanual%%2Frun&sv=1.0&sig=cDQjvvwvCnc4UX-Vd_YYBSrlk6pg_v0eIcLQ6Ze7KFA"
set "TEAMS_WEBHOOK_SECTI=https://default42cb5c2368ef405cb2d6e268013254.a8.environment.api.powerplatform.com:443/powerautomate/automations/direct/cu/02/workflows/742f7f7b703d430088fe8cde092c8ac8/triggers/manual/paths/invoke?api-version=1&sp=%%2Ftriggers%%2Fmanual%%2Frun&sv=1.0&sig=hc4l0K7fUgDbOMNEQL_kcSfVz0zRdEMCahV7xVGTL-Q"
set "TEAMS_WEBHOOK_TJRO=https://default42cb5c2368ef405cb2d6e268013254.a8.environment.api.powerplatform.com:443/powerautomate/automations/direct/cu/07/workflows/834a239a2b904290a7f9dd5b0b7b86fa/triggers/manual/paths/invoke?api-version=1&sp=%%2Ftriggers%%2Fmanual%%2Frun&sv=1.0&sig=NOkNsFL_4HamTBhqBthjHXg0oHEnmWdhwaSmSEQDw04"
set "TEAMS_WEBHOOK_ANA=https://default42cb5c2368ef405cb2d6e268013254.a8.environment.api.powerplatform.com:443/powerautomate/automations/direct/cu/06/workflows/17409cff32004bed9dd48f291dd70e25/triggers/manual/paths/invoke?api-version=1&sp=%%2Ftriggers%%2Fmanual%%2Frun&sv=1.0&sig=VKd1CBIbCh__xxRh_fg1UpzDGxoYcTwaL0C0rK_EGu4"
set "TEAMS_WEBHOOK_TRE_CE=https://default42cb5c2368ef405cb2d6e268013254.a8.environment.api.powerplatform.com:443/powerautomate/automations/direct/cu/11/workflows/3ba288d06bfb47d3a047db4971ebb465/triggers/manual/paths/invoke?api-version=1&sp=%%2Ftriggers%%2Fmanual%%2Frun&sv=1.0&sig=YQVV1FFL0cthDEpZEHCfdLAj8Z-WEagtT0bZKx06QVE"
set "TEAMS_WEBHOOK_MCTI=https://default42cb5c2368ef405cb2d6e268013254.a8.environment.api.powerplatform.com:443/powerautomate/automations/direct/cu/07/workflows/faba8213066d408f89a0e71804454499/triggers/manual/paths/invoke?api-version=1&sp=%%2Ftriggers%%2Fmanual%%2Frun&sv=1.0&sig=wNHsOQxJGM3cUWlRqzWgSyOtKuF3x4-O-qiv_5Vdkzk"
set "TEAMS_WEBHOOK_OPERACIONAL=https://default42cb5c2368ef405cb2d6e268013254.a8.environment.api.powerplatform.com:443/powerautomate/automations/direct/cu/03/workflows/b66220ebabca42da89548b23626297db/triggers/manual/paths/invoke?api-version=1&sp=%%2Ftriggers%%2Fmanual%%2Frun&sv=1.0&sig=_A2JAF_2UPcAGEiD5ZSgQdAXOBNRC76MeIXnCaxFqIg"

python\python.exe app.py
pause
