"""Modo jogo: tira os modelos da placa e segura a fila até o usuário devolver."""
import os
import re
import sqlite3
import subprocess
import sys
import time

from . import voicestudio
from .banco import arquivo, de_carona, jogo_ligado, le, muda, tx
from .comum import RAIZ, SEM_JANELA, diz, duracao
from .consulta import status
from .placa import criado, de_fora, familia, processos, suspende

GRACA = float(os.environ.get("FILA_GPU_GRACA", 45))  # segundos para quem sabe ceder soltar a placa antes de ser congelado
VIGIA_A_CADA = 5
# de quem está fora da fila, só congela programa de modelo: nunca o jogo, o navegador ou o Windows
DE_MODELO = re.compile(r"^(python[\d.]*w?|llama-.*|ollama.*|koboldcpp.*)\.exe$", re.I)


def congela(pids, desde):
    """Suspende os processos e anota quais foram, para soltar depois. Uma anotação vale exatamente uma suspensão.

    `desde` identifica o modo jogo que pediu: se o usuário desligou e ligou outro no meio, este não mexe em mais nada."""
    nomes = processos()
    novos = [(p, criado(p), nomes.get(p, (0, "?"))[1]) for p in pids]
    for _ in range(5):
        with tx() as con:  # anota antes: se este processo morrer no meio, "gpu volta" ainda solta todos
            if jogo_ligado(con) != desde:
                return
            ja = {tuple(c) for c in con.execute("SELECT pid, criado FROM congelados")}  # a vigia pode ter chegado antes
            novos = [n for n in novos if n[1] and n[:2] not in ja]
            con.executemany("INSERT INTO congelados (pid, criado, nome, desde) VALUES (?, ?, ?, ?)", [(*n, time.time()) for n in novos])
        if not novos:
            return
        with tx(so_tranca=True) as con:  # com a transação na mão, nenhum deles é parado no meio de uma gravação na fila
            if jogo_ligado(con) != desde:
                return
            for n in novos:
                suspende(n[0])
        try:
            with tx(3) as con:
                if jogo_ligado(con) == desde:
                    con.executemany("UPDATE congelados SET parado=1 WHERE pid=?", [n[:1] for n in novos])
            return
        except sqlite3.OperationalError:  # um deles parou segurando a leitura do banco: solta e tenta de novo
            with tx(so_tranca=True) as con:
                if jogo_ligado(con) != desde:
                    return
                for n in novos:
                    suspende(n[0], False)
            with tx() as con:
                if jogo_ligado(con) != desde:
                    return
                con.executemany("DELETE FROM congelados WHERE pid=?", [n[:1] for n in novos])


def aperta():
    """Uma passada do modo jogo: tira da placa quem ainda usa. Devolve quem falta sair, ou None se o modo está desligado."""
    with tx() as con:
        desde, rodando, juntos = jogo_ligado(con), le(con, time.time())[0], de_carona(con)
        parados = {p for p, c in con.execute("SELECT pid, criado FROM congelados") if criado(p) == c}
    if not desde:
        return None
    voicestudio.descarrega()
    acabou, alvos, falta = time.time() - desde > GRACA, set().union(*(familia(t["pid"]) for t in juntos)), []
    if rodando and rodando["pid"] not in parados and rodando["cede"] and not acabou:
        falta.append(rodando["nome"])
    elif rodando:
        alvos |= familia(rodando["pid"])
    for nome, pid, _ in [] if os.environ.get("FILA_GPU_FORA") == "nenhum" else de_fora([t["pid"] for t in [rodando, *juntos] if t]):
        if pid in parados or not DE_MODELO.match(nome.split(" (")[0]):
            continue
        if "VoiceStudio" in nome and not acabou:
            falta.append("Voice Studio")
        else:
            alvos.add(pid)
    congela(alvos - parados - {os.getpid()}, desde)
    return falta


def liga():
    """Liga o modo jogo e só volta quando a placa está livre."""
    with tx() as con:
        if jogo_ligado(con):
            return "O modo jogo já estava ligado. Para devolver a placa: gpu volta"
        con.execute("INSERT INTO jogo VALUES (?)", (time.time(),))
    dito = None
    while falta := aperta():
        if falta != dito:
            diz(f"esperando terminar a parte atual, no máximo {GRACA:.0f} s: {', '.join(falta)}")
            dito = falta
        time.sleep(1)
    solto = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    for saindo in (0x01000000, 0):  # fora do grupo de quem chamou, se der: fechar o terminal não derruba a vigia
        try:
            subprocess.Popen([sys.executable, str(RAIZ / "gpu.py"), "vigia"], creationflags=SEM_JANELA | saindo, **solto)
            break
        except OSError:
            pass
    s = status()
    livre = f" {(s['placa']['total_mb'] - s['placa']['usada_mb']) / 1024:.1f} GB livres." if s["placa"] else ""
    return (f"Modo jogo ligado, pode jogar.{livre} Nada entra na placa até: gpu volta"
            + (f"\nCongelados, sem perder nada: {', '.join(s['jogo']['congelados'])}" if s["jogo"] and s["jogo"]["congelados"] else ""))


def vigia():
    """Enquanto este modo jogo durar, segura também quem aparecer depois."""
    minha = None
    while arquivo().exists():
        with tx() as con:
            desde = jogo_ligado(con)
        minha = minha or desde
        if not desde or desde != minha:  # desligado, ou já é outro modo jogo, com a vigia dele
            return
        aperta()
        time.sleep(VIGIA_A_CADA)


def desliga():
    with tx() as con:
        agora, desde = time.time(), jogo_ligado(con)
        rodando = le(con, agora)[0]
        for c in con.execute("SELECT * FROM congelados").fetchall():
            if criado(c["pid"]) != c["criado"]:
                continue
            suspende(c["pid"], False)
            if rodando and c["pid"] == rodando["pid"]:  # o tempo congelado não conta na duração
                muda(con, rodando["id"], trecho=rodando["trecho"] + agora - c["desde"], unidade=rodando["unidade"] + agora - c["desde"])
        con.execute("DELETE FROM congelados")
        con.execute("DELETE FROM jogo")
    return f"Modo jogo desligado depois de {duracao(agora - desde)}. A fila voltou a andar." if desde else "O modo jogo já estava desligado."
