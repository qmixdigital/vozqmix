"""
VozQMIX (macOS) - Utilitários gerais.

Diferenças em relação à versão Windows:
  • Dados ficam em ~/Library/Application Support/VozQMIX/ (padrão da Apple)
    em vez de %APPDATA%.
  • Instância única usa lock de arquivo (fcntl.flock) no lugar de um mutex
    nomeado do Win32. O lock morre junto com o processo, inclusive se ele
    for morto — não deixa cadeado preso como um arquivo PID solto deixaria.
  • Há um teste de permissão de Acessibilidade: sem ela o macOS não deixa
    nenhum app ler teclas globais nem enviar Cmd+V.
"""

import os
import sys
import logging
import subprocess
from logging.handlers import RotatingFileHandler

logger = logging.getLogger(__name__)

APP_NAME = "VozQMIX"
BUNDLE_ID = "com.qmix.vozqmix"

_lock_file = None


# ── Caminhos ────────────────────────────────────────────────────────────
def resource_path(relative_path: str) -> str:
    """
    Caminho de um recurso, funcionando em dev e dentro do .app.

    Num bundle py2app os recursos ficam em Contents/Resources, que vira o
    diretório de trabalho do processo; sys.frozen também é definido.
    """
    if getattr(sys, 'frozen', False):
        base = os.environ.get(
            'RESOURCEPATH', os.path.dirname(os.path.abspath(sys.executable))
        )
        candidate = os.path.join(base, relative_path)
        if os.path.exists(candidate):
            return candidate

    return os.path.join(os.path.abspath(os.path.dirname(__file__)), relative_path)


def get_data_dir() -> str:
    """~/Library/Application Support/VozQMIX/ (criado se não existir)."""
    base = os.path.expanduser("~/Library/Application Support")
    path = os.path.join(base, APP_NAME)
    os.makedirs(path, exist_ok=True)
    return path


def get_data_subdir(name: str) -> str:
    path = os.path.join(get_data_dir(), name)
    os.makedirs(path, exist_ok=True)
    return path


def get_log_dir() -> str:
    """~/Library/Logs/VozQMIX/ — onde o Console.app procura."""
    path = os.path.expanduser(f"~/Library/Logs/{APP_NAME}")
    os.makedirs(path, exist_ok=True)
    return path


# ── Instância única ─────────────────────────────────────────────────────
def acquire_single_instance() -> bool:
    """
    Trava um arquivo em Application Support. Retorna False se outra
    instância já estiver com ele.
    """
    global _lock_file
    import fcntl

    path = os.path.join(get_data_dir(), 'vozqmix.lock')
    try:
        _lock_file = open(path, 'w')
        fcntl.flock(_lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        _lock_file.write(str(os.getpid()))
        _lock_file.flush()
        return True
    except OSError:
        logger.warning("Outra instância do VozQMIX já está em execução.")
        if _lock_file:
            try:
                _lock_file.close()
            except Exception:
                pass
            _lock_file = None
        return False
    except Exception as e:
        logger.error(f"Erro ao criar lock de instância: {e}")
        return True  # Na dúvida, permite execução


def release_single_instance():
    global _lock_file
    if _lock_file:
        import fcntl
        try:
            fcntl.flock(_lock_file.fileno(), fcntl.LOCK_UN)
            _lock_file.close()
        except Exception:
            pass
        _lock_file = None


# ── Log ─────────────────────────────────────────────────────────────────
class _SharedRotatingFileHandler(RotatingFileHandler):
    """
    Rotação que não perde mensagens se outro processo estiver com o arquivo.
    No macOS o rename até funciona com o arquivo aberto, mas o processo de
    Configurações escreve no mesmo log — melhor manter o mesmo comportamento
    tolerante da versão Windows.
    """

    def doRollover(self):
        try:
            super().doRollover()
        except OSError:
            if self.stream is None:
                self.stream = self._open()

    def shouldRollover(self, record):
        try:
            return super().shouldRollover(record)
        except Exception:
            return False


def setup_logging(debug: bool = False, suffix: str = ""):
    """
    Configura o log em ~/Library/Logs/VozQMIX/vozqmix.log.

    `suffix` separa o log do processo de Configurações do log do app
    principal, evitando duas mãos escrevendo no mesmo arquivo.
    """
    log_file = os.path.join(get_log_dir(), f'vozqmix{suffix}.log')
    level = logging.DEBUG if debug else logging.INFO

    handlers: list[logging.Handler] = [
        _SharedRotatingFileHandler(
            log_file, maxBytes=1_000_000, backupCount=3, encoding='utf-8'
        ),
    ]
    if debug:
        handlers.append(logging.StreamHandler())

    logging.basicConfig(
        level=level,
        format='%(asctime)s [%(levelname)s] %(name)s: %(message)s',
        handlers=handlers,
    )


# ── Erros de API ────────────────────────────────────────────────────────
def friendly_error(error: Exception | str) -> str:
    """Traduz exceções da API em mensagens curtas em português."""
    msg = str(error)
    lowered = msg.lower()

    if "authenticationerror" in lowered or "401" in msg or "invalid_api_key" in lowered:
        return "Chave da API inválida. Verifique nas configurações."
    if "ratelimit" in lowered or "429" in msg:
        return "Limite de requisições atingido. Aguarde um momento."
    if "insufficient_quota" in lowered or "billing" in lowered:
        return "Créditos da API esgotados."
    if any(t in lowered for t in ("connection", "timeout", "timed out",
                                  "getaddrinfo", "network", "ssl")):
        return "Sem conexão com a internet. Áudio guardado para reenvio."
    if "413" in msg or "too large" in lowered:
        return "Áudio longo demais para a API."
    if "500" in msg or "502" in msg or "503" in msg or "internalserver" in lowered:
        return "Servidor da API instável. Áudio guardado para reenvio."
    return f"Erro: {msg[:120]}"


def is_transient(error: Exception | str) -> bool:
    """True se o erro provavelmente passa sozinho (vale retry / fila offline)."""
    lowered = str(error).lower()
    transient_markers = (
        "connection", "timeout", "timed out", "getaddrinfo", "network",
        "ssl", "429", "ratelimit", "500", "502", "503", "504",
        "internalserver", "apiconnection", "temporarily",
    )
    return any(marker in lowered for marker in transient_markers)


# ── Permissões do macOS (TCC) ───────────────────────────────────────────
def has_accessibility_permission() -> bool:
    """
    Sem "Acessibilidade" o macOS bloqueia captura de teclas globais e envio
    de Cmd+V — o app abre mas não faz nada, sem erro nenhum. Por isso o
    estado é verificado na inicialização e mostrado ao usuário.
    """
    try:
        from ApplicationServices import AXIsProcessTrusted
        return bool(AXIsProcessTrusted())
    except Exception as e:
        logger.debug(f"Não foi possível checar Acessibilidade: {e}")
        return True  # não bloqueia o app por causa da checagem


def open_accessibility_settings():
    """Abre direto o painel de Acessibilidade nas Configurações do Sistema."""
    _open_privacy_pane("Privacy_Accessibility")


def open_microphone_settings():
    _open_privacy_pane("Privacy_Microphone")


def _open_privacy_pane(anchor: str):
    url = f"x-apple.systempreferences:com.apple.preference.security?{anchor}"
    try:
        subprocess.run(["open", url], check=False, timeout=5)
    except Exception as e:
        logger.warning(f"Falha ao abrir as Configurações do Sistema: {e}")


def notify(title: str, message: str):
    """
    Notificação via osascript.

    UNUserNotificationCenter exigiria app assinado e com bundle registrado;
    NSUserNotification está descontinuada. O osascript funciona em qualquer
    cenário, inclusive rodando o app direto do código-fonte.
    """
    safe_title = title.replace('"', "'")
    safe_message = message.replace('"', "'")
    script = f'display notification "{safe_message}" with title "{safe_title}"'
    try:
        subprocess.run(["osascript", "-e", script], check=False, timeout=5)
    except Exception as e:
        logger.warning(f"Falha ao notificar: {e}")
