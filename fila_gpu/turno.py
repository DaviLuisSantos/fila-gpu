"""A vez na placa: esperar, segurar, dar a vez no meio e devolver."""
import os
import shutil
import subprocess
import time
from pathlib import Path

from . import voicestudio
from .banco import jogo_ligado, le, muda, tx
from .comum import SEM_JANELA, VAR, Cancelado, diz, duracao
from .escalonador import NIVEIS, deve_ceder, previsao
from .placa import criado, de_fora, placa

NO_JOGO = "modo jogo ligado; gpu volta devolve a placa"


def _impede(t, usa_voicestudio, descarregar):
    """Por que a placa ainda não serve para este trabalho (alguém de fora da fila), ou None."""
    if not usa_voicestudio:
        if voicestudio.gerando():
            return "o Voice Studio está gerando um áudio"
        if descarregar:
            voicestudio.descarrega()
    p = placa() if t["vram"] else None
    if p and p[1] - p[0] < t["vram"]:
        quem = ", ".join(f"{n} {mb / 1024:.1f} GB" for n, _, mb in de_fora()[:3])
        return f"só {(p[1] - p[0]) / 1024:.1f} GB livres e precisa de {t['vram'] / 1024:.1f}" + (f"; usando agora: {quem}" if quem else "")
    return None


class vez:
    """with vez(...) as v: espera a vez na placa e segura até sair do bloco.

    unidades/minutos: quantas partes e o tempo total estimado. tipo: chave do histórico que corrige a estimativa.
    cede=True só se o código chama v.ceder() entre as unidades. custo: segundos para recarregar o modelo.
    vram: MB que precisam estar livres para começar (0 não confere). prioridade: None usa GPU_PRIORIDADE ou normal."""

    def __init__(self, nome, tipo=None, unidades=1, minutos=None, prioridade=None, cede=True, custo=90, vram=0,
                 usa_voicestudio=False, frente=False):
        prioridade = prioridade or os.environ.get("GPU_PRIORIDADE") or "normal"
        if prioridade not in NIVEIS:
            raise ValueError(f"prioridade {prioridade!r}: use {', '.join(NIVEIS)}")
        self.usa_voicestudio = usa_voicestudio
        self.dados = dict(nome=nome, tipo=tipo, unidades=max(1, unidades), minutos=minutos, prioridade=NIVEIS[prioridade],
                          cede=int(cede), custo=custo, vram=vram, frente=time.time() if frente else 0)
        self.id = None  # None também quando a vez já é do processo pai

    def __enter__(self):
        if self._herdada():
            return self
        eu, agora = os.getpid(), time.time()
        d = dict(self.dados, estado="esperando", pid=eu, criado=criado(eu), chegou=agora, espera_desde=agora, visto=agora,
                 pasta=os.getcwd(), sessao=os.environ.get("CLAUDE_CODE_HOST_SESSION_ID") or os.environ.get("CLAUDE_CODE_SESSION_ID"))
        with tx() as con:
            self.id = con.execute(f"INSERT INTO trabalhos ({', '.join(d)}) VALUES ({', '.join('?' * len(d))})",
                                  tuple(d.values())).lastrowid
        self._espera()
        return self

    entra = __enter__  # para quem segura a vez fora de um bloco with; termina com sai()

    def sai(self, ok=True):
        self._sai("fim" if ok else "erro")

    def __exit__(self, tipo, *_):
        self._sai("fim" if tipo is None else "erro")
        return False

    @staticmethod
    def _herdada():
        pai = os.environ.get(VAR)
        if not pai:
            return False
        with tx() as con:
            r = le(con, time.time())[0]
            return bool(r and str(r["id"]) == pai)

    def _sai(self, estado):
        if self.id is None:
            return
        os.environ.pop(VAR, None)
        agora = time.time()
        with tx() as con:
            t = con.execute("SELECT * FROM trabalhos WHERE id=?", (self.id,)).fetchone()
            if t["estado"] == "rodando":
                # sem progresso marcado, o trabalho inteiro conta como feito; com tudo pronto, o tempo parado depois não conta
                feitas = t["unidades"] if estado == "fim" and not t["feitas"] else t["feitas"]
                gasto = t["gasto"] + (agora - t["trecho"] if t["feitas"] < t["unidades"] else 0)
                muda(con, self.id, estado=estado, terminou=agora, gasto=gasto, feitas=feitas)
            elif t["estado"] == "esperando":
                muda(con, self.id, estado="cancelado", terminou=agora)

    def _espera(self):
        pausa = float(os.environ.get("FILA_GPU_PAUSA", 2))
        dito, quando, descarregou = None, 0, 0
        try:
            while True:
                agora = time.time()
                with tx() as con:
                    estado = con.execute("SELECT estado FROM trabalhos WHERE id=?", (self.id,)).fetchone()[0]
                    if estado == "cancelado":
                        raise Cancelado(f"o trabalho {self.id} foi tirado da fila")
                    muda(con, self.id, visto=agora, estado="esperando")
                    rodando, fila, hist = le(con, agora)
                    motivo = NO_JOGO if jogo_ligado(con) else None
                if not motivo and not rodando and fila[0]["id"] == self.id:
                    motivo = _impede(fila[0], self.usa_voicestudio, agora - descarregou > 60)
                    if agora - descarregou > 60:
                        descarregou = agora
                    if not motivo and self._entra():
                        if dito:
                            diz("chegou a vez, começando")
                        return
                with tx() as con:
                    muda(con, self.id, motivo=motivo)
                onde = [t["id"] for t in fila].index(self.id) + 1
                chave = (onde, rodando and rodando["id"], bool(motivo), motivo == NO_JOGO)
                if chave != dito or time.time() - quando > 300:
                    dito, quando = chave, time.time()
                    comeca = next((c for t, c, _ in previsao(rodando, fila, hist, agora) if t["id"] == self.id), None)
                    diz(f"trabalho {self.id}, {onde}º da fila"
                         + (f"; rodando agora: {rodando['nome']}" if rodando else "")
                         + (f"; esperando: {motivo}" if motivo else f"; começa em {duracao(comeca)}"))
                time.sleep(pausa)
        except BaseException:
            self._sai("cancelado")
            raise

    def _entra(self):
        agora = time.time()
        with tx() as con:
            rodando, fila, _ = le(con, agora)
            if jogo_ligado(con) or rodando or not fila or fila[0]["id"] != self.id:
                return False
            muda(con, self.id, estado="rodando", comecou=fila[0]["comecou"] or agora, trecho=agora, unidade=agora,
                  frente=0, motivo=None)
        os.environ[VAR] = str(self.id)
        return True

    def progresso(self, n=1):
        """Marca mais n unidades prontas."""
        if self.id is None:
            return
        agora = time.time()
        with tx() as con:
            t = con.execute("SELECT * FROM trabalhos WHERE id=?", (self.id,)).fetchone()
            feitas = t["feitas"] + n
            muda(con, self.id, feitas=feitas, unidades=max(feitas, t["unidades"]), gasto=t["gasto"] + agora - t["trecho"],
                  trecho=agora, unidade=agora)

    def acrescenta(self, n):
        """Mais n unidades para quem ficou com a vez e o modelo carregado."""
        if self.id is None:
            return
        agora = time.time()
        with tx() as con:
            t = con.execute("SELECT * FROM trabalhos WHERE id=?", (self.id,)).fetchone()
            muda(con, self.id, unidades=t["unidades"] + n, **({"trecho": agora, "unidade": agora} if t["feitas"] >= t["unidades"] else {}))

    def alguem_espera(self):
        """Tem gente na fila? Quem está parado com o modelo carregado deve sair."""
        with tx() as con:
            return bool(jogo_ligado(con) or le(con, time.time())[1])

    def ceder(self, liberar=None):
        """Entre unidades: se outro deve passar, chama liberar() (soltar a memória), espera a vez voltar e devolve True."""
        if self.id is None:
            return False
        with tx() as con:
            rodando, fila, hist = le(con, time.time())
            if not rodando or rodando["id"] != self.id:
                return False
            if jogo_ligado(con):
                outro = dict(nome="o jogo", prioridade=None)
            elif fila and deve_ceder(rodando, fila[0], hist, time.time()):
                outro = fila[0]
            else:
                return False
        diz(f"dando a vez para {outro['nome']}; este volta depois")
        if liberar:
            liberar()
        os.environ.pop(VAR, None)
        agora = time.time()
        with tx() as con:
            t = con.execute("SELECT * FROM trabalhos WHERE id=?", (self.id,)).fetchone()
            muda(con, self.id, estado="esperando", espera_desde=agora, visto=agora, parou=1,
                  cedidas=t["cedidas"] + (outro["prioridade"] == t["prioridade"]), gasto=t["gasto"] + agora - t["trecho"])
        self._espera()
        return True


def _programa(nome):
    if nome in ("bash", "sh"):  # fora do Git Bash, "bash" é o do WSL
        git = Path(os.environ.get("ProgramFiles", r"C:\Program Files"), "Git", "bin", "bash.exe")
        if git.exists():
            return str(git)
    return shutil.which(nome) or nome


def roda(comando, **opcoes):
    """Espera a vez, roda o comando e devolve o código de saída."""
    with vez(cede=False, **opcoes) as v:
        p = subprocess.Popen([_programa(comando[0]), *comando[1:]])
        if v.id is not None:  # o dono passa a ser o comando: se este processo for morto, a vez continua com quem usa a placa
            nasceu = criado(p.pid)
            if nasceu:
                with tx() as con:
                    muda(con, v.id, pid=p.pid, criado=nasceu)
        try:
            codigo = p.wait()
        except BaseException:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, creationflags=SEM_JANELA)
            raise
        if codigo:
            v._sai("erro")
        return codigo
