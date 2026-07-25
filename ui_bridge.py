"""
VozQMIX - Ponte entre threads e a interface.

Tkinter só pode ser tocado pela thread que criou o interpretador. Como as
hotkeys, o tray e a transcrição rodam em threads próprias, qualquer chamada
de UI vinda delas passa por aqui: a função é enfileirada e executada na
thread principal no próximo tick.

Antes, o diálogo de configurações era criado direto na thread do tray —
funcionava por sorte e travava sem explicação de vez em quando.
"""

import queue
import logging

logger = logging.getLogger(__name__)


class UiBridge:
    def __init__(self, root, interval_ms: int = 40):
        self._root = root
        self._queue: queue.Queue = queue.Queue()
        self._interval = interval_ms
        self._running = False

    def start(self):
        """Começa a drenar a fila na thread principal."""
        self._running = True
        self._poll()

    def stop(self):
        self._running = False

    def post(self, fn, *args, **kwargs):
        """Agenda `fn(*args, **kwargs)` para rodar na thread da interface."""
        if fn is None:
            return
        self._queue.put((fn, args, kwargs))

    def _poll(self):
        if not self._running:
            return

        # Reagenda ANTES de drenar: uma tarefa pode abrir um diálogo modal
        # (wait_window entra num laço de eventos aninhado e só retorna quando
        # a janela fecha). Se o reagendamento ficasse no fim, a fila congelaria
        # enquanto as Configurações estivessem abertas — e o HUD junto.
        try:
            self._root.after(self._interval, self._poll)
        except Exception:
            # Root destruído: nada mais a fazer.
            self._running = False
            return

        while True:
            try:
                fn, args, kwargs = self._queue.get_nowait()
            except queue.Empty:
                break
            try:
                fn(*args, **kwargs)
            except Exception as e:
                logger.exception(f"Erro em tarefa de interface: {e}")
