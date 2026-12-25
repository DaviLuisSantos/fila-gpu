"""Percebe quando o trabalho da vez travou com o programa ainda aberto e passa a vez, sem matar nada.

Quem espera mede, a cada 10 s, quanto processador, placa e disco o trabalho gastou desde a última vez."""
import os
import time

from . import voicestudio
from .banco import jogo_ligado, le, muda, travados, tx
from .escalonador import resto
from .placa import esforco

LIMITE = float(os.environ.get("FILA_GPU_PARADO", 5 * 60))  # parado por mais que isso, depois de passar da estimativa
NO_PRAZO = 3 * LIMITE  # o mesmo, para quem ainda está dentro da estimativa ou não tem uma
MEDE_A_CADA = min(10, LIMITE / 10)
MINIMO = 0.1  # segundos de trabalho por segundo; um programa só esperando fica perto de 0,02


def observa():
    with tx() as con:
        agora = time.time()
        if jogo_ligado(con):
            return
        alvos = [t for t in [le(con, agora)[0], *travados(con)] if t and agora - (t["medido"] or 0) >= MEDE_A_CADA]
        for t in alvos:
            muda(con, t["id"], medido=agora)  # quem também espera não mede junto
    for t in alvos:
        total = esforco(t["pid"])
        passou = agora - (t["medido"] or 0)
        # sem medida recente não dá para saber o que houve no intervalo
        sabe = t["esforco"] is not None and passou < 6 * MEDE_A_CADA
        ativo = sabe and (abs(total - t["esforco"]) / passou >= MINIMO or voicestudio.gerando())
        parado = (t["parado"] or 0) + passou if sabe and not ativo else 0
        with tx() as con:
            rodando, _, hist = le(con, agora)
            t = dict(con.execute("SELECT * FROM trabalhos WHERE id=?", (t["id"],)).fetchone())
            muda(con, t["id"], esforco=total, parado=parado)
            if jogo_ligado(con):
                continue
            if t["estado"] == "rodando" and parado >= (LIMITE if resto(t, hist, agora) == 0 else NO_PRAZO):
                # o tempo parado não entra na duração
                muda(con, t["id"], estado="travado", gasto=t["gasto"] + max(0, agora - parado - t["trecho"]), trecho=agora)
            elif t["estado"] == "travado" and ativo and not rodando:
                muda(con, t["id"], estado="rodando", trecho=agora, unidade=agora)
