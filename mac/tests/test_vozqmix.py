"""
Testes das partes puras do VozQMIX macOS (sem microfone, sem rede, sem GUI).

Rodar:  python3 -m unittest discover -s tests -v

Os módulos testados aqui não importam AppKit/Quartz no topo — as chamadas
nativas ficam dentro das funções, de propósito, para que esta bateria rode
inclusive fora do macOS durante o desenvolvimento.

Nada aqui toca em ~/Library real: histórico e fila de pendentes recebem
diretórios temporários.
"""

import logging
import os
import sys
import tempfile
import unittest

import numpy as np
import soundfile as sf

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

from audio_recorder import AudioRecorder, Recording, SILENCE_RMS  # noqa: E402
from config import PROVIDER_DEFAULTS, Config  # noqa: E402
from feedback import Feedback  # noqa: E402
from history import History  # noqa: E402
from pending import PendingQueue  # noqa: E402
from transcriber import Transcriber  # noqa: E402
from utils import (  # noqa: E402
    _SharedRotatingFileHandler, friendly_error, is_transient,
)
from window_context import (  # noqa: E402
    PROFILE_CHAT, PROFILE_CODE, PROFILE_DEFAULT, PROFILE_DOC, PROFILE_EMAIL,
    WindowInfo, resolve_profile,
)


class TestErrorClassification(unittest.TestCase):
    def test_auth_error_is_friendly_and_permanent(self):
        self.assertIn("inválida", friendly_error("AuthenticationError: 401"))
        self.assertFalse(is_transient("AuthenticationError: 401"))

    def test_network_errors_are_transient(self):
        for err in ("APIConnectionError: connection failed",
                    "Read timed out",
                    "HTTP 503 Service Unavailable",
                    "RateLimitError: 429"):
            with self.subTest(err=err):
                self.assertTrue(is_transient(err))


class TestPolishGuards(unittest.TestCase):
    def setUp(self):
        self.t = Transcriber(api_key="gsk_test", provider="groq",
                             dictionary=["QMIX", "Cloudflare"])

    def test_token_budget_covers_long_dictation(self):
        text = "palavra " * 700
        self.assertGreater(Transcriber._polish_token_budget(text), 2000)
        self.assertLessEqual(Transcriber._polish_token_budget(text), 4096)

    def test_rejects_hallucination(self):
        self.assertFalse(Transcriber._looks_sane(
            "qual o melhor jeito de fazer isso", "Existem várias formas! " * 20
        ))

    def test_rejects_truncation(self):
        self.assertFalse(Transcriber._looks_sane("a" * 400, "a" * 100))

    def test_accepts_normal_polish(self):
        self.assertTrue(Transcriber._looks_sane(
            "bom dia tudo bem com voce hoje eu queria falar sobre o projeto",
            "Bom dia, tudo bem com você? Hoje eu queria falar sobre o projeto.",
        ))

    def test_ate_tres_palavras_nunca_usa_llm(self):
        self.t.post_process = True
        self.assertFalse(self.t._should_polish("abrir o terminal"))

    def test_curto_bem_formatado_dispensa_llm(self):
        self.t.post_process = True
        self.assertFalse(self.t._should_polish("Vamos testar isso agora."))

    def test_curto_mal_formatado_usa_llm(self):
        self.t.post_process = True
        self.assertTrue(self.t._should_polish("abrir o terminal agora e rodar"))

    def test_long_dictation_uses_llm(self):
        self.t.post_process = True
        self.assertTrue(self.t._should_polish(" ".join(["palavra"] * 30)))

    def test_regra_de_homofonos_esta_no_prompt(self):
        """Erro clássico do ditado em português (e/é) precisa ser corrigível."""
        import inspect
        source = inspect.getsource(Transcriber._polish)
        self.assertIn("homófonos", source)


class TestWhisperPrompt(unittest.TestCase):
    def setUp(self):
        self.t = Transcriber(api_key="gsk_test", dictionary=["QMIX", "Payload"])

    def test_includes_dictionary(self):
        self.assertIn("QMIX", self.t._whisper_prompt(""))

    def test_includes_window_title_when_enabled(self):
        self.assertIn("Contexto:", self.t._whisper_prompt("projeto - VS Code"))

    def test_skips_window_title_when_disabled(self):
        self.t.window_context = False
        self.assertNotIn("Contexto:", self.t._whisper_prompt("qualquer coisa"))

    def test_prompt_is_capped(self):
        t = Transcriber(api_key="gsk_test", dictionary=["palavra"] * 200)
        self.assertLessEqual(len(t._whisper_prompt("titulo")), 400)


class TestProfilesMac(unittest.TestCase):
    """Perfis por bundle identifier — a identidade de app no macOS."""

    def test_terminal(self):
        win = WindowInfo(pid=1, bundle_id="com.apple.terminal", name="Terminal")
        self.assertEqual(resolve_profile(win), PROFILE_CODE)

    def test_iterm(self):
        win = WindowInfo(pid=1, bundle_id="com.googlecode.iterm2", name="iTerm2")
        self.assertEqual(resolve_profile(win), PROFILE_CODE)

    def test_jetbrains_com_sufixo(self):
        win = WindowInfo(pid=1, bundle_id="com.jetbrains.pycharm.ce",
                         name="PyCharm")
        self.assertEqual(resolve_profile(win), PROFILE_CODE)

    def test_vscode_usa_prosa(self):
        """VS Code recebe muito texto corrido (chat com IA, commits)."""
        win = WindowInfo(pid=1, bundle_id="com.microsoft.vscode", name="Code")
        self.assertEqual(resolve_profile(win), PROFILE_DEFAULT)

    def test_whatsapp_nativo(self):
        win = WindowInfo(pid=1, bundle_id="net.whatsapp.whatsapp",
                         name="WhatsApp")
        self.assertEqual(resolve_profile(win), PROFILE_CHAT)

    def test_safari_com_gmail_no_titulo(self):
        win = WindowInfo(pid=1, bundle_id="com.apple.safari", name="Safari",
                         title="Caixa de entrada - Gmail")
        self.assertEqual(resolve_profile(win), PROFILE_EMAIL)

    def test_safari_generico_fica_no_padrao(self):
        win = WindowInfo(pid=1, bundle_id="com.apple.safari", name="Safari",
                         title="Notícias do dia")
        self.assertEqual(resolve_profile(win), PROFILE_DEFAULT)

    def test_mail_nativo(self):
        win = WindowInfo(pid=1, bundle_id="com.apple.mail", name="Mail")
        self.assertEqual(resolve_profile(win), PROFILE_EMAIL)

    def test_notas(self):
        win = WindowInfo(pid=1, bundle_id="com.apple.notes", name="Notas")
        self.assertEqual(resolve_profile(win), PROFILE_DOC)

    def test_app_desconhecido(self):
        win = WindowInfo(pid=1, bundle_id="com.exemplo.app", name="Exemplo")
        self.assertEqual(resolve_profile(win), PROFILE_DEFAULT)

    def test_sem_titulo_nao_quebra(self):
        """Sem permissão de Gravação de Tela o título vem vazio."""
        win = WindowInfo(pid=1, bundle_id="com.apple.safari", name="Safari",
                         title="")
        self.assertEqual(resolve_profile(win), PROFILE_DEFAULT)
        self.assertEqual(win.clean_title, "")

    def test_app_name_cai_para_o_bundle(self):
        self.assertEqual(WindowInfo(bundle_id="com.apple.mail").app_name, "mail")
        self.assertEqual(WindowInfo(name="Mail").app_name, "Mail")

    def test_clean_title_remove_sufixo(self):
        win = WindowInfo(title="Meu projeto - Safari", bundle_id="com.apple.safari")
        self.assertEqual(win.clean_title, "Meu projeto")


class TestHistory(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, 'history.json')

    def tearDown(self):
        self.tmp.cleanup()

    def test_add_and_order(self):
        h = History(max_items=5, path=self.path)
        h.add("primeiro")
        h.add("segundo")
        self.assertEqual(h.latest().text, "segundo")

    def test_respects_cap(self):
        h = History(max_items=3, path=self.path)
        for i in range(10):
            h.add(f"texto {i}")
        self.assertEqual(len(h.items()), 3)

    def test_persists_between_instances(self):
        h = History(max_items=5, path=self.path)
        h.add("sobrevive ao restart", app="Terminal", profile=PROFILE_CODE)
        self.assertEqual(
            History(max_items=5, path=self.path).latest().app, "Terminal"
        )

    def test_add_devolve_entrada_e_mark_pasted_persiste(self):
        h = History(max_items=5, path=self.path)
        entry = h.add("texto salvo antes de colar", pasted=False)
        h.mark_pasted(entry, True)
        self.assertTrue(History(max_items=5, path=self.path).latest().pasted)

    def test_reload_pega_limpeza_feita_por_outro_processo(self):
        """A janela de Configurações roda em outro processo e pode limpar."""
        h = History(max_items=5, path=self.path)
        h.add("algo")
        History(max_items=5, path=self.path).clear()  # "outro processo"
        h.reload()
        self.assertEqual(h.items(), [])

    def test_disabled_history_writes_nothing(self):
        h = History(max_items=0, path=self.path)
        h.add("não deveria gravar")
        self.assertFalse(os.path.exists(self.path))


class TestPendingQueue(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.queue = PendingQueue(directory=os.path.join(self.tmp.name, 'pending'))

    def tearDown(self):
        self.tmp.cleanup()

    def _fake_audio(self) -> str:
        path = os.path.join(self.tmp.name, 'audio.flac')
        with open(path, 'wb') as f:
            f.write(b'fake audio bytes')
        return path

    def test_add_moves_file_and_keeps_meta(self):
        original = self._fake_audio()
        stored = self.queue.add(original, {"profile": PROFILE_CODE, "app": "Terminal"})
        self.assertFalse(os.path.exists(original))
        self.assertEqual(self.queue.items()[0][1]["app"], "Terminal")

    def test_remove_apaga_audio_e_sidecar(self):
        stored = self.queue.add(self._fake_audio(), {})
        self.queue.remove(stored)
        self.assertEqual(self.queue.count(), 0)


class TestAudioWriting(unittest.TestCase):
    def setUp(self):
        self.recorder = AudioRecorder(sample_rate=16000)
        self.written: list[str] = []

    def tearDown(self):
        for path in self.written:
            try:
                os.unlink(path)
            except OSError:
                pass

    def _one_second_of_tone(self) -> np.ndarray:
        t = np.linspace(0, 1, 16000, endpoint=False)
        return (np.sin(2 * np.pi * 220 * t) * 8000).astype(np.int16).reshape(-1, 1)

    def test_flac_e_legivel_e_menor_que_wav(self):
        audio = self._one_second_of_tone()

        self.recorder.audio_format = "flac"
        flac_path = self.recorder._write_audio(audio)
        self.written.append(flac_path)
        data, rate = sf.read(flac_path)
        self.assertEqual(rate, 16000)
        self.assertEqual(len(data), 16000)

        self.recorder.audio_format = "wav"
        wav_path = self.recorder._write_audio(audio)
        self.written.append(wav_path)
        self.assertLess(os.path.getsize(flac_path), os.path.getsize(wav_path))

    def test_stop_sem_start_nao_quebra(self):
        self.assertIsNone(AudioRecorder().stop())

    def test_recording_detecta_silencio(self):
        """Microfone negado no macOS entrega silêncio, não erro."""
        quieto = Recording(path="x", duration=2.0, rms=SILENCE_RMS / 2, peak=0.001)
        self.assertTrue(quieto.is_silent)
        self.assertFalse(
            Recording(path="x", duration=2.0, rms=0.05, peak=0.4).is_silent
        )


class TestFeedbackCache(unittest.TestCase):
    def test_sons_diferentes_convivem_no_cache(self):
        fb = Feedback(sounds_enabled=True, volume=0.2)
        fb._get_sound("start", lambda: b'a')
        fb._get_sound("stop", lambda: b'b')

        calls = []
        fb._get_sound("start", lambda: calls.append(1) or b'a')
        self.assertEqual(calls, [])

    def test_mudanca_de_volume_regenera(self):
        fb = Feedback(sounds_enabled=True, volume=0.2)
        fb._get_sound("start", lambda: b'baixo')
        fb.volume = 0.8
        self.assertEqual(fb._get_sound("start", lambda: b'alto'), b'alto')


class TestLogRotation(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        logging.getLogger('vqx_test_rot').handlers.clear()
        self.tmp.cleanup()

    def test_continua_logando_com_arquivo_travado(self):
        path = os.path.join(self.tmp.name, 'travado.log')
        handler = _SharedRotatingFileHandler(
            path, maxBytes=200, backupCount=2, encoding='utf-8'
        )
        log = logging.getLogger('vqx_test_rot')
        log.setLevel(logging.INFO)
        log.addHandler(handler)

        locker = open(path, 'a', encoding='utf-8')
        try:
            for i in range(40):
                log.info(f"linha {i} com texto suficiente para forcar rotacao")
            handler.flush()
        finally:
            locker.close()
            log.removeHandler(handler)
            handler.close()

        with open(path, encoding='utf-8') as f:
            self.assertIn("linha 39", f.read())


class TestConfigDefaults(unittest.TestCase):
    def test_novos_campos_tem_padrao(self):
        c = Config()
        self.assertEqual(c.audio_format, "flac")
        self.assertTrue(c.paste_guard)
        self.assertTrue(c.smart_profiles)
        self.assertTrue(c.show_overlay)
        self.assertEqual(c.history_size, 20)

    def test_modelo_padrao_e_o_mais_preciso(self):
        self.assertEqual(Config().model, "whisper-large-v3")
        self.assertEqual(PROVIDER_DEFAULTS["groq"]["model"], "whisper-large-v3")

    def test_hotkey_padrao_nao_usa_command(self):
        """⌘+letra é atalho em praticamente todo app do macOS."""
        self.assertNotIn("cmd", Config().hotkey)

    def test_chave_nao_vai_para_o_json(self):
        """A chave mora no Keychain; o JSON não pode conter o campo."""
        import dataclasses
        data = dataclasses.asdict(Config(api_key="gsk_segredo"))
        data.pop('_config_path', None)
        secret = data.pop('api_key', None)
        self.assertEqual(secret, "gsk_segredo")
        self.assertNotIn("gsk_segredo", str(data))


if __name__ == '__main__':
    unittest.main(verbosity=2)
