"""
VozQMIX - Utilitários gerais.
"""

import sys
import os
import ctypes
import logging
from logging.handlers import RotatingFileHandler

logger = logging.getLogger(__name__)

# Nome do mutex para prevenir múltiplas instâncias
MUTEX_NAME = "VozQMIX_SingleInstance_Mutex"
_mutex_handle = None


def resource_path(relative_path: str) -> str:
    """Retorna caminho absoluto para recurso, funciona em dev e PyInstaller."""
    if hasattr(sys, '_MEIPASS'):
        return os.path.join(sys._MEIPASS, relative_path)
    return os.path.join(os.path.abspath(os.path.dirname(__file__)), relative_path)


def get_appdata_dir() -> str:
    """Retorna o diretório de dados da aplicação (%APPDATA%/VozQMIX/)."""
    appdata = os.environ.get('APPDATA', os.path.expanduser('~'))
    app_dir = os.path.join(appdata, 'VozQMIX')
    os.makedirs(app_dir, exist_ok=True)
    return app_dir


def get_appdata_subdir(name: str) -> str:
    """Retorna (criando se preciso) um subdiretório em %APPDATA%/VozQMIX/."""
    path = os.path.join(get_appdata_dir(), name)
    os.makedirs(path, exist_ok=True)
    return path


def acquire_single_instance() -> bool:
    """
    Tenta adquirir um mutex para garantir instância única.
    Retorna True se esta é a única instância, False caso contrário.
    """
    global _mutex_handle
    try:
        _mutex_handle = ctypes.windll.kernel32.CreateMutexW(None, True, MUTEX_NAME)
        last_error = ctypes.windll.kernel32.GetLastError()
        if last_error == 183:  # ERROR_ALREADY_EXISTS
            logger.warning("Outra instância do VozQMIX já está em execução.")
            return False
        return True
    except Exception as e:
        logger.error(f"Erro ao criar mutex: {e}")
        return True  # Na dúvida, permite execução


def release_single_instance():
    """Libera o mutex de instância única."""
    global _mutex_handle
    if _mutex_handle:
        try:
            ctypes.windll.kernel32.ReleaseMutex(_mutex_handle)
            ctypes.windll.kernel32.CloseHandle(_mutex_handle)
        except Exception:
            pass
        _mutex_handle = None


class _SharedRotatingFileHandler(RotatingFileHandler):
    """
    RotatingFileHandler que não perde mensagens quando outro processo está
    com o arquivo aberto.

    No Windows, o rename da rotação falha se outra instância do VozQMIX
    segura o log (acontece sempre que o app é aberto duas vezes). O
    handler padrão descarta o registro em silêncio; aqui apenas seguimos
    escrevendo no arquivo atual e tentamos rotacionar de novo depois.
    """

    def doRollover(self):
        try:
            super().doRollover()
        except OSError:
            # Arquivo travado por outro processo: mantém o stream aberto e
            # continua logando (o tamanho volta a ser checado no próximo emit).
            if self.stream is None:
                self.stream = self._open()

    def shouldRollover(self, record):
        try:
            return super().shouldRollover(record)
        except Exception:
            return False


def setup_logging(debug: bool = False):
    """
    Configura o sistema de logging com rotação — o log antigo crescia
    indefinidamente porque usava FileHandler puro.
    """
    log_dir = os.path.join(get_appdata_dir(), 'logs')
    os.makedirs(log_dir, exist_ok=True)

    log_file = os.path.join(log_dir, 'vozqmix.log')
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


_crash_file = None


def enable_crash_report():
    """
    Liga o faulthandler apontando para %APPDATA%/VozQMIX/crash.log.

    Crash nativo mata o processo sem passar pelo `except` do Python. Se a
    falha vier por um sinal que o faulthandler alcança (SIGSEGV, SIGABRT),
    ele grava a pilha Python de TODAS as threads no arquivo — que é o que
    falta para localizar a corrupção de heap investigada em 29/07/2026.
    """
    global _crash_file
    try:
        import faulthandler
        from datetime import datetime

        path = os.path.join(get_appdata_dir(), 'crash.log')
        _crash_file = open(path, 'a', buffering=1, encoding='utf-8')
        _crash_file.write(
            f"\n=== sessão iniciada {datetime.now().isoformat(timespec='seconds')} "
            f"pid={os.getpid()} ===\n"
        )
        faulthandler.enable(file=_crash_file, all_threads=True)
        logger.info(f"Relatório de crash ativo: {path}")
    except Exception as e:
        logger.warning(f"Não foi possível ligar o relatório de crash: {e}")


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
