"""
VozQMIX (macOS) - Injeção de texto na posição do cursor.

Salva a área de transferência, coloca o texto transcrito, envia ⌘V e devolve
o conteúdo anterior. Usa NSPasteboard e Quartz Event Services via pyobjc.

Pontos que exigem cuidado no macOS:

• O ⌘V só chega nos outros apps se o VozQMIX tiver permissão de
  Acessibilidade. Sem ela, o CGEventPost é engolido silenciosamente — por
  isso o app checa a permissão na inicialização.

• O NSPasteboard guarda vários itens, cada um com vários tipos (texto, RTF,
  HTML, imagem, arquivos). O snapshot preserva todos, para que uma imagem
  copiada não seja destruída por um ditado.

• Enviar ⌘V com o usuário ainda segurando ⌥ ou ⌃ vira outro atalho no app
  de destino, então esperamos os modificadores serem soltos.
"""

import logging
import threading
import time

logger = logging.getLogger(__name__)

# Tempos entre colocar no clipboard, colar e restaurar. Apps pesados
# (Word, Teams) precisam de folga, senão o clipboard volta antes do paste.
PASTE_SETTLE_SECONDS = 0.30
CLIPBOARD_SET_SECONDS = 0.06

# Limites do snapshot — não faz sentido copiar 500 MB de imagem para
# restaurar depois de um ditado.
MAX_ITEM_BYTES = 8 * 1024 * 1024
MAX_SNAPSHOT_BYTES = 24 * 1024 * 1024

# kVK_ANSI_V: o código de tecla física do "V" no layout ANSI.
V_KEYCODE = 9

_paste_lock = threading.Lock()


class TextInjector:
    def __init__(self):
        self._available = True
        try:
            from AppKit import NSPasteboard  # noqa: F401
            from Quartz import CGEventCreateKeyboardEvent  # noqa: F401
        except Exception as e:  # pragma: no cover - só acontece fora do macOS
            self._available = False
            logger.error(f"pyobjc indisponível, colagem desativada: {e}")

    # ── API pública ─────────────────────────────────────────────────────
    def paste(self, text: str) -> bool:
        """Injeta texto na posição atual do cursor. True se conseguiu colar."""
        if not text or not self._available:
            return False
        with _paste_lock:
            return self._paste_via_clipboard(text)

    def copy(self, text: str) -> bool:
        """Só coloca na área de transferência (histórico e guarda de foco)."""
        if not text or not self._available:
            return False
        with _paste_lock:
            return self._set_clipboard(text)

    # ── Implementação ───────────────────────────────────────────────────
    def _paste_via_clipboard(self, text: str) -> bool:
        snapshot = self._snapshot_clipboard()

        if not self._set_clipboard(text):
            logger.error("Falha ao escrever na área de transferência.")
            return False

        self._wait_modifiers_released()
        time.sleep(CLIPBOARD_SET_SECONDS)

        if not self._send_command_v():
            return False

        time.sleep(PASTE_SETTLE_SECONDS)

        if snapshot:
            self._restore_clipboard(snapshot)

        logger.info(f"Texto colado: {len(text)} caracteres.")
        return True

    @staticmethod
    def _send_command_v() -> bool:
        try:
            from Quartz import (
                CGEventCreateKeyboardEvent, CGEventPost, CGEventSetFlags,
                CGEventSourceCreate, kCGEventFlagMaskCommand, kCGHIDEventTap,
                kCGEventSourceStateHIDSystemState,
            )

            source = CGEventSourceCreate(kCGEventSourceStateHIDSystemState)

            key_down = CGEventCreateKeyboardEvent(source, V_KEYCODE, True)
            CGEventSetFlags(key_down, kCGEventFlagMaskCommand)
            CGEventPost(kCGHIDEventTap, key_down)

            key_up = CGEventCreateKeyboardEvent(source, V_KEYCODE, False)
            CGEventSetFlags(key_up, kCGEventFlagMaskCommand)
            CGEventPost(kCGHIDEventTap, key_up)
            return True
        except Exception as e:
            logger.error(f"Falha ao enviar Cmd+V: {e}")
            return False

    @staticmethod
    def _wait_modifiers_released(timeout: float = 1.0):
        """Espera ⌘/⌥/⌃/⇧ serem soltos antes de mandar o ⌘V."""
        try:
            from Quartz import (
                CGEventSourceFlagsState, kCGEventSourceStateCombinedSessionState,
                kCGEventFlagMaskCommand, kCGEventFlagMaskAlternate,
                kCGEventFlagMaskControl, kCGEventFlagMaskShift,
            )
        except Exception:
            return

        mask = (kCGEventFlagMaskCommand | kCGEventFlagMaskAlternate
                | kCGEventFlagMaskControl | kCGEventFlagMaskShift)

        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                flags = CGEventSourceFlagsState(
                    kCGEventSourceStateCombinedSessionState
                )
                if not (flags & mask):
                    return
            except Exception:
                return
            time.sleep(0.03)
        logger.debug("Modificadores ainda pressionados; colando mesmo assim.")

    # ── Área de transferência ───────────────────────────────────────────
    @staticmethod
    def _set_clipboard(text: str) -> bool:
        try:
            from AppKit import NSPasteboard, NSPasteboardTypeString
            pb = NSPasteboard.generalPasteboard()
            pb.clearContents()
            return bool(pb.setString_forType_(text, NSPasteboardTypeString))
        except Exception as e:
            logger.error(f"Erro ao escrever na área de transferência: {e}")
            return False

    @staticmethod
    def _snapshot_clipboard():
        """
        Copia todos os itens e tipos do NSPasteboard para memória própria.
        Retorna uma lista de dicionários {tipo: NSData} ou None.
        """
        try:
            from AppKit import NSPasteboard
            pb = NSPasteboard.generalPasteboard()

            saved = []
            total = 0
            for item in (pb.pasteboardItems() or []):
                entry = {}
                for type_name in (item.types() or []):
                    data = item.dataForType_(type_name)
                    if data is None:
                        continue
                    length = int(data.length())
                    if not length or length > MAX_ITEM_BYTES:
                        continue
                    if total + length > MAX_SNAPSHOT_BYTES:
                        break
                    # Cópia própria: o NSData do item some no clearContents().
                    entry[str(type_name)] = data.copy()
                    total += length
                if entry:
                    saved.append(entry)

            return saved or None
        except Exception as e:
            logger.warning(f"Erro ao copiar a área de transferência: {e}")
            return None

    @staticmethod
    def _restore_clipboard(snapshot) -> bool:
        try:
            from AppKit import NSPasteboard, NSPasteboardItem

            pb = NSPasteboard.generalPasteboard()
            pb.clearContents()

            items = []
            for entry in snapshot:
                item = NSPasteboardItem.alloc().init()
                for type_name, data in entry.items():
                    item.setData_forType_(data, type_name)
                items.append(item)

            if items:
                return bool(pb.writeObjects_(items))
            return True
        except Exception as e:
            logger.warning(f"Erro ao restaurar a área de transferência: {e}")
            return False
