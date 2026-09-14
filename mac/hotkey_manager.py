"""
VozQMIX (macOS) - Hotkey global.

Usa pynput, que no macOS monta um CGEventTap. Três pontos importantes:

• Supressão seletiva: `suppress=True` do pynput bloquearia o teclado
  INTEIRO. Para segurar só a tecla do atalho (o equivalente ao que a versão
  Windows faz com F9), usamos `darwin_intercept`: um callback que recebe
  cada evento e, ao devolver None, engole aquele evento específico.

• Permissão: sem "Acessibilidade" o event tap nem sequer é criado. O pynput
  expõe `listener.IS_TRUSTED` depois que a thread sobe, e é isso que o app
  usa para avisar o usuário em vez de ficar mudo.

• O event tap roda em thread própria com seu run loop — não atrapalha o
  NSApplication da thread principal.
"""

import logging
import threading
import time

from pynput import keyboard

logger = logging.getLogger(__name__)

# Teclas que podem ser suprimidas sem estragar a digitação normal.
# Nunca incluir letras, números ou modificadores sozinhos.
_SUPPRESSIBLE_KEYS = {
    "f1", "f2", "f3", "f4", "f5", "f6", "f7", "f8",
    "f9", "f10", "f11", "f12", "f13", "f14", "f15",
    "f16", "f17", "f18", "f19", "f20",
}

# Nome na configuração → objeto do pynput.
_KEY_MAP = {f"f{i}": getattr(keyboard.Key, f"f{i}", None) for i in range(1, 21)}
_KEY_MAP.update({
    "cmd": keyboard.Key.cmd,
    "command": keyboard.Key.cmd,
    "alt": keyboard.Key.alt,
    "option": keyboard.Key.alt,
    "ctrl": keyboard.Key.ctrl,
    "control": keyboard.Key.ctrl,
    "shift": keyboard.Key.shift,
    "space": keyboard.Key.space,
    "caps lock": keyboard.Key.caps_lock,
    "esc": keyboard.Key.esc,
})

# Variantes esquerda/direita que devem contar como a tecla base.
_NORMALIZE = {
    keyboard.Key.cmd_l: keyboard.Key.cmd,
    keyboard.Key.cmd_r: keyboard.Key.cmd,
    keyboard.Key.alt_l: keyboard.Key.alt,
    keyboard.Key.alt_r: keyboard.Key.alt,
    keyboard.Key.ctrl_l: keyboard.Key.ctrl,
    keyboard.Key.ctrl_r: keyboard.Key.ctrl,
    keyboard.Key.shift_l: keyboard.Key.shift,
    keyboard.Key.shift_r: keyboard.Key.shift,
}

# Códigos de tecla física (kVK_*) das teclas de função, usados na supressão.
_FUNCTION_KEYCODES = {
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97,
    "f7": 98, "f8": 100, "f9": 101, "f10": 109, "f11": 103, "f12": 111,
    "f13": 105, "f14": 107, "f15": 113, "f16": 106, "f17": 64,
    "f18": 79, "f19": 80, "f20": 90,
}


def _parse_hotkey(hotkey: str) -> set:
    """'ctrl+alt' → {Key.ctrl, Key.alt}. Ignora nomes desconhecidos."""
    keys = set()
    for part in hotkey.split("+"):
        part = part.strip().lower()
        key = _KEY_MAP.get(part)
        if key is not None:
            keys.add(key)
        elif len(part) == 1:
            keys.add(keyboard.KeyCode.from_char(part))
        else:
            logger.warning(f"Tecla desconhecida na hotkey: '{part}'")
    return keys


class HotkeyManager:
    def __init__(self, hotkey: str = "f9", mode: str = "hold",
                 on_start=None, on_stop=None, suppress: bool = True):
        self.hotkey = hotkey
        self.mode = mode
        self.on_start = on_start
        self.on_stop = on_stop
        self.suppress = suppress

        self._listener: keyboard.Listener | None = None
        self._required: set = set()
        self._pressed: set = set()
        self._is_recording = False
        self._processing = False
        self._active = False
        self._last_start_time = 0.0
        self._lock = threading.Lock()
        self.trusted = True  # preenchido depois que o listener sobe

    # ── Ciclo de vida ───────────────────────────────────────────────────
    def start(self):
        self._active = True
        self._pressed.clear()
        self._required = _parse_hotkey(self.hotkey)

        intercept = self._make_intercept() if self._is_suppressing() else None

        self._listener = keyboard.Listener(
            on_press=self._on_press,
            on_release=self._on_release,
            suppress=False,          # nunca global: só a tecla do atalho
            darwin_intercept=intercept,
        )
        self._listener.start()
        self._listener.wait()

        # IS_TRUSTED vira False quando falta permissão de Acessibilidade.
        self.trusted = bool(getattr(self._listener, 'IS_TRUSTED', True))

        self._start_watchdog()

        logger.info(
            f"HotkeyManager ativo: '{self.hotkey}' (modo: {self.mode}, "
            f"suppress: {self._is_suppressing()}, acessibilidade: {self.trusted})"
        )

    def stop(self):
        self._active = False
        self._pressed.clear()
        if self._listener is not None:
            try:
                self._listener.stop()
            except Exception as e:
                logger.debug(f"Falha ao parar o listener: {e}")
            self._listener = None
        logger.info("HotkeyManager desativado.")

    def set_processing(self, processing: bool):
        """Bloqueia/desbloqueia novas gravações durante o processamento."""
        self._processing = processing

    def update_hotkey(self, hotkey: str, mode: str, suppress: bool | None = None):
        self.stop()
        self.hotkey = hotkey
        self.mode = mode
        if suppress is not None:
            self.suppress = suppress
        self.start()

    # ── Supressão ───────────────────────────────────────────────────────
    def _is_single_key(self) -> bool:
        return "+" not in self.hotkey

    def _can_suppress(self) -> bool:
        return self.hotkey.strip().lower() in _SUPPRESSIBLE_KEYS

    def _is_suppressing(self) -> bool:
        return self._is_single_key() and self.suppress and self._can_suppress()

    def _make_intercept(self):
        """
        Callback do event tap: devolver None engole o evento.
        Só engolimos a tecla exata do atalho — todo o resto passa intacto.
        """
        keycode = _FUNCTION_KEYCODES.get(self.hotkey.strip().lower())
        if keycode is None:
            return None

        def intercept(event_type, event):
            try:
                from Quartz import (
                    CGEventGetIntegerValueField, kCGKeyboardEventKeycode,
                )
                pressed = CGEventGetIntegerValueField(
                    event, kCGKeyboardEventKeycode
                )
                if int(pressed) == keycode and self._active and not self._processing:
                    return None  # não deixa chegar em mais ninguém
            except Exception as e:
                logger.debug(f"Falha no intercept: {e}")
            return event

        return intercept

    # ── Eventos ─────────────────────────────────────────────────────────
    @staticmethod
    def _normalize(key):
        return _NORMALIZE.get(key, key)

    def _on_press(self, key):
        if not self._active or self._processing:
            return

        key = self._normalize(key)

        with self._lock:
            already_held = key in self._pressed
            self._pressed.add(key)

            if not self._required.issubset(self._pressed):
                return

            if self.mode == "hold":
                if not self._is_recording:
                    self._is_recording = True
                    self._last_start_time = time.time()
                    self._fire(self.on_start)
            else:  # toggle
                if already_held:
                    return  # repetição do sistema enquanto a tecla fica presa
                if self._is_recording:
                    self._is_recording = False
                    self._fire(self.on_stop)
                else:
                    self._is_recording = True
                    self._last_start_time = time.time()
                    self._fire(self.on_start)

    def _on_release(self, key):
        if not self._active:
            return

        key = self._normalize(key)

        with self._lock:
            self._pressed.discard(key)

            if self.mode != "hold" or not self._is_recording:
                return
            if self._required.issubset(self._pressed):
                return

            self._is_recording = False
            self._fire(self.on_stop)

    @staticmethod
    def _fire(callback):
        if callback:
            threading.Thread(target=callback, daemon=True).start()

    # ── Watchdog ────────────────────────────────────────────────────────
    def _start_watchdog(self):
        """
        Rede de segurança: se um evento de soltar a tecla se perder (troca de
        espaço, bloqueio de tela, diálogo de permissão), a gravação ficaria
        aberta para sempre. A cada 1,5s conferimos o estado real do teclado.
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
        if self.mode != "hold" or not self._is_recording or self._processing:
            return
        if time.time() - self._last_start_time < 1.5:
            return
        if self._still_physically_held():
            return

        with self._lock:
            if not self._is_recording:
                return
            self._is_recording = False
            self._pressed.clear()

        logger.warning(
            "Watchdog: gravação presa sem tecla pressionada — encerrando."
        )
        self._fire(self.on_stop)

    def _still_physically_held(self) -> bool:
        """Consulta o estado físico do teclado direto no Quartz."""
        try:
            from Quartz import (
                CGEventSourceKeyState, kCGEventSourceStateCombinedSessionState,
            )
        except Exception:
            return True  # sem como checar: não arrisca parar por engano

        keycodes = []
        for part in self.hotkey.split("+"):
            code = _FUNCTION_KEYCODES.get(part.strip().lower())
            if code is not None:
                keycodes.append(code)

        if not keycodes:
            return True

        try:
            return any(
                CGEventSourceKeyState(kCGEventSourceStateCombinedSessionState, code)
                for code in keycodes
            )
        except Exception:
            return True
