"""
VozQMIX - Histórico das últimas transcrições.

Rede de segurança: se a colagem falhar, se a janela mudar de foco ou se o
usuário simplesmente quiser o texto de novo, nada se perde. As últimas N
transcrições ficam disponíveis no menu da bandeja.

Guardado em %APPDATA%/VozQMIX/history.json. history_size=0 desliga tudo
(nada é escrito em disco).
"""

import json
import os
import logging
import threading
from dataclasses import dataclass, asdict
from datetime import datetime

from utils import get_data_dir

logger = logging.getLogger(__name__)


@dataclass
class HistoryEntry:
    text: str
    timestamp: str  # ISO 8601
    app: str = ""
    profile: str = ""
    pasted: bool = True

    @property
    def when(self) -> str:
        """Hora curta para o menu (ex: '14:32')."""
        try:
            return datetime.fromisoformat(self.timestamp).strftime("%H:%M")
        except Exception:
            return ""

    def preview(self, width: int = 42) -> str:
        """Resumo de uma linha para o menu da bandeja."""
        flat = " ".join(self.text.split())
        if len(flat) > width:
            flat = flat[: width - 1].rstrip() + "…"
        mark = "" if self.pasted else "⚠ "
        return f"{self.when}  {mark}{flat}"


class History:
    """Lista das últimas transcrições, protegida por lock e persistida."""

    def __init__(self, max_items: int = 20, path: str | None = None):
        self.max_items = max_items
        self._entries: list[HistoryEntry] = []
        self._lock = threading.Lock()
        self._path = path or os.path.join(get_data_dir(), 'history.json')
        self._load()

    def _load(self):
        if self.max_items <= 0 or not os.path.exists(self._path):
            return
        try:
            with open(self._path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            self._entries = [
                HistoryEntry(**item)
                for item in data[: self.max_items]
                if isinstance(item, dict) and item.get('text')
            ]
            logger.info(f"Histórico carregado: {len(self._entries)} itens.")
        except Exception as e:
            logger.warning(f"Falha ao carregar histórico: {e}")
            self._entries = []

    def _save(self):
        if self.max_items <= 0:
            return
        try:
            with open(self._path, 'w', encoding='utf-8') as f:
                json.dump(
                    [asdict(e) for e in self._entries],
                    f, indent=2, ensure_ascii=False
                )
        except Exception as e:
            logger.warning(f"Falha ao salvar histórico: {e}")

    def add(self, text: str, app: str = "", profile: str = "",
            pasted: bool = True) -> HistoryEntry | None:
        """
        Registra uma transcrição no topo da lista e devolve a entrada criada.
        Chamado ANTES da colagem: se o clipboard falhar, o texto já está salvo.
        """
        if not text or self.max_items <= 0:
            return None
        entry = HistoryEntry(
            text=text,
            timestamp=datetime.now().isoformat(timespec='seconds'),
            app=app,
            profile=profile,
            pasted=pasted,
        )
        with self._lock:
            self._entries.insert(0, entry)
            del self._entries[self.max_items:]
            self._save()
        return entry

    def mark_pasted(self, entry: HistoryEntry | None, pasted: bool = True):
        """Atualiza o resultado da colagem de uma entrada já registrada."""
        if entry is None:
            return
        with self._lock:
            entry.pasted = pasted
            self._save()

    def reload(self):
        """Relê o arquivo do disco (o processo de Configurações pode ter
        limpado o histórico enquanto o app principal estava rodando)."""
        with self._lock:
            self._entries = []
        self._load()

    def items(self) -> list[HistoryEntry]:
        with self._lock:
            return list(self._entries)

    def get(self, index: int) -> HistoryEntry | None:
        with self._lock:
            if 0 <= index < len(self._entries):
                return self._entries[index]
        return None

    def latest(self) -> HistoryEntry | None:
        return self.get(0)

    def clear(self):
        with self._lock:
            self._entries = []
            try:
                if os.path.exists(self._path):
                    os.unlink(self._path)
            except OSError:
                pass
        logger.info("Histórico limpo.")

    def set_max_items(self, max_items: int):
        """Aplica novo limite (e apaga o arquivo se o histórico for desligado)."""
        with self._lock:
            self.max_items = max_items
            if max_items <= 0:
                self._entries = []
                try:
                    if os.path.exists(self._path):
                        os.unlink(self._path)
                except OSError:
                    pass
                return
            del self._entries[max_items:]
            self._save()
