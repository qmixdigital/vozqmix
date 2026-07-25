"""
VozQMIX - Gerenciamento de hotkey global.
Detecta hold-to-talk ou toggle usando hooks de baixo nível do Windows.
Usa a biblioteca keyboard com rastreamento manual de estado das teclas.

Quando a hotkey é uma tecla única (F9, F10, scroll lock, right alt, etc) e
suppress_hotkey está ativo, a tecla é consumida pelo hook e NÃO chega em
outros aplicativos — evitando que F9 dispare "Leitura em Voz Alta" no Edge,
modo leitura no Firefox, etc.
"""

import keyboard
import threading
import time
import logging

logger = logging.getLogger(__name__)

# Mapeamento de nomes de teclas para nomes normalizados
_KEY_ALIASES = {
    "left ctrl": "ctrl", "right ctrl": "ctrl",
    "left shift": "shift", "right shift": "shift",
    "left alt": "alt", "right alt": "alt", "alt gr": "alt",
    "left windows": "windows", "right windows": "windows",
}

# Teclas que PODEM ser suprimidas em modo single-key sem afetar digitação normal.
# NUNCA incluir "right alt": em teclados ABNT brasileiros é AltGr, usado
# para digitar @, /, ~, €, etc. Suprimir essa tecla quebra o teclado.
_SUPPRESSIBLE_KEYS = {
    "f1", "f2", "f3", "f4", "f5", "f6", "f7", "f8",
    "f9", "f10", "f11", "f12",
    "scroll lock", "pause", "print screen",
    "right shift",
    "caps lock", "insert",
}


def _normalize_key(name: str) -> str:
    """Normaliza nome da tecla (ex: 'left ctrl' -> 'ctrl')."""
    name = name.lower().strip()
    return _KEY_ALIASES.get(name, name)


class HotkeyManager:
    def __init__(self, hotkey: str = "right alt", mode: str = "hold",
                 on_start=None, on_stop=None, suppress: bool = True):
        """
        Args:
            hotkey: Combinação de teclas (ex: "ctrl+shift", "f9", "right alt")
            mode: "hold" (segurar para gravar) ou "toggle" (pressionar para alternar)
            on_start: Callback chamado quando gravação deve iniciar
            on_stop: Callback chamado quando gravação deve parar
            suppress: Se True e a hotkey for single-key, bloqueia a tecla de
                      chegar em outros apps (evita F9 ativar leitura no Edge)
        """
        self.hotkey = hotkey
        self.mode = mode
        self.on_start = on_start
        self.on_stop = on_stop
        self.suppress = suppress
        self._is_recording = False
        self._lock = threading.Lock()
        self._active = False
        self._last_start_time = 0
        self._processing = False
        self._pressed_keys = set()
        self._hook_handles: list = []

    def start(self):
        """Ativa a escuta de hotkeys."""
        self._active = True
        self._pressed_keys.clear()
        self._hook_handles = []

        if self._is_single_key() and self.suppress and self._can_suppress():
            self._setup_single_key_suppressed()
        elif self.mode == "hold":
            self._setup_hold_mode()
        else:
            self._setup_toggle_mode()

        self._start_watchdog()

        logger.info(
            f"HotkeyManager ativo: '{self.hotkey}' "
            f"(modo: {self.mode}, suppress: {self._is_suppressing()})"
        )

    def stop(self):
        """Desativa a escuta de hotkeys."""
        self._active = False
        self._pressed_keys.clear()

        # Remove apenas os hooks desta instância. unhook_all() derrubava
        # qualquer outro hook do processo junto — inclusive os que a própria
        # biblioteca usa para enviar Ctrl+V na hora de colar.
        for handle in self._hook_handles:
            try:
                keyboard.unhook(handle)
            except Exception as e:
                logger.debug(f"Falha ao remover hook individual: {e}")
        self._hook_handles = []
        logger.info("HotkeyManager desativado.")

    def set_processing(self, processing: bool):
        """Bloqueia/desbloqueia novas gravações durante processamento."""
        self._processing = processing

    def _is_single_key(self) -> bool:
        return "+" not in self.hotkey

    def _can_suppress(self) -> bool:
        return self.hotkey.strip().lower() in _SUPPRESSIBLE_KEYS

    def _is_suppressing(self) -> bool:
        return (
            self._is_single_key() and self.suppress and self._can_suppress()
        )

    def _setup_single_key_suppressed(self):
        """
        Usa hook por tecla com suppress=True — impede que a tecla chegue em
        outros apps (navegador, editor, etc). Só funciona com uma tecla.
        """
        key = self.hotkey.strip().lower()
        logger.info(f"Hook exclusivo com supressão ativo em '{key}'.")

        def on_key_event(event):
            if not self._active or self._processing:
                return

            with self._lock:
                if event.event_type == keyboard.KEY_DOWN:
                    if self.mode == "hold":
                        if not self._is_recording:
                            self._is_recording = True
                            self._last_start_time = time.time()
                            if self.on_start:
                                threading.Thread(
                                    target=self.on_start, daemon=True
                                ).start()
                    else:  # toggle
                        # evita repeat firing enquanto segura
                        if event.scan_code in self._pressed_keys:
                            return
                        self._pressed_keys.add(event.scan_code)
                        if self._is_recording:
                            self._is_recording = False
                            if self.on_stop:
                                threading.Thread(
                                    target=self.on_stop, daemon=True
                                ).start()
                        else:
                            self._is_recording = True
                            self._last_start_time = time.time()
                            if self.on_start:
                                threading.Thread(
                                    target=self.on_start, daemon=True
                                ).start()

                elif event.event_type == keyboard.KEY_UP:
                    if self.mode == "hold":
                        if self._is_recording:
                            self._is_recording = False
                            if self.on_stop:
                                threading.Thread(
                                    target=self.on_stop, daemon=True
                                ).start()
                    else:
                        self._pressed_keys.discard(event.scan_code)

        handle = keyboard.hook_key(key, on_key_event, suppress=True)
        self._hook_handles.append(handle)

    # ── Watchdog ────────────────────────────────────────────────────────
    def _start_watchdog(self):
        """
        Rede de segurança contra estado dessincronizado: se o Windows engolir
        o KEY_UP (Alt+Tab, UAC, bloqueio de tela), o app ficava gravando para
        sempre achando que a tecla continuava pressionada. A cada 1,5s
        conferimos o estado físico do teclado e encerramos se necessário.
        """
        def loop():
            while self._active:
                time.sleep(1.5)
                try:
                    self._check_stuck()
                except Exception as e:
                    logger.debug(f"Watchdog falhou: {e}")

        threading.Thread(target=loop, daemon=True, name="hotkey-watchdog").start()

    def _check_stuck(self):
        # Em modo toggle é normal gravar sem tecla pressionada.
        if self.mode != "hold" or not self._is_recording or self._processing:
            return
        if time.time() - self._last_start_time < 1.5:
            return

        keys = [k.strip().lower() for k in self.hotkey.split("+")]
        try:
            still_held = any(keyboard.is_pressed(k) for k in keys)
        except Exception:
            return  # nome de tecla exótico: não arrisca parar por engano

        if still_held:
            return

        with self._lock:
            if not self._is_recording:
                return
            self._is_recording = False
            self._pressed_keys.clear()

        logger.warning(
            "Watchdog: gravação presa sem tecla pressionada — encerrando."
        )
        if self.on_stop:
            threading.Thread(target=self.on_stop, daemon=True).start()

    def _setup_hold_mode(self):
        """Configura modo hold-to-talk rastreando estado das teclas manualmente."""
        required_keys = set(
            k.strip().lower() for k in self.hotkey.split("+")
        )
        logger.info(f"Hold mode: teclas requeridas = {required_keys}")

        def on_key_event(event):
            if not self._active or self._processing:
                return

            key_name = _normalize_key(event.name)

            with self._lock:
                if event.event_type == keyboard.KEY_DOWN:
                    self._pressed_keys.add(key_name)

                    if required_keys.issubset(self._pressed_keys):
                        if not self._is_recording:
                            self._is_recording = True
                            self._last_start_time = time.time()
                            logger.debug(f"Hotkey ativada: {self._pressed_keys}")
                            if self.on_start:
                                threading.Thread(
                                    target=self.on_start, daemon=True
                                ).start()

                elif event.event_type == keyboard.KEY_UP:
                    self._pressed_keys.discard(key_name)

                    if self._is_recording:
                        if not required_keys.issubset(self._pressed_keys):
                            self._is_recording = False
                            logger.debug(f"Hotkey desativada: tecla solta = {key_name}")
                            if self.on_stop:
                                threading.Thread(
                                    target=self.on_stop, daemon=True
                                ).start()

        self._hook_handles.append(keyboard.hook(on_key_event))

    def _setup_toggle_mode(self):
        """Configura modo toggle (pressionar para alternar gravação)."""
        required_keys = set(
            k.strip().lower() for k in self.hotkey.split("+")
        )

        def on_key_event(event):
            if not self._active or self._processing:
                return

            key_name = _normalize_key(event.name)

            with self._lock:
                if event.event_type == keyboard.KEY_DOWN:
                    if key_name in self._pressed_keys:
                        return
                    self._pressed_keys.add(key_name)

                    if required_keys.issubset(self._pressed_keys):
                        if self._is_recording:
                            self._is_recording = False
                            if self.on_stop:
                                threading.Thread(
                                    target=self.on_stop, daemon=True
                                ).start()
                        else:
                            self._is_recording = True
                            self._last_start_time = time.time()
                            if self.on_start:
                                threading.Thread(
                                    target=self.on_start, daemon=True
                                ).start()

                elif event.event_type == keyboard.KEY_UP:
                    self._pressed_keys.discard(key_name)

        self._hook_handles.append(keyboard.hook(on_key_event))

    def update_hotkey(self, hotkey: str, mode: str, suppress: bool | None = None):
        """Atualiza a hotkey e o modo em tempo de execução."""
        self.stop()
        self.hotkey = hotkey
        self.mode = mode
        if suppress is not None:
            self.suppress = suppress
        self.start()
