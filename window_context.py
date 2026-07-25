"""
VozQMIX - Contexto da janela ativa.

Descobre em qual aplicativo o usuário está ditando para:
  1. Escolher o perfil de formatação (código, chat, e-mail, documento).
  2. Dar contexto ao Whisper via prompt (melhora nomes próprios e jargão).
  3. Garantir que o texto seja colado na MESMA janela onde a fala começou.

Tudo via Win32 puro (ctypes) — sem dependências novas.
"""

import ctypes
import ctypes.wintypes as wt
import os
import re
import logging
from dataclasses import dataclass

logger = logging.getLogger(__name__)

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

user32.GetForegroundWindow.argtypes = []
user32.GetForegroundWindow.restype = wt.HWND
user32.GetWindowTextLengthW.argtypes = [wt.HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.GetWindowThreadProcessId.restype = wt.DWORD

kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
kernel32.OpenProcess.restype = wt.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [
    wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)
]
kernel32.QueryFullProcessImageNameW.restype = wt.BOOL
kernel32.CloseHandle.argtypes = [wt.HANDLE]
kernel32.CloseHandle.restype = wt.BOOL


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

# Executável → perfil. Nomes sempre em minúsculas, sem caminho.
#
# VS Code, Cursor e Windsurf ficam de fora do perfil "code" de propósito:
# hoje se escreve muito mais texto corrido dentro deles (chat com IA,
# comentários, mensagens de commit) do que comando puro, e prosa sem
# pontuação incomoda mais do que um comando com ponto final a mais.
# Terminais e IDEs tradicionais continuam no perfil técnico.
_EXE_PROFILES = {
    # Editores de código e terminais
    "devenv.exe": PROFILE_CODE,
    "idea64.exe": PROFILE_CODE,
    "pycharm64.exe": PROFILE_CODE,
    "webstorm64.exe": PROFILE_CODE,
    "phpstorm64.exe": PROFILE_CODE,
    "sublime_text.exe": PROFILE_CODE,
    "notepad++.exe": PROFILE_CODE,
    "windowsterminal.exe": PROFILE_CODE,
    "powershell.exe": PROFILE_CODE,
    "pwsh.exe": PROFILE_CODE,
    "cmd.exe": PROFILE_CODE,
    "mintty.exe": PROFILE_CODE,
    "wsl.exe": PROFILE_CODE,
    "putty.exe": PROFILE_CODE,
    # Comunicação
    "whatsapp.exe": PROFILE_CHAT,
    "telegram.exe": PROFILE_CHAT,
    "discord.exe": PROFILE_CHAT,
    "slack.exe": PROFILE_CHAT,
    "ms-teams.exe": PROFILE_CHAT,
    "teams.exe": PROFILE_CHAT,
    # E-mail
    "outlook.exe": PROFILE_EMAIL,
    "olk.exe": PROFILE_EMAIL,
    "thunderbird.exe": PROFILE_EMAIL,
    # Documentos
    "winword.exe": PROFILE_DOC,
    "notepad.exe": PROFILE_DOC,
    "wordpad.exe": PROFILE_DOC,
    "obsidian.exe": PROFILE_DOC,
    "onenote.exe": PROFILE_DOC,
    "notion.exe": PROFILE_DOC,
}

# Navegadores: o app não diz nada, o título da aba diz tudo.
_BROWSER_EXES = {
    "chrome.exe", "msedge.exe", "firefox.exe", "brave.exe",
    "opera.exe", "vivaldi.exe", "arc.exe", "zen.exe",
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

# Sufixos de título que só poluem o contexto ("... - Google Chrome").
_TITLE_NOISE = re.compile(
    r"\s*[-—|]\s*(google chrome|microsoft edge|mozilla firefox|brave|opera|"
    r"vivaldi|visual studio code|windows powershell)\s*$",
    re.I,
)


@dataclass(frozen=True)
class WindowInfo:
    hwnd: int = 0
    title: str = ""
    exe: str = ""

    @property
    def app_name(self) -> str:
        """Nome curto do app para exibir no histórico (ex: 'code')."""
        if not self.exe:
            return "desconhecido"
        return os.path.splitext(self.exe)[0]

    @property
    def clean_title(self) -> str:
        """Título sem o sufixo do navegador/editor, limitado a 80 chars."""
        title = _TITLE_NOISE.sub("", self.title or "").strip()
        return title[:80]


EMPTY_WINDOW = WindowInfo()


def _process_exe(hwnd: int) -> str:
    """Nome do executável dono da janela, em minúsculas. '' se falhar."""
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return ""

    handle = kernel32.OpenProcess(
        PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value
    )
    if not handle:
        return ""
    try:
        size = wt.DWORD(1024)
        buf = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(
            handle, 0, buf, ctypes.byref(size)
        ):
            return os.path.basename(buf.value).lower()
    finally:
        kernel32.CloseHandle(handle)
    return ""


def foreground_window() -> WindowInfo:
    """Retorna informações da janela em primeiro plano. Nunca levanta exceção."""
    try:
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return EMPTY_WINDOW

        length = user32.GetWindowTextLengthW(hwnd)
        title = ""
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value

        return WindowInfo(hwnd=int(hwnd), title=title, exe=_process_exe(hwnd))
    except Exception as e:
        logger.debug(f"Falha ao ler janela ativa: {e}")
        return EMPTY_WINDOW


def is_still_focused(window: WindowInfo) -> bool:
    """
    True se a janela informada continua em primeiro plano.
    Usado como guarda antes de colar — evita despejar o texto no app errado.
    """
    if not window or not window.hwnd:
        return True  # sem referência, não bloqueia
    try:
        return int(user32.GetForegroundWindow()) == window.hwnd
    except Exception:
        return True


def resolve_profile(window: WindowInfo) -> str:
    """Decide o perfil de formatação a partir do app e do título da janela."""
    if not window or not window.exe:
        return PROFILE_DEFAULT

    exe = window.exe.lower()
    title = window.title or ""

    if exe in _BROWSER_EXES:
        for pattern, profile in _TITLE_PROFILES:
            if pattern.search(title):
                return profile
        return PROFILE_DEFAULT

    direct = _EXE_PROFILES.get(exe)
    if direct:
        return direct

    # Apps desconhecidos ainda podem se denunciar pelo título.
    for pattern, profile in _TITLE_PROFILES:
        if pattern.search(title):
            return profile

    return PROFILE_DEFAULT
