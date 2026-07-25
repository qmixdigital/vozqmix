"""
VozQMIX - Ícone na bandeja do sistema (system tray).
Usa a logo QMIX com indicadores de estado coloridos.

O menu é dinâmico (pystray aceita um callable no lugar da lista de itens):
mostra as últimas transcrições para recopiar e a fila de áudios pendentes
quando existe algo esperando reenvio.

Roda em uma thread própria — a thread principal fica com o Tkinter, que é
o único jeito seguro de abrir janelas no Windows.
"""

import os
import pystray
from PIL import Image, ImageDraw
import logging

from utils import resource_path

logger = logging.getLogger(__name__)


def _load_icon(name: str) -> Image.Image:
    """Carrega ícone PNG dos assets. Fallback para ícone gerado se não encontrar."""
    png_path = resource_path(os.path.join("assets", f"{name}.png"))
    if os.path.exists(png_path):
        return Image.open(png_path).convert('RGBA')

    # Fallback: ícone simples gerado em memória
    colors = {
        "icon_idle": (100, 100, 100),
        "icon_recording": (220, 50, 50),
        "icon_processing": (220, 180, 50),
    }
    color = colors.get(name, (100, 100, 100))
    img = Image.new('RGBA', (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse([2, 2, 62, 62], fill=color)
    return img


def _format_hotkey(hotkey: str) -> str:
    return " + ".join(part.strip().upper() for part in hotkey.split("+"))


class TrayApp:
    def __init__(self, on_settings=None, on_quit=None, on_toggle_autostart=None,
                 hotkey: str = "ctrl+alt", history_provider=None,
                 on_history_copy=None, on_history_clear=None,
                 pending_provider=None, on_retry_pending=None):
        self.on_settings = on_settings
        self.on_quit = on_quit
        self.on_toggle_autostart = on_toggle_autostart
        self.history_provider = history_provider or (lambda: [])
        self.on_history_copy = on_history_copy
        self.on_history_clear = on_history_clear
        self.pending_provider = pending_provider or (lambda: 0)
        self.on_retry_pending = on_retry_pending

        self._icon: pystray.Icon | None = None
        self._state = "idle"
        self._autostart = False
        self._hotkey_label = _format_hotkey(hotkey)

        # Carrega os ícones QMIX dos arquivos PNG
        self._icons = {
            "idle": _load_icon("icon_idle"),
            "recording": _load_icon("icon_recording"),
            "processing": _load_icon("icon_processing"),
        }

    # ── Menu dinâmico ───────────────────────────────────────────────────
    def _history_items(self):
        entries = self.history_provider()
        if not entries:
            yield pystray.MenuItem("(vazio)", None, enabled=False)
            return

        for index, entry in enumerate(entries):
            # pystray só aceita ações com no máximo 2 argumentos (icon, item),
            # então o índice vem por closure e não por argumento default.
            yield pystray.MenuItem(entry.preview(), self._copy_action(index))
        yield pystray.Menu.SEPARATOR
        yield pystray.MenuItem("Limpar histórico", self._clear_history)

    def _menu_items(self):
        yield pystray.MenuItem("VozQMIX - Transcritor de Voz", None, enabled=False)
        yield pystray.MenuItem(
            f"Atalho: {self._hotkey_label}", None, enabled=False
        )
        yield pystray.Menu.SEPARATOR

        yield pystray.MenuItem(
            "Últimas transcrições",
            pystray.Menu(self._history_items),
        )

        pending = self.pending_provider()
        if pending:
            plural = "s" if pending > 1 else ""
            yield pystray.MenuItem(
                f"Reenviar {pending} áudio{plural} pendente{plural}",
                self._retry_pending,
            )

        yield pystray.Menu.SEPARATOR
        yield pystray.MenuItem("Configurações...", self._show_settings)
        yield pystray.MenuItem(
            "Iniciar com Windows",
            self._toggle_autostart,
            checked=lambda item: self._autostart,
        )
        yield pystray.Menu.SEPARATOR
        yield pystray.MenuItem("Sair", self._quit)

    # ── Ciclo de vida ───────────────────────────────────────────────────
    def run(self):
        """Inicia o ícone na bandeja. Bloqueia a thread chamadora."""
        self._icon = pystray.Icon(
            name="VozQMIX",
            icon=self._icons["idle"],
            title=f"VozQMIX - Pronto ({self._hotkey_label} para gravar)",
            menu=pystray.Menu(self._menu_items),
        )
        logger.info("Ícone na bandeja iniciado.")
        self._icon.run()

    def stop(self):
        """Para o ícone na bandeja."""
        if self._icon:
            try:
                self._icon.stop()
            except Exception as e:
                logger.warning(f"Falha ao parar o ícone da bandeja: {e}")

    def refresh(self):
        """Reconstrói o menu (histórico ou pendentes mudaram)."""
        if self._icon:
            try:
                self._icon.update_menu()
            except Exception as e:
                logger.debug(f"Falha ao atualizar menu: {e}")

    # ── Estado visual ───────────────────────────────────────────────────
    def set_state(self, state: str):
        """Atualiza ícone e tooltip conforme estado: idle, recording, processing."""
        self._state = state
        if self._icon:
            self._icon.icon = self._icons.get(state, self._icons["idle"])
            tooltips = {
                "idle": f"VozQMIX - Pronto ({self._hotkey_label} para gravar)",
                "recording": "VozQMIX - Gravando...",
                "processing": "VozQMIX - Transcrevendo...",
            }
            self._icon.title = tooltips.get(state, "VozQMIX")

    def set_autostart(self, enabled: bool):
        """Atualiza estado visual do checkbox de autostart."""
        self._autostart = enabled
        self.refresh()

    def set_hotkey(self, hotkey: str):
        self._hotkey_label = _format_hotkey(hotkey)
        self.set_state(self._state)
        self.refresh()

    def notify(self, message: str):
        """Mostra notificação toast do Windows."""
        if self._icon:
            try:
                self._icon.notify(message, "VozQMIX")
            except Exception as e:
                logger.warning(f"Falha ao mostrar notificação: {e}")

    # ── Callbacks do menu ───────────────────────────────────────────────
    def _show_settings(self, icon=None, item=None):
        if self.on_settings:
            self.on_settings()

    def _toggle_autostart(self, icon=None, item=None):
        if self.on_toggle_autostart:
            self.on_toggle_autostart()

    def _copy_action(self, index: int):
        """Fabrica um handler (icon, item) que recopia a entrada `index`."""
        def handler(icon=None, item=None):
            self._copy_history(index)
        return handler

    def _copy_history(self, index: int):
        if self.on_history_copy:
            self.on_history_copy(index)

    def _clear_history(self, icon=None, item=None):
        if self.on_history_clear:
            self.on_history_clear()
        self.refresh()

    def _retry_pending(self, icon=None, item=None):
        if self.on_retry_pending:
            self.on_retry_pending()

    def _quit(self, icon=None, item=None):
        if icon:
            icon.stop()
        if self.on_quit:
            self.on_quit()
