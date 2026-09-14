"""
VozQMIX (macOS) - Feedback sonoro discreto.

Os WAVs continuam sendo gerados em memória (mesmo código da versão Windows),
mas a reprodução usa NSSound em vez de winsound. NSSound toca de forma
assíncrona e não conflita com o InputStream do PortAudio.

Detalhe do pyobjc: se o objeto NSSound for coletado pelo garbage collector
antes de terminar, o som corta no meio. Por isso cada som toca com uma
referência viva até o fim da duração conhecida.
"""

import io
import logging
import math
import struct
import threading
import wave

logger = logging.getLogger(__name__)

_SAMPLE_RATE = 22050  # menor que 44100 para WAV compacto, suficiente p/ bipes
_playing: set = set()
_playing_lock = threading.Lock()


def _tone_wav(freq: float, duration_ms: int, volume: float = 0.2) -> bytes:
    """WAV de 16-bit PCM mono com tom senoidal + fade in/out de 8ms."""
    n = int(_SAMPLE_RATE * duration_ms / 1000)
    fade = int(_SAMPLE_RATE * 0.008)
    amplitude = max(0.0, min(1.0, volume)) * 32767

    samples = []
    for i in range(n):
        if i < fade:
            env = i / fade
        elif i > n - fade:
            env = (n - i) / fade
        else:
            env = 1.0
        v = int(amplitude * env * math.sin(2 * math.pi * freq * i / _SAMPLE_RATE))
        samples.append(v)

    buf = io.BytesIO()
    with wave.open(buf, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(_SAMPLE_RATE)
        w.writeframes(struct.pack(f'<{n}h', *samples))
    return buf.getvalue()


def _silence_wav(duration_ms: int) -> bytes:
    n = int(_SAMPLE_RATE * duration_ms / 1000)
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(_SAMPLE_RATE)
        w.writeframes(b'\x00\x00' * n)
    return buf.getvalue()


def _concat_wavs(wav_list: list) -> bytes:
    frames = []
    params = None
    for w_bytes in wav_list:
        with wave.open(io.BytesIO(w_bytes), 'rb') as r:
            if params is None:
                params = r.getparams()
            frames.append(r.readframes(r.getnframes()))
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as w:
        w.setparams(params)
        w.writeframes(b''.join(frames))
    return buf.getvalue()


class Feedback:
    def __init__(self, sounds_enabled: bool = True, volume: float = 0.20):
        self.sounds_enabled = sounds_enabled
        self.volume = max(0.0, min(1.0, volume))
        self._cache: dict[str, bytes] = {}

    def _get_sound(self, key: str, builder) -> bytes:
        """Cacheia WAVs pelo volume atual (rebuild se o volume mudar)."""
        cache_key = f"{key}:{self.volume:.2f}"
        if cache_key not in self._cache:
            self._cache = {
                k: v for k, v in self._cache.items()
                if k.endswith(f":{self.volume:.2f}")
            }
            self._cache[cache_key] = builder()
        return self._cache[cache_key]

    def _play_async(self, wav_bytes: bytes, duration_ms: int):
        if not self.sounds_enabled or self.volume <= 0.001:
            return

        def do_play():
            try:
                from AppKit import NSSound
                from Foundation import NSData

                data = NSData.dataWithBytes_length_(wav_bytes, len(wav_bytes))
                sound = NSSound.alloc().initWithData_(data)
                if sound is None:
                    logger.warning("NSSound não aceitou o WAV gerado.")
                    return

                with _playing_lock:
                    _playing.add(sound)
                sound.play()

                # Mantém a referência viva até o som terminar; sem isso o
                # coletor pode liberar o objeto no meio da reprodução.
                def release():
                    with _playing_lock:
                        _playing.discard(sound)

                timer = threading.Timer(duration_ms / 1000 + 0.4, release)
                timer.daemon = True
                timer.start()
            except Exception as e:
                logger.warning(f"Falha ao tocar feedback: {e}")

        threading.Thread(target=do_play, daemon=True).start()

    def recording_started(self):
        """Tom único curto e suave — 'pronto, pode falar'."""
        self._play_async(
            self._get_sound("start", lambda: _tone_wav(880, 60, self.volume)), 60
        )

    def recording_stopped(self):
        """Tom único grave — 'captei, processando'."""
        self._play_async(
            self._get_sound("stop", lambda: _tone_wav(587, 60, self.volume)), 60
        )

    def transcription_done(self):
        """Clique sutil quando o texto é colado."""
        self._play_async(
            self._get_sound("done", lambda: _tone_wav(1175, 40, self.volume * 0.7)),
            40,
        )

    def error_sound(self):
        """Dois tons descendentes — erro sem ser agressivo."""
        self._play_async(
            self._get_sound("error", lambda: _concat_wavs([
                _tone_wav(440, 100, self.volume),
                _silence_wav(40),
                _tone_wav(330, 150, self.volume),
            ])),
            290,
        )
