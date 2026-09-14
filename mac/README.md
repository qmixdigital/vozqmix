# VozQMIX para macOS

Transcritor de voz com IA. Segure uma tecla, fale, solte — o texto aparece
digitado onde o cursor estiver, em qualquer aplicativo.

Vive na barra de menus (não ocupa o Dock), usa Groq ou OpenAI e é feito para
português do Brasil. É a versão macOS do VozQMIX para Windows, com as mesmas
funcionalidades.

> **Status:** o código está completo, mas **nunca foi executado num Mac** —
> foi escrito e testado a partir de uma máquina Windows. A metade portátil
> (transcrição, histórico, fila, perfis, configuração) tem 46 testes
> automatizados passando; a metade nativa (AppKit, Quartz, Keychain) precisa
> da primeira execução num Mac para ser validada. Veja
> [O que ainda não foi validado](#o-que-ainda-não-foi-validado).

---

## Instalação

### Opção 1 — gerar o aplicativo

Num Mac com Python 3.11+:

```bash
cd "VozQMIX Mac"
./build.sh
```

Sai um `dist/VozQMIX.app`. Arraste para `/Applications`.

### Opção 2 — rodar direto do código

```bash
pip3 install -r requirements.txt
python3 main.py
```

Nesse modo as permissões do sistema são pedidas para o **Terminal** (ou para
o app que executou o Python), não para o VozQMIX. Serve bem para testar.

## Permissões (a parte que costuma dar trabalho)

O macOS bloqueia captura de teclado e colagem por padrão. Sem autorizar, o
app abre, o ícone aparece na barra e **nada acontece** — sem mensagem de erro
nenhuma. Por isso o VozQMIX checa e avisa na primeira execução.

| Permissão | Para quê | Obrigatória |
|---|---|---|
| **Acessibilidade** | Capturar o atalho global e enviar ⌘V | Sim |
| **Microfone** | Gravar a fala | Sim |
| **Gravação de Tela** | Ler o título da janela ativa (contexto do Whisper) | Não |

Ajustes do Sistema → Privacidade e Segurança → cada uma delas. O app abre
esse painel sozinho quando detecta que falta Acessibilidade.

Sem Gravação de Tela, o VozQMIX apenas deixa de mandar o título da janela
como contexto — os perfis por aplicativo continuam funcionando, porque eles
usam o *bundle identifier*, que não exige permissão.

## Uso

| Ação | Como |
|------|------|
| Gravar | Segurar a tecla de atalho (padrão: `F9`) e falar |
| Parar | Soltar a tecla — a transcrição começa sozinha |
| Modo alternado | Configurações → "Alternar (pressionar)" |
| Recopiar algo | Barra de menus → Últimas transcrições → clicar no item |
| Configurar | Barra de menus → Configurações |

Em teclados completos, `F13` a `F19` são as melhores teclas: o macOS não usa
nenhuma delas. Em notebooks, `F9`–`F12` (pode ser preciso segurar `Fn`,
dependendo do ajuste "Usar teclas F1, F2 etc. como teclas de função padrão").

Combinações com `⌘` não são recomendadas — quase toda letra com Command já é
atalho de algum app.

## Recursos

Iguais aos da versão Windows:

- **Velocidade** — upload em FLAC (~metade do WAV), conexão aberta enquanto
  você fala, e ditados curtos já bem formatados pulam o pós-processamento
- **Nada se perde** — histórico na barra de menus, guarda de colagem quando
  você troca de app, fila de reenvio quando a internet cai, e a área de
  transferência (inclusive imagens e arquivos) volta ao lugar depois
- **Contexto** — a formatação se adapta ao app: Terminal e Xcode sem
  pontuação decorativa, Mail com parágrafos, WhatsApp informal
- **HUD** — pílula flutuante com cronômetro e nível do microfone, que não
  rouba o foco (`NSPanel` não-ativável)
- **Dicionário** — palavras que a IA deve respeitar

## Onde ficam os arquivos

```
~/Library/Application Support/VozQMIX/
    config.json      configurações (SEM a chave da API)
    history.json     últimas transcrições
    pending/         áudios aguardando reenvio
    vozqmix.lock     controle de instância única

~/Library/Logs/VozQMIX/
    vozqmix.log              log do app
    vozqmix-settings.log     log da janela de Configurações

~/Library/LaunchAgents/
    com.qmix.vozqmix.plist   só existe se "Iniciar com o sistema" estiver ligado
```

A **chave da API fica no Keychain**, não no `config.json` — é o equivalente
macOS do DPAPI usado no Windows. Se você já tinha um `config.json` da versão
antiga com a chave dentro, ela é migrada para o Keychain na primeira execução
e removida do arquivo.

## Diferenças em relação à versão Windows

| Assunto | Windows | macOS |
|---|---|---|
| Chave da API | DPAPI | Keychain (`security`) |
| Atalho global | `keyboard` | `pynput` + event tap |
| Colagem | Win32 clipboard + Ctrl+V | NSPasteboard + ⌘V |
| HUD | Tk sem foco (`WS_EX_NOACTIVATE`) | `NSPanel` não-ativável |
| Bandeja | pystray em thread | pystray na thread principal |
| Configurações | Tk na thread principal | Tk em **processo separado** |
| Início automático | Registro (Run) | LaunchAgent |
| Alvo da colagem | Handle da janela | PID do aplicativo |

**Por que as Configurações rodam em outro processo:** Tk e AppKit disputam a
thread principal. No macOS quem fica com ela é o NSApplication da barra de
menus, então não sobraria thread para o Tk. Em processos separados, cada um
tem a sua e ninguém trava. O filho grava o mesmo `config.json`; o pai
recarrega quando a janela fecha.

## Desenvolvimento

```
main.py             orquestração; NSApplication na thread principal
mainthread.py       agenda trabalho de interface na thread principal
audio_recorder.py   captura do microfone (sounddevice) e gravação em FLAC
transcriber.py      Whisper + pós-processamento com LLM
text_injector.py    NSPasteboard e ⌘V via Quartz
hotkey_manager.py   atalho global (pynput), supressão seletiva e watchdog
window_context.py   app ativo (NSWorkspace) e perfis por bundle id
history.py          histórico persistido
pending.py          fila de áudios que falharam
overlay.py          HUD flutuante (NSPanel sem foco)
tray_app.py         ícone da barra de menus (pystray)
settings_app.py     processo da janela de Configurações
ui_dialogs.py       diálogos em Tkinter
feedback.py         bipes gerados em memória, tocados com NSSound
config.py           configuração + Keychain
utils.py            caminhos, log, instância única, permissões
```

Testes (rodam em qualquer sistema — os módulos portáteis não importam AppKit
no topo justamente para isso):

```bash
python3 -m unittest discover -s tests -v
```

## O que ainda não foi validado

Escrito no Windows, então **a primeira execução num Mac é o verdadeiro
teste**. Estes são os pontos que eu revisaria primeiro, em ordem:

1. **Supressão da tecla** (`hotkey_manager.py`) — o `darwin_intercept` recebe
   o código físico da tecla; confira se a sua tecla de atalho realmente para
   de chegar nos outros apps.
2. **Janela de Configurações no app empacotado** — o processo se promove a
   app comum para poder receber teclado (`_become_regular_app`). Se a janela
   abrir mas não aceitar digitação, é aí que está.
3. **HUD** — deve aparecer embaixo e no centro, sem roubar foco. Se ao ditar
   o texto colar no lugar errado, suspeite dele primeiro.
4. **Restauração da área de transferência** — copie uma imagem, dite algo e
   confirme que a imagem voltou.
5. **Ícone na barra de menus** — os PNGs são coloridos e vão redimensionados
   para 22pt; pode ser que fiquem melhores como imagem *template*
   (monocromática).
6. **LaunchAgent** — ligue "Iniciar com o sistema", reinicie e confirme.

Se algum desses falhar, o log em `~/Library/Logs/VozQMIX/vozqmix.log` diz
exatamente até onde o app chegou.
