"""
VozQMIX - HUD flutuante de gravação.

Uma pílula discreta na parte de baixo da tela mostrando o que está
acontecendo: tempo de gravação, nível do microfone ao vivo, transcrição em
andamento e o resultado. Sem isso, o único retorno era o ícone da bandeja —
fácil demais falar dez segundos para descobrir depois que o microfone estava
mudo ou que a gravação nem tinha começado.

Detalhe crítico: a janela NÃO pode roubar o foco. Se roubasse, o Ctrl+V da
colagem iria parar no lugar errado. Por isso o estilo estendido recebe
WS_EX_NOACTIVATE (nunca ativa) e WS_EX_TRANSPARENT (cliques atravessam),
além de WS_EX_TOOLWINDOW para não aparecer no Alt+Tab.

Todos os métodos públicos devem ser chamados na thread da interface
(use a UiBridge).
"""

import ctypes
import logging
import tkinter as tk
from collections import deque

logger = logging.getLogger(__name__)

# Estilos estendidos do Win32
GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_TRANSPARENT = 0x00000020
WS_EX_NOACTIVATE = 0x08000000

# Paleta (mesma identidade dos diálogos)
PILL_BG = '#121824'
PILL_BORDER = '#243044'
TRANSPARENT_KEY = '#ff00fe'  # cor-chave que o Windows torna 100% transparente
TEXT = '#e8ecf4'
TEXT_MUTED = '#8b95a7'
ACCENT = '#1aff66'
REC = '#ff4d5e'
WARN = '#fbbf24'
DANGER = '#ff5566'

WIDTH = 268
HEIGHT = 52
MARGIN_BOTTOM = 96
BARS = 9


class Overlay:
    """HUD sem foco, desenhado sobre todas as janelas."""

    def __init__(self, root: tk.Misc, enabled: bool = True):
        self._root = root
        self.enabled = enabled
        self._win: tk.Toplevel | None = None
        self._canvas: tk.Canvas | None = None
        self._after_id = None
        self._visible = False
        self._level_fn = None
        self._elapsed_fn = None
        self._levels: deque[float] = deque([0.0] * BARS, maxlen=BARS)
        self._phase = 0

    # ── Construção ──────────────────────────────────────────────────────
    def _build(self):
        if self._win is not None:
            return

        win = tk.Toplevel(self._root)
        win.withdraw()
        win.overrideredirect(True)
        win.attributes('-topmost', True)
        try:
            win.attributes('-transparentcolor', TRANSPARENT_KEY)
        except tk.TclError:
            logger.debug("transparentcolor indisponível; usando fundo sólido.")
        win.configure(bg=TRANSPARENT_KEY)

        canvas = tk.Canvas(
            win, width=WIDTH, height=HEIGHT,
            bg=TRANSPARENT_KEY, highlightthickness=0, bd=0,
        )
        canvas.pack()

        screen_w = win.winfo_screenwidth()
        screen_h = win.winfo_screenheight()
        x = (screen_w - WIDTH) // 2
        y = screen_h - HEIGHT - MARGIN_BOTTOM
        win.geometry(f"{WIDTH}x{HEIGHT}+{x}+{y}")

        self._win = win
        self._canvas = canvas
        win.update_idletasks()
        self._apply_no_activate()

    def _apply_no_activate(self):
        """Marca a janela como não-ativável e click-through no Win32."""
        if self._win is None:
            return
        try:
            hwnd = ctypes.windll.user32.GetParent(self._win.winfo_id())
            if not hwnd:
                hwnd = self._win.winfo_id()
            user32 = ctypes.windll.user32
            get_style = getattr(user32, 'GetWindowLongPtrW', user32.GetWindowLongW)
            set_style = getattr(user32, 'SetWindowLongPtrW', user32.SetWindowLongW)
            current = get_style(hwnd, GWL_EXSTYLE)
            set_style(
                hwnd, GWL_EXSTYLE,
                current | WS_EX_NOACTIVATE | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW,
            )
        except Exception as e:
            logger.debug(f"Não foi possível aplicar estilo sem foco: {e}")

    # ── Estados ─────────────────────────────────────────────────────────
    def show_recording(self, level_fn=None, elapsed_fn=None):
        """Mostra o HUD em modo gravação, animando nível e cronômetro."""
        if not self.enabled:
            return
        self._level_fn = level_fn
        self._elapsed_fn = elapsed_fn
        self._levels = deque([0.0] * BARS, maxlen=BARS)
        self._show()
        self._cancel_tick()
        self._tick_recording()

    def show_processing(self):
        """Troca para 'transcrevendo', com reticências animadas."""
        if not self.enabled:
            return
        self._show()
        self._cancel_tick()
        self._phase = 0
        self._tick_processing()

    def flash_done(self, chars: int):
        """Confirmação verde e some sozinho."""
        if not self.enabled:
            return
        self._flash(f"✓  {chars} caracteres colados", ACCENT, 1100)

    def flash_copied(self, chars: int):
        """A janela mudou: texto ficou no clipboard em vez de ser colado."""
        if not self.enabled:
            return
        self._flash(f"📋  Copiado ({chars} chars) — a janela mudou", WARN, 2600)

    def flash_error(self, message: str):
        if not self.enabled:
            return
        self._flash(f"⚠  {message}", DANGER, 2800)

    def hide(self):
        self._cancel_tick()
        self._visible = False
        if self._win is not None:
            try:
                self._win.withdraw()
            except Exception:
                pass

    def set_enabled(self, enabled: bool):
        self.enabled = enabled
        if not enabled:
            self.hide()

    def destroy(self):
        self._cancel_tick()
        if self._win is not None:
            try:
                self._win.destroy()
            except Exception:
                pass
            self._win = None
            self._canvas = None

    # ── Animação ────────────────────────────────────────────────────────
    def _show(self):
        self._build()
        if not self._visible and self._win is not None:
            self._win.deiconify()
            self._win.lift()
            self._visible = True
            # deiconify pode recriar o handle: reforça o estilo sem foco.
            self._apply_no_activate()

    def _cancel_tick(self):
        if self._after_id is not None and self._win is not None:
            try:
                self._win.after_cancel(self._after_id)
            except Exception:
                pass
        self._after_id = None

    def _tick_recording(self):
        if self._win is None or not self._visible:
            return

        level = 0.0
        try:
            if self._level_fn:
                level = float(self._level_fn())
        except Exception:
            level = 0.0
        self._levels.append(level)

        elapsed = 0.0
        try:
            if self._elapsed_fn:
                elapsed = float(self._elapsed_fn())
        except Exception:
            elapsed = 0.0

        minutes, seconds = divmod(int(elapsed), 60)
        silent = max(self._levels) < 0.0015 and elapsed > 1.2
        label = "Microfone mudo?" if silent else f"Gravando  {minutes}:{seconds:02d}"

        self._draw(
            dot_color=WARN if silent else REC,
            text=label,
            text_color=WARN if silent else TEXT,
            meter=True,
        )
        self._after_id = self._win.after(80, self._tick_recording)

    def _tick_processing(self):
        if self._win is None or not self._visible:
            return
        self._phase = (self._phase + 1) % 4
        dots = "." * self._phase
        self._draw(
            dot_color=ACCENT,
            text=f"Transcrevendo{dots}",
            text_color=TEXT,
            meter=False,
            spinner=True,
        )
        self._after_id = self._win.after(220, self._tick_processing)

    def _flash(self, text: str, color: str, duration_ms: int):
        self._show()
        self._cancel_tick()
        self._draw(dot_color=color, text=text, text_color=color, meter=False)
        self._after_id = self._win.after(duration_ms, self.hide)

    # ── Desenho ─────────────────────────────────────────────────────────
    def _draw(self, dot_color: str, text: str, text_color: str,
              meter: bool = False, spinner: bool = False):
        canvas = self._canvas
        if canvas is None:
            return
        canvas.delete('all')

        self._round_rect(
            canvas, 1, 1, WIDTH - 1, HEIGHT - 1, 16,
            fill=PILL_BG, outline=PILL_BORDER,
        )

        # Indicador circular à esquerda (pulsa durante a gravação)
        cx, cy, r = 22, HEIGHT // 2, 5
        if spinner:
            extent = 90 + self._phase * 60
            canvas.create_arc(
                cx - r - 2, cy - r - 2, cx + r + 2, cy + r + 2,
                start=self._phase * 90, extent=extent,
                style='arc', outline=dot_color, width=2,
            )
        else:
            canvas.create_oval(
                cx - r, cy - r, cx + r, cy + r,
                fill=dot_color, outline='',
            )

        canvas.create_text(
            40, cy, text=text, anchor='w',
            fill=text_color, font=("Segoe UI", 9, "bold"),
        )

        if meter:
            self._draw_meter(canvas)

    def _draw_meter(self, canvas: tk.Canvas):
        """Barras de nível do microfone, mais recentes à direita."""
        base_x = WIDTH - 22
        cy = HEIGHT // 2
        for i, level in enumerate(reversed(self._levels)):
            # Escala perceptual: RMS de fala vive na faixa 0.01–0.25.
            norm = min(1.0, (max(level, 0.0) ** 0.5) * 2.4)
            height = max(2, int(norm * 16))
            x = base_x - i * 6
            color = ACCENT if norm > 0.08 else TEXT_MUTED
            canvas.create_rectangle(
                x - 2, cy - height // 2, x, cy + height // 2,
                fill=color, outline='',
            )

    @staticmethod
    def _round_rect(canvas: tk.Canvas, x1, y1, x2, y2, r, **kwargs):
        """Retângulo arredondado via polígono suavizado (Tk não tem nativo)."""
        points = [
            x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r,
            x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
            x1, y2, x1, y2 - r, x1, y1 + r, x1, y1,
        ]
        return canvas.create_polygon(points, smooth=True, **kwargs)
