# fila-gpu

[![testes](https://github.com/DaviLuisSantos/fila-gpu/actions/workflows/testes.yml/badge.svg)](https://github.com/DaviLuisSantos/fila-gpu/actions/workflows/testes.yml)
![Windows](https://img.shields.io/badge/Windows-10%20%7C%2011-0078d4)
![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776ab)
![sem dependências](https://img.shields.io/badge/depend%C3%AAncias-nenhuma-2ea44f)
[![MIT](https://img.shields.io/badge/licen%C3%A7a-MIT-lightgrey)](LICENSE)

**Uma fila para a sua placa de vídeo.** Várias sessões do Claude Code, scripts e terminais dividem uma GPU só, um trabalho
por vez, e você toma a placa de volta com um comando quando quiser jogar.

> **In English:** a GPU job queue for a single Windows PC shared by several Claude Code sessions, scripts and you. One job at a
> time, shortest first, with priorities, ETAs, a hook that stops agents from bypassing the queue, and a game mode that freezes
> everything and resumes it later. Python standard library only, no daemon. Docs, commands and messages are in Portuguese.

```text
$ gpu status
Placa: 7.4 de 12 GB, 100% de uso
Rodando: #12 Clipes do episódio 3 (prioridade normal, 4 de 10), há 8 min, faltam 12 min; no próximo intervalo dá a vez para #14
1º: #14 Voz do trailer (prioridade normal), começa em 1 min, termina em 3 min
2º: #13 Treino da LoRA (prioridade baixa), começa em 15 min, termina em 1 h 00 min
```

## Por que existe

Quando dois modelos não cabem juntos na placa, o Windows não dá erro: ele joga parte da memória para a RAM e os dois passam a
rodar várias vezes mais devagar. Isso acontece o tempo todo quando duas ou três sessões de um agente resolvem gerar voz,
transcrever e renderizar ao mesmo tempo, porque uma não sabe da outra.

Um depois do outro termina antes de todos juntos. A fila faz isso sem ninguém precisar combinar nada.

## O que ela faz

- **Um trabalho por vez**, visível de qualquer terminal, script ou sessão do Claude, com quanto falta e quando o seu começa.
- **O mais curto passa na frente**, inclusive de quem já está rodando, se ele souber dar a vez. A conta inclui o tempo de
  recarregar o modelo, então a troca só acontece quando compensa.
- **Carona**: um trabalho curto que cabe na memória roda junto com um longo, em vez de esperar por ele.
- **Prioridades** (`baixa`, `normal`, `alta`, `urgente`), furar a fila e envelhecimento: ninguém espera para sempre.
- **Estimativas que aprendem** com o ritmo do próprio trabalho e com os anteriores parecidos, em tempo e em memória.
- **O Claude usa sozinho.** Um hook lê o comando antes de rodar. Se ele carrega um modelo na placa por fora da fila, o comando é
  barrado e o Claude recebe de volta o jeito certo.
- **Modo jogo**: `gpu jogo` libera a placa, `gpu volta` faz tudo continuar de onde parou.
- **Sem servidor e sem dependências.** Só a biblioteca padrão do Python e um arquivo SQLite. Se um programa morre, a vez dele é
  liberada sozinha; se trava aberto, também.

## Instalar

Precisa de Windows, placa NVIDIA e Python 3.10 ou mais novo.

```powershell
git clone https://github.com/DaviLuisSantos/fila-gpu
python fila-gpu\gpu.py instalar
```

O instalador faz quatro coisas, e pode ser rodado de novo sem repetir nada:

| O quê | Onde |
|---|---|
| Atalho `gpu`, para PowerShell, cmd e Git Bash | `~\.local\bin` (outra pasta: `--pasta`) |
| Hook que barra GPU fora da fila | `~\.claude\settings.json` |
| Regra curta ensinando o Claude a usar a fila | `~\.claude\CLAUDE.md` |
| Servidor MCP `fila-gpu` | via `claude mcp add` |

Antes da primeira mudança, cada arquivo do Claude ganha uma cópia `.antes-da-fila-gpu` ao lado. Não usa o Claude Code?
`python fila-gpu\gpu.py instalar --so-atalho`. Para desfazer: `gpu desinstalar`.

Não mova a pasta depois de instalar: a fila mora nela. Se mover, rode `instalar` de novo.

## Usar

```text
gpu status                                     o que roda, quanto falta, quem espera
gpu relatorio                                  o que dá para otimizar, pelo que os trabalhos já feitos mediram
gpu icone                                      ícone na bandeja; um clique abre a fila numa janela
gpu icone --com-windows                        o mesmo, e passa a abrir junto com o Windows
gpu run --nome "Treino X" --min 40 -- comando  entra na fila, espera e roda
gpu frente 12                                  o trabalho 12 vira o próximo, sem interromper o atual
gpu prioridade 12 urgente                      baixa, normal, alta ou urgente
gpu cancelar 12                                tira da fila quem ainda espera
gpu jogo                                       libera a placa para jogar
gpu volta                                      acabou o jogo: tudo continua de onde parou
```

Opções do `gpu run`:

| Opção | Para quê |
|---|---|
| `--min 40` | duração estimada; sem ela o trabalho vai para trás dos que têm |
| `--vram 7000` | MB livres necessários para começar (padrão 5000; 0 não confere e não pega carona). O `gpu status` mostra quanto os últimos usaram |
| `--prioridade alta` | nível inicial (também pela variável `GPU_PRIORIDADE`) |
| `--frente` | entra como o próximo |
| `--tipo treino` | nome comum a trabalhos parecidos; a duração passa a sair do histórico deles |
| `--voicestudio` | o comando usa o Voice Studio, então não descarrega o modelo dele |

`gpu run` devolve o código de saída do comando. Um processo filho de quem já tem a vez não entra na fila de novo.

### Ícone na bandeja

`gpu icone` põe um ícone ao lado do relógio. O terminal pode ser fechado depois.

- O número indica quantos esperam. Sem espera, o traço indica inatividade, ▶ execução, ‖ modo jogo e ! possível travamento. Verde: tem trabalho rodando; cinza: nada rodando; laranja: modo jogo; vermelho: algum
  parece travado.
- O mouse parado em cima mostra VRAM, temperatura, o que roda e quanto falta.
- A janela tem tema claro e escuro. Ela segue o Windows; o botão Tema fixa um dos dois.
- Um aviso do Windows aparece quando um trabalho de 10 min ou mais termina, quando um de 1 min ou mais dá erro ou é encerrado, e
  quando algum parece travado. Clicar nele abre a janela. O botão direito desliga e liga os avisos.
- Um clique abre a janela, atualizada a cada 3 s. F5 atualiza na hora. Esc oculta a janela e mantém o ícone. Ela tem três abas:
  - **Agora**: o que roda, dez minutos de uso da GPU e da VRAM em gráfico, e a fila. Escolha um trabalho que espera para passá-lo na
    frente, mudar a prioridade ou tirá-lo da fila.
  - **Histórico**: os últimos 200, com espera, tempo previsto e real, memória pedida e usada.
  - **Otimizar**: o mesmo que o `gpu relatorio`.
- Fora da fila, cada linha mostra um PID a partir de 1000 MB de VRAM dedicada. O nome vem do alias, arquivo do modelo ou manifesto do Ollama. GPU compartilhada é RAM usada pela GPU, inclusive em uso normal. RAM residente inclui páginas do processo em memória física. Não some as colunas nem atribua toda a RAM ao estouro da VRAM. Um traço indica leitura indisponível.
- O botão no alto da janela liga e desliga o modo jogo. Ligar pode levar até 45 s, enquanto quem está rodando solta a memória.
- Botão direito: Abrir, Ligar ou Desligar modo jogo, avisos e Sair.

O Windows costuma esconder ícones novos na setinha `^`; arraste para a barra se quiser vê-lo sempre. Rodar `gpu icone` de novo só
abre a janela. O ícone não entra na fila nem usa a placa.

Para abrir junto com o Windows: `gpu icone --com-windows`. Para deixar de abrir: `gpu icone --no-com-windows`.

### Telemetria e relatório

A cada 5 s, cada trabalho que está com a placa anota uso, VRAM, temperatura e consumo da GPU, processador e RAM do computador, e o
processador, o disco e a memória compartilhada dele mesmo. Fica só neste computador, em `estado/telemetria.db`: as amostras por 30
dias, o resumo de cada trabalho para sempre.

`gpu relatorio` (`--dias 7`, `--json`) aponta memória pedida demais ou de menos, placa ociosa e o provável gargalo, temperatura
alta, trabalhos que falham muito e estimativas que a fila não tem como corrigir. Só sugere: não muda nada sozinho.

Uso, VRAM, temperatura e consumo são da placa inteira, então incluem quem roda de carona ou fora da fila.

### No Claude Code

Peça do jeito normal: "gera a voz do capítulo 2", "transcreve esse vídeo". Ele entra na fila, diz quem está na frente e quanto
falta, e o trabalho começa sozinho. "Isso é urgente", "passa na frente" e "vou jogar" também funcionam.

O hook olha só o que é **executado**, e segue `cd`, variáveis, heredocs, `.cmd`, `.ps1`, `.sh` e os módulos que o script Python
importa. Ler, buscar ou editar um arquivo que fala de CUDA passa direto. Na dúvida, ele deixa passar. Se barrar algo que não usa
a placa:

```text
SEM_GPU=1 python script.py            Bash
$env:SEM_GPU=1; python script.py      PowerShell
```

## Modo jogo

Do `gpu jogo` até o `gpu volta`, ou do botão da janela do ícone:

1. ninguém da fila começa; quem chega continua entrando nela e espera;
2. quem está rodando e sabe dar a vez termina a parte atual e solta a memória, em no máximo 45 s; os outros são congelados na
   hora, sem perder nada;
3. programa de modelo fora da fila (`python`, `llama-*`, `ollama`, `koboldcpp`) com mais de 1 GB na placa também é congelado,
   mesmo que apareça depois.

Nenhum outro programa é tocado; a exceção seria um jogo que rode como `python.exe`. Congelado não gasta processamento, mas a
memória dele continua reservada. O modo não desliga sozinho, nem reiniciando o computador.

## Em Python: dar a vez no meio

Um trabalho longo feito de várias partes pode deixar um curto passar entre uma e outra:

```python
import sys
sys.path.insert(0, r"C:\caminho\para\fila-gpu")
from fila_gpu import vez

with vez("Vozes do episódio 3", tipo="vozes", unidades=len(falas), minutos=6, vram=6500) as v:
    modelo = carrega()
    for fala in falas:
        if v.ceder(descarrega):   # solta a memória se for dar a vez; True quando a vez voltou
            modelo = carrega()
        gera(modelo, fala)
        v.progresso()
```

Se o código não chama `ceder()`, passe `cede=False`: ele roda inteiro, e o modo jogo o congela na hora em vez de esperar.

## Quem passa primeiro

1. Quem foi posto na `frente`.
2. A maior prioridade.
3. O mais curto.
4. Quem chegou antes.

Quem está rodando e sabe ceder dá a vez, entre uma parte e outra, quando o primeiro da fila é mais urgente ou terminaria antes
dele mesmo contando a recarga do modelo. Depois ele volta de onde parou.

- Quem não cabe na memória por causa de um programa de fora da fila continua em primeiro, mas não segura quem cabe.
- A cada 30 min de espera o trabalho sobe um nível, até `alta`. Só `urgente` continua acima.
- Um trabalho dá a vez no máximo 3 vezes para outros da mesma prioridade, e nunca se o que falta é menor que a recarga.
- Trabalho travado perde a vez: 5 min parado depois de passar da estimativa, ou 15 min dentro dela. O programa não é morto: aparece no
  `gpu status` como `PARECE TRAVADO`, com o comando para encerrar. Se acordar e usar `vez`, ele espera a vez voltar e continua.

### Estimativa

Depois da primeira parte pronta, vale o ritmo medido no próprio trabalho. Antes disso, a previsão começa no `--min` e é corrigida,
do menos para o mais parecido, e mais quanto mais exemplos houver:

1. pelo quanto os últimos trabalhos com `--min` de tamanho parecido erraram;
2. pelos últimos 5 da mesma família: nomes iguais sem contar números e parênteses, como `Quadros parte5` e `Quadros parte6`;
3. pelos últimos 5 do mesmo `--tipo`, ou do mesmo nome.

Medido refazendo a previsão de 697 trabalhos reais, cada um só com o que se sabia quando entrou na fila:

| | Erro mediano | Dentro do dobro ou da metade | Erro médio |
|---|---|---|---|
| Só o `--min` | 2,18x | 46% | 1,6 min |
| Até a versão 1.4 | 1,97x | 51% | 1,7 min |
| Agora | 1,41x | 75% | 1,1 min |

Quem passa da estimativa aparece com mais um quarto do tempo que já rodou, em vez de 0. Isso só vale para o que é mostrado: ceder,
carona e travamento continuam contando que o tempo dele acabou.

### Carona

Dois trabalhos juntos não rendem mais que um depois do outro, mesmo cabendo na memória. Medido numa RTX 2060 de 12 GB, somando a
velocidade dos dois (1,00 = igual a revezar):

| Par | Velocidade de cada um | Soma |
|---|---|---|
| Whisper turbo + Whisper small | 53% e 42% | 0,95 |
| Whisper turbo + convoluções em PyTorch | 57% e 41% | 0,99 |
| convoluções + convoluções | 35% e 36% | 0,71 |

Por isso a regra continua sendo um por vez, com uma exceção: não faz sentido um teste de 20 s esperar 10 min. Ele roda junto se

- dura no máximo 5 min e um terço do que falta para o outro;
- cabe na memória com 1 GB de folga, já descontado o que o outro ainda pode pedir;
- não é menos importante que quem roda nem que o próximo da fila.

Só um pega carona por vez. Numa simulação com 56 trabalhos reais sorteados, chegando um a cada 220 s em média, as mudanças da
versão 1.1 baixaram a espera mediana de 123 s para cerca de 35 s e a média em 21%.

## Configuração

Opcional. Copie `config.exemplo.json` para `config.json` e deixe só o que usar:

| Chave | Para quê |
|---|---|
| `voicestudio` | endereço do Voice Studio; a fila descarrega o modelo parado dele quando a placa é de outro |
| `modulos_gpu` | módulos Python seus que carregam modelo na placa; importar um deles conta como usar a GPU |
| `scripts_integrados` | scripts que já entram na fila sozinhos; o Claude fica sabendo pelo MCP |
| `apelidos` | pedaços de caminho que identificam um programa no `gpu status` |

## Limites

- Uma placa só, e só no Windows.
- Memória reservada é a que o trabalho pediu ou a maior que os parecidos já usaram. Se um trabalho novo pedir menos do que usa, a
  carona dele pode estourar a placa.
- `gpu run` não pausa no meio para outro trabalho passar: o comando roda inteiro (o modo jogo congela).
- O hook não vê GPU usada por dentro de `npm run` ou de um programa que chama outro. Nesses, use `gpu run` ou ponha `vez` no script.
- "Parado" é não gastar processador, placa nem disco, sem nenhum outro programa de modelo calculando. Um download lento ou um
  servidor remoto pode parecer travado; um modelo de fora da fila em uso constante esconde um travamento. A medição só acontece
  enquanto alguém espera.
- Um comando de `gpu run` dado por travado que acorda sozinho não tem como ser segurado: roda junto com quem recebeu a vez.
- O que você abre na mão, como o ComfyUI, aparece no `gpu status` como "fora da fila", mas só é parado pelo modo jogo.

## Por dentro

```text
gpu.py                  entrada única, chamada pelo atalho, pelo hook e pelo MCP
fila_gpu/
  escalonador.py        quem passa primeiro (funções puras)
  banco.py              estado em SQLite: estado/fila.db
  turno.py              esperar, segurar, dar a vez e devolver
  jogo.py               modo jogo
  placa.py              Windows e NVIDIA: processos, memória por processo, congelar
  consulta.py           status, frente, prioridade, cancelar
  telemetria.py         o que cada trabalho mede de si mesmo, e o relatório
  icone.py              o ícone da bandeja e a janela
  trava.py              o hook do Claude Code
  mcp.py  cli.py        as duas portas de entrada
  instalar.py           atalho, hook, regra e MCP
  travado.py            percebe quem parou com o programa aberto
  voicestudio.py        integração opcional
tests/                  trabalhos de mentira; não usam a placa
```

Quem espera confere a vez a cada 2 s, numa transação que só um processo por vez consegue abrir. O dono da vez é identificado pelo
PID e pela hora de criação do processo, então um PID reaproveitado não engana a fila.

```powershell
python -m unittest discover -s tests
```

## Projetos parecidos

[gpushift](https://github.com/EdwardGlockner/gpushift) tem painel no navegador e várias placas.
[dibs](https://github.com/andrewboldi/dibs) e [gpuq](https://github.com/spunwave/gpuq) são para Linux.
[pueue](https://github.com/Nukesor/pueue) é uma ótima fila de comandos, sem olhar para a GPU.

## Licença

[MIT](LICENSE)
