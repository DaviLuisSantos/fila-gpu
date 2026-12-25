"""O estado da fila, num SQLite que todos os processos dividem."""
import contextlib
import os
import sqlite3
import statistics
from pathlib import Path

from .comum import RAIZ
from .escalonador import chave, ordem
from .placa import criado

SUMIU = 60  # segundos sem sinal de quem espera até deixar de contar na fila


def arquivo():
    return Path(os.environ.get("FILA_GPU_DB") or RAIZ / "estado" / "fila.db")


@contextlib.contextmanager
def tx(espera=30, so_tranca=False):
    """Transação de escrita: só um processo por vez decide quem entra."""
    arq = arquivo()
    arq.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(arq, timeout=espera, isolation_level=None)
    con.row_factory = sqlite3.Row
    try:
        con.execute("BEGIN IMMEDIATE")
        con.execute("""CREATE TABLE IF NOT EXISTS trabalhos (
            id INTEGER PRIMARY KEY AUTOINCREMENT, nome TEXT, tipo TEXT, estado TEXT, prioridade INTEGER,
            unidades INTEGER, feitas INTEGER DEFAULT 0, minutos REAL, custo REAL, cede INTEGER, vram INTEGER,
            pid INTEGER, criado INTEGER, sessao TEXT, pasta TEXT, motivo TEXT,
            frente REAL DEFAULT 0, cedidas INTEGER DEFAULT 0, parou INTEGER DEFAULT 0, gasto REAL DEFAULT 0,
            chegou REAL, espera_desde REAL, visto REAL, comecou REAL, trecho REAL, unidade REAL, terminou REAL,
            pico REAL, medido REAL, esforco REAL, parado REAL)""")
        tem = {c[1] for c in con.execute("PRAGMA table_info(trabalhos)")}
        for nova in ("pico", "medido", "esforco", "parado"):  # banco de uma versão anterior
            if nova not in tem:
                con.execute(f"ALTER TABLE trabalhos ADD COLUMN {nova} REAL")
        con.execute("CREATE TABLE IF NOT EXISTS jogo (desde REAL)")
        con.execute("CREATE TABLE IF NOT EXISTS congelados (pid INTEGER, criado INTEGER, nome TEXT, desde REAL, parado INTEGER DEFAULT 0)")
        yield con
        # até um COMMIT sem gravação espera quem está lendo; o ROLLBACK não espera ninguém
        con.execute("ROLLBACK" if so_tranca else "COMMIT")
    except BaseException:
        if con.in_transaction:
            con.execute("ROLLBACK")
        raise
    finally:
        con.close()


def muda(con, id_, **campos):
    con.execute(f"UPDATE trabalhos SET {', '.join(c + '=?' for c in campos)} WHERE id=?", (*campos.values(), id_))


def jogo_ligado(con):
    """Desde quando o modo jogo está ligado, ou None."""
    r = con.execute("SELECT desde FROM jogo").fetchone()
    return r and r[0]


def le(con, agora):
    """(rodando ou None, fila em ordem, histórico), depois de dar baixa em quem morreu."""
    vivos = []
    for t in map(dict, con.execute("SELECT * FROM trabalhos WHERE estado IN ('rodando', 'carona', 'travado', 'esperando')")):
        if criado(t["pid"]) == t["criado"]:
            vivos.append(t)
        else:
            muda(con, t["id"], estado="morto", terminou=agora)
    hist = {}
    for t in con.execute("""SELECT tipo, nome, gasto / feitas AS seg FROM trabalhos WHERE estado='fim' AND feitas > 0
                            ORDER BY id DESC LIMIT 400"""):
        if len(hist.setdefault(chave(t), [])) < 10:
            hist[chave(t)].append(t["seg"])
    # o tipo é escolhido para isso; um nome repetido por acaso só vale depois de 3 vezes
    hist = {k: statistics.median(v) for k, v in hist.items() if len(v) >= 3 or not k.startswith("nome:")}
    rodando = next((t for t in vivos if t["estado"] == "rodando"), None)
    fila = [t for t in vivos if t["estado"] == "esperando" and agora - t["visto"] < SUMIU]
    return rodando, ordem(fila, hist, agora), hist


def de_carona(con):
    """Os trabalhos curtos que rodam junto com o da vez. Chame depois de le(), que dá baixa em quem morreu."""
    return [dict(t) for t in con.execute("SELECT * FROM trabalhos WHERE estado='carona' ORDER BY id")]


def travados(con):
    """Quem perdeu a vez por estar parado, com o programa ainda aberto."""
    return [dict(t) for t in con.execute("SELECT * FROM trabalhos WHERE estado='travado' ORDER BY id")]


def precisa(con, t):
    """MB de um trabalho: o que ele pediu ou o maior pico dos últimos 10 parecidos, o que for maior. 0 se não se sabe."""
    picos = con.execute("SELECT pico FROM trabalhos WHERE pico IS NOT NULL AND COALESCE(tipo, 'nome:' || nome)=? ORDER BY id DESC LIMIT 10",
                        (chave(t),)).fetchall()
    return max([t["vram"] or 0] + [p[0] for p in picos])
