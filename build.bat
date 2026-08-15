@echo off
echo =============================================
echo    VozQMIX - Gerando executavel...
echo =============================================
echo.

:: Gera os icones primeiro
echo [1/4] Gerando icones...
python generate_icons.py
if errorlevel 1 (
    echo ERRO: Falha ao gerar icones.
    pause
    exit /b 1
)

:: Instala dependencias (inclui as de build)
echo [2/4] Verificando dependencias...
pip install -r requirements-dev.txt --quiet
if errorlevel 1 (
    echo ERRO: Falha ao instalar dependencias.
    pause
    exit /b 1
)

:: Nao gera executavel com teste quebrado
echo [3/4] Rodando testes...
python -m unittest discover -s tests
if errorlevel 1 (
    echo.
    echo ERRO: Testes falharam. Build abortado.
    pause
    exit /b 1
)

:: O .exe antigo pode estar rodando (o Windows permite renomear, nao sobrescrever)
if exist "dist\VozQMIX.old.exe" del /f /q "dist\VozQMIX.old.exe"
if exist "dist\VozQMIX.exe" ren "dist\VozQMIX.exe" "VozQMIX.old.exe"

:: Gera o executavel
echo [4/4] Gerando VozQMIX.exe...
pyinstaller ^
    --onefile ^
    --windowed ^
    --name VozQMIX ^
    --icon assets/icon_idle.ico ^
    --add-data "assets;assets" ^
    --hidden-import pystray._win32 ^
    --hidden-import sounddevice ^
    --hidden-import soundfile ^
    --hidden-import _sounddevice_data ^
    --hidden-import keyboard._winkeyboard ^
    --exclude-module numba ^
    --exclude-module llvmlite ^
    --exclude-module scipy ^
    --exclude-module pandas ^
    --exclude-module matplotlib ^
    --exclude-module faster_whisper ^
    --exclude-module ctranslate2 ^
    --exclude-module torch ^
    --exclude-module IPython ^
    --exclude-module pytest ^
    --clean ^
    --noconfirm ^
    main.py

if errorlevel 1 (
    echo.
    echo ERRO: Falha ao gerar o executavel.
    pause
    exit /b 1
)

echo.
echo =============================================
echo    VozQMIX.exe gerado com sucesso!
echo    Arquivo: dist\VozQMIX.exe
echo    (feche o VozQMIX antigo e abra o novo)
echo =============================================
echo.
pause
