#!/bin/bash
#
# VozQMIX - executa direto do código-fonte, sem gerar o aplicativo.
# Dê DOIS CLIQUES para testar rapidamente.
#
# Diferença para o instalar.command: aqui não existe VozQMIX.app. O programa
# roda dentro do Terminal, e o macOS pede as permissões para o TERMINAL, não
# para o VozQMIX. Serve para validar que tudo funciona antes de empacotar.
#
# Para encerrar: use "Sair" no ícone da barra de menus, ou Ctrl+C aqui.
#

cd "$(dirname "$0")" || exit 1

echo "============================================================"
echo "   VozQMIX - execução direta (modo teste)"
echo "============================================================"
echo

if ! command -v python3 >/dev/null 2>&1; then
    echo "Python 3 não encontrado. Abrindo a página de download..."
    open "https://www.python.org/downloads/macos/"
    read -r -p "Instale o Python e rode este arquivo de novo. ENTER para fechar."
    exit 1
fi

if [ ! -d ".venv" ]; then
    echo "Preparando ambiente isolado (só na primeira vez)..."
    python3 -m venv .venv || exit 1
fi

# shellcheck disable=SC1091
source .venv/bin/activate
pip install --quiet --upgrade pip
pip install --quiet -r requirements.txt || {
    echo "Falhou ao instalar as dependências."
    read -r -p "ENTER para fechar."; exit 1;
}

echo
echo "IMPORTANTE: neste modo, autorize o TERMINAL em"
echo "Ajustes do Sistema > Privacidade e Segurança > Acessibilidade."
echo
echo "O ícone aparece na barra de menus, no topo da tela."
echo "Log em: ~/Library/Logs/VozQMIX/vozqmix.log"
echo

python main.py --debug

read -r -p "O VozQMIX encerrou. ENTER para fechar esta janela."
