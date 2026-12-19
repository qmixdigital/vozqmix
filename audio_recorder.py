"""
VozQMIX - Gravação de áudio do microfone.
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
import os
import tempfile
import threading
import time
import logging
from dataclasses import dataclass

logger = logging.getLogger(__name__)

MIN_DURATION_SECONDS = 0.3
SILENCE_RMS = 0.0015  # abaixo disso o microfone está praticamente mudo
# Acima desta fração de amostras no talo, o áudio está distorcido de verdade.
# Picos isolados são normais em consoantes explosivas; 0,5% já é sistemático.
CLIPPING_RATIO = 0.005
CLIP_THRESHOLD = 32700  # de 32767: praticamente encostando no limite

# Prazos das chamadas ao PortAudio. Com o serviço de áudio do Windows em
# pane (ou um fone Bluetooth reconectando), abrir/parar/fechar o stream
# pode bloquear para sempre; sem prazo, isso congelava o F9 e o encerramento.
OPEN_TIMEOUT_SECONDS = 5.0
CLOSE_TIMEOUT_SECONDS = 3.0
LOCK_TIMEOUT_SECONDS = 8.0


class AudioTimeoutError(RuntimeError):
    """Uma chamada ao driver de áudio não respondeu dentro do prazo."""


def _call_with_timeout(fn, timeout: float, etapa: str, on_abandon=None):
    """
    Roda fn() numa thread descartável e espera no máximo `timeout` segundos.
    Se estourar, registra a etapa no log e levanta AudioTimeoutError; a thread
    presa fica para trás (daemon) e, se um dia terminar, on_abandon(resultado)
    limpa o que ela criou.
    """
    box = {}
    done = threading.Event()
    state = {"abandoned": False}
    guard = threading.Lock()

    def worker():
        try:
            box["value"] = fn()
        except BaseException as e:  # noqa: BLE001 - repassado ao chamador
            box["error"] = e
        finally:
            with guard:
                done.set()
                late = state["abandoned"]
            if late and on_abandon and "value" in box:
                try:
                    on_abandon(box["value"])
                except Exception:
                    pass

    threading.Thread(target=worker, daemon=True, name=f"audio-{etapa}").start()
    if not done.wait(timeout):
        with guard:
            if not done.is_set():
                state["abandoned"] = True
        if state["abandoned"]:
            logger.error(
                f"Etapa '{etapa}' travou: sem resposta do driver de áudio "
                f"em {timeout:.0f}s."
            )
            raise AudioTimeoutError(
                f"O áudio do Windows não respondeu ao {etapa}. "
                f"Verifique o microfone ou o serviço de áudio do Windows."
            )
    if "error" in box:
        raise box["error"]
    return box.get("value")


@dataclass
class Recording:
    """Resultado de uma gravação encerrada."""
    path: str
    duration: float
    rms: float
    peak: float
    clipped_ratio: float = 0.0   # fração de amostras no talo da escala

    @property
    def is_silent(self) -> bool:
        return self.rms < SILENCE_RMS

    @property
    def is_weak(self) -> bool:
        """Áudio curto ou fraco: terreno onde o modelo alucina frases-fantasma."""
        return self.duration < 3.0 or self.rms < 0.008 or self.peak < 0.06

    @property
    def is_clipped(self) -> bool:
        """
        Áudio saturado: o sinal bateu no limite e foi ceifado, virando
        distorção. O Whisper erra bem mais assim, e o estrago é silencioso —
        a transcrição volta, só que pior. Em 18/08/2026 isso passou dias
        despercebido porque nada avisava.
        """
        return self.clipped_ratio > CLIPPING_RATIO


class AudioRecorder:
    def __init__(self, sample_rate: int = 16000, channels: int = 1,
                 device: int | None = None, max_seconds: int = 300,
                 on_max_reached=None, audio_format: str = "flac",
                 device_name: str = "", on_device_changed=None):
        self.sample_rate = sample_rate
        self.channels = channels
        self.device = device
        # O índice do PortAudio NÃO é estável: conectar um fone Bluetooth,
        # tirar um microfone USB ou atualizar driver renumera tudo. Guardamos
        # também o nome para reencontrar o dispositivo certo depois.
        self.device_name = device_name
        self.on_device_changed = on_device_changed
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

    # ── Resolução do dispositivo ────────────────────────────────────────
    def resolve_device(self) -> int | None:
        """
        Devolve um índice de entrada VÁLIDO para gravar agora.

        Ordem: índice salvo (se ainda existir e for o mesmo aparelho) →
        busca pelo nome salvo → padrão do sistema (None).

        Existe porque o índice do PortAudio muda sozinho: em 15/08/2026 o
        índice 40 salvo na configuração simplesmente deixou de existir (o
        sistema passou a ter 29 dispositivos) e toda gravação falhava com
        "Error querying device 40".
        """
        if self.device is None:
            return None

        # 1. O índice salvo ainda aponta para um dispositivo de entrada?
        try:
            info = sd.query_devices(self.device)
            if info['max_input_channels'] > 0:
                if not self.device_name or info['name'] == self.device_name:
                    return self.device
                logger.info(
                    f"Índice {self.device} agora é '{info['name']}', não "
                    f"'{self.device_name}'. Procurando pelo nome."
                )
        except Exception as e:
            logger.warning(f"Dispositivo {self.device} indisponível: {e}")

        # 2. Achar pelo nome salvo (o índice mudou, o aparelho continua aí)
        if self.device_name:
            try:
                for indice, nome in self.list_devices():
                    if nome == self.device_name:
                        logger.info(
                            f"Microfone '{nome}' reencontrado no índice "
                            f"{indice} (era {self.device})."
                        )
                        self._avisar_mudanca(
                            f"O microfone mudou de posição no sistema. "
                            f"Usando '{nome}'."
                        )
                        self.device = indice
                        return indice
            except Exception as e:
                logger.warning(f"Falha ao procurar microfone pelo nome: {e}")

        # 3. Desistir do salvo e usar o padrão do sistema
        logger.warning(
            f"Microfone salvo não está mais disponível "
            f"(índice={self.device}, nome='{self.device_name}'). "
            f"Usando o padrão do sistema."
        )
        self._avisar_mudanca(
            "O microfone configurado sumiu do sistema. "
            "Gravando pelo microfone padrão do Windows."
        )
        return None

    def _avisar_mudanca(self, mensagem: str):
        if self.on_device_changed:
            try:
                self.on_device_changed(mensagem)
            except Exception as e:
                logger.debug(f"Falha ao avisar mudança de dispositivo: {e}")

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

            dispositivo = self.resolve_device()

            def abrir(indice):
                """Cria e inicia o stream, deixando o estado consistente."""
                logger.info(f"Abrindo o microfone (índice {indice})...")

                def criar_e_iniciar():
                    stream = sd.InputStream(
                        samplerate=self.sample_rate,
                        channels=self.channels,
                        dtype='int16',
                        device=indice,
                        callback=callback,
                        blocksize=1024,
                    )
                    try:
                        stream.start()
                    except Exception:
                        try:
                            stream.close()
                        except Exception:
                            pass
                        raise
                    return stream

                def descartar_tardio(stream):
                    # O driver respondeu depois do prazo: ninguém mais quer
                    # esse stream, então fecha para não vazar.
                    logger.warning("Stream aberto fora do prazo, fechando.")
                    stream.stop()
                    stream.close()

                # A flag precisa estar de pé ANTES do start: o callback do
                # PortAudio começa a chegar na hora e descarta o áudio se
                # achar que a gravação não está ativa.
                self._is_recording = True
                self._start_time = time.time()
                try:
                    stream = _call_with_timeout(
                        criar_e_iniciar, OPEN_TIMEOUT_SECONDS,
                        "abrir o microfone", on_abandon=descartar_tardio,
                    )
                except Exception:
                    self._is_recording = False
                    self._start_time = 0.0
                    self._stream = None
                    raise
                self._stream = stream
                return stream

            try:
                abrir(dispositivo)
            except AudioTimeoutError:
                # Driver travado: tentar outro dispositivo só dobraria a espera.
                raise
            except Exception as e:
                # Última rede: o usuário já apertou a tecla e vai começar a
                # falar. Melhor gravar pelo padrão do sistema do que perder
                # o ditado inteiro.
                if dispositivo is not None:
                    logger.warning(
                        f"Falha ao abrir o microfone {dispositivo} ({e}). "
                        f"Tentando o padrão do sistema."
                    )
                    self._avisar_mudanca(
                        "Não consegui abrir o microfone escolhido. "
                        "Gravando pelo padrão do Windows."
                    )
                    try:
                        abrir(None)
                    except Exception as e2:
                        logger.error(f"Erro ao iniciar gravação: {e2}")
                        raise
                else:
                    logger.error(f"Erro ao iniciar gravação: {e}")
                    raise

            logger.info("Gravação iniciada.")

    def stop(self) -> Recording | None:
        """
        Para a gravação e devolve o áudio salvo em arquivo temporário.
        Retorna None se nada útil foi capturado.
        O chamador é responsável por deletar (ou enfileirar) o arquivo.
        """
        if not self._lock.acquire(timeout=LOCK_TIMEOUT_SECONDS):
            # start() ficou preso segurando o lock: não esperar para sempre.
            logger.error(
                "Etapa 'parar a gravação' travou: o microfone ainda está "
                "sendo aberto por outra chamada."
            )
            self._is_recording = False
            raise AudioTimeoutError(
                "O áudio do Windows não respondeu ao parar a gravação."
            )
        try:
            if not self._is_recording and self._stream is None:
                logger.debug("stop() sem gravação ativa, ignorando.")
                return None

            self._is_recording = False
            wall = (time.time() - self._start_time) if self._start_time else 0.0
            close_ok = self._close_stream()
            self._start_time = 0.0
            self._level = 0.0

            frames, self._frames = self._frames, []
        finally:
            self._lock.release()

        if not frames:
            logger.warning("Nenhum frame de áudio capturado.")
            if not close_ok:
                raise AudioTimeoutError(
                    "O áudio do Windows travou ao fechar o microfone e nada "
                    "foi gravado."
                )
            return None

        audio_data = np.concatenate(frames, axis=0)

        audio_data = self._fix_clock_drift(audio_data, wall)

        duration = len(audio_data) / self.sample_rate
        if duration < MIN_DURATION_SECONDS:
            logger.info(f"Gravação muito curta ({duration:.1f}s), descartando.")
            return None

        audio_float = audio_data.astype(np.float32) / 32768.0
        rms = float(np.sqrt(np.mean(audio_float ** 2)))
        peak = float(np.max(np.abs(audio_float)))
        clipped_ratio = float(
            np.count_nonzero(np.abs(audio_data) >= CLIP_THRESHOLD) / audio_data.size
        )
        logger.info(
            f"Gravação finalizada: {duration:.1f}s, "
            f"RMS={rms:.4f}, PEAK={peak:.4f}, saturado={clipped_ratio * 100:.2f}%, "
            f"device={self.device}"
        )
        if clipped_ratio > CLIPPING_RATIO:
            logger.warning(
                f"ÁUDIO SATURADO ({clipped_ratio * 100:.1f}% das amostras no talo) "
                f"— o volume do microfone está alto demais e a transcrição perde "
                f"precisão."
            )
        if rms < SILENCE_RMS:
            logger.warning(
                "ÁUDIO PRATICAMENTE MUDO — verifique o microfone no Windows "
                "ou troque o dispositivo nas Configurações."
            )

        path = self._write_audio(audio_data)
        if not path:
            return None
        try:  # cópia do último áudio enviado, para diagnóstico
            import shutil
            from utils import get_appdata_dir
            shutil.copyfile(path, os.path.join(get_appdata_dir(), "last_audio" + os.path.splitext(path)[1]))
        except Exception:
            pass

        return Recording(path=path, duration=duration, rms=rms, peak=peak,
                         clipped_ratio=clipped_ratio)

    def _fix_clock_drift(self, audio_data, wall: float):
        """
        Conferência de relógio: o áudio capturado tem de durar o mesmo que o
        tempo real da gravação. Em 19/12/2026 o microfone da webcam (padrão do
        Windows) entregava só ~72% das amostras declaradas: o áudio chegava
        acelerado e os dois modelos transcreviam lixo. Se faltar mais de 8%,
        estica o áudio para a duração real e avisa no log.
        """
        if wall < 1.0 or len(audio_data) == 0:
            return audio_data
        expected = wall * self.sample_rate
        got = len(audio_data)
        ratio = got / expected
        if 0.92 <= ratio <= 1.08:
            return audio_data
        logger.warning(
            f"RELÓGIO DO MICROFONE FORA: capturou {ratio * 100:.0f}% do tempo real "
            f"({got / self.sample_rate:.1f}s de {wall:.1f}s); corrigindo a "
            f"duração. Troque o microfone padrão se a transcrição sair errada."
        )
        n = int(expected)
        x_old = np.arange(got, dtype=np.float64)
        x_new = np.linspace(0, got - 1, n)
        fixed = np.interp(x_new, x_old, audio_data.reshape(-1).astype(np.float64))
        return np.clip(fixed, -32768, 32767).astype(np.int16).reshape(-1, 1)

    def _close_stream(self) -> bool:
        """
        Fecha o stream do PortAudio com prazo, ignorando erros de driver.
        Devolve False se o driver travou (o stream é abandonado).
        """
        stream = self._stream
        if stream is None:
            return True
        self._stream = None

        def fechar():
            stream.stop()
            stream.close()

        try:
            _call_with_timeout(fechar, CLOSE_TIMEOUT_SECONDS,
                               "fechar o microfone")
        except AudioTimeoutError:
            return False
        except Exception as e:
            logger.warning(f"Erro ao fechar stream: {e}")
        return True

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
