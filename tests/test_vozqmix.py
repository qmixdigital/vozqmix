"""
Testes das partes puras do VozQMIX (sem microfone, sem rede, sem GUI).

Rodar:  python -m unittest discover -s tests -v

Nada aqui toca no %APPDATA% real: histórico e fila de pendentes recebem
diretórios temporários.
"""

import logging
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

import numpy as np
import soundfile as sf

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

import audio_recorder  # noqa: E402
from audio_recorder import AudioRecorder, Recording, SILENCE_RMS  # noqa: E402
from config import Config, PROVIDER_DEFAULTS, _dpapi_decrypt, _dpapi_encrypt  # noqa: E402
from feedback import Feedback  # noqa: E402
from history import History  # noqa: E402
from pending import PendingQueue  # noqa: E402
import text_injector  # noqa: E402
from text_injector import CF_UNICODETEXT, TextInjector  # noqa: E402
from transcriber import (  # noqa: E402
    Transcriber, detect_artifact, uses_short_prompt,
    is_quota_error, parse_retry_seconds,
)
from utils import (  # noqa: E402
    _SharedRotatingFileHandler, friendly_error, is_transient,
)
from window_context import (  # noqa: E402
    PROFILE_CHAT, PROFILE_CODE, PROFILE_DEFAULT, PROFILE_EMAIL,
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

    def test_transient_message_mentions_reenvio(self):
        self.assertIn("reenvio", friendly_error("APIConnectionError: connection"))


class TestPolishGuards(unittest.TestCase):
    """As proteções do pós-processamento (o bug do texto truncado morava aqui)."""

    def setUp(self):
        self.t = Transcriber(api_key="gsk_test", provider="groq",
                             dictionary=["QMIX", "Cloudflare"])

    def test_token_budget_scales_with_text(self):
        short = Transcriber._polish_token_budget("oi" * 10)
        long = Transcriber._polish_token_budget("palavra " * 1000)
        self.assertGreater(long, short)
        # Teto de 8192: subiu de 4096 quando o modelo de limpeza passou a ser
        # de raciocínio e o orçamento precisou cobrir os tokens de "pensar".
        self.assertLessEqual(long, 8192)

    def test_token_budget_covers_long_dictation(self):
        # 5 minutos de fala ≈ 4000+ caracteres: o cálculo antigo (min(2000, ...))
        # cortava a resposta no meio sem avisar.
        text = "palavra " * 700  # ~5600 chars
        self.assertGreater(Transcriber._polish_token_budget(text), 2000)

    def test_rejects_hallucination(self):
        original = "qual o melhor jeito de fazer isso"
        hallucinated = "Existem várias formas! " * 20
        self.assertFalse(Transcriber._looks_sane(original, hallucinated))

    def test_rejects_truncation(self):
        original = "a" * 400
        truncated = "a" * 100
        self.assertFalse(Transcriber._looks_sane(original, truncated))

    def test_accepts_normal_polish(self):
        original = "bom dia tudo bem com voce hoje eu queria falar sobre o projeto"
        polished = "Bom dia, tudo bem com você? Hoje eu queria falar sobre o projeto."
        self.assertTrue(Transcriber._looks_sane(original, polished))

    def test_ate_tres_palavras_nunca_usa_llm(self):
        self.t.post_process = True
        self.assertFalse(self.t._should_polish("abrir o terminal"))
        self.assertFalse(self.t._should_polish("sim"))

    def test_curto_bem_formatado_dispensa_llm(self):
        # O Whisper já devolveu maiúscula e ponto final: o LLM não teria o que
        # fazer e a chamada seria só latência.
        self.t.post_process = True
        self.assertFalse(self.t._should_polish("Vamos testar isso agora."))

    def test_curto_mal_formatado_usa_llm(self):
        self.t.post_process = True
        self.assertTrue(self.t._should_polish("abrir o terminal agora e rodar"))

    def test_long_dictation_uses_llm(self):
        self.t.post_process = True
        self.assertTrue(self.t._should_polish(" ".join(["palavra"] * 30)))

    def test_texto_vazio_nao_usa_llm(self):
        self.t.post_process = True
        self.assertFalse(self.t._should_polish("   "))

    def test_disabled_post_process_never_polishes(self):
        self.t.post_process = False
        self.assertFalse(self.t._should_polish(" ".join(["palavra"] * 50)))


class TestTravaEcoAlucinacao(unittest.TestCase):
    DICIO = ["QMIX", "Jean", "favicon", ".htaccess", "Claude", "home", "hrefs",
             "expirado", "Semrush", "Quiz", "IndexNow", "Guest Post", "Kátia"]

    def det(self, text, weak=False, prompt=None):
        return detect_artifact(text, self.DICIO, prompt, weak)

    def test_lista_do_dicionario_e_descartada(self):
        eco = "QMIX, Jean, favicon, .htaccess, Claude, home, hrefs, expirado, Semrush, Quiz, IndexNow"
        self.assertIsNotNone(self.det(eco))

    def test_eco_do_prompt_curto_e_descartado(self):
        t = Transcriber(api_key="sk-test", provider="openai",
                        model="gpt-4o-transcribe", dictionary=self.DICIO)
        p = t._whisper_prompt("janela")
        self.assertIsNone(p)
        self.assertIsNotNone(self.det("Teste de teste em português do Brasil."))
        self.assertIsNotNone(self.det("context:"))

    def test_prompt_whisper_antigo_continua_com_dicionario(self):
        t = Transcriber(api_key="gsk_test", provider="groq", dictionary=self.DICIO)
        self.assertIn("favicon", t._whisper_prompt(""))
        self.assertFalse(uses_short_prompt("whisper-large-v3-turbo"))
        self.assertTrue(uses_short_prompt("gpt-4o-mini-transcribe"))

    def test_espaco_em_branco_em_audio_fraco(self):
        self.assertIsNotNone(self.det("Espaço em branco.", weak=True))

    def test_espaco_em_branco_em_fala_normal_passa(self):
        self.assertIsNone(self.det("Espaço em branco.", weak=False))

    def test_frases_fantasma(self):
        self.assertIsNotNone(self.det("Legendas pela comunidade Amara.org", weak=True))
        self.assertIsNotNone(self.det("Obrigado por assistir!", weak=True))
        self.assertIsNotNone(self.det(
            "Novas estratégias e ferramentas para otimizar o SEO do seu site.", weak=True))

    def test_frase_normal_com_qmix_passa(self):
        self.assertIsNone(self.det(
            "Peça para a Kátia conferir se a QMIX já publicou a matéria do cliente hoje.", weak=True))
        self.assertIsNone(self.det("Me gere em HTML e abra no meu navegador.", weak=True))
        self.assertIsNone(self.det("Abra a home da QMIX e confira o favicon do site.", weak=False))

    def test_texto_vazio_e_nulo(self):
        self.assertIsNone(self.det(""))


class TestFallbackLimite(unittest.TestCase):
    def setUp(self):
        self.t = Transcriber(api_key="gsk_x", provider="groq",
                             model="whisper-large-v3", post_process=False,
                             fallback_api_key="sk-x", retry_attempts=0,
                             dictionary=["QMIX"])
        self.msgs = []
        self.t.on_fallback = self.msgs.append
        self.calls = []

        def prim(**kw):
            self.calls.append(("groq", kw["model"], "prompt" in kw))
            raise RuntimeError("Error code: 429 - rate_limit_exceeded. Please try again in 14m24s.")

        def fb(**kw):
            self.calls.append(("openai", kw["model"], "prompt" in kw))
            return "Texto pela reserva."

        self.t.client = mock.Mock()
        self.t.client.audio.transcriptions.create.side_effect = prim
        self.t.fallback_client = mock.Mock()
        self.t.fallback_client.audio.transcriptions.create.side_effect = fb
        fd, self.path = tempfile.mkstemp(suffix=".flac"); os.close(fd)
        with open(self.path, "wb") as f:
            f.write(b"x")

    def tearDown(self):
        os.unlink(self.path)

    def test_parse_tempo(self):
        self.assertEqual(parse_retry_seconds("try again in 14m24s"), 864)
        self.assertEqual(parse_retry_seconds("try again in 1h2m3.5s."), 3723.5)
        self.assertIsNone(parse_retry_seconds("sem tempo"))
        self.assertTrue(is_quota_error("Error code: 429"))
        self.assertFalse(is_quota_error("connection reset"))

    def test_429_refaz_na_openai_sem_prompt(self):
        out = self.t.transcribe(self.path, weak_audio=False)
        self.assertEqual(out, "Texto pela reserva.")
        self.assertEqual(self.calls, [("groq", "whisper-large-v3", True),
                                      ("openai", "gpt-4o-transcribe", False)])
        self.assertIn("no limite", self.msgs[0])
        self.assertGreater(self.t._limited_until - time.time(), 800)
        self.assertLess(self.t._limited_until - time.time(), 900)

    def test_durante_o_limite_nao_tenta_groq(self):
        self.t.transcribe(self.path)
        self.calls.clear()
        self.t.transcribe(self.path)
        self.assertEqual([c[0] for c in self.calls], ["openai"])

    def test_sem_reserva_o_429_sobe(self):
        self.t.fallback_client = None
        with self.assertRaises(RuntimeError):
            self.t.transcribe(self.path)

    def test_polish_429_usa_mini_da_openai(self):
        self.t.post_process = True
        self.t.client.chat.completions.create.side_effect = RuntimeError("429 rate_limit_exceeded")
        self.t.fallback_client.chat.completions.create.return_value = mock.Mock(
            choices=[mock.Mock(message=mock.Mock(content="ok"))])
        self.t._create_polish("s", "u", "texto")
        self.assertEqual(
            self.t.fallback_client.chat.completions.create.call_args.kwargs["model"],
            "gpt-4o-mini")


class TestModeloAposentado(unittest.TestCase):
    """
    Guarda de 22/08/2026: a Groq removeu o llama-3.3-70b-versatile e todo
    ditado passou dias voltando cru — sem pontuação, sem dicionário — com o
    erro visível só numa linha de log.
    """

    def _erro_404(self):
        return Exception(
            "Error code: 404 - {'error': {'message': 'The model "
            "`llama-3.3-70b-versatile` does not exist or you do not have "
            "access to it.', 'code': 'model_not_found'}}"
        )

    def test_reconhece_modelo_aposentado(self):
        self.assertTrue(Transcriber._is_model_missing(self._erro_404()))
        self.assertTrue(Transcriber._is_model_missing("model has been deprecated"))
        self.assertFalse(Transcriber._is_model_missing("rate limit exceeded"))
        self.assertFalse(Transcriber._is_model_missing("connection timeout"))

    def test_troca_sozinho_e_avisa(self):
        avisos = []
        t = Transcriber(api_key="gsk_x", post_process=True,
                        post_process_model="llama-3.3-70b-versatile",
                        on_model_changed=lambda a, n: avisos.append((a, n)))

        disponiveis = mock.Mock()
        disponiveis.data = [mock.Mock(id=m) for m in
                            ("whisper-large-v3", "openai/gpt-oss-120b",
                             "openai/gpt-oss-20b")]
        t.client.models.list = mock.Mock(return_value=disponiveis)

        chamadas = []

        def create(**kw):
            chamadas.append(kw["model"])
            if kw["model"] == "llama-3.3-70b-versatile":
                raise self._erro_404()
            resposta = mock.Mock()
            resposta.choices = [mock.Mock(message=mock.Mock(content="Texto limpo."))]
            return resposta

        t.client.chat.completions.create = create
        resultado = t._create_polish("sistema", "usuario", "texto qualquer")

        self.assertEqual(chamadas, ["llama-3.3-70b-versatile", "openai/gpt-oss-120b"])
        self.assertEqual(t.post_process_model, "openai/gpt-oss-120b")
        self.assertEqual(avisos, [("llama-3.3-70b-versatile", "openai/gpt-oss-120b")])
        self.assertEqual(resultado.choices[0].message.content, "Texto limpo.")

    def test_erro_comum_nao_troca_modelo(self):
        t = Transcriber(api_key="gsk_x", post_process=True,
                        post_process_model="openai/gpt-oss-120b")
        t.client.chat.completions.create = mock.Mock(
            side_effect=Exception("Error code: 429 - rate limit"))
        with self.assertRaises(Exception):
            t._create_polish("s", "u", "t")
        self.assertEqual(t.post_process_model, "openai/gpt-oss-120b")

    def test_orcamento_cobre_raciocinio(self):
        """Modelo de raciocínio gasta tokens pensando; sem folga a resposta
        volta cortada (medido: 257 chars viraram 8)."""
        curto = Transcriber._polish_token_budget("oi tudo bem")
        self.assertGreater(curto, 2000, "precisa de folga para o raciocínio")
        longo = Transcriber._polish_token_budget("palavra " * 2000)
        self.assertLessEqual(longo, 8192)
        self.assertGreater(longo, curto)


class TestWhisperPrompt(unittest.TestCase):
    def setUp(self):
        self.t = Transcriber(api_key="gsk_test", dictionary=["QMIX", "Payload"])

    def test_includes_dictionary(self):
        self.assertIn("QMIX", self.t._whisper_prompt(""))

    def test_includes_window_title_when_enabled(self):
        prompt = self.t._whisper_prompt("dr-henrique-bufaical - VS Code")
        self.assertIn("Contexto:", prompt)
        self.assertIn("bufaical", prompt)

    def test_skips_window_title_when_disabled(self):
        self.t.window_context = False
        self.assertNotIn("Contexto:", self.t._whisper_prompt("qualquer coisa"))

    def test_no_prompt_without_context(self):
        t = Transcriber(api_key="gsk_test", dictionary=[])
        self.assertIsNone(t._whisper_prompt(""))

    def test_prompt_is_capped(self):
        t = Transcriber(api_key="gsk_test", dictionary=["palavra"] * 200)
        self.assertLessEqual(len(t._whisper_prompt("titulo")), 400)


class TestProfiles(unittest.TestCase):
    def test_editor_moderno_usa_prosa(self):
        """VS Code/Cursor recebem muito texto corrido (chat com IA, commits),
        então prosa bem pontuada vale mais que o perfil técnico."""
        for exe in ("code.exe", "cursor.exe", "windsurf.exe"):
            with self.subTest(exe=exe):
                win = WindowInfo(hwnd=1, title="main.py - projeto", exe=exe)
                self.assertEqual(resolve_profile(win), PROFILE_DEFAULT)

    def test_ide_tradicional_usa_perfil_tecnico(self):
        win = WindowInfo(hwnd=1, title="Projeto - PyCharm", exe="pycharm64.exe")
        self.assertEqual(resolve_profile(win), PROFILE_CODE)

    def test_terminal(self):
        win = WindowInfo(hwnd=1, title="PowerShell", exe="windowsterminal.exe")
        self.assertEqual(resolve_profile(win), PROFILE_CODE)

    def test_browser_whatsapp(self):
        win = WindowInfo(hwnd=1, title="WhatsApp Web", exe="chrome.exe")
        self.assertEqual(resolve_profile(win), PROFILE_CHAT)

    def test_browser_gmail(self):
        win = WindowInfo(
            hwnd=1, title="Caixa de entrada - Gmail - Google Chrome",
            exe="chrome.exe",
        )
        self.assertEqual(resolve_profile(win), PROFILE_EMAIL)

    def test_browser_generico_fica_no_padrao(self):
        win = WindowInfo(hwnd=1, title="Notícias do dia", exe="msedge.exe")
        self.assertEqual(resolve_profile(win), PROFILE_DEFAULT)

    def test_app_desconhecido(self):
        win = WindowInfo(hwnd=1, title="Programa X", exe="qualquer.exe")
        self.assertEqual(resolve_profile(win), PROFILE_DEFAULT)

    def test_janela_vazia(self):
        self.assertEqual(resolve_profile(WindowInfo()), PROFILE_DEFAULT)

    def test_clean_title_remove_sufixo_do_navegador(self):
        win = WindowInfo(title="Meu projeto - Google Chrome", exe="chrome.exe")
        self.assertEqual(win.clean_title, "Meu projeto")

    def test_app_name(self):
        self.assertEqual(WindowInfo(exe="code.exe").app_name, "code")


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
        self.assertEqual(len(h.items()), 2)

    def test_respects_cap(self):
        h = History(max_items=3, path=self.path)
        for i in range(10):
            h.add(f"texto {i}")
        self.assertEqual(len(h.items()), 3)
        self.assertEqual(h.latest().text, "texto 9")

    def test_persists_between_instances(self):
        h = History(max_items=5, path=self.path)
        h.add("sobrevive ao restart", app="code", profile=PROFILE_CODE)
        reloaded = History(max_items=5, path=self.path)
        self.assertEqual(reloaded.latest().text, "sobrevive ao restart")
        self.assertEqual(reloaded.latest().app, "code")

    def test_disabled_history_writes_nothing(self):
        h = History(max_items=0, path=self.path)
        h.add("não deveria gravar")
        self.assertEqual(h.items(), [])
        self.assertFalse(os.path.exists(self.path))

    def test_clear(self):
        h = History(max_items=5, path=self.path)
        h.add("algo")
        h.clear()
        self.assertEqual(h.items(), [])
        self.assertFalse(os.path.exists(self.path))

    def test_add_devolve_entrada_e_mark_pasted_persiste(self):
        """O texto é salvo antes da colagem; o resultado é atualizado depois."""
        h = History(max_items=5, path=self.path)
        entry = h.add("texto salvo antes de colar", pasted=False)
        self.assertIsNotNone(entry)
        self.assertFalse(h.latest().pasted)

        h.mark_pasted(entry, True)
        self.assertTrue(History(max_items=5, path=self.path).latest().pasted)

    def test_mark_pasted_com_none_nao_quebra(self):
        h = History(max_items=0, path=self.path)
        h.mark_pasted(h.add("ignorado"), True)  # add devolve None

    def test_preview_marca_nao_colado(self):
        h = History(max_items=5, path=self.path)
        h.add("texto que ficou no clipboard", pasted=False)
        self.assertIn("⚠", h.latest().preview())

    def test_preview_trunca(self):
        h = History(max_items=5, path=self.path)
        h.add("palavra " * 50)
        self.assertLessEqual(len(h.latest().preview(width=42)), 50)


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
        stored = self.queue.add(original, {"profile": PROFILE_CODE, "app": "code"})

        self.assertIsNotNone(stored)
        self.assertFalse(os.path.exists(original))
        self.assertTrue(os.path.exists(stored))

        items = self.queue.items()
        self.assertEqual(len(items), 1)
        path, meta = items[0]
        self.assertEqual(meta["profile"], PROFILE_CODE)
        self.assertIn("queued_at", meta)

    def test_remove_apaga_audio_e_sidecar(self):
        stored = self.queue.add(self._fake_audio(), {})
        self.queue.remove(stored)
        self.assertEqual(self.queue.count(), 0)
        self.assertFalse(os.path.exists(stored + '.json'))

    def test_add_de_arquivo_inexistente(self):
        self.assertIsNone(self.queue.add("nao-existe.flac", {}))

    def test_count(self):
        self.queue.add(self._fake_audio(), {})
        self.assertEqual(self.queue.count(), 1)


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
        self.assertTrue(flac_path.endswith('.flac'))

        data, rate = sf.read(flac_path)
        self.assertEqual(rate, 16000)
        self.assertEqual(len(data), 16000)

        self.recorder.audio_format = "wav"
        wav_path = self.recorder._write_audio(audio)
        self.written.append(wav_path)
        self.assertLess(os.path.getsize(flac_path), os.path.getsize(wav_path))

    def test_formato_invalido_cai_para_wav(self):
        path = AudioRecorder(audio_format="xyz")._write_audio(self._one_second_of_tone())
        self.written.append(path)
        self.assertTrue(path.endswith('.wav'))

    def test_stop_sem_start_nao_quebra(self):
        self.assertIsNone(AudioRecorder().stop())

    def test_recording_detecta_saturacao(self):
        """Guarda de 22/08/2026: 80% das gravações estavam distorcidas e nada
        avisava — a qualidade da transcrição caiu em silêncio por dias."""
        limpo = Recording(path="x", duration=5.0, rms=0.06, peak=0.62,
                          clipped_ratio=0.0)
        pico_isolado = Recording(path="x", duration=5.0, rms=0.09, peak=1.0,
                                 clipped_ratio=0.001)
        distorcido = Recording(path="x", duration=5.0, rms=0.12, peak=1.0,
                               clipped_ratio=0.08)
        self.assertFalse(limpo.is_clipped)
        self.assertFalse(pico_isolado.is_clipped,
                         "consoante explosiva isolada não é distorção")
        self.assertTrue(distorcido.is_clipped)

    def test_recording_detecta_silencio(self):
        quieto = Recording(path="x", duration=2.0, rms=SILENCE_RMS / 2, peak=0.001)
        falando = Recording(path="x", duration=2.0, rms=0.05, peak=0.4)
        self.assertTrue(quieto.is_silent)
        self.assertFalse(falando.is_silent)


class TestResolucaoDoMicrofone(unittest.TestCase):
    """
    Guarda de regressão de 15/08/2026: nada gravava, com
    "Error querying device 40" a cada tentativa.

    O índice do PortAudio não é estável — conectar um fone Bluetooth ou
    tirar um microfone USB renumera tudo, e o índice salvo na configuração
    passa a apontar para nada (ou, pior, para outro aparelho).
    """

    def _com_dispositivos(self, dispositivos, indice_valido=None):
        """dispositivos = [(indice, nome)] disponíveis agora."""
        def fake_query(indice=None):
            for i, nome in dispositivos:
                if i == indice:
                    return {'name': nome, 'max_input_channels': 2}
            raise ValueError(f"Error querying device {indice}")

        p1 = mock.patch.object(audio_recorder.sd, 'query_devices',
                               side_effect=fake_query)
        p2 = mock.patch.object(AudioRecorder, 'list_devices',
                               staticmethod(lambda: dispositivos))
        p1.start(); p2.start()
        self.addCleanup(p1.stop); self.addCleanup(p2.stop)

    def test_indice_valido_e_mantido(self):
        self._com_dispositivos([(3, "Microfone (Realtek)")])
        rec = AudioRecorder(device=3, device_name="Microfone (Realtek)")
        self.assertEqual(rec.resolve_device(), 3)

    def test_indice_sumiu_encontra_pelo_nome(self):
        """O caso real: índice 40 sumiu, o aparelho continua no sistema."""
        self._com_dispositivos([(1, "Microfone (Realtek)"), (7, "Headset USB")])
        rec = AudioRecorder(device=40, device_name="Headset USB")
        self.assertEqual(rec.resolve_device(), 7)

    def test_indice_agora_e_outro_aparelho(self):
        """Pior caso: o índice existe, mas virou outro microfone."""
        self._com_dispositivos([(40, "Webcam"), (2, "Headset USB")])
        rec = AudioRecorder(device=40, device_name="Headset USB")
        self.assertEqual(rec.resolve_device(), 2)

    def test_sem_nome_e_indice_invalido_cai_no_padrao(self):
        self._com_dispositivos([(1, "Microfone (Realtek)")])
        rec = AudioRecorder(device=40, device_name="")
        self.assertIsNone(rec.resolve_device())

    def test_aparelho_sumiu_de_vez_cai_no_padrao(self):
        self._com_dispositivos([(1, "Microfone (Realtek)")])
        rec = AudioRecorder(device=40, device_name="Headset que foi embora")
        self.assertIsNone(rec.resolve_device())

    def test_padrao_do_sistema_continua_padrao(self):
        self._com_dispositivos([(1, "Microfone (Realtek)")])
        self.assertIsNone(AudioRecorder(device=None).resolve_device())

    def test_avisa_quando_troca(self):
        avisos = []
        self._com_dispositivos([(1, "Microfone (Realtek)")])
        rec = AudioRecorder(device=40, device_name="Headset sumido",
                            on_device_changed=avisos.append)
        rec.resolve_device()
        self.assertEqual(len(avisos), 1)
        self.assertIn("padrão", avisos[0].lower())


class TestPrazoDoDriverDeAudio(unittest.TestCase):
    """Driver de áudio travado deve virar erro com prazo, nunca congelar."""

    def setUp(self):
        for nome, valor in (("OPEN_TIMEOUT_SECONDS", 0.3),
                            ("CLOSE_TIMEOUT_SECONDS", 0.3),
                            ("LOCK_TIMEOUT_SECONDS", 0.5)):
            p = mock.patch.object(audio_recorder, nome, valor)
            p.start(); self.addCleanup(p.stop)

    def test_abrir_travado_levanta_erro_e_libera_o_estado(self):
        import threading
        solta = threading.Event()
        self.addCleanup(solta.set)
        p = mock.patch.object(audio_recorder.sd, 'InputStream',
                              side_effect=lambda **kw: solta.wait(5))
        p.start(); self.addCleanup(p.stop)
        rec = AudioRecorder(device=None)
        with self.assertRaises(audio_recorder.AudioTimeoutError):
            rec.start()
        self.assertFalse(rec.is_recording)
        self.assertIsNone(rec._stream)

    def test_fechar_travado_nao_prende_o_stop(self):
        import threading
        solta = threading.Event()
        self.addCleanup(solta.set)
        stream = mock.Mock()
        stream.stop.side_effect = lambda: solta.wait(5)
        rec = AudioRecorder(device=None)
        rec._stream = stream
        rec._is_recording = True
        with self.assertRaises(audio_recorder.AudioTimeoutError):
            rec.stop()
        self.assertIsNone(rec._stream)
        self.assertFalse(rec.is_recording)


class TestFeedbackCache(unittest.TestCase):
    def test_reusa_som_do_cache(self):
        fb = Feedback(sounds_enabled=True, volume=0.2)
        calls = []

        def builder():
            calls.append(1)
            return b'wav'

        fb._get_sound("start", builder)
        fb._get_sound("start", builder)
        self.assertEqual(len(calls), 1)

    def test_sons_diferentes_convivem_no_cache(self):
        """O bug antigo: cada som novo apagava o anterior do cache."""
        fb = Feedback(sounds_enabled=True, volume=0.2)
        fb._get_sound("start", lambda: b'a')
        fb._get_sound("stop", lambda: b'b')

        calls = []

        def builder():
            calls.append(1)
            return b'a'

        fb._get_sound("start", builder)
        self.assertEqual(calls, [])

    def test_mudanca_de_volume_regenera(self):
        fb = Feedback(sounds_enabled=True, volume=0.2)
        fb._get_sound("start", lambda: b'baixo')
        fb.volume = 0.8
        self.assertEqual(fb._get_sound("start", lambda: b'alto'), b'alto')


class TestLogRotation(unittest.TestCase):
    """Rotação do log não pode perder mensagens quando o arquivo está travado
    por outra instância do app (acontece ao abrir o VozQMIX duas vezes)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        logging.getLogger('vqx_test_rot').handlers.clear()
        self.tmp.cleanup()

    def _log_lines(self, path, handler_name, locked: bool):
        handler = _SharedRotatingFileHandler(
            path, maxBytes=200, backupCount=2, encoding='utf-8'
        )
        log = logging.getLogger(handler_name)
        log.setLevel(logging.INFO)
        log.addHandler(handler)

        locker = open(path, 'a', encoding='utf-8') if locked else None
        try:
            for i in range(40):
                log.info(f"linha {i} com texto suficiente para forcar rotacao")
            handler.flush()
        finally:
            if locker:
                locker.close()
            log.removeHandler(handler)
            handler.close()

        with open(path, encoding='utf-8') as f:
            return f.read()

    def test_continua_logando_com_arquivo_travado(self):
        path = os.path.join(self.tmp.name, 'travado.log')
        content = self._log_lines(path, 'vqx_test_rot', locked=True)
        self.assertIn("linha 39", content)

    def test_rotaciona_normalmente_quando_livre(self):
        path = os.path.join(self.tmp.name, 'livre.log')
        self._log_lines(path, 'vqx_test_rot2', locked=False)
        self.assertTrue(os.path.exists(path + '.1'))


class TestClipboardSafety(unittest.TestCase):
    """
    Guarda de regressão da investigação de 29/07/2026.

    Enumerar todos os formatos da área de transferência e tratar cada handle
    como HGLOBAL é uso indevido da API do Windows: CF_BITMAP, CF_PALETTE e
    CF_ENHMETAFILE devolvem handles do GDI, e pedir formatos derivados no
    meio da enumeração muda a área de transferência durante a própria
    iteração. Estes testes provam qual caminho cada modo percorre, sem
    tocar na área de transferência real.
    """

    def _fakes(self, injector):
        """Substitui as chamadas Win32 por dublês que registram o uso."""
        chamadas = {"enum": 0, "formatos_pedidos": [], "disponivel": 0}

        def fake_is_available(fmt):
            chamadas["disponivel"] += 1
            return 1

        def fake_open(_hwnd):
            return 1

        def fake_enum(fmt):
            chamadas["enum"] += 1
            return 13 if fmt == 0 else 0  # devolve CF_UNICODETEXT e encerra

        def fake_get_data(fmt):
            chamadas["formatos_pedidos"].append(fmt)
            return 4242  # handle de mentira

        patches = [
            mock.patch.object(text_injector.user32, 'IsClipboardFormatAvailable',
                              side_effect=fake_is_available),
            mock.patch.object(text_injector.user32, 'OpenClipboard',
                              side_effect=fake_open),
            mock.patch.object(text_injector.user32, 'CloseClipboard',
                              return_value=1),
            mock.patch.object(text_injector.user32, 'EnumClipboardFormats',
                              side_effect=fake_enum),
            mock.patch.object(text_injector.user32, 'GetClipboardData',
                              side_effect=fake_get_data),
            mock.patch.object(text_injector.kernel32, 'GlobalSize',
                              return_value=10),
            mock.patch.object(text_injector.kernel32, 'GlobalLock',
                              return_value=0),  # 0 encerra sem ler memória
            mock.patch.object(text_injector.kernel32, 'GlobalUnlock',
                              return_value=1),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return chamadas

    def test_modo_seguro_nao_enumera_formatos(self):
        injector = TextInjector(preserve_all_formats=False)
        chamadas = self._fakes(injector)

        injector._snapshot_clipboard()

        self.assertEqual(chamadas["enum"], 0,
                         "modo seguro não pode enumerar formatos")
        self.assertEqual(chamadas["formatos_pedidos"], [CF_UNICODETEXT],
                         "modo seguro deve pedir só o texto")
        self.assertGreater(chamadas["disponivel"], 0,
                           "deve perguntar antes com IsClipboardFormatAvailable")

    def test_modo_completo_enumera(self):
        injector = TextInjector(preserve_all_formats=True)
        chamadas = self._fakes(injector)

        injector._snapshot_clipboard()

        self.assertGreater(chamadas["enum"], 0,
                           "modo completo enumera (por isso é o suspeito)")

    def test_padrao_e_o_modo_seguro(self):
        self.assertFalse(TextInjector().preserve_all_formats)
        self.assertFalse(Config().preserve_clipboard)

    def test_sem_texto_nao_abre_a_area_de_transferencia(self):
        injector = TextInjector(preserve_all_formats=False)
        aberturas = {"n": 0}

        def conta_abertura(_hwnd):
            aberturas["n"] += 1
            return 1

        for alvo, subst in (
            ('IsClipboardFormatAvailable', lambda fmt: 0),
            ('OpenClipboard', conta_abertura),
        ):
            p = mock.patch.object(text_injector.user32, alvo, side_effect=subst)
            p.start()
            self.addCleanup(p.stop)

        self.assertIsNone(injector._snapshot_clipboard())
        self.assertEqual(aberturas["n"], 0)


class TestDialogVisibility(unittest.TestCase):
    """
    Guarda de regressão do bug de 29/07/2026: as Configurações abriam e
    fechavam na mesma hora.

    Causa: o root do app é escondido (withdraw) e os diálogos eram marcados
    com transient() nele. Pela regra do Tk, janela transient acompanha o
    estado do mestre — mestre escondido, filha escondida.

    O teste anterior não pegou isso porque acionava os botões por código,
    sem nunca perguntar se a janela estava de fato na tela. Agora pergunta:
    winfo_viewable() é o que diz se ela apareceu.
    """

    def setUp(self):
        import tkinter as tk
        self.tk = tk
        self.tmp = tempfile.TemporaryDirectory()
        self.root = tk.Tk()
        self.root.withdraw()      # exatamente como o app roda

    def tearDown(self):
        try:
            self.root.destroy()
        except Exception:
            pass
        self.tmp.cleanup()

    def _config(self):
        cfg = Config()
        cfg._config_path = os.path.join(self.tmp.name, 'config.json')
        cfg.api_key = "gsk_teste"
        return cfg

    def _medir(self, dialog):
        """Abre o diálogo, mede a visibilidade e fecha."""
        medido = {}

        def checar():
            win = getattr(dialog, 'root', None)
            if win is None:
                medido['erro'] = "diálogo não criou janela"
                return
            medido['viewable'] = win.winfo_viewable()
            medido['state'] = win.state()
            win.destroy()

        self.root.after(400, checar)
        dialog.show()
        return medido

    def test_configuracoes_aparecem_na_tela(self):
        from ui_dialogs import SettingsDialog
        dialog = SettingsDialog(
            master=self.root, config=self._config(),
            audio_devices=[(0, "Microfone de teste")],
        )
        medido = self._medir(dialog)
        self.assertNotIn('erro', medido)
        self.assertEqual(medido.get('state'), 'normal',
                         "a janela não pode nascer withdrawn")
        self.assertEqual(medido.get('viewable'), 1,
                         "as Configurações precisam aparecer na tela")

    def test_setup_inicial_aparece_na_tela(self):
        """Sem isto, uma instalação nova não conseguiria digitar a chave."""
        from ui_dialogs import SetupDialog
        dialog = SetupDialog(master=self.root)
        medido = self._medir(dialog)
        self.assertNotIn('erro', medido)
        self.assertEqual(medido.get('state'), 'normal')
        self.assertEqual(medido.get('viewable'), 1)


class TestConfigDefaults(unittest.TestCase):
    def test_novos_campos_tem_padrao(self):
        c = Config()
        self.assertEqual(c.audio_format, "flac")
        self.assertTrue(c.warm_connection)
        self.assertTrue(c.paste_guard)
        self.assertTrue(c.smart_profiles)
        self.assertTrue(c.window_context)
        self.assertTrue(c.show_overlay)
        self.assertEqual(c.history_size, 20)
        self.assertGreater(c.min_words_post_process, 0)

    def test_dpapi_round_trip(self):
        secret = "gsk_chave_de_teste_123"
        self.assertEqual(_dpapi_decrypt(_dpapi_encrypt(secret)), secret)

    def test_provider_defaults_completos(self):
        for provider, data in PROVIDER_DEFAULTS.items():
            with self.subTest(provider=provider):
                for field in ("base_url", "model", "post_model", "key_prefix"):
                    self.assertIn(field, data)

    def test_modelo_padrao_e_o_mais_preciso(self):
        """O turbo erra mais em palavra curta do português; o padrão é o large-v3."""
        self.assertEqual(Config().model, "whisper-large-v3")
        self.assertEqual(PROVIDER_DEFAULTS["groq"]["model"], "whisper-large-v3")

    def test_dropdown_lista_o_recomendado_primeiro(self):
        from ui_dialogs import MODEL_HINTS, PROVIDER_MODELS
        self.assertEqual(PROVIDER_MODELS["groq"][0], "whisper-large-v3")
        for model in PROVIDER_MODELS["groq"]:
            self.assertIn(model, MODEL_HINTS)


if __name__ == '__main__':
    unittest.main(verbosity=2)
