"""
VozQMIX (macOS) - Execução na thread principal.

O AppKit exige que qualquer coisa de interface aconteça na thread principal.
Como hotkeys, transcrição e reenvio rodam em threads próprias, tudo o que
toca no HUD passa por aqui.

É o equivalente da UiBridge da versão Windows, só que em vez de uma fila
própria usamos o AppHelper do pyobjc, que já enfileira no run loop do
NSApplication — o mesmo run loop que o ícone da barra de menus usa.
"""

import logging

logger = logging.getLogger(__name__)


def run_on_main(fn, *args, **kwargs):
    """Agenda `fn` para rodar na thread principal. Seguro de qualquer thread."""
    if fn is None:
        return

    def wrapper():
        try:
            fn(*args, **kwargs)
        except Exception as e:
            logger.exception(f"Erro em tarefa de interface: {e}")

    try:
        from PyObjCTools import AppHelper
        AppHelper.callAfter(wrapper)
    except Exception as e:
        # Sem run loop (testes, execução parcial): executa na hora.
        logger.debug(f"AppHelper indisponível, execução direta: {e}")
        wrapper()


def run_later(delay: float, fn, *args, **kwargs):
    """Mesma ideia, com atraso em segundos (usado pelas animações do HUD)."""
    if fn is None:
        return

    def wrapper():
        try:
            fn(*args, **kwargs)
        except Exception as e:
            logger.exception(f"Erro em tarefa atrasada de interface: {e}")

    try:
        from PyObjCTools import AppHelper
        AppHelper.callLater(delay, wrapper)
    except Exception as e:
        logger.debug(f"AppHelper indisponível, tarefa atrasada ignorada: {e}")
