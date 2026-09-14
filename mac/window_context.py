"""
VozQMIX (macOS) - Contexto do aplicativo ativo.

Descobre em qual app o usuário está ditando para:
  1. Escolher o perfil de formatação (código, chat, e-mail, documento).
  2. Dar contexto ao Whisper via prompt (melhora nomes próprios e jargão).
  3. Garantir que o texto seja colado no MESMO app onde a fala começou.

Duas diferenças importantes em relação ao Windows:

• A identidade do alvo é o *bundle identifier* + PID do app, não um handle de
  janela. Para a guarda de colagem isso é até melhor: se o usuário trocar de
  janela dentro do mesmo app, colar continua correto; se trocar de app, não.

• O título da janela exige permissão de Gravação de Tela a partir do macOS
  10.15. Sem ela, o sistema devolve as janelas sem o campo de nome. O app
  funciona igual — apenas deixa de mandar o título como contexto — e o perfil,
  que depende só do bundle id, continua funcionando sem permissão nenhuma.
"""

import logging
import re
from dataclasses import dataclass

logger = logging.getLogger(__name__)

# ── Perfis de formatação ────────────────────────────────────────────────
PROFILE_DEFAULT = "default"
PROFILE_CODE = "code"
PROFILE_CHAT = "chat"
PROFILE_EMAIL = "email"
PROFILE_DOC = "doc"

PROFILE_LABELS = {
    PROFILE_DEFAULT: "Padrão",
    PROFILE_CODE: "Código/terminal",
    PROFILE_CHAT: "Conversa",
    PROFILE_EMAIL: "E-mail",
    PROFILE_DOC: "Documento",
}

# Bundle identifier → perfil.
#
# VS Code, Cursor e Windsurf ficam de fora do perfil "code" de propósito:
# hoje se escreve muito mais texto corrido dentro deles (chat com IA,
# comentários, mensagens de commit) do que comando puro, e prosa sem
# pontuação incomoda mais do que um comando com ponto final a mais.
_BUNDLE_PROFILES = {
    # Terminais e IDEs tradicionais
    "com.apple.terminal": PROFILE_CODE,
    "com.googlecode.iterm2": PROFILE_CODE,
    "co.zeit.hyper": PROFILE_CODE,
    "dev.warp.warp-stable": PROFILE_CODE,
    "com.jetbrains.pycharm": PROFILE_CODE,
    "com.jetbrains.intellij": PROFILE_CODE,
    "com.jetbrains.webstorm": PROFILE_CODE,
    "com.jetbrains.phpstorm": PROFILE_CODE,
    "com.sublimetext.4": PROFILE_CODE,
    "com.sublimetext.3": PROFILE_CODE,
    "com.apple.dt.xcode": PROFILE_CODE,
    # Comunicação
    "net.whatsapp.whatsapp": PROFILE_CHAT,
    "ru.keepcoder.telegram": PROFILE_CHAT,
    "com.hnc.discord": PROFILE_CHAT,
    "com.tinyspeck.slackmacgap": PROFILE_CHAT,
    "com.microsoft.teams": PROFILE_CHAT,
    "com.microsoft.teams2": PROFILE_CHAT,
    "com.apple.messages": PROFILE_CHAT,
    # E-mail
    "com.apple.mail": PROFILE_EMAIL,
    "com.microsoft.outlook": PROFILE_EMAIL,
    "org.mozilla.thunderbird": PROFILE_EMAIL,
    "com.readdle.smartemail-mac": PROFILE_EMAIL,
    # Documentos
    "com.apple.textedit": PROFILE_DOC,
    "com.apple.notes": PROFILE_DOC,
    "com.apple.iwork.pages": PROFILE_DOC,
    "com.microsoft.word": PROFILE_DOC,
    "md.obsidian": PROFILE_DOC,
    "notion.id": PROFILE_DOC,
    "com.evernote.evernote": PROFILE_DOC,
}

_BROWSER_BUNDLES = {
    "com.apple.safari",
    "com.google.chrome",
    "com.google.chrome.canary",
    "org.mozilla.firefox",
    "com.brave.browser",
    "com.microsoft.edgemac",
    "company.thebrowser.browser",   # Arc
    "com.operasoftware.opera",
    "com.vivaldi.vivaldi",
}

_TITLE_PROFILES = [
    (re.compile(r"\bwhats\s?app\b", re.I), PROFILE_CHAT),
    (re.compile(r"\b(telegram|discord|slack|messenger)\b", re.I), PROFILE_CHAT),
    (re.compile(r"\b(gmail|outlook|webmail|correio|roundcube|zimbra)\b", re.I),
     PROFILE_EMAIL),
    (re.compile(r"\b(github|gitlab|stack\s?overflow|codepen|replit|codesandbox)\b",
                re.I), PROFILE_CODE),
    (re.compile(r"\b(google\s+docs|documentos\s+google|notion|confluence)\b", re.I),
     PROFILE_DOC),
]

# Sufixos de título que só poluem o contexto.
_TITLE_NOISE = re.compile(
    r"\s*[-—|]\s*(google chrome|safari|microsoft edge|mozilla firefox|brave|"
    r"opera|vivaldi|visual studio code)\s*$",
    re.I,
)

_titles_unavailable_logged = False


@dataclass(frozen=True)
class WindowInfo:
    pid: int = 0
    bundle_id: str = ""
    name: str = ""          # nome legível do app ("Safari")
    title: str = ""         # título da janela (pode vir vazio, ver módulo)

    @property
    def app_name(self) -> str:
        """Nome curto do app para o histórico."""
        if self.name:
            return self.name
        if self.bundle_id:
            return self.bundle_id.rsplit(".", 1)[-1]
        return "desconhecido"

    @property
    def clean_title(self) -> str:
        title = _TITLE_NOISE.sub("", self.title or "").strip()
        return title[:80]


EMPTY_WINDOW = WindowInfo()


def _frontmost_app():
    from AppKit import NSWorkspace
    return NSWorkspace.sharedWorkspace().frontmostApplication()


def _window_title(pid: int) -> str:
    """
    Título da janela frontal do processo. Volta '' quando o macOS não
    autoriza (falta Gravação de Tela) — o app segue funcionando sem isso.
    """
    global _titles_unavailable_logged
    try:
        from Quartz import (
            CGWindowListCopyWindowInfo,
            kCGWindowListOptionOnScreenOnly,
            kCGWindowListExcludeDesktopElements,
            kCGNullWindowID,
        )

        options = kCGWindowListOptionOnScreenOnly | kCGWindowListExcludeDesktopElements
        windows = CGWindowListCopyWindowInfo(options, kCGNullWindowID) or []

        for info in windows:
            if info.get('kCGWindowOwnerPID') != pid:
                continue
            if info.get('kCGWindowLayer', 0) != 0:  # 0 = janela normal
                continue
            name = info.get('kCGWindowName')
            if name:
                return str(name)

        if not _titles_unavailable_logged:
            _titles_unavailable_logged = True
            logger.info(
                "Título da janela indisponível (o macOS exige permissão de "
                "Gravação de Tela). O perfil por aplicativo continua ativo."
            )
    except Exception as e:
        logger.debug(f"Falha ao ler o título da janela: {e}")
    return ""


def foreground_window() -> WindowInfo:
    """Informações do app em primeiro plano. Nunca levanta exceção."""
    try:
        app = _frontmost_app()
        if app is None:
            return EMPTY_WINDOW

        pid = int(app.processIdentifier())
        bundle_id = (app.bundleIdentifier() or "").lower()
        name = str(app.localizedName() or "")

        return WindowInfo(
            pid=pid,
            bundle_id=bundle_id,
            name=name,
            title=_window_title(pid),
        )
    except Exception as e:
        logger.debug(f"Falha ao ler o app ativo: {e}")
        return EMPTY_WINDOW


def is_still_focused(window: WindowInfo) -> bool:
    """
    True se o app informado continua em primeiro plano.
    Compara PID: trocar de janela dentro do mesmo app continua sendo seguro
    para colar, trocar de app não.
    """
    if not window or not window.pid:
        return True  # sem referência, não bloqueia
    try:
        app = _frontmost_app()
        return app is not None and int(app.processIdentifier()) == window.pid
    except Exception:
        return True


def resolve_profile(window: WindowInfo) -> str:
    """Decide o perfil de formatação pelo app e, nos navegadores, pelo título."""
    if not window or not window.bundle_id:
        return PROFILE_DEFAULT

    bundle_id = window.bundle_id.lower()
    title = window.title or ""

    if bundle_id in _BROWSER_BUNDLES:
        for pattern, profile in _TITLE_PROFILES:
            if pattern.search(title):
                return profile
        return PROFILE_DEFAULT

    direct = _BUNDLE_PROFILES.get(bundle_id)
    if direct:
        return direct

    # Prefixos cobrem variações (com.jetbrains.pycharm.ce, etc).
    for known, profile in _BUNDLE_PROFILES.items():
        if bundle_id.startswith(known):
            return profile

    for pattern, profile in _TITLE_PROFILES:
        if pattern.search(title):
            return profile

    return PROFILE_DEFAULT
