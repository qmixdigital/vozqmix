"""
VozQMIX - Fila de áudios pendentes.

Antes, uma queda de internet apagava a gravação junto com o erro. Agora o
áudio vai para %APPDATA%/VozQMIX/pending/ com um sidecar .json de metadados
e é reenviado sozinho quando a conexão volta.

Cada áudio guarda o contexto da gravação (perfil, título da janela) para que
o reenvio produza exatamente o mesmo resultado do envio original.
"""

import json
import os
import shutil
import time
import logging
import threading

from utils import get_appdata_subdir

logger = logging.getLogger(__name__)

MAX_ITEMS = 25
MAX_AGE_DAYS = 7


class PendingQueue:
    """Fila em disco de gravações que falharam no envio."""

    def __init__(self, directory: str | None = None):
        self.dir = directory or get_appdata_subdir('pending')
        os.makedirs(self.dir, exist_ok=True)
        self._lock = threading.Lock()
        self.cleanup()

    # ── Escrita ─────────────────────────────────────────────────────────
    def add(self, audio_path: str, meta: dict | None = None) -> str | None:
        """
        Move o áudio para a fila. Retorna o novo caminho (ou None se falhar).
        O arquivo original deixa de existir — quem chamou não deve mais usá-lo.
        """
        if not audio_path or not os.path.exists(audio_path):
            return None

        with self._lock:
            try:
                stamp = time.strftime('%Y%m%d-%H%M%S')
                ext = os.path.splitext(audio_path)[1] or '.wav'
                dest = os.path.join(self.dir, f'{stamp}-{int(time.time() * 1000) % 10000}{ext}')
                shutil.move(audio_path, dest)

                payload = dict(meta or {})
                payload['queued_at'] = time.time()
                with open(dest + '.json', 'w', encoding='utf-8') as f:
                    json.dump(payload, f, ensure_ascii=False, indent=2)

                logger.info(f"Áudio guardado para reenvio: {os.path.basename(dest)}")
                return dest
            except Exception as e:
                logger.error(f"Falha ao enfileirar áudio pendente: {e}")
                return None

    # ── Leitura ─────────────────────────────────────────────────────────
    def items(self) -> list[tuple[str, dict]]:
        """Lista (caminho_do_audio, metadados) do mais antigo para o mais novo."""
        try:
            files = [
                os.path.join(self.dir, name)
                for name in os.listdir(self.dir)
                if not name.endswith('.json')
            ]
        except OSError:
            return []

        result = []
        for path in sorted(files, key=lambda p: os.path.getmtime(p)):
            meta = {}
            try:
                with open(path + '.json', 'r', encoding='utf-8') as f:
                    meta = json.load(f)
            except Exception:
                pass
            result.append((path, meta))
        return result

    def count(self) -> int:
        return len(self.items())

    # ── Remoção ─────────────────────────────────────────────────────────
    def remove(self, audio_path: str):
        """Descarta um item da fila (áudio + sidecar)."""
        for path in (audio_path, audio_path + '.json'):
            try:
                if os.path.exists(path):
                    os.unlink(path)
            except OSError as e:
                logger.warning(f"Falha ao remover pendente {path}: {e}")

    def clear(self):
        for path, _ in self.items():
            self.remove(path)
        logger.info("Fila de pendentes esvaziada.")

    def cleanup(self):
        """Descarta itens velhos demais ou excedentes ao limite da fila."""
        items = self.items()

        cutoff = time.time() - MAX_AGE_DAYS * 86400
        for path, meta in items:
            queued_at = meta.get('queued_at', 0)
            if queued_at and queued_at < cutoff:
                logger.info(f"Pendente expirado, descartando: {os.path.basename(path)}")
                self.remove(path)

        items = self.items()
        excess = len(items) - MAX_ITEMS
        for path, _ in items[:max(0, excess)]:
            logger.info(f"Fila cheia, descartando o mais antigo: {os.path.basename(path)}")
            self.remove(path)
