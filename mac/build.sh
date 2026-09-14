#!/usr/bin/env bash
#
# VozQMIX (macOS) - gera dist/VozQMIX.app
#
#   ./build.sh
#
# Roda os testes antes e assina o app no fim. A assinatura ad-hoc importa
# mais do que parece: sem ela, o macOS trata cada build como um app novo e
# APAGA as permissões de Acessibilidade/Microfone que você já tinha dado.

set -euo pipefail

cd "$(dirname "$0")"

echo "============================================="
echo "   VozQMIX - build para macOS"
echo "============================================="

if [[ "$(uname)" != "Darwin" ]]; then
    echo "ERRO: este build precisa rodar num Mac."
    exit 1
fi

PYTHON="${PYTHON:-python3}"

echo
echo "[1/5] Dependências..."
"$PYTHON" -m pip install -r requirements-dev.txt --quiet

echo "[2/5] Testes..."
"$PYTHON" -m unittest discover -s tests
echo "      ok"

echo "[3/5] Ícone .icns..."
if [[ ! -f assets/VozQMIX.icns && -f assets/icon_idle.png ]]; then
    rm -rf build/VozQMIX.iconset
    mkdir -p build/VozQMIX.iconset
    for size in 16 32 64 128 256 512; do
        sips -z $size $size assets/icon_idle.png \
            --out "build/VozQMIX.iconset/icon_${size}x${size}.png" >/dev/null
        sips -z $((size*2)) $((size*2)) assets/icon_idle.png \
            --out "build/VozQMIX.iconset/icon_${size}x${size}@2x.png" >/dev/null
    done
    iconutil -c icns build/VozQMIX.iconset -o assets/VozQMIX.icns
    echo "      assets/VozQMIX.icns gerado"
else
    echo "      já existe (ou sem PNG de origem), pulando"
fi

echo "[4/5] Empacotando com py2app..."
rm -rf build dist
"$PYTHON" setup.py py2app >/dev/null

echo "[5/5] Assinatura ad-hoc..."
codesign --force --deep --sign - dist/VozQMIX.app
codesign --verify --deep --strict dist/VozQMIX.app && echo "      assinatura ok"

echo
echo "============================================="
echo "   Pronto: dist/VozQMIX.app"
echo
echo "   1. Arraste para /Applications"
echo "   2. Abra uma vez e autorize:"
echo "      Ajustes > Privacidade e Segurança > Acessibilidade"
echo "      Ajustes > Privacidade e Segurança > Microfone"
echo "   3. O ícone aparece na barra de menus (não no Dock)"
echo "============================================="
