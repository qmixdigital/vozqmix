"""
VozQMIX - Gerenciamento de configuração.
Armazena configurações em %APPDATA%/VozQMIX/config.json.
A API key é criptografada usando Windows DPAPI.
"""

import json
import os
import ctypes
import ctypes.wintypes
import base64
import logging
from dataclasses import dataclass, field, asdict

from utils import get_appdata_dir

logger = logging.getLogger(__name__)

# Windows DPAPI structures
_crypt32 = ctypes.windll.crypt32
_kernel32 = ctypes.windll.kernel32


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ('cbData', ctypes.wintypes.DWORD),
        ('pbData', ctypes.POINTER(ctypes.c_byte)),
    ]


def _dpapi_encrypt(data: str) -> str:
    """Criptografa string usando Windows DPAPI. Retorna base64."""
    try:
        encoded = data.encode('utf-8')
        input_blob = _DATA_BLOB()
        input_blob.cbData = len(encoded)
        input_blob.pbData = ctypes.cast(
            ctypes.create_string_buffer(encoded, len(encoded)),
            ctypes.POINTER(ctypes.c_byte)
        )
        output_blob = _DATA_BLOB()

        if _crypt32.CryptProtectData(
            ctypes.byref(input_blob), None, None, None, None, 0,
            ctypes.byref(output_blob)
        ):
            encrypted = ctypes.string_at(output_blob.pbData, output_blob.cbData)
            _kernel32.LocalFree(output_blob.pbData)
            return base64.b64encode(encrypted).decode('ascii')
    except Exception as e:
        logger.warning(f"DPAPI encrypt falhou, armazenando em texto: {e}")
    return data


def _dpapi_decrypt(data: str) -> str:
    """Descriptografa string usando Windows DPAPI. Aceita base64."""
    try:
        encrypted = base64.b64decode(data)
        input_blob = _DATA_BLOB()
        input_blob.cbData = len(encrypted)
        input_blob.pbData = ctypes.cast(
            ctypes.create_string_buffer(encrypted, len(encrypted)),
            ctypes.POINTER(ctypes.c_byte)
        )
        output_blob = _DATA_BLOB()

        if _crypt32.CryptUnprotectData(
            ctypes.byref(input_blob), None, None, None, None, 0,
            ctypes.byref(output_blob)
        ):
            decrypted = ctypes.string_at(output_blob.pbData, output_blob.cbData)
            _kernel32.LocalFree(output_blob.pbData)
            return decrypted.decode('utf-8')
    except Exception as e:
        logger.warning(f"DPAPI decrypt falhou, tentando texto puro: {e}")
    return data


PROVIDER_DEFAULTS = {
    "groq": {
        "base_url": "https://api.groq.com/openai/v1",
        # large-v3 (não o turbo) é o padrão: o turbo é a variante destilada,
        # mais rápida na inferência mas com mais erro em palavras curtas do
        # português (e/é, versão/conversão). Como o tempo de resposta é
        # dominado por rede e fila, a troca custa pouco e acerta mais.
        "model": "whisper-large-v3",
        "turbo_model": "whisper-large-v3-turbo",
        # A Groq aposentou o llama-3.3-70b-versatile (404 model_not_found em
        # 22/08/2026) e o pós-processamento passou dias falhando em silêncio:
        # o texto voltava cru, sem pontuação e sem o dicionário. O gpt-oss-120b
        # foi medido no lugar dele com o texto real do usuário — 4/4 termos do
        # dicionário aplicados, ~700 ms num ditado médio.
        "post_model": "openai/gpt-oss-120b",
        "key_prefix": "gsk_",
    },
    "openai": {
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini-transcribe",
        "post_model": "gpt-4.1-nano",
        "key_prefix": "sk-",
    },
}


@dataclass
class Config:
    api_key: str = ""
    provider: str = "groq"  # "groq" ou "openai"
    model: str = "whisper-large-v3"
    language: str = "pt"  # Fixo: Português do Brasil
    # ctrl+alt é o default seguro: não conflita com navegador e não bloqueia
    # teclas essenciais como AltGr (right alt em teclados ABNT).
    hotkey: str = "ctrl+alt"
    mode: str = "hold"  # "hold" ou "toggle"
    # Supressão desligada por padrão — evita risco de travar teclas importantes.
    # Usuário pode ativar nas configurações se quiser (só para F9-F12 e similares).
    suppress_hotkey: bool = False
    sample_rate: int = 16000
    channels: int = 1
    feedback_sounds: bool = True
    feedback_volume: float = 0.20  # 0.0 = mudo, 1.0 = forte. Default discreto.
    max_recording_seconds: int = 300
    input_device: int | None = None
    # O índice acima não é estável (muda quando um dispositivo de áudio entra
    # ou sai do sistema). O nome permite reencontrar o microfone certo — em
    # 15/08/2026 o índice 40 salvo aqui deixou de existir e nada gravava.
    input_device_name: str = ""
    autostart: bool = False
    dictionary: list[str] = field(default_factory=list)  # Palavras personalizadas
    # Pontuação automática LIGADA por padrão — pós-processa com llama-3.3-70b
    # (prompt blindado contra alucinação). Resultado MUITO melhor.
    post_process: bool = True
    post_process_model: str = ""  # Modelo LLM; vazio = usa default do provider

    # ── Reserva quando o provedor principal bate o limite (429) ──────────
    # A chave fica criptografada no config como fallback_api_key_encrypted.
    fallback_api_key: str = ""
    fallback_provider: str = "openai"
    fallback_model: str = "gpt-4o-transcribe"
    fallback_post_model: str = "gpt-4o-mini"

    # ── Velocidade ──────────────────────────────────────────────────────
    # FLAC é lossless e ocupa ~metade de um WAV 16 kHz: upload bem mais rápido.
    audio_format: str = "flac"
    # Aquece a conexão TLS assim que a gravação começa, para o handshake não
    # acontecer depois, com o áudio já pronto na mão.
    warm_connection: bool = True
    # Ditados curtos já vêm bem pontuados do Whisper: pular o LLM economiza
    # uma viagem de rede inteira no caso mais comum.
    min_words_post_process: int = 12
    # Tentativas extras em erros transitórios (rede instável, 429, 5xx).
    retry_attempts: int = 2

    # ── Rede de segurança ───────────────────────────────────────────────
    history_size: int = 20      # 0 desliga o histórico (nada vai para o disco)
    # Só cola se a janela ainda for a mesma de quando a fala começou; caso
    # contrário deixa no clipboard e avisa, em vez de despejar no app errado.
    paste_guard: bool = True

    # ── Contexto ────────────────────────────────────────────────────────
    # Ajusta a formatação ao app em foco (código, chat, e-mail, documento).
    smart_profiles: bool = True
    # Manda o título da janela como contexto do Whisper (nomes próprios/jargão).
    window_context: bool = True

    # ── Interface ───────────────────────────────────────────────────────
    show_overlay: bool = True   # HUD flutuante com tempo e nível do microfone

    # ── Investigação do crash de 26–29/07/2026 ──────────────────────────
    # Dez crashes com STATUS_HEAP_CORRUPTION (0xc0000374), sempre no mesmo
    # ponto: depois de transcrever, antes de colar. Não reproduzi em nenhum
    # dos cinco testes isolados, então estas duas chaves existem para o uso
    # real produzir a evidência.
    #
    # preserve_clipboard: quando True, guarda TODOS os formatos da área de
    # transferência (imagens, arquivos) enumerando handles crus — o único
    # código nativo novo nesse caminho, e portanto o principal suspeito.
    # Desligado por enquanto: volta ao comportamento antigo (só texto), que
    # rodou meses sem crash. Se ainda travar assim, o suspeito está limpo.
    preserve_clipboard: bool = False
    # trace_delivery: registra cada passo da entrega no log, para que a
    # última linha antes do crash aponte a instrução exata.
    trace_delivery: bool = True

    _config_path: str = field(default="", init=False, repr=False)

    def __post_init__(self):
        self._config_path = os.path.join(get_appdata_dir(), 'config.json')

    def save(self):
        """Salva configuração em arquivo JSON."""
        data = asdict(self)
        data.pop('_config_path', None)
        # Criptografa a API key antes de salvar
        if data.get('api_key'):
            data['api_key_encrypted'] = _dpapi_encrypt(data['api_key'])
            data['api_key'] = ""
        if data.get('fallback_api_key'):
            data['fallback_api_key_encrypted'] = _dpapi_encrypt(data['fallback_api_key'])
        data['fallback_api_key'] = ""
        try:
            with open(self._config_path, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            logger.info("Configuração salva com sucesso.")
        except Exception as e:
            logger.error(f"Erro ao salvar configuração: {e}")

    @classmethod
    def load(cls) -> 'Config':
        """Carrega configuração do arquivo JSON."""
        config = cls()
        if not os.path.exists(config._config_path):
            logger.info("Arquivo de configuração não encontrado, usando padrões.")
            return config

        had_provider_field = False
        try:
            with open(config._config_path, 'r', encoding='utf-8') as f:
                data = json.load(f)

            had_provider_field = 'provider' in data

            encrypted_key = data.pop('api_key_encrypted', '')
            if encrypted_key:
                config.api_key = _dpapi_decrypt(encrypted_key)
            elif data.get('api_key'):
                config.api_key = data['api_key']

            fb_encrypted = data.pop('fallback_api_key_encrypted', '')
            if fb_encrypted:
                config.fallback_api_key = _dpapi_decrypt(fb_encrypted)

            for key, value in data.items():
                if key in ('api_key', 'fallback_api_key', '_config_path'):
                    continue
                if hasattr(config, key):
                    setattr(config, key, value)

            # Migração: config antigo (sem campo 'provider') era OpenAI-only.
            # Detecta pelo prefixo da chave para não quebrar usuários existentes.
            if not had_provider_field and config.api_key:
                if config.api_key.startswith("sk-"):
                    config.provider = "openai"
                    # Modelo ainda é um default do Groq (nunca escolhido pelo
                    # usuário): troca pelo equivalente da OpenAI.
                    if config.model in ("whisper-large-v3",
                                        "whisper-large-v3-turbo"):
                        config.model = PROVIDER_DEFAULTS["openai"]["model"]
                    logger.info("Migração: detectado provider=openai pela chave.")
                elif config.api_key.startswith("gsk_"):
                    config.provider = "groq"
                    logger.info("Migração: detectado provider=groq pela chave.")

            logger.info(
                f"Configuração carregada (provider={config.provider}, "
                f"model={config.model})."
            )
        except Exception as e:
            logger.error(f"Erro ao carregar configuração: {e}")

        return config
