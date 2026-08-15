"""
VozQMIX - Diálogos de interface (setup inicial e configurações).
Layout refinado com hierarquia visual, agrupamento por seção e dicas contextuais.
Interface toda em português.

Todos os diálogos são Toplevel de um root escondido criado no main, e SEMPRE
abrem na thread principal (o tray agenda a abertura pela UiBridge). Criar
janelas Tk direto da thread do tray funcionava por sorte e travava do nada.
"""

import os
import tkinter as tk
from tkinter import ttk
import threading
import webbrowser
import logging

from PIL import Image, ImageTk

from config import PROVIDER_DEFAULTS
from utils import resource_path

logger = logging.getLogger(__name__)

# Paleta QMIX — verde vibrante da marca em fundo escuro
BG = '#0a0e1a'            # fundo geral (quase preto, tom navy da logo)
SURFACE = '#121824'       # cards/seções
SURFACE_ALT = '#0d1220'   # inputs
BORDER = '#1f2937'        # divisores sutis
TEXT = '#e8ecf4'          # texto principal
TEXT_MUTED = '#8b95a7'    # texto secundário / hints
ACCENT = '#1aff66'        # VERDE QMIX — ações primárias, destaques, foco
ACCENT_SOFT = '#5affa0'   # verde hover
INFO = '#4db8ff'          # links/info
SUCCESS = '#1aff66'       # mesmo verde da marca
DANGER = '#ff5566'        # exclusão/erro
WARNING = '#fbbf24'


def _load_logo(size: int = 48) -> ImageTk.PhotoImage | None:
    """Carrega o logo QMIX em tamanho específico. Retorna None se falhar."""
    try:
        path = resource_path(os.path.join("assets", "logo_qmix.png"))
        if not os.path.exists(path):
            return None
        img = Image.open(path).convert("RGBA")
        img.thumbnail((size, size), Image.LANCZOS)
        return ImageTk.PhotoImage(img)
    except Exception as e:
        logger.warning(f"Falha ao carregar logo: {e}")
        return None

PROVIDER_LABEL = {
    "groq": "Groq  ·  rápido e barato (recomendado)",
    "openai": "OpenAI",
}

PROVIDER_SIGNUP_URL = {
    "groq": "https://console.groq.com/keys",
    "openai": "https://platform.openai.com/api-keys",
}

# O primeiro da lista é o recomendado (vira o default ao trocar de provedor).
PROVIDER_MODELS = {
    "groq": ["whisper-large-v3", "whisper-large-v3-turbo"],
    "openai": ["gpt-4o-mini-transcribe", "gpt-4o-transcribe", "whisper-1"],
}

MODEL_HINTS = {
    "whisper-large-v3": "mais preciso — recomendado",
    "whisper-large-v3-turbo": "mais rápido, erra mais em palavras curtas",
}

MAX_DURATION_CHOICES = {
    "1 minuto": 60,
    "2 minutos": 120,
    "5 minutos": 300,
    "10 minutos": 600,
}

HISTORY_CHOICES = {
    "Desligado": 0,
    "Últimas 10": 10,
    "Últimas 20": 20,
    "Últimas 50": 50,
}


def _label(parent, text, size=10, muted=False, bold=False, pady=(0, 2)):
    """Helper para labels com estilo consistente."""
    tk.Label(
        parent, text=text,
        font=("Segoe UI", size, "bold" if bold else "normal"),
        fg=TEXT_MUTED if muted else TEXT, bg=parent.cget('bg'),
        anchor='w', justify='left', wraplength=460,
    ).pack(fill='x', pady=pady)


def _entry(parent, textvariable, show=None, monospace=False):
    """Input com estilo consistente."""
    e = tk.Entry(
        parent, textvariable=textvariable,
        font=("Consolas" if monospace else "Segoe UI", 10),
        bg=SURFACE_ALT, fg=TEXT,
        insertbackground=TEXT,
        relief='flat', bd=0,
        highlightthickness=1,
        highlightbackground=BORDER,
        highlightcolor=ACCENT_SOFT,
    )
    if show is not None:
        e.config(show=show)
    e.pack(fill='x', ipady=6, pady=(0, 2))
    return e


def _section(parent, title, icon=""):
    """Cria um card de seção com header e retorna o frame de conteúdo."""
    outer = tk.Frame(parent, bg=BG)
    outer.pack(fill='x', pady=(0, 12))

    card = tk.Frame(outer, bg=SURFACE, highlightthickness=1,
                    highlightbackground=BORDER)
    card.pack(fill='x')

    header = tk.Frame(card, bg=SURFACE)
    header.pack(fill='x', padx=16, pady=(12, 8))
    tk.Label(
        header, text=f"{icon}  {title}" if icon else title,
        font=("Segoe UI", 11, "bold"),
        fg=TEXT, bg=SURFACE, anchor='w'
    ).pack(fill='x')

    body = tk.Frame(card, bg=SURFACE)
    body.pack(fill='x', padx=16, pady=(0, 14))
    return body


def _primary_button(parent, text, command):
    btn = tk.Button(
        parent, text=text,
        font=("Segoe UI", 10, "bold"),
        bg=ACCENT, fg=BG,  # texto escuro sobre verde vibrante — alta legibilidade
        activebackground=ACCENT_SOFT, activeforeground=BG,
        relief='flat', bd=0, padx=24, pady=10,
        cursor='hand2', command=command,
    )
    return btn


def _secondary_button(parent, text, command):
    btn = tk.Button(
        parent, text=text,
        font=("Segoe UI", 10),
        bg=SURFACE, fg=TEXT,
        activebackground=SURFACE_ALT, activeforeground=TEXT,
        relief='flat', bd=0, padx=22, pady=10,
        cursor='hand2', command=command,
    )
    return btn


def _small_button(parent, text, command, fg=TEXT):
    return tk.Button(
        parent, text=text,
        font=("Segoe UI", 9),
        bg=SURFACE_ALT, fg=fg,
        activebackground=BORDER, activeforeground=fg,
        relief='flat', bd=0, padx=12, pady=5, cursor='hand2',
        command=command,
    )


def _checkbutton(parent, text, variable, hint=None):
    c = tk.Checkbutton(
        parent, text=text, variable=variable,
        bg=SURFACE, fg=TEXT,
        selectcolor=SURFACE_ALT,
        activebackground=SURFACE, activeforeground=TEXT,
        font=("Segoe UI", 10),
        wraplength=460, justify='left', anchor='w',
    )
    c.pack(fill='x', pady=(2, 0))
    if hint:
        _label(parent, hint, size=9, muted=True, pady=(0, 4))
    return c


def _center(win, width: int, height: int):
    win.update_idletasks()
    x = (win.winfo_screenwidth() - width) // 2
    y = max(0, (win.winfo_screenheight() - height) // 2)
    win.geometry(f"{width}x{height}+{x}+{y}")


def _attach_to_master(win, master):
    """
    Prende o diálogo ao mestre sem desaparecer.

    `transient()` faz a janela ACOMPANHAR O ESTADO do mestre. O root do app é
    escondido de propósito (existe só para hospedar o HUD e os diálogos), e
    com isso o Tk marcava o diálogo como withdrawn logo depois de criá-lo: a
    janela abria e sumia na mesma hora, sem erro nenhum no log.

    Só usamos transient quando o mestre está de fato visível.
    """
    try:
        if master is not None and master.winfo_viewable():
            win.transient(master)
    except Exception as e:
        logger.debug(f"transient() ignorado: {e}")

    try:
        win.grab_set()
    except Exception as e:
        logger.debug(f"grab_set() falhou: {e}")

    win.update_idletasks()

    # Rede de segurança: se ainda assim a janela não estiver visível, força.
    try:
        if not win.winfo_viewable():
            logger.warning("Diálogo nasceu escondido; forçando a exibição.")
            win.deiconify()
    except Exception as e:
        logger.debug(f"deiconify() falhou: {e}")

    win.lift()
    win.focus_force()


class SetupDialog:
    """Diálogo de configuração inicial — provider + API key."""

    def __init__(self, master, on_save=None, validate_key_fn=None,
                 initial_provider: str = "groq"):
        self.master = master
        self.on_save = on_save
        self.validate_key_fn = validate_key_fn
        self.initial_provider = initial_provider
        self.result_key = None
        self.result_provider = initial_provider

    def show(self):
        self.root = tk.Toplevel(self.master)
        self.root.title("VozQMIX — Configuração Inicial")
        self.root.resizable(False, False)
        self.root.configure(bg=BG)
        _center(self.root, 520, 500)

        # Header com logo QMIX
        header = tk.Frame(self.root, bg=BG)
        header.pack(fill='x', pady=(24, 16))
        self._logo_img = _load_logo(64)
        if self._logo_img:
            tk.Label(header, image=self._logo_img, bg=BG).pack()
        tk.Label(
            header, text="VozQMIX",
            font=("Segoe UI", 22, "bold"),
            fg=ACCENT, bg=BG
        ).pack(pady=(6, 0))
        tk.Label(
            header, text="Transcritor de voz com IA",
            font=("Segoe UI", 10),
            fg=TEXT_MUTED, bg=BG
        ).pack(pady=(2, 0))

        # Conteúdo
        content = tk.Frame(self.root, bg=BG)
        content.pack(fill='x', padx=32)

        _label(content, "Serviço de transcrição", bold=True, pady=(0, 4))
        self.provider_var = tk.StringVar(
            value=PROVIDER_LABEL[self.initial_provider]
        )
        provider_combo = ttk.Combobox(
            content, textvariable=self.provider_var,
            values=list(PROVIDER_LABEL.values()),
            state="readonly", font=("Segoe UI", 10)
        )
        provider_combo.pack(fill='x', ipady=3, pady=(0, 4))
        provider_combo.bind("<<ComboboxSelected>>", self._on_provider_change)

        self.link_label = tk.Label(
            content, text="",
            font=("Segoe UI", 9, "underline"),
            fg=INFO, bg=BG, cursor="hand2", anchor='w'
        )
        self.link_label.pack(fill='x', pady=(0, 16))
        self.link_label.bind("<Button-1>", self._open_signup)
        self._update_link()

        _label(content, "Chave da API", bold=True, pady=(0, 4))
        key_frame = tk.Frame(content, bg=BG)
        key_frame.pack(fill='x', pady=(0, 4))

        self.key_var = tk.StringVar()
        self.key_entry = tk.Entry(
            key_frame, textvariable=self.key_var,
            font=("Consolas", 10), show="•",
            bg=SURFACE_ALT, fg=TEXT,
            insertbackground=TEXT,
            relief='flat', bd=0,
            highlightthickness=1,
            highlightbackground=BORDER,
            highlightcolor=ACCENT_SOFT,
        )
        self.key_entry.pack(side='left', fill='x', expand=True, ipady=6)

        self.show_btn = tk.Button(
            key_frame, text="👁",
            font=("Segoe UI", 11),
            bg=SURFACE_ALT, fg=TEXT_MUTED,
            activebackground=BORDER, activeforeground=TEXT,
            relief='flat', bd=0, width=3, cursor='hand2',
            command=self._toggle_show_key
        )
        self.show_btn.pack(side='right', padx=(4, 0))
        self._key_visible = False

        _label(
            content,
            "A chave é salva com criptografia do Windows (DPAPI) e nunca deixa seu PC.",
            size=9, muted=True, pady=(0, 8)
        )

        self.status_var = tk.StringVar()
        tk.Label(
            content, textvariable=self.status_var,
            font=("Segoe UI", 10), fg=TEXT_MUTED, bg=BG
        ).pack(pady=(8, 0))

        # Footer
        btn_frame = tk.Frame(self.root, bg=BG)
        btn_frame.pack(side='bottom', pady=(0, 24))
        _secondary_button(
            btn_frame, "Validar chave", self._validate
        ).pack(side='left', padx=6)
        _primary_button(
            btn_frame, "Salvar e iniciar", self._save
        ).pack(side='left', padx=6)

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        _attach_to_master(self.root, self.master)
        self.key_entry.focus_set()
        self.master.wait_window(self.root)

        if self.result_key:
            return (self.result_key, self.result_provider)
        return None

    def _current_provider(self) -> str:
        label = self.provider_var.get()
        for k, v in PROVIDER_LABEL.items():
            if v == label:
                return k
        return "groq"

    def _on_provider_change(self, _event=None):
        self._update_link()
        self.status_var.set("")

    def _update_link(self):
        provider = self._current_provider()
        host = "console.groq.com/keys" if provider == "groq" else "platform.openai.com/api-keys"
        self.link_label.config(text=f"🔗  Obter chave em {host}")

    def _open_signup(self, _event=None):
        webbrowser.open(PROVIDER_SIGNUP_URL[self._current_provider()])

    def _toggle_show_key(self):
        self._key_visible = not self._key_visible
        self.key_entry.config(show="" if self._key_visible else "•")

    def _validate(self):
        key = self.key_var.get().strip()
        provider = self._current_provider()
        if not key:
            self.status_var.set("Insira a chave da API.")
            return

        expected = PROVIDER_DEFAULTS[provider]["key_prefix"]
        if not key.startswith(expected):
            self.status_var.set(
                f"Chaves do {provider} começam com '{expected}'."
            )
            return

        self.status_var.set("Validando...")

        if self.validate_key_fn:
            def validate():
                valid = self.validate_key_fn(key, provider)
                try:
                    self.root.after(0, lambda: self.status_var.set(
                        "✓ Chave válida!" if valid
                        else "✗ Chave inválida. Verifique e tente novamente."
                    ))
                except Exception:
                    pass
            threading.Thread(target=validate, daemon=True).start()
        else:
            self.status_var.set("Chave aceita (validação offline).")

    def _save(self):
        key = self.key_var.get().strip()
        if not key:
            self.status_var.set("Insira a chave da API.")
            return

        self.result_key = key
        self.result_provider = self._current_provider()
        if self.on_save:
            self.on_save(key)
        self.root.destroy()

    def _on_close(self):
        self.root.destroy()


class SettingsDialog:
    """Diálogo de configurações completo com seções e slider de volume."""

    def __init__(self, master, config, audio_devices=None, on_save=None,
                 validate_key_fn=None, on_clear_history=None,
                 pending_count: int = 0, on_retry_pending=None):
        self.master = master
        self.config = config
        self.audio_devices = audio_devices or []
        self.on_save = on_save
        self.validate_key_fn = validate_key_fn
        self.on_clear_history = on_clear_history
        self.pending_count = pending_count
        self.on_retry_pending = on_retry_pending

    def show(self):
        self.root = tk.Toplevel(self.master)
        self.root.title("VozQMIX — Configurações")

        # Janela adaptável a notebooks pequenos: usa no máximo
        # 90% da altura da tela, mas nunca passa de 860px.
        self.root.update_idletasks()
        screen_h = self.root.winfo_screenheight()
        _center(self.root, 560, min(860, int(screen_h * 0.90)))
        self.root.minsize(520, 480)
        self.root.resizable(True, True)
        self.root.configure(bg=BG)

        # Header com logo QMIX
        header = tk.Frame(self.root, bg=BG)
        header.pack(fill='x', pady=(18, 14))

        logo_row = tk.Frame(header, bg=BG)
        logo_row.pack()
        self._logo_img = _load_logo(40)
        if self._logo_img:
            tk.Label(logo_row, image=self._logo_img, bg=BG).pack(side='left', padx=(0, 10))
        tk.Label(
            logo_row, text="Configurações",
            font=("Segoe UI", 16, "bold"),
            fg=ACCENT, bg=BG
        ).pack(side='left')

        # Footer FIXO no rodapé — empacotado PRIMEIRO para reservar espaço.
        # Assim o botão Salvar fica sempre visível em qualquer tamanho de tela.
        footer = tk.Frame(self.root, bg=BG)
        footer.pack(side='bottom', fill='x', pady=(8, 16), padx=20)
        _secondary_button(
            footer, "Cancelar", self.root.destroy
        ).pack(side='left', padx=(0, 6))
        _primary_button(
            footer, "Salvar", self._save
        ).pack(side='left')

        # Container do conteúdo rolável (acima do footer)
        body = tk.Frame(self.root, bg=BG)
        body.pack(side='top', fill='both', expand=True)

        canvas = tk.Canvas(body, bg=BG, highlightthickness=0)
        canvas.pack(side='left', fill='both', expand=True, padx=(20, 4))

        scrollbar = tk.Scrollbar(body, orient='vertical', command=canvas.yview)
        scrollbar.pack(side='right', fill='y', padx=(0, 6))
        canvas.configure(yscrollcommand=scrollbar.set)

        scroll_frame = tk.Frame(canvas, bg=BG)
        canvas.create_window((0, 0), window=scroll_frame, anchor='nw', width=500)

        # Roda do mouse presa a ESTA janela (bind_all vazava para o resto do app)
        def _on_mousewheel(event):
            canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        self.root.bind("<MouseWheel>", _on_mousewheel)

        def _on_configure(_event):
            canvas.configure(scrollregion=canvas.bbox("all"))
        scroll_frame.bind("<Configure>", _on_configure)

        self._build_ai_section(scroll_frame)
        self._build_hotkey_section(scroll_frame)
        self._build_audio_section(scroll_frame)
        self._build_behavior_section(scroll_frame)
        self._build_dictionary_section(scroll_frame)

        # Só depois de montar tudo: prende ao mestre, garante visibilidade e
        # dá foco. Antes isso era feito no início com transient() puro, e a
        # janela sumia sozinha quando o mestre estava escondido.
        _attach_to_master(self.root, self.master)

        self.master.wait_window(self.root)

    # ── Seções ──────────────────────────────────────────────────────────
    def _build_ai_section(self, parent):
        sec = _section(parent, "Serviço de IA", icon="🤖")

        _label(sec, "Serviço de transcrição")
        self.provider_var = tk.StringVar(
            value=PROVIDER_LABEL.get(
                self.config.provider, PROVIDER_LABEL["groq"]
            )
        )
        provider_combo = ttk.Combobox(
            sec, textvariable=self.provider_var,
            values=list(PROVIDER_LABEL.values()),
            state="readonly", font=("Segoe UI", 10)
        )
        provider_combo.pack(fill='x', ipady=3, pady=(0, 10))
        provider_combo.bind("<<ComboboxSelected>>", self._on_provider_change)

        _label(sec, "Chave da API")
        self.key_var = tk.StringVar(value=self.config.api_key)
        _entry(sec, self.key_var, show="•", monospace=True)

        key_actions = tk.Frame(sec, bg=SURFACE)
        key_actions.pack(fill='x', pady=(4, 2))
        _small_button(key_actions, "Validar chave", self._validate_key).pack(side='left')
        self.key_status_var = tk.StringVar(
            value="Salva com criptografia do Windows (DPAPI)."
        )
        self.key_status_label = tk.Label(
            key_actions, textvariable=self.key_status_var,
            font=("Segoe UI", 9), fg=TEXT_MUTED, bg=SURFACE, anchor='w'
        )
        self.key_status_label.pack(side='left', padx=(10, 0))

        _label(sec, "Modelo", pady=(10, 2))
        self.model_var = tk.StringVar(value=self.config.model)
        self.model_combo = ttk.Combobox(
            sec, textvariable=self.model_var,
            values=PROVIDER_MODELS.get(self.config.provider, []),
            state="readonly", font=("Segoe UI", 10)
        )
        self.model_combo.pack(fill='x', ipady=3, pady=(0, 2))
        self.model_combo.bind("<<ComboboxSelected>>", self._on_model_change)

        self.model_hint_var = tk.StringVar(
            value=MODEL_HINTS.get(self.config.model, "")
        )
        tk.Label(
            sec, textvariable=self.model_hint_var,
            font=("Segoe UI", 9), fg=TEXT_MUTED, bg=SURFACE, anchor='w',
        ).pack(fill='x', pady=(0, 10))

        self.post_var = tk.BooleanVar(value=self.config.post_process)
        _checkbutton(
            sec,
            "Adicionar pontuação automática",
            self.post_var,
            hint="Passa a transcrição por um LLM pequeno para adicionar "
                 "pontuação, maiúsculas e forçar a grafia do dicionário. "
                 "Ditados curtos pulam essa etapa automaticamente (mais rápido)."
        )

    def _build_hotkey_section(self, parent):
        sec = _section(parent, "Atalho de gravação", icon="⌨")

        _label(sec, "Tecla de atalho")
        self.hotkey_var = tk.StringVar(value=self.config.hotkey)
        ttk.Combobox(
            sec, textvariable=self.hotkey_var,
            values=[
                "scroll lock", "caps lock", "pause",
                "f9", "f10", "f11", "f12",
                "ctrl+alt", "ctrl+shift", "ctrl+space",
            ],
            state="readonly", font=("Segoe UI", 10)
        ).pack(fill='x', ipady=3, pady=(0, 4))
        _label(
            sec,
            "Dica: \"scroll lock\" é a recomendada — tecla sem uso no "
            "Windows, não conflita com nada.",
            size=9, muted=True, pady=(0, 10)
        )

        _label(sec, "Modo de gravação")
        mode_frame = tk.Frame(sec, bg=SURFACE)
        mode_frame.pack(fill='x', pady=(0, 10))
        self.mode_var = tk.StringVar(value=self.config.mode)
        for val, lbl in [("hold", "Segurar para falar"),
                          ("toggle", "Alternar (pressionar)")]:
            tk.Radiobutton(
                mode_frame, text=lbl, variable=self.mode_var,
                value=val, bg=SURFACE, fg=TEXT,
                selectcolor=SURFACE_ALT,
                activebackground=SURFACE, activeforeground=TEXT,
                font=("Segoe UI", 10)
            ).pack(side='left', padx=(0, 20))

        self.suppress_var = tk.BooleanVar(value=self.config.suppress_hotkey)
        _checkbutton(
            sec,
            "Bloquear tecla de chegar em outros apps",
            self.suppress_var,
            hint="Útil para F9, F10, etc — impede que o navegador "
                 "dispare leitura em voz alta enquanto você fala."
        )

    def _build_audio_section(self, parent):
        sec = _section(parent, "Áudio", icon="🔊")

        _label(sec, "Microfone")
        device_names = ["Padrão do sistema"] + [
            name for _, name in self.audio_devices
        ]
        self.device_var = tk.StringVar(value=device_names[0])
        if self.config.input_device is not None:
            for idx, name in self.audio_devices:
                if idx == self.config.input_device:
                    self.device_var.set(name)
                    break
        ttk.Combobox(
            sec, textvariable=self.device_var,
            values=device_names, state="readonly",
            font=("Segoe UI", 10)
        ).pack(fill='x', ipady=3, pady=(0, 10))

        _label(sec, "Duração máxima da gravação")
        current_duration = next(
            (k for k, v in MAX_DURATION_CHOICES.items()
             if v == self.config.max_recording_seconds),
            "5 minutos",
        )
        self.duration_var = tk.StringVar(value=current_duration)
        ttk.Combobox(
            sec, textvariable=self.duration_var,
            values=list(MAX_DURATION_CHOICES.keys()),
            state="readonly", font=("Segoe UI", 10)
        ).pack(fill='x', ipady=3, pady=(0, 14))

        self.sound_var = tk.BooleanVar(value=self.config.feedback_sounds)
        _checkbutton(
            sec, "Tocar sons ao iniciar/parar gravação", self.sound_var
        )

        _label(sec, "Volume dos sons", pady=(10, 2))
        self.volume_var = tk.DoubleVar(value=self.config.feedback_volume)
        vol_frame = tk.Frame(sec, bg=SURFACE)
        vol_frame.pack(fill='x', pady=(0, 2))
        self.volume_label = tk.Label(
            vol_frame, text=self._vol_display(self.volume_var.get()),
            font=("Segoe UI", 9), fg=TEXT_MUTED, bg=SURFACE, width=10, anchor='e'
        )
        self.volume_label.pack(side='right')

        volume_scale = tk.Scale(
            vol_frame, from_=0.0, to=1.0, resolution=0.05,
            orient='horizontal', variable=self.volume_var,
            bg=SURFACE, fg=TEXT, troughcolor=SURFACE_ALT,
            highlightthickness=0, bd=0,
            activebackground=ACCENT, sliderrelief='flat',
            showvalue=False, length=320,
            command=self._on_volume_change
        )
        volume_scale.pack(side='left', fill='x', expand=True)

        _small_button(sec, "▶  Testar som", self._preview_sound).pack(
            anchor='w', pady=(8, 0)
        )

    def _build_behavior_section(self, parent):
        sec = _section(parent, "Comportamento", icon="⚡")

        self.overlay_var = tk.BooleanVar(value=self.config.show_overlay)
        _checkbutton(
            sec,
            "Mostrar indicador flutuante na tela",
            self.overlay_var,
            hint="Pílula discreta na parte de baixo com o tempo de gravação, "
                 "o nível do microfone e o andamento da transcrição."
        )

        self.profiles_var = tk.BooleanVar(value=self.config.smart_profiles)
        _checkbutton(
            sec,
            "Adaptar formatação ao aplicativo",
            self.profiles_var,
            hint="Ditado no editor de código sai sem pontuação decorativa; "
                 "no e-mail sai com parágrafos; no WhatsApp sai informal."
        )

        self.window_ctx_var = tk.BooleanVar(value=self.config.window_context)
        _checkbutton(
            sec,
            "Usar o título da janela como contexto",
            self.window_ctx_var,
            hint="Ajuda a IA a acertar nomes próprios e termos técnicos do "
                 "que você está fazendo no momento."
        )

        self.paste_guard_var = tk.BooleanVar(value=self.config.paste_guard)
        _checkbutton(
            sec,
            "Não colar se a janela mudar",
            self.paste_guard_var,
            hint="Se você trocar de janela durante a transcrição, o texto vai "
                 "para a área de transferência em vez de ser colado no lugar errado."
        )

        _label(sec, "Histórico de transcrições", pady=(10, 2))
        current_history = next(
            (k for k, v in HISTORY_CHOICES.items()
             if v == self.config.history_size),
            "Últimas 20",
        )
        self.history_var = tk.StringVar(value=current_history)
        ttk.Combobox(
            sec, textvariable=self.history_var,
            values=list(HISTORY_CHOICES.keys()),
            state="readonly", font=("Segoe UI", 10)
        ).pack(fill='x', ipady=3, pady=(0, 4))
        _label(
            sec,
            "Fica disponível no menu da bandeja para recopiar. "
            "Guardado só no seu PC.",
            size=9, muted=True, pady=(0, 6)
        )

        actions = tk.Frame(sec, bg=SURFACE)
        actions.pack(fill='x', pady=(2, 0))
        _small_button(
            actions, "Limpar histórico", self._clear_history, fg=DANGER
        ).pack(side='left')

        if self.pending_count:
            _small_button(
                actions,
                f"Reenviar {self.pending_count} pendente(s)",
                self._retry_pending,
            ).pack(side='left', padx=(8, 0))

    def _build_dictionary_section(self, parent):
        sec = _section(parent, "Dicionário", icon="📖")

        _label(
            sec,
            "Palavras que a IA deve respeitar — nomes próprios, "
            "termos técnicos, marcas.",
            size=9, muted=True, pady=(0, 8)
        )

        # Linha de entrada: digita palavra + botão Adicionar (ao topo)
        add_row = tk.Frame(sec, bg=SURFACE)
        add_row.pack(fill='x', pady=(0, 8))

        self.new_word_var = tk.StringVar()
        self._placeholder = "Digite uma palavra e aperte Enter"
        new_word_entry = tk.Entry(
            add_row, textvariable=self.new_word_var,
            font=("Segoe UI", 10),
            bg=SURFACE_ALT, fg=TEXT_MUTED,
            insertbackground=TEXT, relief='flat', bd=0,
            highlightthickness=1, highlightbackground=BORDER,
            highlightcolor=ACCENT,
        )
        new_word_entry.pack(side='left', fill='x', expand=True, ipady=6)
        self._word_entry = new_word_entry
        self.new_word_var.set(self._placeholder)

        def _on_focus_in(_e):
            if self.new_word_var.get() == self._placeholder:
                self.new_word_var.set("")
                new_word_entry.config(fg=TEXT)

        def _on_focus_out(_e):
            if not self.new_word_var.get().strip():
                self.new_word_var.set(self._placeholder)
                new_word_entry.config(fg=TEXT_MUTED)

        new_word_entry.bind('<FocusIn>', _on_focus_in)
        new_word_entry.bind('<FocusOut>', _on_focus_out)
        new_word_entry.bind('<Return>', lambda e: self._add_word())

        tk.Button(
            add_row, text="+ Adicionar",
            font=("Segoe UI", 10, "bold"),
            bg=ACCENT, fg=BG,
            activebackground=ACCENT_SOFT, activeforeground=BG,
            relief='flat', bd=0, padx=16, pady=6, cursor='hand2',
            command=self._add_word
        ).pack(side='right', padx=(6, 0))

        self.dict_status_var = tk.StringVar()
        self.dict_status_label = tk.Label(
            sec, textvariable=self.dict_status_var,
            font=("Segoe UI", 9, "bold"), fg=TEXT_MUTED, bg=SURFACE, anchor='w'
        )
        self.dict_status_label.pack(fill='x', pady=(2, 6))

        # Lista + scrollbar + botão remover
        dict_frame = tk.Frame(sec, bg=SURFACE)
        dict_frame.pack(fill='x', pady=(0, 6))

        list_holder = tk.Frame(dict_frame, bg=SURFACE_ALT,
                               highlightthickness=1, highlightbackground=BORDER)
        list_holder.pack(side='left', fill='both', expand=True)

        scrollbar = tk.Scrollbar(
            list_holder, orient='vertical',
            bg=SURFACE_ALT, troughcolor=BG,
            activebackground=ACCENT_SOFT,
            relief='flat', bd=0, width=14,
        )
        scrollbar.pack(side='right', fill='y')

        self.dict_listbox = tk.Listbox(
            list_holder, height=6,
            font=("Segoe UI", 10),
            bg=SURFACE_ALT, fg=TEXT,
            selectbackground=ACCENT, selectforeground=BG,
            relief='flat', bd=0,
            highlightthickness=0,
            yscrollcommand=scrollbar.set,
        )
        self.dict_listbox.pack(side='left', fill='both', expand=True, ipady=3)
        scrollbar.config(command=self.dict_listbox.yview)

        for word in self.config.dictionary:
            self.dict_listbox.insert(tk.END, word)

        tk.Button(
            dict_frame, text="Remover",
            font=("Segoe UI", 10),
            bg=SURFACE_ALT, fg=DANGER,
            activebackground=BORDER, activeforeground=DANGER,
            relief='flat', bd=0, padx=10, pady=6, cursor='hand2',
            command=self._remove_word
        ).pack(side='right', padx=(6, 0), anchor='n')

    # ── Ações ───────────────────────────────────────────────────────────
    def _vol_display(self, v: float) -> str:
        if v <= 0.001:
            return "Mudo"
        return f"{int(round(v * 100))}%"

    def _on_volume_change(self, _value):
        self.volume_label.config(text=self._vol_display(self.volume_var.get()))

    def _preview_sound(self):
        """Toca o som de início com o volume atual para preview."""
        try:
            from feedback import Feedback
            fb = Feedback(sounds_enabled=True, volume=self.volume_var.get())
            fb.recording_started()
        except Exception as e:
            logger.warning(f"Falha ao preview: {e}")

    def _validate_key(self):
        key = self.key_var.get().strip()
        provider = self._current_provider()
        if not key:
            self._set_key_status("Insira a chave da API.", WARNING)
            return

        expected = PROVIDER_DEFAULTS[provider]["key_prefix"]
        if not key.startswith(expected):
            self._set_key_status(
                f"Chaves do {provider} começam com '{expected}'.", WARNING
            )
            return

        if not self.validate_key_fn:
            self._set_key_status("Validação indisponível.", TEXT_MUTED)
            return

        self._set_key_status("Validando...", TEXT_MUTED)

        def validate():
            valid = self.validate_key_fn(key, provider)
            try:
                self.root.after(0, lambda: self._set_key_status(
                    "✓ Chave válida." if valid else "✗ Chave inválida.",
                    SUCCESS if valid else DANGER,
                ))
            except Exception:
                pass

        threading.Thread(target=validate, daemon=True).start()

    def _set_key_status(self, message: str, color: str):
        self.key_status_var.set(message)
        self.key_status_label.config(fg=color)

    def _clear_history(self):
        if self.on_clear_history:
            self.on_clear_history()
        self.dict_status_var.set("Histórico limpo.")
        self.dict_status_label.config(fg=SUCCESS)

    def _retry_pending(self):
        if self.on_retry_pending:
            self.on_retry_pending()
        self.dict_status_var.set("Reenvio dos pendentes iniciado.")
        self.dict_status_label.config(fg=SUCCESS)

    def _current_provider(self) -> str:
        label = self.provider_var.get()
        for k, v in PROVIDER_LABEL.items():
            if v == label:
                return k
        return "groq"

    def _on_provider_change(self, _event=None):
        provider = self._current_provider()
        models = PROVIDER_MODELS.get(provider, [])
        self.model_combo.configure(values=models)
        if self.model_var.get() not in models:
            self.model_var.set(PROVIDER_DEFAULTS[provider]["model"])
        self._on_model_change()

    def _on_model_change(self, _event=None):
        self.model_hint_var.set(MODEL_HINTS.get(self.model_var.get(), ""))

    def _add_word(self):
        word = self.new_word_var.get().strip()
        if not word or word == getattr(self, '_placeholder', ''):
            self.dict_status_var.set("Digite uma palavra antes de clicar em Adicionar.")
            self.dict_status_label.config(fg=WARNING)
            return
        if word in self.dict_listbox.get(0, tk.END):
            self.dict_status_var.set(f"'{word}' já está no dicionário.")
            self.dict_status_label.config(fg=WARNING)
            return
        self.dict_listbox.insert(tk.END, word)
        self.dict_listbox.see(tk.END)  # rola até o item recém-adicionado
        self.dict_listbox.selection_clear(0, tk.END)
        self.dict_listbox.selection_set(tk.END)
        self.new_word_var.set("")
        self._word_entry.config(fg=TEXT)
        self._word_entry.focus_set()
        total = self.dict_listbox.size()
        self.dict_status_var.set(
            f"✓ '{word}' adicionada ({total} no total). Clique SALVAR no final."
        )
        self.dict_status_label.config(fg=SUCCESS)

    def _remove_word(self):
        selection = self.dict_listbox.curselection()
        if not selection:
            self.dict_status_var.set("Selecione uma palavra na lista antes de Remover.")
            self.dict_status_label.config(fg=WARNING)
            return
        word = self.dict_listbox.get(selection[0])
        self.dict_listbox.delete(selection[0])
        self.dict_status_var.set(f"✓ '{word}' removida. Clique SALVAR no final.")
        self.dict_status_label.config(fg=SUCCESS)

    def _save(self):
        self.config.api_key = self.key_var.get().strip()
        self.config.provider = self._current_provider()
        self.config.model = self.model_var.get()
        self.config.language = "pt"
        self.config.hotkey = self.hotkey_var.get()
        self.config.mode = self.mode_var.get()
        self.config.suppress_hotkey = self.suppress_var.get()
        self.config.feedback_sounds = self.sound_var.get()
        self.config.feedback_volume = float(self.volume_var.get())
        self.config.post_process = self.post_var.get()
        self.config.dictionary = list(self.dict_listbox.get(0, tk.END))
        self.config.max_recording_seconds = MAX_DURATION_CHOICES.get(
            self.duration_var.get(), self.config.max_recording_seconds
        )
        self.config.show_overlay = self.overlay_var.get()
        self.config.smart_profiles = self.profiles_var.get()
        self.config.window_context = self.window_ctx_var.get()
        self.config.paste_guard = self.paste_guard_var.get()
        self.config.history_size = HISTORY_CHOICES.get(
            self.history_var.get(), self.config.history_size
        )

        device_name = self.device_var.get()
        if device_name == "Padrão do sistema":
            self.config.input_device = None
            self.config.input_device_name = ""
        else:
            for idx, name in self.audio_devices:
                if name == device_name:
                    self.config.input_device = idx
                    # Guardar o nome junto: o índice muda sozinho quando um
                    # dispositivo de áudio entra ou sai do sistema.
                    self.config.input_device_name = name
                    break

        self.config.save()

        if self.on_save:
            self.on_save(self.config)

        self.root.destroy()
        logger.info("Configurações salvas pelo usuário.")
