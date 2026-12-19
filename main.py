"""
VozQMIX - Transcritor de Voz com IA
Ponto de entrada e controlador principal da aplicação.

Fluxo: hotkey pressionada → grava áudio → hotkey solta → transcreve → cola texto

Arquitetura de threads:
  • Thread principal: Tkinter (root escondido, HUD e diálogos). É a única que
    pode tocar na interface — tudo o mais passa pela UiBridge.
  • Thread do tray: pystray, com seu próprio message loop.
  • Threads efêmeras: hotkey (start/stop), transcrição, reenvio de pendentes.

Nada do que é falado se perde: falha de rede vai para a fila de pendentes,
mudança de janela durante a transcrição deixa o texto no clipboard, e as
últimas transcrições ficam no menu da bandeja.
"""

import sys
import os
import threading
import logging
import winreg
import tkinter as tk

from utils import (
    setup_logging, acquire_single_instance, release_single_instance,
    enable_crash_report, friendly_error, is_transient,
)
from config import Config
from audio_recorder import AudioRecorder, Recording
from transcriber import Transcriber, TranscriptionRejected
from text_injector import TextInjector
from hotkey_manager import HotkeyManager
from feedback import Feedback
from tray_app import TrayApp
from history import History
from pending import PendingQueue
from overlay import Overlay
from ui_bridge import UiBridge
from ui_dialogs import SetupDialog, SettingsDialog
from window_context import (
    EMPTY_WINDOW, PROFILE_DEFAULT, WindowInfo,
    foreground_window, is_still_focused, resolve_profile,
)

logger = logging.getLogger(__name__)

STARTUP_FLUSH_DELAY = 6.0  # segundos até tentar reenviar pendentes ao abrir
QUIT_TIMEOUT_SECONDS = 6.0  # prazo do encerramento limpo antes de forçar a saída


class AppController:
    """Controlador principal que orquestra todos os módulos."""

    def __init__(self):
        self.config = Config.load()
        self.recorder = AudioRecorder(
            sample_rate=self.config.sample_rate,
            channels=self.config.channels,
            device=self.config.input_device,
            max_seconds=self.config.max_recording_seconds,
            on_max_reached=self._on_max_duration_reached,
            audio_format=self.config.audio_format,
            device_name=self.config.input_device_name,
            on_device_changed=self._on_device_changed,
        )
        self.transcriber: Transcriber | None = None
        self.injector = TextInjector(
            preserve_all_formats=self.config.preserve_clipboard,
            trace=self.config.trace_delivery,
        )
        self.feedback = Feedback(
            sounds_enabled=self.config.feedback_sounds,
            volume=self.config.feedback_volume,
        )
        self.history = History(max_items=self.config.history_size)
        self.pending = PendingQueue()
        self.hotkey_manager: HotkeyManager | None = None
        self.tray: TrayApp | None = None
        self.overlay: Overlay | None = None
        self.bridge: UiBridge | None = None
        self.root: tk.Tk | None = None

        # Contexto capturado no início da fala (janela alvo e perfil).
        self._capture_window: WindowInfo = EMPTY_WINDOW
        self._capture_profile: str = PROFILE_DEFAULT
        self._quitting = False
        self._settings_open = False

    # ── Inicialização ───────────────────────────────────────────────────
    def run(self):
        """Inicia a aplicação. Bloqueia no mainloop do Tk até sair."""
        self.root = tk.Tk()
        self.root.withdraw()
        self.root.title("VozQMIX")

        self.bridge = UiBridge(self.root)
        self.bridge.start()

        self.overlay = Overlay(self.root, enabled=self.config.show_overlay)

        # Verificar API key (diálogo modal na thread principal)
        if not self.config.api_key:
            if not self._show_setup():
                logger.info("Usuário cancelou o setup inicial.")
                return

        self._build_transcriber()

        self.hotkey_manager = HotkeyManager(
            hotkey=self.config.hotkey,
            mode=self.config.mode,
            on_start=self._on_start_recording,
            on_stop=self._on_stop_recording,
            suppress=self.config.suppress_hotkey,
        )
        self.hotkey_manager.start()

        self.tray = TrayApp(
            on_settings=lambda: self.bridge.post(self._show_settings),
            on_quit=self._on_quit,
            on_toggle_autostart=self._toggle_autostart,
            hotkey=self.config.hotkey,
            history_provider=self.history.items,
            on_history_copy=self._copy_from_history,
            on_history_clear=self._clear_history,
            pending_provider=self.pending.count,
            on_retry_pending=lambda: self._flush_pending_async(delay=0.0),
        )
        self.tray.set_autostart(self.config.autostart)
        threading.Thread(
            target=self.tray.run, daemon=True, name="tray"
        ).start()

        self._flush_pending_async(delay=STARTUP_FLUSH_DELAY)

        logger.info("VozQMIX iniciado com sucesso.")
        self.root.mainloop()
        self._cleanup()

    def _build_transcriber(self):
        self.transcriber = Transcriber(
            api_key=self.config.api_key,
            model=self.config.model,
            language=self.config.language,
            dictionary=self.config.dictionary,
            provider=self.config.provider,
            post_process=self.config.post_process,
            post_process_model=self.config.post_process_model,
            min_words_post_process=self.config.min_words_post_process,
            retry_attempts=self.config.retry_attempts,
            window_context=self.config.window_context,
            smart_profiles=self.config.smart_profiles,
            on_model_changed=self._on_post_model_changed,
            fallback_api_key=self.config.fallback_api_key,
            fallback_provider=self.config.fallback_provider,
            fallback_model=self.config.fallback_model,
            fallback_post_model=self.config.fallback_post_model,
            on_fallback=self._notify,
        )

    def _show_setup(self) -> bool:
        """Mostra diálogo de setup inicial. Retorna True se a chave foi salva."""
        dialog = SetupDialog(
            master=self.root,
            on_save=None,
            validate_key_fn=self._validate_key,
            initial_provider=self.config.provider,
        )
        result = dialog.show()

        if result:
            key, provider = result
            self.config.api_key = key
            self.config.provider = provider
            # Alinhar modelo default ao provider se usuário não customizou
            from config import PROVIDER_DEFAULTS
            self.config.model = PROVIDER_DEFAULTS[provider]["model"]
            self.config.save()
            return True
        return False

    @staticmethod
    def _validate_key(key: str, provider: str) -> bool:
        return Transcriber(api_key=key, provider=provider).validate_api_key()

    # ── Gravação ────────────────────────────────────────────────────────
    def _on_post_model_changed(self, antigo: str, novo: str):
        """O provedor aposentou o modelo de pontuação e o app trocou sozinho."""
        logger.warning(f"Modelo de pontuação trocado: {antigo} -> {novo}")
        self._notify(
            f"O modelo de pontuação '{antigo}' foi aposentado pelo provedor. "
            f"Passei a usar '{novo}'."
        )

    def _on_audio_clipped(self, recording: Recording):
        """
        O áudio saturou: o sinal bateu no teto e virou distorção.

        Vale transcrever mesmo assim (o texto sai, só que pior), mas o
        usuário PRECISA saber — em 18/08/2026 o volume do microfone subiu
        sozinho e passaram dias com 80% das gravações distorcidas, sem
        nenhum sinal de que a qualidade tinha caído.
        """
        logger.warning(
            f"Áudio saturado: {recording.clipped_ratio * 100:.1f}% das amostras "
            f"no talo (RMS={recording.rms:.4f})."
        )
        self._post_ui(
            self.overlay.flash_error,
            "Áudio saturado — abaixe o volume do microfone",
        )
        if getattr(self, '_clip_warned', False):
            return
        self._clip_warned = True
        self._notify(
            "O microfone está alto demais e o áudio está distorcendo, o que "
            "piora a transcrição. Reduza o volume dele nas configurações de "
            "som do Windows."
        )

    def _on_device_changed(self, mensagem: str):
        """
        O microfone salvo saiu de cena e o app trocou sozinho.
        Avisa uma vez por sessão — repetir a cada ditado seria irritante.
        """
        if getattr(self, '_device_warned', False):
            return
        self._device_warned = True
        logger.warning(f"Microfone trocado automaticamente: {mensagem}")
        self._notify(mensagem)
        self._post_ui(self.overlay.flash_error, "Microfone trocado")

    def _on_max_duration_reached(self):
        """Callback: duração máxima da gravação atingida — força parada."""
        logger.info("Duração máxima atingida, encerrando gravação.")
        self._on_stop_recording()

    def _on_start_recording(self):
        """Callback: hotkey pressionada - inicia gravação."""
        try:
            # Onde o usuário está falando decide o perfil de formatação e,
            # mais tarde, se é seguro colar.
            self._capture_window = foreground_window()
            self._capture_profile = (
                resolve_profile(self._capture_window)
                if self.config.smart_profiles else PROFILE_DEFAULT
            )
            # O título entra no prompt do Whisper, então precisa aparecer no
            # log: sem ele não dá para saber se um erro de transcrição veio do
            # áudio ou de um contexto que puxou o modelo para a palavra errada.
            logger.info(
                f"Contexto: {self._capture_window.app_name} "
                f"(perfil: {self._capture_profile}) "
                f"janela='{self._capture_window.clean_title[:60]}'"
            )

            self.feedback.recording_started()
            self._set_state("recording")
            self._post_ui(
                self.overlay.show_recording,
                self.recorder.level,
                self.recorder.elapsed,
            )

            self.recorder.start()

            # Abre a conexão TLS enquanto o usuário fala, para o handshake
            # não custar tempo depois, com o áudio já pronto.
            if self.config.warm_connection and self.transcriber:
                threading.Thread(
                    target=self.transcriber.warm_up, daemon=True, name="warmup"
                ).start()

            logger.info("Gravação iniciada pelo usuário.")
        except Exception as e:
            logger.error(f"Erro ao iniciar gravação: {e}")
            self._set_state("idle")
            self._post_ui(self.overlay.flash_error, "Erro ao acessar o microfone")
            self._notify(f"Erro ao gravar: {e}")
            self.feedback.error_sound()

    def _on_stop_recording(self):
        """Callback: hotkey solta - para gravação e dispara a transcrição."""
        try:
            self.feedback.recording_stopped()
            self._set_state("processing")
            if self.hotkey_manager:
                self.hotkey_manager.set_processing(True)

            recording = self.recorder.stop()

            if recording is None:
                logger.info("Sem áudio capturado, ignorando.")
                self._finish_idle()
                return

            if recording.is_silent:
                logger.warning("Áudio mudo — nem vale enviar para a API.")
                self._discard(recording.path)
                self.feedback.error_sound()
                self._post_ui(
                    self.overlay.flash_error,
                    "Microfone mudo — verifique o dispositivo",
                )
                self._finish_idle()
                return

            if recording.is_clipped:
                self._on_audio_clipped(recording)

            self._post_ui(self.overlay.show_processing)
            threading.Thread(
                target=self._do_transcribe, args=(recording,),
                daemon=True, name="transcribe",
            ).start()

        except Exception as e:
            logger.exception(f"Erro no stop_recording: {e}")
            self._post_ui(self.overlay.flash_error, "Erro ao encerrar a gravação")
            self.feedback.error_sound()
            self._finish_idle()

    def _do_transcribe(self, recording: Recording):
        """Envia o áudio, entrega o texto e cuida do arquivo temporário."""
        window = self._capture_window
        profile = self._capture_profile

        try:
            try:
                text = self.transcriber.transcribe(
                    recording.path,
                    window_title=window.clean_title,
                    profile=profile,
                    weak_audio=recording.is_weak,
                )
            except TranscriptionRejected as e:
                # Eco do prompt ou alucinação: não cola nada. O motivo vai ao
                # log, o texto descartado não.
                logger.warning(f"Ditado descartado: {e.reason}.")
                self._discard(recording.path)
                self.feedback.error_sound()
                self._post_ui(
                    self.overlay.flash_error,
                    "Não entendi a fala, tente de novo",
                )
                return
            except Exception as e:
                # Só falhas de ENVIO chegam aqui — um erro na entrega não pode
                # ser confundido com "sem internet" nem reenfileirar o áudio.
                message = friendly_error(e)
                logger.error(f"Erro na transcrição: {e}")

                if is_transient(e):
                    # A gravação não pode morrer junto com a falha de rede.
                    self.pending.add(recording.path, {
                        "window_title": window.clean_title,
                        "app": window.app_name,
                        "profile": profile,
                    })
                    if self.tray:
                        self.tray.refresh()
                else:
                    self._discard(recording.path)

                self.feedback.error_sound()
                self._post_ui(self.overlay.flash_error, message)
                self._notify(message)
                return

            self._discard(recording.path)

            if not text:
                logger.warning("Transcrição retornou vazio.")
                self._post_ui(self.overlay.flash_error, "Nada foi reconhecido")
                return

            try:
                self._deliver(text, window, profile)
            except Exception as e:
                logger.exception(f"Erro ao entregar o texto: {e}")
                self.feedback.error_sound()
                self._post_ui(
                    self.overlay.flash_error,
                    "Falha ao colar — texto está no histórico",
                )

            if self.pending.count():
                self._flush_pending_async(delay=0.5)
        finally:
            self._finish_idle()

    def _trace(self, mensagem: str):
        """
        Rastro passo a passo da entrega.

        Existe por causa dos crashes de heap de 26–29/07/2026, que matam o
        processo sem traceback: com isto, a última linha gravada no log
        aponta exatamente qual passo estava em execução.
        """
        if self.config.trace_delivery:
            logger.info(f"[entrega] {mensagem}")

    def _deliver(self, text: str, window: WindowInfo, profile: str):
        """Cola o texto — ou, se a janela mudou, guarda no clipboard."""
        chars = len(text)
        self._trace(f"A inicio ({chars} chars, app={window.app_name})")

        # Histórico ANTES de mexer no clipboard: qualquer coisa que dê errado
        # daqui para a frente já encontra o texto salvo.
        entry = self.history.add(
            text, app=window.app_name, profile=profile, pasted=False
        )
        self._trace("B historico gravado")
        if self.tray:
            self.tray.refresh()
        self._trace("C menu da bandeja atualizado")

        if self.config.paste_guard and not is_still_focused(window):
            logger.warning(
                "Janela mudou durante a transcrição: texto vai para o clipboard."
            )
            self.injector.copy(text)
            self.feedback.error_sound()
            self._post_ui(self.overlay.flash_copied, chars)
            self._notify(
                "A janela mudou — texto copiado para a área de transferência."
            )
            return

        self._trace("D foco conferido, chamando a colagem")
        pasted = self.injector.paste(text)
        self._trace(f"E colagem retornou {pasted}")
        self.history.mark_pasted(entry, pasted)
        self._trace("F historico marcado")

        if pasted:
            self.feedback.transcription_done()
            self._trace("G som de conclusao disparado")
            self._post_ui(self.overlay.flash_done, chars)
            self._trace("H HUD avisado")
            logger.info(f"Texto transcrito e colado: {chars} chars")
        else:
            self.feedback.error_sound()
            self._post_ui(
                self.overlay.flash_error,
                "Não consegui colar — texto está no histórico",
            )

    # ── Fila de pendentes ───────────────────────────────────────────────
    def _flush_pending_async(self, delay: float = 0.0):
        """Tenta reenviar os áudios que falharam, sem travar nada."""
        def worker():
            if delay:
                threading.Event().wait(delay)
            self._flush_pending()

        threading.Thread(target=worker, daemon=True, name="pending").start()

    def _flush_pending(self):
        items = self.pending.items()
        if not items or not self.transcriber:
            return

        logger.info(f"Reenviando {len(items)} áudio(s) pendente(s)...")
        recovered = 0

        for path, meta in items:
            try:
                text = self.transcriber.transcribe(
                    path,
                    window_title=meta.get("window_title", ""),
                    profile=meta.get("profile", PROFILE_DEFAULT),
                )
            except Exception as e:
                if is_transient(e):
                    logger.info(f"Ainda sem conexão, mantendo na fila: {e}")
                    break  # rede continua ruim: tenta tudo de novo depois
                logger.error(f"Pendente descartado por erro definitivo: {e}")
                self.pending.remove(path)
                continue

            self.pending.remove(path)

            if text:
                recovered += 1
                # Colar agora seria imprevisível (o usuário está em outra
                # tarefa): o texto vai para o histórico, de onde ele recopia.
                self.history.add(
                    text,
                    app=meta.get("app", ""),
                    profile=meta.get("profile", PROFILE_DEFAULT),
                    pasted=False,
                )

        if recovered:
            plural = "s" if recovered > 1 else ""
            self._notify(
                f"{recovered} transcrição{plural} recuperada{plural} — "
                f"disponível{plural} no histórico."
            )
        if self.tray:
            self.tray.refresh()

    # ── Histórico ───────────────────────────────────────────────────────
    def _copy_from_history(self, index: int):
        entry = self.history.get(index)
        if not entry:
            return
        if self.injector.copy(entry.text):
            self._notify(f"Copiado: {len(entry.text)} caracteres.")
            self.feedback.transcription_done()
        else:
            self._notify("Não consegui copiar para a área de transferência.")

    def _clear_history(self):
        self.history.clear()
        if self.tray:
            self.tray.refresh()

    # ── Configurações ───────────────────────────────────────────────────
    def _show_settings(self):
        """Abre o diálogo de configurações (sempre na thread principal)."""
        # O menu da bandeja não é Tk, então o grab_set do diálogo não impede
        # um segundo clique em "Configurações" — este guard impede.
        if self._settings_open:
            logger.debug("Configurações já estão abertas.")
            return

        try:
            devices = AudioRecorder.list_devices()
        except Exception:
            devices = []

        dialog = SettingsDialog(
            master=self.root,
            config=self.config,
            audio_devices=devices,
            on_save=self._apply_settings,
            validate_key_fn=self._validate_key,
            on_clear_history=self._clear_history,
            pending_count=self.pending.count(),
            on_retry_pending=lambda: self._flush_pending_async(delay=0.0),
        )

        self._settings_open = True
        logger.info("Abrindo as Configurações...")
        try:
            dialog.show()
            logger.info("Configurações fechadas.")
        finally:
            self._settings_open = False

    def _apply_settings(self, new_config: Config):
        """Aplica em tempo real tudo o que mudou nas configurações."""
        self.config = new_config

        if self.transcriber:
            self.transcriber.update_credentials(
                new_config.api_key, provider=new_config.provider
            )
            self.transcriber.model = new_config.model
            self.transcriber.language = new_config.language
            self.transcriber.dictionary = new_config.dictionary
            self.transcriber.post_process = new_config.post_process
            self.transcriber.post_process_model = (
                new_config.post_process_model
                or self.transcriber.post_process_model
            )
            self.transcriber.min_words_post_process = (
                new_config.min_words_post_process
            )
            self.transcriber.retry_attempts = new_config.retry_attempts
            self.transcriber.window_context = new_config.window_context
            self.transcriber.smart_profiles = new_config.smart_profiles

        self.recorder.device = new_config.input_device
        self.recorder.device_name = new_config.input_device_name
        self.recorder.max_seconds = new_config.max_recording_seconds
        self.recorder.audio_format = new_config.audio_format

        if self.hotkey_manager:
            self.hotkey_manager.update_hotkey(
                new_config.hotkey,
                new_config.mode,
                suppress=new_config.suppress_hotkey,
            )

        self.feedback.sounds_enabled = new_config.feedback_sounds
        self.feedback.volume = max(0.0, min(1.0, new_config.feedback_volume))

        self.history.set_max_items(new_config.history_size)

        if self.overlay:
            self.overlay.set_enabled(new_config.show_overlay)

        self._set_autostart(new_config.autostart)
        if self.tray:
            self.tray.set_autostart(new_config.autostart)
            self.tray.set_hotkey(new_config.hotkey)

        logger.info("Configurações aplicadas.")

    # ── Autostart ───────────────────────────────────────────────────────
    def _toggle_autostart(self):
        """Alterna o autostart com Windows."""
        self.config.autostart = not self.config.autostart
        self._set_autostart(self.config.autostart)
        self.config.save()
        if self.tray:
            self.tray.set_autostart(self.config.autostart)

    @staticmethod
    def _autostart_command() -> str:
        """
        Comando gravado no registro. Precisa de aspas (o caminho tem espaços)
        e, fora do .exe, do caminho do script — antes registrava só o
        python.exe, que subia no boot sem fazer nada.
        """
        if getattr(sys, 'frozen', False):
            return f'"{sys.executable}"'

        script = os.path.abspath(os.path.join(os.path.dirname(__file__), 'main.py'))
        interpreter = sys.executable
        windowless = interpreter.replace('python.exe', 'pythonw.exe')
        if os.path.exists(windowless):
            interpreter = windowless
        return f'"{interpreter}" "{script}"'

    def _set_autostart(self, enable: bool):
        """Configura o registro do Windows para iniciar com o sistema."""
        key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
        try:
            key = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE
            )
            try:
                if enable:
                    winreg.SetValueEx(
                        key, "VozQMIX", 0, winreg.REG_SZ, self._autostart_command()
                    )
                    logger.info("Autostart ativado.")
                else:
                    try:
                        winreg.DeleteValue(key, "VozQMIX")
                        logger.info("Autostart desativado.")
                    except FileNotFoundError:
                        pass
            finally:
                winreg.CloseKey(key)
        except Exception as e:
            logger.error(f"Erro ao configurar autostart: {e}")

    # ── Encerramento ────────────────────────────────────────────────────
    def _on_quit(self):
        """Encerra a aplicação (chamado pela thread do tray)."""
        if self._quitting:
            return
        self._quitting = True
        logger.info("Encerrando VozQMIX...")

        # Rede de segurança: se o encerramento limpo não terminar em poucos
        # segundos (driver de áudio preso, thread travada), libera o mutex
        # de instância única e força a saída, para o programa nunca ficar
        # vivo e impedir que seja aberto de novo.
        self._quit_stage = "início"
        timer = threading.Timer(QUIT_TIMEOUT_SECONDS, self._force_exit)
        timer.daemon = True
        timer.start()

        self._quit_stage = "parar o atalho de teclado"
        if self.hotkey_manager:
            self.hotkey_manager.stop()
        try:
            # Se estava gravando, fecha o stream e joga fora o arquivo:
            # sair no meio de uma fala não deve deixar lixo no %TEMP%.
            self._quit_stage = "fechar o microfone"
            leftover = self.recorder.stop()
            if leftover:
                self._discard(leftover.path)
        except Exception as e:
            logger.error(f"Falha ao fechar o microfone no encerramento: {e}")

        self._quit_stage = "sair do loop da interface"
        if self.bridge and self.root:
            self.bridge.post(self.root.quit)

    def _force_exit(self):
        """Encerramento limpo estourou o prazo: libera o mutex e sai."""
        logger.error(
            f"Encerramento travou na etapa '{getattr(self, '_quit_stage', '?')}' "
            f"(prazo de {QUIT_TIMEOUT_SECONDS:.0f}s). Forçando a saída."
        )
        try:
            release_single_instance()
        finally:
            logging.shutdown()
            os._exit(0)

    def _cleanup(self):
        """Roda na thread principal, depois do mainloop."""
        self._quit_stage = "parar a ponte da interface"
        if self.bridge:
            self.bridge.stop()
        self._quit_stage = "destruir o overlay"
        if self.overlay:
            self.overlay.destroy()
        self._quit_stage = "remover o ícone da bandeja"
        if self.tray:
            self.tray.stop()
        self._quit_stage = "destruir a janela"
        if self.root:
            try:
                self.root.destroy()
            except Exception:
                pass
        release_single_instance()

    # ── Helpers ─────────────────────────────────────────────────────────
    def _post_ui(self, fn, *args):
        """Agenda algo na thread da interface (ignora se ela nem existe)."""
        if self.bridge and fn:
            self.bridge.post(fn, *args)

    def _set_state(self, state: str):
        if self.tray:
            self.tray.set_state(state)

    def _notify(self, message: str):
        if self.tray:
            self.tray.notify(message)

    def _finish_idle(self):
        """Volta ao estado ocioso e libera a hotkey para uma nova gravação."""
        self._set_state("idle")
        if self.hotkey_manager:
            self.hotkey_manager.set_processing(False)

    @staticmethod
    def _discard(path: str):
        try:
            os.unlink(path)
        except OSError:
            pass


def _message_box(title: str, message: str, error: bool = False):
    """Caixa de diálogo independente (usada antes/depois do app existir)."""
    try:
        from tkinter import messagebox
        root = tk.Tk()
        root.withdraw()
        if error:
            messagebox.showerror(title, message)
        else:
            messagebox.showwarning(title, message)
        root.destroy()
    except Exception:
        pass


def main():
    """Ponto de entrada principal."""
    debug = "--debug" in sys.argv
    setup_logging(debug=debug)
    enable_crash_report()

    logger.info("=" * 50)
    logger.info("VozQMIX iniciando...")
    logger.info("=" * 50)

    # Prevenir múltiplas instâncias
    if not acquire_single_instance():
        _message_box(
            "VozQMIX",
            "O VozQMIX já está em execução.\n"
            "Verifique o ícone na bandeja do sistema."
        )
        return

    try:
        app = AppController()
        app.run()
    except Exception as e:
        logger.exception(f"Erro fatal: {e}")
        _message_box(
            "VozQMIX - Erro",
            f"Ocorreu um erro inesperado:\n\n{e}\n\n"
            "Verifique o log em %APPDATA%/VozQMIX/logs/",
            error=True,
        )
    finally:
        release_single_instance()


if __name__ == "__main__":
    main()
