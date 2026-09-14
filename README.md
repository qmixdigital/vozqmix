# VozQMIX

Transcritor de voz com IA para Windows. Segure uma tecla, fale, solte — o texto
aparece digitado onde o cursor estiver, em qualquer aplicativo.

Roda na bandeja do sistema, usa Groq (rápido e barato) ou OpenAI, e é feito
para português do Brasil.

---

## Como funciona

```
tecla pressionada  →  grava do microfone  →  tecla solta  →  Whisper  →  limpeza com LLM  →  cola no app
```

O áudio vai para a nuvem só durante a transcrição; nada fica armazenado fora
do seu PC. A chave da API é guardada criptografada com o DPAPI do Windows.

## Recursos

**Velocidade**
- Upload em FLAC (lossless, cerca de metade do tamanho de um WAV)
- A conexão TLS é aberta assim que você começa a falar, não depois
- Ditados curtos pulam o pós-processamento — o Whisper já pontua bem

**Nada se perde**
- Histórico das últimas transcrições no menu da bandeja, com recópia em um clique
- Se a janela mudar durante a transcrição, o texto vai para a área de
  transferência em vez de ser colado no lugar errado
- Falha de rede não apaga a gravação: o áudio entra numa fila e é reenviado
  sozinho quando a conexão volta
- O conteúdo do seu clipboard (inclusive imagens e arquivos) volta ao lugar
  depois da colagem

**Contexto**
- A formatação se adapta ao aplicativo: código e terminal saem sem pontuação
  decorativa, e-mail sai com parágrafos, chat sai informal
- O título da janela ativa entra como contexto do Whisper, melhorando nomes
  próprios e jargão técnico
- Dicionário personalizado para marcas, nomes e termos que a IA costuma errar

**Interface**
- HUD flutuante com tempo de gravação e nível do microfone ao vivo (avisa
  quando o microfone está mudo, antes de você falar por um minuto à toa)
- Sons discretos de início, fim e conclusão, com volume ajustável
- Ícone de bandeja com estado (ocioso / gravando / transcrevendo)

## Instalação

Baixe/gere o `dist\VozQMIX.exe` e execute. Na primeira vez ele pede a chave da API:

- **Groq** (recomendado): https://console.groq.com/keys — chave começa com `gsk_`
- **OpenAI**: https://platform.openai.com/api-keys — chave começa com `sk-`

Para rodar direto do código:

```bat
pip install -r requirements.txt
python main.py
```

Use `python main.py --debug` para ver o log no console.

## Uso

| Ação | Como |
|------|------|
| Gravar | Segurar a tecla de atalho (padrão: `F9`) e falar |
| Parar | Soltar a tecla — a transcrição começa sozinha |
| Modo alternado | Configurações → "Alternar (pressionar)": uma vez começa, outra termina |
| Recopiar algo | Bandeja → Últimas transcrições → clicar no item |
| Configurar | Bandeja → Configurações |

Dica: `scroll lock` é a melhor tecla de atalho — o Windows não usa para mais nada.

## Configurações

| Seção | O que ajusta |
|-------|--------------|
| Serviço de IA | Provedor, chave (com validação), modelo, pontuação automática |
| Atalho | Tecla, modo (segurar/alternar), bloqueio da tecla em outros apps |
| Áudio | Microfone, duração máxima, sons e volume |
| Comportamento | HUD, perfis por aplicativo, contexto da janela, guarda de colagem, histórico |
| Dicionário | Palavras que a IA deve respeitar |

Tudo fica em `%APPDATA%\VozQMIX\`:

```
config.json      configurações (chave criptografada com DPAPI)
history.json     últimas transcrições
pending/         áudios aguardando reenvio
logs/            vozqmix.log (com rotação em 1 MB)
```

## Desenvolvimento

```
main.py             orquestração e ciclo de vida
audio_recorder.py   captura do microfone (sounddevice) e gravação em FLAC/WAV
transcriber.py      Whisper + pós-processamento com LLM
text_injector.py    clipboard e Ctrl+V via Win32
hotkey_manager.py   hotkey global, supressão de tecla e watchdog
window_context.py   janela ativa, perfis por aplicativo
history.py          histórico persistido
pending.py          fila de áudios que falharam
overlay.py          HUD flutuante (sem foco, click-through)
ui_bridge.py        execução de callbacks na thread da interface
ui_dialogs.py       setup inicial e configurações (Tkinter)
tray_app.py         ícone e menu da bandeja (pystray)
feedback.py         bipes gerados em memória
config.py           configuração + DPAPI
utils.py            log, instância única, classificação de erros
```

**Threads:** a principal roda o Tkinter (HUD e diálogos); o tray tem a sua;
hotkeys e transcrição usam threads efêmeras. Qualquer coisa que toque na
interface passa pela `UiBridge` — Tkinter não é thread-safe.

Testes:

```bat
python -m unittest discover -s tests -v
```

Build do executável (roda os testes antes e preserva o `.exe` antigo como
`VozQMIX.old.exe`):

```bat
build.bat
```

## Versão para macOS

A pasta [mac/](mac/) contém o porte completo para macOS, com instalador de
duplo clique (`instalar.command`) e guias em texto. Veja o
[README do macOS](mac/README.md) para permissões e detalhes.

## Licença

MIT. Use, modifique e distribua à vontade. Veja [LICENSE](LICENSE).

## Problemas comuns

| Sintoma | Causa provável |
|---------|----------------|
| HUD diz "Microfone mudo" | Microfone errado nas Configurações ou mudo no Windows |
| "Chave da API inválida" | Chave expirada ou do provedor errado (`gsk_` × `sk-`) |
| Texto colado no app errado | Ative "Não colar se a janela mudar" nas Configurações |
| Tecla de atalho dispara ação em outro app | Ative "Bloquear tecla de chegar em outros apps" (F9–F12, scroll lock) |
| Nada acontece ao apertar a tecla | Outra instância já está rodando — veja a bandeja |
