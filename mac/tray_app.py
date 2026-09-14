"""
VozQMIX (macOS) - Ícone na barra de menus.

Usa pystray, como na versão Windows, mas com duas diferenças que vêm do
AppKit:

• `run()` PRECISA ser chamado na thread principal — é ele que inicia o
  NSApplication. Por isso, no macOS, é a bandeja que fica com a thread
  principal e o HUD é agendado nela (mainthread.run_on_main), o inverso
  do arranjo do Windows.

• As notificações não usam `icon.notify()`: a API que o pystray chama por
  baixo está descontinuada e não aparece nas versões novas do macOS. Em vez
  disso mandamos pelo osascript, que funciona até rodando pelo código-fonte.
"""

import logging
import os

import pystray
from PIL import Image, ImageDraw

from utils import notify as system_notify, resource_path

logger = logging.getLogger(__name__)

# A barra de menus do macOS trabalha em ~22pt; imagens maiores ficam
# recortadas ou desproporcionais.
MENUBAR_ICON_SIZE = (22, 22)


def _load_icon(name: str) -> Image.Image:
    """Carrega o PNG dos assets já no tamanho da barra de menus."""
    png_path = resource_path(os.path.join("assets", f"{name}.png"))
    if os.path.exists(png_path):
        image = Image.open(png_path).convert('RGBA')
    else:
        colors = {
            "icon_idle": (100, 100, 100),
            "icon_recording": (220, 50, 50),
            "icon_processing": (220, 180, 50),
        }
        color = colors.get(name, (100, 100, 100))
        image = Image.new('RGBA', (64, 64), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        draw.ellipse([2, 2, 62, 62], fill=color)

    return image.resize(MENUBAR_ICON_SIZE, Image.LANCZOS)


def _format_hotkey(hotkey: str) -> str:
    symbols = {"cmd": "⌘", "command": "⌘", "alt": "⌥", "option": "⌥",
               "ctrl": "⌃", "control": "⌃", "shift": "⇧"}
    parts = []
    for part in hotkey.split("+"):
        part = part.strip().lower()
        parts.append(symbols.get(part, part.upper()))
    return "".join(parts) if len(parts) > 1 else parts[0]


class TrayApp:
    def __init__(self, on_settings=None, on_quit=None, on_toggle_autostart=None,
                 hotkey: str = "f9", history_provider=None,
                 on_history_copy=None, on_history_clear=None,
                 pending_provider=None, on_retry_pending=None,
                 on_open_permissions=None):
        self.on_settings = on_settings
        self.on_quit = on_quit
        self.on_toggle_autostart = on_toggle_autostart
        self.history_provider = history_provider or (lambda: [])
        self.on_history_copy = on_history_copy
        self.on_history_clear = on_history_clear
        self.pending_provider = pending_provider or (lambda: 0)
        self.on_retry_pending = on_retry_pending
        self.on_open_permissions = on_open_permissions

        self._icon: pystray.Icon | None = None
        self._state = "idle"
        self._autostart = False
        self._needs_permission = False
        self._hotkey_label = _format_hotkey(hotkey)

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
        yield pystray.MenuItem(f"Atalho: {self._hotkey_label}", None, enabled=False)

        if self._needs_permission:
            yield pystray.Menu.SEPARATOR
            yield pystray.MenuItem(
                "⚠ Falta permissão de Acessibilidade",
                self._open_permissions,
            )

        yield pystray.Menu.SEPARATOR
        yield pystray.MenuItem(
            "Últimas transcrições", pystray.Menu(self._history_items)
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
            "Iniciar com o sistema",
            self._toggle_autostart,
            checked=lambda item: self._autostart,
        )
        yield pystray.Menu.SEPARATOR
        yield pystray.MenuItem("Sair", self._quit)

    # ── Ciclo de vida ───────────────────────────────────────────────────
    def run(self):
        """
        Inicia o ícone. BLOQUEIA a thread — e no macOS precisa ser a thread
        principal, porque é aqui que o NSApplication começa a rodar.
        """
        self._icon = pystray.Icon(
            name="VozQMIX",
            icon=self._icons["idle"],
            title="VozQMIX",
            menu=pystray.Menu(self._menu_items),
        )
        logger.info("Ícone da barra de menus iniciado.")
        self._icon.run()

    def stop(self):
        if self._icon:
            try:
                self._icon.stop()
            except Exception as e:
                logger.warning(f"Falha ao parar o ícone: {e}")

    def refresh(self):
        """Reconstrói o menu (histórico ou pendentes mudaram)."""
        if self._icon:
            try:
                self._icon.update_menu()
            except Exception as e:
                logger.debug(f"Falha ao atualizar menu: {e}")

    # ── Estado visual ───────────────────────────────────────────────────
    def set_state(self, state: str):
        self._state = state
        if self._icon:
            try:
                self._icon.icon = self._icons.get(state, self._icons["idle"])
            except Exception as e:
                logger.debug(f"Falha ao trocar o ícone: {e}")

    def set_autostart(self, enabled: bool):
        self._autostart = enabled
        self.refresh()

    def set_hotkey(self, hotkey: str):
        self._hotkey_label = _format_hotkey(hotkey)
        self.refresh()

    def set_needs_permission(self, needs: bool):
        """Mostra (ou esconde) o aviso de permissão faltando no menu."""
        self._needs_permission = needs
        self.refresh()

    @staticmethod
    def notify(message: str):
        system_notify("VozQMIX", message)

    # ── Callbacks do menu ───────────────────────────────────────────────
    def _show_settings(self, icon=None, item=None):
        if self.on_settings:
            self.on_settings()

    def _toggle_autostart(self, icon=None, item=None):
        if self.on_toggle_autostart:
            self.on_toggle_autostart()

    def _copy_action(self, index: int):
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

    def _open_permissions(self, icon=None, item=None):
        if self.on_open_permissions:
            self.on_open_permissions()

    def _quit(self, icon=None, item=None):
        if icon:
            icon.stop()
        if self.on_quit:
            self.on_quit()
