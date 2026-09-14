"""
Empacotamento do VozQMIX para macOS com py2app.

    python3 setup.py py2app          # gera dist/VozQMIX.app
    python3 setup.py py2app -A       # modo alias, para desenvolvimento

Precisa rodar NUM MAC — py2app monta a estrutura do .app e usa ferramentas
do próprio sistema.
"""

import os

from setuptools import setup

APP = ['main.py']

DATA_FILES = [
    ('assets', [
        os.path.join('assets', name)
        for name in sorted(os.listdir('assets'))
        if name.endswith('.png')
    ]),
]

PLIST = {
    'CFBundleName': 'VozQMIX',
    'CFBundleDisplayName': 'VozQMIX',
    'CFBundleIdentifier': 'com.qmix.vozqmix',
    'CFBundleVersion': '2.0.0',
    'CFBundleShortVersionString': '2.0.0',
    'NSHumanReadableCopyright': 'QMIX Digital',
    'LSMinimumSystemVersion': '11.0',

    # Agente: vive na barra de menus, sem ícone no Dock. A janela de
    # Configurações se promove a app comum enquanto está aberta.
    'LSUIElement': True,

    # OBRIGATÓRIO: sem esta chave o macOS encerra o app na hora em que ele
    # tenta abrir o microfone, sem sequer perguntar ao usuário.
    'NSMicrophoneUsageDescription':
        'O VozQMIX grava o microfone enquanto você segura o atalho para '
        'transcrever sua fala em texto.',

    # Usada pelas notificações via osascript.
    'NSAppleEventsUsageDescription':
        'O VozQMIX usa eventos do sistema para mostrar notificações.',

    # Só é pedida se o usuário ativar o contexto por título de janela.
    'NSScreenCaptureUsageDescription':
        'O título da janela ativa é usado como contexto para melhorar a '
        'precisão da transcrição. Nada é capturado nem gravado.',
}

OPTIONS = {
    'argv_emulation': False,   # com True o app trava esperando eventos Apple
    'plist': PLIST,
    'packages': [
        'openai', 'httpx', 'certifi', 'pynput', 'objc', 'AppKit', 'Foundation',
        'Quartz', 'PIL', 'pystray', 'numpy', 'sounddevice', 'soundfile',
    ],
    'includes': ['tkinter'],
    'excludes': ['pytest', 'setuptools', 'wheel'],
}

# O ícone é opcional: sem .icns o py2app usa o padrão (veja o README para
# gerar um a partir do PNG com iconutil).
if os.path.exists(os.path.join('assets', 'VozQMIX.icns')):
    OPTIONS['iconfile'] = os.path.join('assets', 'VozQMIX.icns')

setup(
    name='VozQMIX',
    app=APP,
    data_files=DATA_FILES,
    options={'py2app': OPTIONS},
    setup_requires=['py2app'],
)
