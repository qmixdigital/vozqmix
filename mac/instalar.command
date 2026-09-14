#!/bin/bash
#
# VozQMIX - instalador para macOS
# Dê DOIS CLIQUES neste arquivo. Ele faz tudo sozinho.
#
# O que acontece aqui:
#   1. confere se o Python 3 existe
#   2. cria um ambiente isolado (.venv) para não bagunçar o seu sistema
#   3. instala as dependências
#   4. roda os testes
#   5. gera o VozQMIX.app e coloca em /Applications
#

cd "$(dirname "$0")" || exit 1

VERDE='\033[0;32m'; VERMELHO='\033[0;31m'; AMARELO='\033[1;33m'; NORMAL='\033[0m'

clear
echo "============================================================"
echo "   VozQMIX - Instalação no macOS"
echo "============================================================"
echo

pausar_e_sair() {
    echo
    read -r -p "Pressione ENTER para fechar esta janela."
    exit "${1:-0}"
}

# ── 1. Python ───────────────────────────────────────────────────────────
echo "[1/5] Procurando o Python 3..."
if ! command -v python3 >/dev/null 2>&1; then
    echo -e "${VERMELHO}   Python 3 não encontrado.${NORMAL}"
    echo "   Vou abrir a página de download. Instale a versão mais recente"
    echo "   e depois dê dois cliques neste arquivo de novo."
    open "https://www.python.org/downloads/macos/"
    pausar_e_sair 1
fi
VERSAO=$(python3 --version 2>&1)
echo -e "${VERDE}   $VERSAO${NORMAL}"

# ── 2. Ambiente isolado ─────────────────────────────────────────────────
echo "[2/5] Preparando ambiente isolado..."
if [ ! -d ".venv" ]; then
    python3 -m venv .venv || {
        echo -e "${VERMELHO}   Falhou ao criar o ambiente.${NORMAL}"; pausar_e_sair 1;
    }
fi
# shellcheck disable=SC1091
source .venv/bin/activate
echo -e "${VERDE}   pronto${NORMAL}"

# ── 3. Dependências ─────────────────────────────────────────────────────
echo "[3/5] Instalando dependências (pode levar alguns minutos)..."
pip install --quiet --upgrade pip
if ! pip install --quiet -r requirements-dev.txt; then
    echo -e "${VERMELHO}   Falhou ao instalar as dependências.${NORMAL}"
    echo "   Rode novamente; se persistir, me mostre a mensagem acima."
    pausar_e_sair 1
fi
echo -e "${VERDE}   pronto${NORMAL}"

# ── 4. Testes ───────────────────────────────────────────────────────────
echo "[4/5] Conferindo o código..."
if ! python -m unittest discover -s tests >/dev/null 2>&1; then
    echo -e "${AMARELO}   Alguns testes falharam — seguindo assim mesmo.${NORMAL}"
    echo "   (rode 'python -m unittest discover -s tests -v' para ver o detalhe)"
else
    echo -e "${VERDE}   todos os testes passaram${NORMAL}"
fi

# ── 5. Aplicativo ───────────────────────────────────────────────────────
echo "[5/5] Gerando o VozQMIX.app..."

# Ícone .icns a partir do PNG, se ainda não existir
if [ ! -f assets/VozQMIX.icns ] && [ -f assets/icon_idle.png ]; then
    rm -rf build/VozQMIX.iconset
    mkdir -p build/VozQMIX.iconset
    for TAMANHO in 16 32 64 128 256 512; do
        sips -z $TAMANHO $TAMANHO assets/icon_idle.png \
            --out "build/VozQMIX.iconset/icon_${TAMANHO}x${TAMANHO}.png" >/dev/null 2>&1
        sips -z $((TAMANHO*2)) $((TAMANHO*2)) assets/icon_idle.png \
            --out "build/VozQMIX.iconset/icon_${TAMANHO}x${TAMANHO}@2x.png" >/dev/null 2>&1
    done
    iconutil -c icns build/VozQMIX.iconset -o assets/VozQMIX.icns 2>/dev/null
fi

rm -rf build dist
if ! python setup.py py2app >/tmp/vozqmix-build.log 2>&1; then
    echo -e "${VERMELHO}   Falhou ao gerar o aplicativo.${NORMAL}"
    echo "   Detalhes em /tmp/vozqmix-build.log (últimas linhas):"
    tail -20 /tmp/vozqmix-build.log
    pausar_e_sair 1
fi

# Assinatura ad-hoc: sem ela o macOS trata cada versão como um app novo
# e apaga as permissões de Acessibilidade/Microfone já concedidas.
codesign --force --deep --sign - dist/VozQMIX.app >/dev/null 2>&1
xattr -dr com.apple.quarantine dist/VozQMIX.app >/dev/null 2>&1

if cp -R dist/VozQMIX.app /Applications/ 2>/dev/null; then
    DESTINO="/Applications/VozQMIX.app"
else
    DESTINO="$(pwd)/dist/VozQMIX.app"
    echo -e "${AMARELO}   Não consegui copiar para /Applications.${NORMAL}"
    echo "   O aplicativo ficou em: $DESTINO"
fi
echo -e "${VERDE}   pronto${NORMAL}"

# ── Fim ─────────────────────────────────────────────────────────────────
echo
echo "============================================================"
echo -e "   ${VERDE}Instalado:${NORMAL} $DESTINO"
echo "============================================================"
echo
echo "AGORA FALTAM DUAS AUTORIZAÇÕES DO MACOS."
echo "Sem elas o app abre e não faz absolutamente nada:"
echo
echo "   1. Abra o VozQMIX (ele aparece na BARRA DE MENUS, no topo"
echo "      da tela, não no Dock)"
echo "   2. Ajustes do Sistema > Privacidade e Segurança >"
echo "      Acessibilidade  -> ligue o VozQMIX"
echo "   3. Na primeira gravação ele pede o Microfone -> permita"
echo
echo "Na primeira abertura ele também vai pedir a chave da API."
echo "Veja o arquivo: 2 - COMO CRIAR A CHAVE DA API.txt"
echo

read -r -p "Abrir o VozQMIX agora? [s/N] " RESPOSTA
case "$RESPOSTA" in
    [sS]*) open "$DESTINO" ;;
esac

pausar_e_sair 0
