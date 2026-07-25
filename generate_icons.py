"""
VozQMIX - Gerador de ícones usando a logo QMIX.
Usa a logo original e adiciona um indicador de estado (borda colorida).
Execute este script antes do build: python generate_icons.py
"""

import os
from PIL import Image, ImageDraw

# Caminho da logo QMIX original
LOGO_PATH = r"C:\Users\User\Documents\GitHub\qmixseo\img\android-chrome-512x512.png"


def create_state_icon(logo: Image.Image, border_color: tuple | None = None,
                      size: int = 256) -> Image.Image:
    """
    Cria ícone a partir da logo QMIX.
    Para estados ativos (gravando/processando), adiciona um indicador de borda colorida.
    """
    # Redimensionar logo para o tamanho desejado
    img = logo.copy().resize((size, size), Image.Resampling.LANCZOS)

    if border_color:
        draw = ImageDraw.Draw(img)
        # Desenha um anel colorido na borda para indicar estado
        border_w = max(size // 16, 4)
        draw.ellipse(
            [2, 2, size - 2, size - 2],
            outline=border_color, width=border_w
        )
        # Pequeno círculo indicador no canto inferior direito
        dot_size = size // 4
        dot_x = size - dot_size - 4
        dot_y = size - dot_size - 4
        draw.ellipse(
            [dot_x, dot_y, dot_x + dot_size, dot_y + dot_size],
            fill=border_color,
            outline=(255, 255, 255), width=max(size // 64, 2)
        )

    return img


def main():
    os.makedirs("assets", exist_ok=True)

    # Carregar logo QMIX
    if not os.path.exists(LOGO_PATH):
        print(f"ERRO: Logo nao encontrada em {LOGO_PATH}")
        print("Usando icones genericos...")
        return

    logo = Image.open(LOGO_PATH).convert('RGBA')
    print(f"  Logo carregada: {logo.size}")

    states = {
        "icon_idle": None,                      # Sem indicador (logo pura)
        "icon_recording": (220, 50, 50),         # Vermelho
        "icon_processing": (220, 180, 50),        # Amarelo
    }

    for name, color in states.items():
        img = create_state_icon(logo, border_color=color)

        # Salvar como .ico com múltiplos tamanhos
        ico_sizes = [(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
        ico_images = [img.resize(s, Image.Resampling.LANCZOS) for s in ico_sizes]

        ico_path = os.path.join("assets", f"{name}.ico")
        ico_images[0].save(
            ico_path, format='ICO',
            sizes=ico_sizes,
            append_images=ico_images[1:]
        )

        # Salvar também como .png (usado pelo pystray)
        png_path = os.path.join("assets", f"{name}.png")
        img.resize((64, 64), Image.Resampling.LANCZOS).save(png_path)

        print(f"  Criado: {ico_path} + {png_path}")

    # Copiar logo original para assets também
    logo_copy_path = os.path.join("assets", "logo_qmix.png")
    logo.save(logo_copy_path)
    print(f"  Copiada: {logo_copy_path}")

    print("Icones QMIX gerados com sucesso!")


if __name__ == "__main__":
    main()
