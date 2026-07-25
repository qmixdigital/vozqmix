"""
VozQMIX - Feedback sonoro discreto.
Usa winsound.PlaySound com WAV em memória — não conflita com o InputStream
aberto pelo AudioRecorder (evita o problema clássico do PortAudio de não
permitir streams simultâneos em alguns drivers Windows).
"""

import io
import wave
import struct
import math
import winsound
import threading
import logging

logger = logging.getLogger(__name__)

_SAMPLE_RATE = 22050  # menor que 44100 para WAV compacto, suficiente p/ bipes
_play_lock = threading.Lock()


def _tone_wav(freq: float, duration_ms: int, volume: float = 0.2) -> bytes:
    """
    Gera um WAV de 16-bit PCM mono com tom senoidal + fade in/out de 8ms.
    Retorna bytes prontos para winsound.PlaySound(SND_MEMORY).
    """
    n = int(_SAMPLE_RATE * duration_ms / 1000)
    fade = int(_SAMPLE_RATE * 0.008)
    amplitude = max(0.0, min(1.0, volume)) * 32767

    samples = []
    for i in range(n):
        # Envelope de fade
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
        w.setsampwidth(2)  # 16-bit
        w.setframerate(_SAMPLE_RATE)
        w.writeframes(struct.pack(f'<{n}h', *samples))
    return buf.getvalue()


def _silence_wav(duration_ms: int) -> bytes:
    """Gera um WAV curto de silêncio (usado entre tons da sequência)."""
    n = int(_SAMPLE_RATE * duration_ms / 1000)
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(_SAMPLE_RATE)
        w.writeframes(b'\x00\x00' * n)
    return buf.getvalue()


def _concat_wavs(wav_list: list) -> bytes:
    """Concatena múltiplos WAVs mono 16-bit no mesmo sample rate."""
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
        """
        Args:
            sounds_enabled: ativa/desativa todos os sons
            volume: 0.0 (mudo) a 1.0 (forte). Default 0.20 = bem discreto.
        """
        self.sounds_enabled = sounds_enabled
        self.volume = max(0.0, min(1.0, volume))
        self._cache: dict[str, bytes] = {}

    def _get_sound(self, key: str, builder) -> bytes:
        """
        Cacheia WAVs pelo volume atual (rebuild se volume mudar).
        Antes o dicionário inteiro era substituído a cada som novo, então
        start/stop/done se expulsavam do cache e tudo era regerado sempre.
        """
        cache_key = f"{key}:{self.volume:.2f}"
        if cache_key not in self._cache:
            # Volume mudou: descarta as versões antigas para o cache não crescer.
            self._cache = {
                k: v for k, v in self._cache.items()
                if k.endswith(f":{self.volume:.2f}")
            }
            self._cache[cache_key] = builder()
        return self._cache[cache_key]

    def _play_async(self, wav_bytes: bytes):
        if not self.sounds_enabled or self.volume <= 0.001:
            return
        def do_play():
            with _play_lock:
                try:
                    winsound.PlaySound(
                        wav_bytes,
                        winsound.SND_MEMORY | winsound.SND_NODEFAULT
                    )
                except Exception as e:
                    logger.warning(f"Falha ao tocar feedback: {e}")
        threading.Thread(target=do_play, daemon=True).start()

    def recording_started(self):
        """Tom único curto e suave — 'pronto, pode falar'."""
        wav = self._get_sound(
            "start", lambda: _tone_wav(880, 60, self.volume)
        )
        self._play_async(wav)

    def recording_stopped(self):
        """Tom único grave — 'captei, processando'."""
        wav = self._get_sound(
            "stop", lambda: _tone_wav(587, 60, self.volume)
        )
        self._play_async(wav)

    def transcription_done(self):
        """Clique sutil quando o texto é colado."""
        wav = self._get_sound(
            "done", lambda: _tone_wav(1175, 40, self.volume * 0.7)
        )
        self._play_async(wav)

    def error_sound(self):
        """Dois tons descendentes — erro sem ser agressivo."""
        wav = self._get_sound(
            "error",
            lambda: _concat_wavs([
                _tone_wav(440, 100, self.volume),
                _silence_wav(40),
                _tone_wav(330, 150, self.volume),
            ])
        )
        self._play_async(wav)
