"""
VozQMIX (macOS) - Janela de Configurações (processo separado).

Por que um processo só para isso: Tkinter e AppKit disputam a thread
principal. O app principal já entrega a thread principal ao NSApplication
(ícone da barra de menus), então não sobra thread para o Tk. Rodando as
Configurações como processo próprio, cada um fica com a sua thread principal
e não há conflito nem travamento.

Comunicação com o app principal:
  • O filho lê e grava o mesmo config.json (e o Keychain).
  • Código de saída 0 = salvou; 1 = cancelou.
  • O pai recarrega a configuração do disco quando vê o código 0.

Rodar direto também funciona:  python settings_app.py
"""

import logging
import sys
import tkinter as tk

from audio_recorder import AudioRecorder
from config import PROVIDER_DEFAULTS, Config
from history import History
from transcriber import Transcriber
from ui_dialogs import SettingsDialog, SetupDialog
from utils import setup_logging

logger = logging.getLogger(__name__)


def _validate_key(key: str, provider: str) -> bool:
    return Transcriber(api_key=key, provider=provider).validate_api_key()


def _bring_to_front(window):
    """
    Janela de processo sem ícone no Dock não vem para a frente sozinha.
    O -topmost momentâneo resolve sem deixar a janela presa sobre as outras.
    """
    try:
        window.lift()
        window.attributes('-topmost', True)
        window.after(400, lambda: window.attributes('-topmost', False))
        window.focus_force()
    except Exception as e:
        logger.debug(f"Falha ao trazer a janela para a frente: {e}")


def _become_regular_app():
    """
    Promove este processo a aplicativo comum.

    O app principal roda como agente (LSUIElement), sem ícone no Dock — e um
    agente NÃO consegue receber foco de teclado. Como a janela de
    Configurações é o MESMO binário, ela nasceria impossível de digitar.
    Trocar a política de ativação antes de o Tk subir resolve: a janela ganha
    Dock e teclado enquanto está aberta, e some junto com o processo.
    """
    try:
        from AppKit import NSApplication, NSApplicationActivationPolicyRegular
        NSApplication.sharedApplication().setActivationPolicy_(
            NSApplicationActivationPolicyRegular
        )
    except Exception as e:
        logger.debug(f"Não foi possível trocar a política de ativação: {e}")


def run_settings(setup: bool = False) -> int:
    """Abre o diálogo apropriado. Retorna 0 se salvou, 1 se cancelou."""
    setup_logging(suffix="-settings")

    _become_regular_app()

    config = Config.load()
    root = tk.Tk()
    root.withdraw()

    try:
        if setup or not config.api_key:
            return _run_setup(root, config)
        return _run_settings(root, config)
    finally:
        try:
            root.destroy()
        except Exception:
            pass


def _run_setup(root, config: Config) -> int:
    dialog = SetupDialog(
        master=root,
        validate_key_fn=_validate_key,
        initial_provider=config.provider,
    )

    # O diálogo é criado dentro de show(); trazemos para a frente logo depois.
    root.after(150, lambda: _bring_to_front(getattr(dialog, 'root', root)))
    result = dialog.show()

    if not result:
        logger.info("Setup inicial cancelado.")
        return 1

    key, provider = result
    config.api_key = key
    config.provider = provider
    config.model = PROVIDER_DEFAULTS[provider]["model"]
    config.save()
    logger.info("Setup inicial concluído.")
    return 0


def _run_settings(root, config: Config) -> int:
    try:
        devices = AudioRecorder.list_devices()
    except Exception as e:
        logger.warning(f"Não consegui listar microfones: {e}")
        devices = []

    saved = {"ok": False}

    def on_save(_config):
        saved["ok"] = True

    def clear_history():
        # O app principal recarrega o histórico do disco quando esta janela
        # fecha com sucesso, então basta apagar o arquivo aqui.
        History(max_items=config.history_size).clear()

    dialog = SettingsDialog(
        master=root,
        config=config,
        audio_devices=devices,
        on_save=on_save,
        validate_key_fn=_validate_key,
        on_clear_history=clear_history,
        # O reenvio de pendentes é acionado pelo menu da barra: quem tem a
        # fila em memória é o processo principal, não este.
        pending_count=0,
        on_retry_pending=None,
    )

    root.after(150, lambda: _bring_to_front(getattr(dialog, 'root', root)))
    dialog.show()

    return 0 if saved["ok"] else 1


if __name__ == "__main__":
    sys.exit(run_settings(setup="--setup" in sys.argv))
