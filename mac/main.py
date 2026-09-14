"""
VozQMIX (macOS) - Transcritor de Voz com IA
Ponto de entrada e controlador principal.

Fluxo: hotkey pressionada → grava áudio → hotkey solta → transcreve → cola texto

Arquitetura de threads (espelho invertido da versão Windows):
  • Thread principal: NSApplication, iniciado pelo ícone da barra de menus.
    O HUD é desenhado nela através de mainthread.run_on_main.
  • Thread do pynput: event tap do teclado, com seu próprio run loop.
  • Threads efêmeras: transcrição, reenvio de pendentes, espera do diálogo
    de Configurações.
  • Processo separado: a janela de Configurações (Tkinter). Tk e AppKit
    brigam pela thread principal no mesmo processo — em processos separados,
    cada um tem a sua e ninguém trava.

Nada do que é falado se perde: falha de rede vai para a fila de pendentes,
troca de aplicativo durante a transcrição deixa o texto na área de
transferência, e as últimas transcrições ficam no menu da barra.
"""

import logging
import os
import subprocess
import sys
import threading

from audio_recorder import AudioRecorder, Recording
from config import Config
from feedback import Feedback
from history import History
from hotkey_manager import HotkeyManager
from mainthread import run_on_main
from overlay import Overlay
from pending import PendingQueue
from text_injector import TextInjector
from transcriber import Transcriber
from tray_app import TrayApp
from utils import (
    BUNDLE_ID, acquire_single_instance, friendly_error, has_accessibility_permission,
    is_transient, notify, open_accessibility_settings, release_single_instance,
    setup_logging,
)
from window_context import (
    EMPTY_WINDOW, PROFILE_DEFAULT, WindowInfo,
    foreground_window, is_still_focused, resolve_profile,
)

logger = logging.getLogger(__name__)

STARTUP_FLUSH_DELAY = 6.0
LAUNCH_AGENT_PATH = os.path.expanduser(
    f"~/Library/LaunchAgents/{BUNDLE_ID}.plist"
)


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
        )
        self.transcriber: Transcriber | None = None
        self.injector = TextInjector()
        self.feedback = Feedback(
            sounds_enabled=self.config.feedback_sounds,
            volume=self.config.feedback_volume,
        )
        self.history = History(max_items=self.config.history_size)
        self.pending = PendingQueue()
        self.hotkey_manager: HotkeyManager | None = None
        self.tray: TrayApp | None = None
        self.overlay: Overlay | None = None

        self._capture_window: WindowInfo = EMPTY_WINDOW
        self._capture_profile: str = PROFILE_DEFAULT
        self._quitting = False
        self._settings_open = False

    # ── Inicialização ───────────────────────────────────────────────────
    def run(self):
        """Inicia a aplicação. Bloqueia no run loop do AppKit até sair."""
        if not self.config.api_key:
            if not self._run_settings_process(setup=True):
                logger.info("Usuário cancelou o setup inicial.")
                return
            self.config = Config.load()
            if not self.config.api_key:
                return

        self.overlay = Overlay(enabled=self.config.show_overlay)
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
            on_settings=self._open_settings_async,
            on_quit=self._on_quit,
            on_toggle_autostart=self._toggle_autostart,
            hotkey=self.config.hotkey,
            history_provider=self.history.items,
            on_history_copy=self._copy_from_history,
            on_history_clear=self._clear_history,
            pending_provider=self.pending.count,
            on_retry_pending=lambda: self._flush_pending_async(delay=0.0),
            on_open_permissions=open_accessibility_settings,
        )
        self.tray.set_autostart(self.config.autostart)

        self._check_permissions()
        self._flush_pending_async(delay=STARTUP_FLUSH_DELAY)

        logger.info("VozQMIX iniciado com sucesso.")
        self.tray.run()  # NSApplication assume a thread principal aqui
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
        )

    def _check_permissions(self):
        """
        Sem Acessibilidade o app abre, o ícone aparece e absolutamente nada
        funciona — nem capturar a tecla, nem colar. Melhor dizer isso na cara
        do que deixar o usuário achando que está quebrado.
        """
        trusted = has_accessibility_permission()
        if self.hotkey_manager is not None:
            trusted = trusted and self.hotkey_manager.trusted

        if self.tray:
            self.tray.set_needs_permission(not trusted)

        if not trusted:
            logger.warning("Sem permissão de Acessibilidade.")
            notify(
                "VozQMIX precisa de permissão",
                "Autorize o VozQMIX em Ajustes > Privacidade e Segurança > "
                "Acessibilidade para capturar o atalho e colar o texto."
            )
            open_accessibility_settings()

    # ── Gravação ────────────────────────────────────────────────────────
    def _on_max_duration_reached(self):
        logger.info("Duração máxima atingida, encerrando gravação.")
        self._on_stop_recording()

    def _on_start_recording(self):
        try:
            self._capture_window = foreground_window()
            self._capture_profile = (
                resolve_profile(self._capture_window)
                if self.config.smart_profiles else PROFILE_DEFAULT
            )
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

            if self.config.warm_connection and self.transcriber:
                threading.Thread(
                    target=self.transcriber.warm_up, daemon=True, name="warmup"
                ).start()

            logger.info("Gravação iniciada pelo usuário.")
        except Exception as e:
            logger.error(f"Erro ao iniciar gravação: {e}")
            self._set_state("idle")
            self._post_ui(self.overlay.flash_error, "Erro ao acessar o microfone")
            self._notify(
                "Não consegui acessar o microfone. Verifique Ajustes > "
                "Privacidade e Segurança > Microfone."
            )
            self.feedback.error_sound()

    def _on_stop_recording(self):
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
        window = self._capture_window
        profile = self._capture_profile

        try:
            try:
                text = self.transcriber.transcribe(
                    recording.path,
                    window_title=window.clean_title,
                    profile=profile,
                )
            except Exception as e:
                # Só falhas de ENVIO chegam aqui — um erro na entrega não pode
                # ser confundido com "sem internet" nem reenfileirar o áudio.
                message = friendly_error(e)
                logger.error(f"Erro na transcrição: {e}")

                if is_transient(e):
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

    def _deliver(self, text: str, window: WindowInfo, profile: str):
        """Cola o texto — ou, se o app mudou, guarda na área de transferência."""
        chars = len(text)

        # Histórico ANTES de mexer no clipboard: qualquer coisa que dê errado
        # daqui para a frente já encontra o texto salvo.
        entry = self.history.add(
            text, app=window.app_name, profile=profile, pasted=False
        )
        if self.tray:
            self.tray.refresh()

        if self.config.paste_guard and not is_still_focused(window):
            logger.warning(
                "App mudou durante a transcrição: texto vai para a área de "
                "transferência."
            )
            self.injector.copy(text)
            self.feedback.error_sound()
            self._post_ui(self.overlay.flash_copied, chars)
            self._notify(
                "O aplicativo mudou — texto copiado para a área de transferência."
            )
            return

        pasted = self.injector.paste(text)
        self.history.mark_pasted(entry, pasted)

        if pasted:
            self.feedback.transcription_done()
            self._post_ui(self.overlay.flash_done, chars)
            logger.info(f"Texto transcrito e colado: {chars} chars")
        else:
            self.feedback.error_sound()
            self._post_ui(
                self.overlay.flash_error,
                "Não consegui colar — texto está no histórico",
            )

    # ── Fila de pendentes ───────────────────────────────────────────────
    def _flush_pending_async(self, delay: float = 0.0):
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
                    break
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

    # ── Configurações (processo separado) ───────────────────────────────
    @staticmethod
    def _settings_command(setup: bool) -> list[str]:
        """
        Comando que abre a janela de Configurações.

        Congelado: o próprio binário do .app com --settings (o main() trata o
        argumento antes de qualquer outra coisa). Rodando pelo código-fonte:
        o interpretador atual com settings_app.py.
        """
        if getattr(sys, 'frozen', False):
            args = [sys.executable, "--settings"]
        else:
            script = os.path.join(
                os.path.dirname(os.path.abspath(__file__)), "settings_app.py"
            )
            args = [sys.executable, script]
        if setup:
            args.append("--setup")
        return args

    def _run_settings_process(self, setup: bool = False) -> bool:
        """Abre o diálogo e espera. True se o usuário salvou."""
        command = self._settings_command(setup)
        logger.info(f"Abrindo Configurações: {' '.join(command)}")
        try:
            result = subprocess.run(command, timeout=1800)
            return result.returncode == 0
        except Exception as e:
            logger.error(f"Falha ao abrir as Configurações: {e}")
            self._notify("Não consegui abrir a janela de Configurações.")
            return False

    def _open_settings_async(self):
        """Chamado pelo menu: não pode bloquear o run loop da barra."""
        if self._settings_open:
            logger.debug("Configurações já estão abertas.")
            return

        def worker():
            self._settings_open = True
            try:
                saved = self._run_settings_process(setup=False)
                if saved:
                    self._apply_settings(Config.load())
            finally:
                self._settings_open = False

        threading.Thread(target=worker, daemon=True, name="settings").start()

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

        # O processo de Configurações pode ter limpado o histórico no disco.
        self.history.reload()
        self.history.set_max_items(new_config.history_size)

        if self.overlay:
            self._post_ui(self.overlay.set_enabled, new_config.show_overlay)

        self._set_autostart(new_config.autostart)
        if self.tray:
            self.tray.set_autostart(new_config.autostart)
            self.tray.set_hotkey(new_config.hotkey)

        logger.info("Configurações aplicadas.")

    # ── Autostart (LaunchAgent) ─────────────────────────────────────────
    @staticmethod
    def _autostart_arguments() -> list[str]:
        if getattr(sys, 'frozen', False):
            return [sys.executable]
        script = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "main.py"
        )
        return [sys.executable, script]

    def _toggle_autostart(self):
        self.config.autostart = not self.config.autostart
        self._set_autostart(self.config.autostart)
        self.config.save()
        if self.tray:
            self.tray.set_autostart(self.config.autostart)

    def _set_autostart(self, enable: bool):
        """
        Cria/remove o LaunchAgent em ~/Library/LaunchAgents.
        É o mecanismo suportado pela Apple para "abrir ao iniciar sessão".
        """
        try:
            if enable:
                os.makedirs(os.path.dirname(LAUNCH_AGENT_PATH), exist_ok=True)
                arguments = "".join(
                    f"        <string>{arg}</string>\n"
                    for arg in self._autostart_arguments()
                )
                plist = (
                    '<?xml version="1.0" encoding="UTF-8"?>\n'
                    '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
                    '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
                    '<plist version="1.0">\n'
                    '<dict>\n'
                    '    <key>Label</key>\n'
                    f'    <string>{BUNDLE_ID}</string>\n'
                    '    <key>ProgramArguments</key>\n'
                    '    <array>\n'
                    f'{arguments}'
                    '    </array>\n'
                    '    <key>RunAtLoad</key>\n'
                    '    <true/>\n'
                    '    <key>ProcessType</key>\n'
                    '    <string>Interactive</string>\n'
                    '</dict>\n'
                    '</plist>\n'
                )
                with open(LAUNCH_AGENT_PATH, 'w', encoding='utf-8') as f:
                    f.write(plist)
                subprocess.run(
                    ["launchctl", "load", "-w", LAUNCH_AGENT_PATH],
                    capture_output=True, timeout=10,
                )
                logger.info("Autostart ativado (LaunchAgent).")
            else:
                subprocess.run(
                    ["launchctl", "unload", "-w", LAUNCH_AGENT_PATH],
                    capture_output=True, timeout=10,
                )
                if os.path.exists(LAUNCH_AGENT_PATH):
                    os.unlink(LAUNCH_AGENT_PATH)
                logger.info("Autostart desativado.")
        except Exception as e:
            logger.error(f"Erro ao configurar autostart: {e}")

    # ── Encerramento ────────────────────────────────────────────────────
    def _on_quit(self):
        if self._quitting:
            return
        self._quitting = True
        logger.info("Encerrando VozQMIX...")

        if self.hotkey_manager:
            self.hotkey_manager.stop()
        try:
            leftover = self.recorder.stop()
            if leftover:
                self._discard(leftover.path)
        except Exception:
            pass

    def _cleanup(self):
        if self.overlay:
            self.overlay.destroy()
        release_single_instance()

    # ── Helpers ─────────────────────────────────────────────────────────
    def _post_ui(self, fn, *args):
        """Agenda algo na thread principal (ignora se o HUD nem existe)."""
        if self.overlay and fn:
            run_on_main(fn, *args)

    def _set_state(self, state: str):
        if self.tray:
            self.tray.set_state(state)

    def _notify(self, message: str):
        notify("VozQMIX", message)

    def _finish_idle(self):
        self._set_state("idle")
        if self.hotkey_manager:
            self.hotkey_manager.set_processing(False)

    @staticmethod
    def _discard(path: str):
        try:
            os.unlink(path)
        except OSError:
            pass


def main():
    """Ponto de entrada principal."""
    # O diálogo de Configurações roda como processo separado usando o MESMO
    # binário: precisa ser tratado antes do lock de instância única.
    if "--settings" in sys.argv:
        from settings_app import run_settings
        sys.exit(run_settings(setup="--setup" in sys.argv))

    debug = "--debug" in sys.argv
    setup_logging(debug=debug)

    logger.info("=" * 50)
    logger.info("VozQMIX iniciando...")
    logger.info("=" * 50)

    if not acquire_single_instance():
        notify("VozQMIX", "O VozQMIX já está em execução (veja a barra de menus).")
        return

    try:
        app = AppController()
        app.run()
    except Exception as e:
        logger.exception(f"Erro fatal: {e}")
        notify("VozQMIX - Erro", f"{str(e)[:120]} (veja ~/Library/Logs/VozQMIX)")
    finally:
        release_single_instance()


if __name__ == "__main__":
    main()
