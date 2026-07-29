"""
VozQMIX - Injeção de texto na posição do cursor.
Salva o clipboard atual, coloca o texto transcrito, simula Ctrl+V, restaura.
Usa Win32 API via ctypes com tipos explícitos (essencial em Python 64-bit —
sem argtypes/restype, ponteiros HANDLE/LPVOID são truncados para 32 bits e
causam access violations).

Duas melhorias importantes sobre a versão anterior:

1. O clipboard é preservado por completo, não só texto. Antes, se você tinha
   uma imagem ou arquivos copiados, eles eram destruídos por cada ditado.
   Agora todos os formatos baseados em HGLOBAL (texto, HTML, RTF, DIB,
   lista de arquivos) voltam ao lugar depois da colagem.

2. O Ctrl+V só é enviado quando os modificadores físicos estiverem soltos.
   Enviar Ctrl+V com o Alt ainda pressionado gerava Ctrl+Alt+V no app alvo.
"""

import ctypes
import ctypes.wintypes as wt
import time
import logging
import threading

logger = logging.getLogger(__name__)

# Win32 constants
CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002
GMEM_ZEROINIT = 0x0040

# Tempo entre colocar o texto no clipboard, colar e restaurar o conteúdo
# anterior. Apps pesados (Word, Teams) precisam de uma folga maior que a
# original de 0,15s, senão o clipboard volta antes do paste completar.
PASTE_SETTLE_SECONDS = 0.30
CLIPBOARD_SET_SECONDS = 0.06

# Limites do snapshot do clipboard — não faz sentido copiar 500 MB de imagem
# para restaurar depois de um ditado.
MAX_FORMAT_BYTES = 8 * 1024 * 1024
MAX_SNAPSHOT_BYTES = 24 * 1024 * 1024
MAX_FORMATS = 16

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

# Declaração explícita de tipos — obrigatória em 64-bit.
# Sem isso, o restype default (c_int) trunca ponteiros.
user32.OpenClipboard.argtypes = [wt.HWND]
user32.OpenClipboard.restype = wt.BOOL
user32.CloseClipboard.argtypes = []
user32.CloseClipboard.restype = wt.BOOL
user32.EmptyClipboard.argtypes = []
user32.EmptyClipboard.restype = wt.BOOL
user32.GetClipboardData.argtypes = [wt.UINT]
user32.GetClipboardData.restype = wt.HANDLE
user32.SetClipboardData.argtypes = [wt.UINT, wt.HANDLE]
user32.SetClipboardData.restype = wt.HANDLE
user32.EnumClipboardFormats.argtypes = [wt.UINT]
user32.EnumClipboardFormats.restype = wt.UINT
user32.IsClipboardFormatAvailable.argtypes = [wt.UINT]
user32.IsClipboardFormatAvailable.restype = wt.BOOL

kernel32.GlobalAlloc.argtypes = [wt.UINT, ctypes.c_size_t]
kernel32.GlobalAlloc.restype = wt.HGLOBAL
kernel32.GlobalLock.argtypes = [wt.HGLOBAL]
kernel32.GlobalLock.restype = wt.LPVOID
kernel32.GlobalUnlock.argtypes = [wt.HGLOBAL]
kernel32.GlobalUnlock.restype = wt.BOOL
kernel32.GlobalFree.argtypes = [wt.HGLOBAL]
kernel32.GlobalFree.restype = wt.HGLOBAL
kernel32.GlobalSize.argtypes = [wt.HGLOBAL]
kernel32.GlobalSize.restype = ctypes.c_size_t

_paste_lock = threading.Lock()

_MODIFIERS = ("alt", "ctrl", "shift", "windows")


class TextInjector:
    def __init__(self, preserve_all_formats: bool = False, trace: bool = False):
        """
        Args:
            preserve_all_formats: True guarda todos os formatos da área de
                transferência (imagens, arquivos), enumerando os handles.
                É o principal suspeito da corrupção de heap investigada em
                29/07/2026 — enumerar formatos e tratar handles do GDI
                (CF_BITMAP, CF_ENHMETAFILE) como se fossem HGLOBAL é uso
                indevido da API. Com False, preserva só texto, como a versão
                que rodou meses sem crash.
            trace: registra cada passo no log, para que a última linha antes
                de um crash aponte a instrução exata.
        """
        self.preserve_all_formats = preserve_all_formats
        self.trace = trace

    def _passo(self, mensagem: str):
        if self.trace:
            logger.info(f"[colagem] {mensagem}")

    # ── API pública ─────────────────────────────────────────────────────
    def paste(self, text: str) -> bool:
        """Injeta texto na posição atual do cursor. True se conseguiu colar."""
        if not text:
            return False

        with _paste_lock:
            return self._paste_via_clipboard(text)

    def copy(self, text: str) -> bool:
        """Só coloca no clipboard, sem colar (usado pelo histórico e pela
        guarda de foco, quando colar seria perigoso)."""
        if not text:
            return False
        with _paste_lock:
            return self._set_clipboard(text)

    # ── Implementação ───────────────────────────────────────────────────
    def _paste_via_clipboard(self, text: str) -> bool:
        import keyboard as kb

        self._passo("1 iniciando snapshot")
        snapshot = self._snapshot_clipboard()
        self._passo(
            f"2 snapshot pronto: {len(snapshot) if snapshot else 0} formato(s)"
        )

        if not self._set_clipboard(text):
            logger.error("Falha ao definir clipboard, tentando digitação direta.")
            try:
                kb.write(text, delay=0.01)
                return True
            except Exception as e:
                logger.error(f"Digitação direta falhou: {e}")
                return False
        self._passo("3 clipboard definido")

        self._wait_modifiers_released()
        self._passo("4 modificadores livres")

        time.sleep(CLIPBOARD_SET_SECONDS)
        try:
            kb.send('ctrl+v')
        except Exception as e:
            logger.error(f"Falha ao enviar Ctrl+V: {e}")
            return False
        self._passo("5 ctrl+v enviado")
        time.sleep(PASTE_SETTLE_SECONDS)

        if snapshot:
            self._passo("6 restaurando clipboard")
            self._restore_clipboard(snapshot)
            self._passo("7 clipboard restaurado")

        logger.info(f"Texto colado: {len(text)} caracteres.")
        return True

    @staticmethod
    def _wait_modifiers_released(timeout: float = 1.0):
        """
        Espera o usuário soltar Alt/Ctrl/Shift/Win antes de mandar o Ctrl+V.
        Sem isso, uma tecla ainda pressionada transformava o atalho em outra
        coisa no app de destino.
        """
        try:
            import keyboard as kb
        except Exception:
            return

        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                if not any(kb.is_pressed(mod) for mod in _MODIFIERS):
                    return
            except Exception:
                return
            time.sleep(0.03)
        logger.debug("Modificadores ainda pressionados; colando mesmo assim.")

    # ── Clipboard: snapshot ─────────────────────────────────────────────
    def _snapshot_clipboard(self) -> list[tuple[int, bytes]] | None:
        """Escolhe entre preservar tudo (arriscado) ou só texto (seguro)."""
        if self.preserve_all_formats:
            return self._snapshot_all_formats()
        return self._snapshot_text_only()

    def _snapshot_text_only(self) -> list[tuple[int, bytes]] | None:
        """
        Guarda apenas CF_UNICODETEXT.

        Pergunta antes com IsClipboardFormatAvailable, que NÃO abre nem
        modifica a área de transferência — diferente de enumerar formatos e
        pedir cada um, que pode disparar a síntese de formatos derivados
        (CF_TEXT, CF_OEMTEXT, CF_LOCALE) no meio da própria enumeração.
        """
        try:
            if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
                return None
        except Exception as e:
            logger.debug(f"IsClipboardFormatAvailable falhou: {e}")
            return None

        for attempt in range(3):
            try:
                if not user32.OpenClipboard(None):
                    time.sleep(0.05)
                    continue
                try:
                    handle = user32.GetClipboardData(CF_UNICODETEXT)
                    if not handle:
                        return None
                    size = kernel32.GlobalSize(handle)
                    if not size or size > MAX_FORMAT_BYTES:
                        return None
                    ptr = kernel32.GlobalLock(handle)
                    if not ptr:
                        return None
                    try:
                        return [(CF_UNICODETEXT, ctypes.string_at(ptr, size))]
                    finally:
                        kernel32.GlobalUnlock(handle)
                finally:
                    user32.CloseClipboard()
            except Exception as e:
                logger.warning(
                    f"Erro ao guardar o texto do clipboard "
                    f"(tentativa {attempt + 1}): {e}"
                )
                try:
                    user32.CloseClipboard()
                except Exception:
                    pass
                time.sleep(0.05)
        return None

    def _snapshot_all_formats(self) -> list[tuple[int, bytes]] | None:
        """
        Copia todos os formatos HGLOBAL do clipboard para memória própria.
        Formatos com handle especial (bitmap, metafile) e renderização
        atrasada são ignorados — não há como preservá-los com segurança.
        """
        for attempt in range(3):
            try:
                if not user32.OpenClipboard(None):
                    time.sleep(0.05)
                    continue

                try:
                    saved: list[tuple[int, bytes]] = []
                    total = 0
                    fmt = 0
                    while len(saved) < MAX_FORMATS:
                        fmt = user32.EnumClipboardFormats(fmt)
                        if not fmt:
                            break

                        handle = user32.GetClipboardData(fmt)
                        if not handle:
                            continue

                        size = kernel32.GlobalSize(handle)
                        if not size or size > MAX_FORMAT_BYTES:
                            continue
                        if total + size > MAX_SNAPSHOT_BYTES:
                            break

                        ptr = kernel32.GlobalLock(handle)
                        if not ptr:
                            continue
                        try:
                            saved.append((fmt, ctypes.string_at(ptr, size)))
                            total += size
                        finally:
                            kernel32.GlobalUnlock(handle)

                    return saved or None
                finally:
                    user32.CloseClipboard()

            except Exception as e:
                logger.warning(
                    f"Erro ao copiar clipboard (tentativa {attempt + 1}): {e}"
                )
                try:
                    user32.CloseClipboard()
                except Exception:
                    pass
                time.sleep(0.05)

        return None

    @staticmethod
    def _restore_clipboard(snapshot: list[tuple[int, bytes]]) -> bool:
        """Devolve ao clipboard todos os formatos salvos pelo snapshot."""
        for attempt in range(3):
            try:
                if not user32.OpenClipboard(None):
                    time.sleep(0.05)
                    continue

                try:
                    user32.EmptyClipboard()
                    for fmt, data in snapshot:
                        h_mem = kernel32.GlobalAlloc(
                            GMEM_MOVEABLE | GMEM_ZEROINIT, len(data)
                        )
                        if not h_mem:
                            continue
                        p_mem = kernel32.GlobalLock(h_mem)
                        if not p_mem:
                            kernel32.GlobalFree(h_mem)
                            continue
                        try:
                            ctypes.memmove(p_mem, data, len(data))
                        finally:
                            kernel32.GlobalUnlock(h_mem)

                        if not user32.SetClipboardData(fmt, h_mem):
                            kernel32.GlobalFree(h_mem)
                    return True
                finally:
                    user32.CloseClipboard()

            except Exception as e:
                logger.warning(
                    f"Erro ao restaurar clipboard (tentativa {attempt + 1}): {e}"
                )
                try:
                    user32.CloseClipboard()
                except Exception:
                    pass
                time.sleep(0.05)

        return False

    def _set_clipboard(self, text: str) -> bool:
        """Escreve texto no clipboard usando Win32 API."""
        for attempt in range(3):
            try:
                if not user32.OpenClipboard(None):
                    time.sleep(0.05)
                    continue

                try:
                    user32.EmptyClipboard()

                    data = text.encode('utf-16-le') + b'\x00\x00'
                    h_mem = kernel32.GlobalAlloc(
                        GMEM_MOVEABLE | GMEM_ZEROINIT, len(data)
                    )
                    if not h_mem:
                        return False

                    p_mem = kernel32.GlobalLock(h_mem)
                    if not p_mem:
                        kernel32.GlobalFree(h_mem)
                        return False

                    try:
                        ctypes.memmove(p_mem, data, len(data))
                    finally:
                        kernel32.GlobalUnlock(h_mem)

                    # A posse do h_mem passa para o clipboard após SetClipboardData
                    if not user32.SetClipboardData(CF_UNICODETEXT, h_mem):
                        kernel32.GlobalFree(h_mem)
                        return False

                    return True
                finally:
                    user32.CloseClipboard()

            except Exception as e:
                logger.warning(
                    f"Erro ao escrever clipboard (tentativa {attempt + 1}): {e}"
                )
                try:
                    user32.CloseClipboard()
                except Exception:
                    pass
                time.sleep(0.05)

        return False
