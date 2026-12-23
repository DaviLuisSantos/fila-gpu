# Fila da GPU

Um trabalho por vez na placa de vídeo, com a fila visível para qualquer sessão do Claude, terminal ou script.
Sem servidor: o estado fica em `estado/fila.db` e quem espera confere a vez a cada 2 s.

## Usar

```
gpu status                                     o que roda, quanto falta, quem espera
gpu run --nome "Treino X" --min 40 -- comando  entra na fila, espera e roda
gpu frente 12                                  o trabalho 12 vira o próximo, sem interromper o atual
gpu prioridade 12 urgente                      baixa, normal, alta ou urgente
gpu cancelar 12                                tira da fila quem ainda espera
```

`gpu run` aceita `--prioridade`, `--frente`, `--tipo` (duração sai do histórico), `--vram MB` (padrão 5000 livres para começar;
0 não confere) e `--voicestudio` (o comando usa o Voice Studio). No Git Bash, use `gpu.cmd`.

Entram na fila sozinhos: `narrar.cmd`, `narrar_ps2.cmd`, `ps2 vozes`, `ps2 h3`, `gerar_voz_v2.py` e os scripts que copiam a
função `gerar` dele, `refazer_frases.py`. Para mudar a prioridade deles: `$env:GPU_PRIORIDADE = "alta"` antes de rodar.

## Quem passa primeiro

1. Quem foi posto na `frente`.
2. A maior prioridade. Cada 30 min de espera sobe um nível, até alta; só urgente continua acima.
3. O mais curto.
4. Quem chegou antes.

O trabalho que está rodando dá a vez, entre uma parte e outra, quando o primeiro da fila tem prioridade maior ou, na mesma
prioridade, termina antes dele já contando o tempo de recarregar o modelo. No máximo 3 vezes por trabalho na mesma
prioridade, e nunca se o que falta é menor que a recarga. `gpu run` não cede no meio: o comando roda inteiro.

A duração usa o ritmo medido no próprio trabalho, senão a mediana dos últimos 10 do mesmo tipo, senão a estimativa informada.

## Limites

- Quem não passa pela fila (tela do Voice Studio, ComfyUI, servidor de modelo local) aparece em `status` como "fora da fila",
  mas não é parado. A vez só começa com a memória que o trabalho pede.
- Ao dar a vez, a fila descarrega o modelo parado do Voice Studio; a próxima geração nele recarrega em 1 a 1,5 min.

## Em Python

```python
sys.path.insert(0, r"D:\Projetos\fila-gpu"); from fila_gpu import vez

with vez("Vozes ep 3", tipo="ps2-vozes", unidades=8, minutos=6, vram=6500) as v:
    for fala in falas:
        if v.ceder(descarrega):   # solta a memória se for dar a vez; True quando voltou
            carrega()
        gera(fala)
        v.progresso()
```

Um processo filho de quem já tem a vez não entra na fila de novo.

Testes, sem usar a placa: `python teste.py`.
