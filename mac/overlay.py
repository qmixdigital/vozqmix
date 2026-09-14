"""
VozQMIX (macOS) - HUD flutuante de gravação.

Uma pílula discreta na parte de baixo da tela mostrando o que está
acontecendo: tempo de gravação, nível do microfone ao vivo, transcrição em
andamento e o resultado.

O detalhe crítico é o mesmo da versão Windows: a janela NÃO pode roubar o
foco, senão o ⌘V da colagem vai parar no lugar errado. No macOS isso se
resolve com um NSPanel:

  • NSWindowStyleMaskNonactivatingPanel — o painel nunca vira janela ativa
  • orderFrontRegardless() — aparece sem ativar o app
  • setIgnoresMouseEvents_(True) — cliques atravessam
  • canJoinAllSpaces + stationary — acompanha o usuário entre espaços

Todos os métodos públicos precisam rodar na thread principal (use
mainthread.run_on_main).
"""

import logging

from mainthread import run_later

logger = logging.getLogger(__name__)

WIDTH = 268.0
HEIGHT = 52.0
MARGIN_BOTTOM = 96.0
BARS = 9

# Paleta (mesma identidade dos diálogos)
_PILL_BG = (0.070, 0.094, 0.141, 0.96)
_PILL_BORDER = (0.141, 0.188, 0.267, 1.0)
_TEXT = (0.910, 0.925, 0.957, 1.0)
_TEXT_MUTED = (0.545, 0.584, 0.655, 1.0)
_ACCENT = (0.102, 1.0, 0.400, 1.0)
_REC = (1.0, 0.302, 0.369, 1.0)
_WARN = (0.984, 0.749, 0.141, 1.0)
_DANGER = (1.0, 0.333, 0.400, 1.0)


def _color(rgba):
    from AppKit import NSColor
    r, g, b, a = rgba
    return NSColor.colorWithCalibratedRed_green_blue_alpha_(r, g, b, a)


_view_class = None


def _make_view_class():
    """
    Cria a subclasse de NSView só quando o AppKit está disponível.
    Definir a classe no import quebraria a importação do módulo fora do
    macOS (e nos testes das partes puras).

    O resultado fica em cache porque o Objective-C registra classes por nome
    no processo inteiro: criar "HudView" duas vezes é erro de runtime.
    """
    global _view_class
    if _view_class is not None:
        return _view_class

    from AppKit import (
        NSView, NSBezierPath, NSFont, NSFontAttributeName,
        NSForegroundColorAttributeName,
    )
    from Foundation import NSAttributedString, NSMakeRect, NSMakePoint

    class HudView(NSView):
        """Desenha a pílula: indicador, texto e medidor de nível."""

        def initWithFrame_(self, frame):
            self = super().initWithFrame_(frame)
            if self is None:
                return None
            self.text = ""
            self.text_color = _TEXT
            self.dot_color = _ACCENT
            self.levels = [0.0] * BARS
            self.show_meter = False
            self.spinner_phase = 0
            self.show_spinner = False
            return self

        def isOpaque(self):
            return False

        def drawRect_(self, rect):
            # Pílula de fundo
            body = NSMakeRect(1, 1, WIDTH - 2, HEIGHT - 2)
            path = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
                body, 16, 16
            )
            _color(_PILL_BG).set()
            path.fill()
            _color(_PILL_BORDER).set()
            path.setLineWidth_(1.0)
            path.stroke()

            cy = HEIGHT / 2

            # Indicador à esquerda
            if self.show_spinner:
                arc = NSBezierPath.bezierPath()
                arc.appendBezierPathWithArcWithCenter_radius_startAngle_endAngle_(
                    NSMakePoint(22, cy), 7,
                    self.spinner_phase * 90,
                    self.spinner_phase * 90 + 140,
                )
                _color(self.dot_color).set()
                arc.setLineWidth_(2.0)
                arc.stroke()
            else:
                dot = NSBezierPath.bezierPathWithOvalInRect_(
                    NSMakeRect(17, cy - 5, 10, 10)
                )
                _color(self.dot_color).set()
                dot.fill()

            # Texto
            attrs = {
                NSFontAttributeName: NSFont.boldSystemFontOfSize_(12),
                NSForegroundColorAttributeName: _color(self.text_color),
            }
            label = NSAttributedString.alloc().initWithString_attributes_(
                self.text, attrs
            )
            size = label.size()
            label.drawAtPoint_(NSMakePoint(40, cy - size.height / 2))

            if self.show_meter:
                self._draw_meter(cy)

        def _draw_meter(self, cy):
            base_x = WIDTH - 22
            for i, level in enumerate(reversed(self.levels)):
                # Escala perceptual: RMS de fala vive na faixa 0.01–0.25.
                norm = min(1.0, (max(level, 0.0) ** 0.5) * 2.4)
                height = max(2.0, norm * 16)
                x = base_x - i * 6
                _color(_ACCENT if norm > 0.08 else _TEXT_MUTED).set()
                bar = NSBezierPath.bezierPathWithRect_(
                    NSMakeRect(x - 2, cy - height / 2, 2.5, height)
                )
                bar.fill()

    _view_class = HudView
    return _view_class


class Overlay:
    """HUD sem foco, desenhado sobre todas as janelas."""

    def __init__(self, enabled: bool = True):
        self.enabled = enabled
        self._panel = None
        self._view = None
        self._visible = False
        self._token = 0          # invalida animações antigas
        self._level_fn = None
        self._elapsed_fn = None
        self._levels = [0.0] * BARS

    # ── Construção ──────────────────────────────────────────────────────
    def _build(self):
        if self._panel is not None:
            return
        try:
            from AppKit import (
                NSPanel, NSBackingStoreBuffered, NSColor, NSScreen,
                NSStatusWindowLevel, NSWindowStyleMaskBorderless,
                NSWindowStyleMaskNonactivatingPanel,
                NSWindowCollectionBehaviorCanJoinAllSpaces,
                NSWindowCollectionBehaviorStationary,
                NSWindowCollectionBehaviorFullScreenAuxiliary,
            )
            from Foundation import NSMakeRect

            screen = NSScreen.mainScreen()
            visible = screen.visibleFrame()
            x = visible.origin.x + (visible.size.width - WIDTH) / 2
            y = visible.origin.y + MARGIN_BOTTOM

            panel = NSPanel.alloc().initWithContentRect_styleMask_backing_defer_(
                NSMakeRect(x, y, WIDTH, HEIGHT),
                NSWindowStyleMaskBorderless | NSWindowStyleMaskNonactivatingPanel,
                NSBackingStoreBuffered,
                False,
            )
            panel.setLevel_(NSStatusWindowLevel)
            panel.setOpaque_(False)
            panel.setBackgroundColor_(NSColor.clearColor())
            panel.setHasShadow_(True)
            panel.setIgnoresMouseEvents_(True)
            panel.setHidesOnDeactivate_(False)
            panel.setReleasedWhenClosed_(False)
            panel.setCollectionBehavior_(
                NSWindowCollectionBehaviorCanJoinAllSpaces
                | NSWindowCollectionBehaviorStationary
                | NSWindowCollectionBehaviorFullScreenAuxiliary
            )

            view_class = _make_view_class()
            view = view_class.alloc().initWithFrame_(
                NSMakeRect(0, 0, WIDTH, HEIGHT)
            )
            panel.setContentView_(view)

            self._panel = panel
            self._view = view
        except Exception as e:
            logger.error(f"Falha ao criar o HUD (seguindo sem ele): {e}")
            self.enabled = False

    # ── Estados ─────────────────────────────────────────────────────────
    def show_recording(self, level_fn=None, elapsed_fn=None):
        if not self.enabled:
            return
        self._level_fn = level_fn
        self._elapsed_fn = elapsed_fn
        self._levels = [0.0] * BARS
        self._show()
        self._token += 1
        self._tick_recording(self._token)

    def show_processing(self):
        if not self.enabled:
            return
        self._show()
        self._token += 1
        self._tick_processing(self._token, 0)

    def flash_done(self, chars: int):
        self._flash(f"✓  {chars} caracteres colados", _ACCENT, 1.1)

    def flash_copied(self, chars: int):
        self._flash(f"📋  Copiado ({chars}) — o app mudou", _WARN, 2.6)

    def flash_error(self, message: str):
        self._flash(f"⚠  {message}", _DANGER, 2.8)

    def hide(self):
        self._token += 1
        self._visible = False
        if self._panel is not None:
            try:
                self._panel.orderOut_(None)
            except Exception:
                pass

    def set_enabled(self, enabled: bool):
        self.enabled = enabled
        if not enabled:
            self.hide()

    def destroy(self):
        self._token += 1
        if self._panel is not None:
            try:
                self._panel.close()
            except Exception:
                pass
            self._panel = None
            self._view = None

    # ── Animação ────────────────────────────────────────────────────────
    def _show(self):
        self._build()
        if self._panel is None:
            return
        if not self._visible:
            # orderFrontRegardless mostra sem ativar o app — é o que impede
            # o HUD de roubar o foco de onde o texto vai ser colado.
            self._panel.orderFrontRegardless()
            self._visible = True

    def _tick_recording(self, token: int):
        if token != self._token or not self._visible or self._view is None:
            return

        level = 0.0
        try:
            if self._level_fn:
                level = float(self._level_fn())
        except Exception:
            level = 0.0
        self._levels = (self._levels + [level])[-BARS:]

        elapsed = 0.0
        try:
            if self._elapsed_fn:
                elapsed = float(self._elapsed_fn())
        except Exception:
            elapsed = 0.0

        minutes, seconds = divmod(int(elapsed), 60)
        silent = max(self._levels) < 0.0015 and elapsed > 1.2

        self._view.text = (
            "Microfone mudo?" if silent else f"Gravando  {minutes}:{seconds:02d}"
        )
        self._view.text_color = _WARN if silent else _TEXT
        self._view.dot_color = _WARN if silent else _REC
        self._view.levels = list(self._levels)
        self._view.show_meter = True
        self._view.show_spinner = False
        self._view.setNeedsDisplay_(True)

        run_later(0.08, self._tick_recording, token)

    def _tick_processing(self, token: int, phase: int):
        if token != self._token or not self._visible or self._view is None:
            return

        self._view.text = "Transcrevendo" + "." * (phase % 4)
        self._view.text_color = _TEXT
        self._view.dot_color = _ACCENT
        self._view.show_meter = False
        self._view.show_spinner = True
        self._view.spinner_phase = phase
        self._view.setNeedsDisplay_(True)

        run_later(0.22, self._tick_processing, token, phase + 1)

    def _flash(self, text: str, color, duration: float):
        if not self.enabled:
            return
        self._show()
        if self._view is None:
            return
        self._token += 1
        token = self._token

        self._view.text = text
        self._view.text_color = color
        self._view.dot_color = color
        self._view.show_meter = False
        self._view.show_spinner = False
        self._view.setNeedsDisplay_(True)

        def maybe_hide():
            if token == self._token:
                self.hide()

        run_later(duration, maybe_hide)
