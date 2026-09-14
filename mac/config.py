"""
VozQMIX (macOS) - Gerenciamento de configuração.

Configurações em ~/Library/Application Support/VozQMIX/config.json.
A chave da API NÃO fica nesse arquivo: vai para o Keychain do usuário,
que é o equivalente macOS do DPAPI usado na versão Windows.

O acesso ao Keychain usa o utilitário `security` (já vem no sistema) em vez
de mais uma dependência. Contrapartida conhecida: durante a gravação a chave
aparece na linha de comando do processo `security`, visível para outros
processos do MESMO usuário por alguns milissegundos. Como qualquer processo
seu já poderia ler o Keychain com o mesmo comando, o risco extra é nulo na
prática — mas está registrado aqui de propósito.
"""

import json
import os
import getpass
import logging
import subprocess
from dataclasses import dataclass, field, asdict

from utils import APP_NAME, get_data_dir

logger = logging.getLogger(__name__)

KEYCHAIN_SERVICE = "VozQMIX API Key"


def _keychain_account() -> str:
    try:
        return getpass.getuser()
    except Exception:
        return os.environ.get("USER", "vozqmix")


def keychain_save(secret: str) -> bool:
    """Grava (ou substitui) a chave no Keychain do login."""
    if not secret:
        return False
    try:
        result = subprocess.run(
            ["security", "add-generic-password",
             "-a", _keychain_account(),
             "-s", KEYCHAIN_SERVICE,
             "-w", secret,
             "-U",  # atualiza se já existir
             "-T", ""],  # sem apps pré-autorizados além do próprio processo
            capture_output=True, text=True, timeout=10,
        )
        if result.returncode == 0:
            logger.info("Chave da API salva no Keychain.")
            return True
        logger.error(f"Keychain recusou a gravação: {result.stderr.strip()[:200]}")
    except Exception as e:
        logger.error(f"Erro ao gravar no Keychain: {e}")
    return False


def keychain_load() -> str:
    """Lê a chave do Keychain. Retorna '' se não existir."""
    try:
        result = subprocess.run(
            ["security", "find-generic-password",
             "-a", _keychain_account(),
             "-s", KEYCHAIN_SERVICE,
             "-w"],
            capture_output=True, text=True, timeout=10,
        )
        if result.returncode == 0:
            return result.stdout.strip()
        logger.info("Nenhuma chave encontrada no Keychain.")
    except Exception as e:
        logger.error(f"Erro ao ler o Keychain: {e}")
    return ""


def keychain_delete() -> bool:
    try:
        subprocess.run(
            ["security", "delete-generic-password",
             "-a", _keychain_account(), "-s", KEYCHAIN_SERVICE],
            capture_output=True, text=True, timeout=10,
        )
        return True
    except Exception as e:
        logger.warning(f"Erro ao remover do Keychain: {e}")
        return False


PROVIDER_DEFAULTS = {
    "groq": {
        "base_url": "https://api.groq.com/openai/v1",
        # large-v3 (não o turbo) é o padrão: o turbo é a variante destilada,
        # mais rápida na inferência mas com mais erro em palavras curtas do
        # português (e/é, versão/conversão). Como o tempo de resposta é
        # dominado por rede e fila, a troca custa pouco e acerta mais.
        "model": "whisper-large-v3",
        "turbo_model": "whisper-large-v3-turbo",
        # llama-3.3-70b-versatile segue instruções muito melhor que o 8b,
        # evitando alucinações onde o modelo responde ao texto em vez de só limpá-lo.
        "post_model": "llama-3.3-70b-versatile",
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
    # F9 é o padrão no macOS: teclas de função altas costumam estar livres e
    # podem ser suprimidas sem afetar digitação. Combinações com Command são
    # arriscadas (⌘+letra é atalho em praticamente todo app).
    hotkey: str = "f9"
    mode: str = "hold"  # "hold" ou "toggle"
    # No macOS a supressão é seletiva (só a tecla do atalho), via event tap.
    suppress_hotkey: bool = True
    sample_rate: int = 16000
    channels: int = 1
    feedback_sounds: bool = True
    feedback_volume: float = 0.20
    max_recording_seconds: int = 300
    input_device: int | None = None
    autostart: bool = False
    dictionary: list[str] = field(default_factory=list)
    post_process: bool = True
    post_process_model: str = ""

    # ── Velocidade ──────────────────────────────────────────────────────
    audio_format: str = "flac"
    warm_connection: bool = True
    min_words_post_process: int = 12
    retry_attempts: int = 2

    # ── Rede de segurança ───────────────────────────────────────────────
    history_size: int = 20
    paste_guard: bool = True

    # ── Contexto ────────────────────────────────────────────────────────
    smart_profiles: bool = True
    window_context: bool = True

    # ── Interface ───────────────────────────────────────────────────────
    show_overlay: bool = True

    _config_path: str = field(default="", init=False, repr=False)

    def __post_init__(self):
        self._config_path = os.path.join(get_data_dir(), 'config.json')

    def save(self):
        """Grava o JSON e manda a chave para o Keychain."""
        data = asdict(self)
        data.pop('_config_path', None)
        secret = data.pop('api_key', "")

        if secret:
            keychain_save(secret)

        try:
            with open(self._config_path, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            logger.info("Configuração salva com sucesso.")
        except Exception as e:
            logger.error(f"Erro ao salvar configuração: {e}")

    @classmethod
    def load(cls) -> 'Config':
        config = cls()
        config.api_key = keychain_load()

        if not os.path.exists(config._config_path):
            logger.info("Arquivo de configuração não encontrado, usando padrões.")
            return config

        try:
            with open(config._config_path, 'r', encoding='utf-8') as f:
                data = json.load(f)

            # Compatibilidade: versões antigas guardavam a chave no arquivo.
            # Migra para o Keychain e limpa o JSON na primeira execução.
            legacy_key = data.pop('api_key', "") or data.pop('api_key_encrypted', "")
            migrated = False
            if legacy_key and not config.api_key and not legacy_key.startswith('AQAA'):
                config.api_key = legacy_key
                keychain_save(legacy_key)
                migrated = True
                logger.info("Chave migrada do arquivo para o Keychain.")

            for key, value in data.items():
                if key in ('api_key', 'api_key_encrypted', '_config_path'):
                    continue
                if hasattr(config, key):
                    setattr(config, key, value)

            if migrated:
                config.save()  # reescreve o JSON já sem a chave

            logger.info(
                f"Configuração carregada (provider={config.provider}, "
                f"model={config.model})."
            )
        except Exception as e:
            logger.error(f"Erro ao carregar configuração: {e}")

        return config
