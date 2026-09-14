"""
VozQMIX (macOS) - Gravação de áudio do microfone.

O sounddevice/PortAudio funciona igual no macOS, mas a primeira gravação
dispara o pedido de permissão de Microfone do sistema. Se o usuário negar,
o stream abre e entrega silêncio — daí a checagem de RMS mais adiante, que
identifica exatamente esse caso.
Usa sounddevice com InputStream para gravação de duração variável (hold-to-talk).

start() e stop() são atômicos sob o mesmo lock: como o hotkey manager dispara
os dois em threads separadas, um toque muito rápido na tecla fazia o stop()
rodar ANTES do start() abrir o stream — e o microfone ficava gravando para
sempre. Serializar as duas operações elimina a corrida na raiz.

O upload usa FLAC por padrão (lossless, ~metade do tamanho do WAV), o que
corta boa parte do tempo de envio sem perder nada de qualidade.
"""

import sounddevice as sd
import soundfile as sf
import numpy as np
import tempfile
import threading
import time
import logging
from dataclasses import dataclass

logger = logging.getLogger(__name__)

MIN_DURATION_SECONDS = 0.3
SILENCE_RMS = 0.0015  # abaixo disso o microfone está praticamente mudo


@dataclass
class Recording:
    """Resultado de uma gravação encerrada."""
    path: str
    duration: float
    rms: float
    peak: float

    @property
    def is_silent(self) -> bool:
        return self.rms < SILENCE_RMS


class AudioRecorder:
    def __init__(self, sample_rate: int = 16000, channels: int = 1,
                 device: int | None = None, max_seconds: int = 300,
                 on_max_reached=None, audio_format: str = "flac"):
        self.sample_rate = sample_rate
        self.channels = channels
        self.device = device
        self.max_seconds = max_seconds
        self.on_max_reached = on_max_reached
        self.audio_format = audio_format
        self._frames: list[np.ndarray] = []
        self._samples_captured = 0
        self._stream: sd.InputStream | None = None
        self._is_recording = False
        self._lock = threading.RLock()
        self._max_reached_fired = False
        self._level = 0.0
        self._start_time = 0.0

    # ── Estado observável (para o HUD) ──────────────────────────────────
    @property
    def is_recording(self) -> bool:
        return self._is_recording

    def level(self) -> float:
        """Nível instantâneo do microfone (0.0 a 1.0), para o medidor visual."""
        return self._level

    def elapsed(self) -> float:
        """Segundos desde o início da gravação atual."""
        if not self._start_time:
            return 0.0
        return time.time() - self._start_time

    # ── Ciclo de gravação ───────────────────────────────────────────────
    def start(self):
        """Inicia gravação do microfone. Atômico em relação a stop()."""
        with self._lock:
            if self._stream is not None:
                # Defensivo: um start() sem stop() anterior não deve vazar stream.
                logger.warning("start() com stream aberto — fechando o anterior.")
                self._close_stream()

            self._frames = []
            self._samples_captured = 0
            self._max_reached_fired = False
            self._level = 0.0

            max_samples = int(self.max_seconds * self.sample_rate)

            def callback(indata, frames, time_info, status):
                if status:
                    logger.warning(f"Status do áudio: {status}")
                if not self._is_recording:
                    return

                block = indata.copy()
                self._frames.append(block)
                self._samples_captured += frames

                # Nível para o HUD — RMS do bloco normalizado.
                try:
                    as_float = block.astype(np.float32) / 32768.0
                    self._level = float(np.sqrt(np.mean(as_float ** 2)))
                except Exception:
                    pass

                if (
                    self._samples_captured >= max_samples
                    and not self._max_reached_fired
                ):
                    self._max_reached_fired = True
                    logger.warning(
                        f"Limite de {self.max_seconds}s atingido, "
                        f"parando gravação."
                    )
                    if self.on_max_reached:
                        threading.Thread(
                            target=self.on_max_reached, daemon=True
                        ).start()

            try:
                self._stream = sd.InputStream(
                    samplerate=self.sample_rate,
                    channels=self.channels,
                    dtype='int16',
                    device=self.device,
                    callback=callback,
                    blocksize=1024,
                )
                self._is_recording = True
                self._start_time = time.time()
                self._stream.start()
                logger.info("Gravação iniciada.")
            except Exception as e:
                logger.error(f"Erro ao iniciar gravação: {e}")
                self._is_recording = False
                self._start_time = 0.0
                self._stream = None
                raise

    def stop(self) -> Recording | None:
        """
        Para a gravação e devolve o áudio salvo em arquivo temporário.
        Retorna None se nada útil foi capturado.
        O chamador é responsável por deletar (ou enfileirar) o arquivo.
        """
        with self._lock:
            if not self._is_recording and self._stream is None:
                logger.debug("stop() sem gravação ativa, ignorando.")
                return None

            self._is_recording = False
            self._close_stream()
            self._start_time = 0.0
            self._level = 0.0

            frames, self._frames = self._frames, []

        if not frames:
            logger.warning("Nenhum frame de áudio capturado.")
            return None

        audio_data = np.concatenate(frames, axis=0)

        duration = len(audio_data) / self.sample_rate
        if duration < MIN_DURATION_SECONDS:
            logger.info(f"Gravação muito curta ({duration:.1f}s), descartando.")
            return None

        audio_float = audio_data.astype(np.float32) / 32768.0
        rms = float(np.sqrt(np.mean(audio_float ** 2)))
        peak = float(np.max(np.abs(audio_float)))
        logger.info(
            f"Gravação finalizada: {duration:.1f}s, "
            f"RMS={rms:.4f}, PEAK={peak:.4f}, device={self.device}"
        )
        if rms < SILENCE_RMS:
            logger.warning(
                "ÁUDIO PRATICAMENTE MUDO — verifique o microfone no Windows "
                "ou troque o dispositivo nas Configurações."
            )

        path = self._write_audio(audio_data)
        if not path:
            return None

        return Recording(path=path, duration=duration, rms=rms, peak=peak)

    def _close_stream(self):
        """Fecha o stream do PortAudio ignorando erros de driver."""
        if self._stream is None:
            return
        try:
            self._stream.stop()
            self._stream.close()
        except Exception as e:
            logger.warning(f"Erro ao fechar stream: {e}")
        finally:
            self._stream = None

    def _write_audio(self, audio_data: np.ndarray) -> str | None:
        """
        Salva em FLAC (padrão) para reduzir o upload pela metade.
        Cai para WAV se o libsndfile local não tiver suporte a FLAC.
        """
        preferred = (self.audio_format or "flac").lower()
        attempts = [preferred, "wav"] if preferred != "wav" else ["wav"]

        for fmt in attempts:
            try:
                tmp = tempfile.NamedTemporaryFile(
                    suffix=f'.{fmt}', delete=False, prefix='vozqmix_'
                )
                tmp.close()
                sf.write(
                    tmp.name, audio_data, self.sample_rate,
                    format=fmt.upper(),
                )
                return tmp.name
            except Exception as e:
                logger.warning(f"Falha ao salvar áudio em {fmt.upper()}: {e}")

        logger.error("Não foi possível salvar o áudio em nenhum formato.")
        return None

    @staticmethod
    def list_devices() -> list[tuple[int, str]]:
        """Retorna lista de dispositivos de entrada disponíveis: (índice, nome)."""
        devices = sd.query_devices()
        input_devices = []
        for i, d in enumerate(devices):
            if d['max_input_channels'] > 0:
                input_devices.append((i, d['name']))
        return input_devices
