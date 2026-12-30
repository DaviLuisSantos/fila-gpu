"""A vez na placa: esperar, segurar, dar a vez no meio e devolver."""
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

from . import telemetria, travado, voicestudio
from .banco import de_carona, jogo_ligado, le, muda, precisa, travados, tx
from .comum import SEM_JANELA, VAR, Cancelado, diz, duracao
from .escalonador import NIVEIS, carona, curto_perto_de, deve_ceder, previsao
from .placa import criado, de_fora, placa, vram_da_familia

ACABANDO = "está terminando"  # espera curta, por uma carona: não libera ninguém para ultrapassar
NO_JOGO = "modo jogo ligado; gpu volta devolve a placa"


def _falta_ocupar(mb, t):
    """MB que um trabalho em andamento ainda pode pedir, além do que já usa."""
    return max(0, mb - vram_da_familia(t["pid"]))


def _impede(t, usa_voicestudio, descarregar, juntos=()):
    """Por que a placa ainda não serve para este trabalho (alguém de fora da fila), ou None."""
    if not usa_voicestudio:
        if voicestudio.gerando():
            return "o Voice Studio está gerando um áudio"
        if descarregar:
            voicestudio.descarrega()
    if juntos and not t["vram"]:
        return f"{juntos[0][1]['nome']} {ACABANDO}"
    p = placa() if t["vram"] else None
    minha = vram_da_familia(t["pid"]) if p and t["comecou"] else 0  # quem volta pode ainda estar com o modelo carregado
    reservado = sum(_falta_ocupar(mb, j) for mb, j in juntos)
    if p and p[1] - p[0] + minha - reservado < t["vram"]:
        if juntos:
            return f"{juntos[0][1]['nome']} {ACABANDO} e a memória não dá para os dois"
        quem = ", ".join(f"{n} {mb / 1024:.1f} GB" for n, _, mb in de_fora()[:3])
        return f"só {(p[1] - p[0]) / 1024:.1f} GB livres e precisa de {t['vram'] / 1024:.1f}" + (f"; usando agora: {quem}" if quem else "")
    return None


def _pode_tentar(id_, rodando, fila, juntos):
    """É o primeiro da fila, ou todos à frente dele já tentaram e estão presos por falta de memória."""
    if rodando or id_ not in [t["id"] for t in fila]:
        return False
    frente = fila[:[t["id"] for t in fila].index(id_)]
    return not frente or not juntos and all(t["motivo"] and ACABANDO not in t["motivo"] for t in frente)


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
        self._mede = None  # evento que encerra a medição do trabalho

    def __enter__(self):
        if self._herdada():
            return self
        self.pid = eu = os.getpid()
        agora = time.time()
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
            return pai in [str(t["id"]) for t in [r, *de_carona(con), *travados(con)] if t]

    def _sai(self, estado):
        if self.id is None:
            return
        os.environ.pop(VAR, None)
        if self._mede:
            self._mede.set()
        agora = time.time()
        with tx() as con:
            t = con.execute("SELECT * FROM trabalhos WHERE id=?", (self.id,)).fetchone()
            if t["estado"] in ("rodando", "carona"):
                # sem progresso marcado, o trabalho inteiro conta como feito; com tudo pronto, o tempo parado depois não conta
                feitas = t["unidades"] if estado == "fim" and not t["feitas"] else t["feitas"]
                gasto = t["gasto"] + (agora - t["trecho"] if t["feitas"] < t["unidades"] else 0)
                muda(con, self.id, estado=estado, terminou=agora, gasto=gasto, feitas=feitas)
            elif t["estado"] == "travado":
                muda(con, self.id, estado=estado, terminou=agora)
            elif t["estado"] == "esperando":
                muda(con, self.id, estado="cancelado", terminou=agora)

    def _retoma(self, t):
        """Se a fila deu este trabalho por travado e passou a vez, espera ela voltar antes de seguir."""
        if t["estado"] != "travado":
            return False
        diz("este trabalho ficou parado e a vez passou adiante; ele continua assim que ela voltar")
        os.environ.pop(VAR, None)
        agora = time.time()
        with tx() as con:
            muda(con, self.id, estado="esperando", espera_desde=agora, visto=agora, frente=agora, parado=0, esforco=None)
        self._espera()
        return True

    def _espera(self):
        pausa = float(os.environ.get("FILA_GPU_PAUSA", 2))
        dito, quando, descarregou, olhou, mediu = None, 0, 0, 0, 0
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
                    juntos = [(precisa(con, t), t) for t in de_carona(con)]
                if not motivo and _pode_tentar(self.id, rodando, fila, [t for _, t in juntos]):
                    motivo = _impede(next(t for t in fila if t["id"] == self.id), self.usa_voicestudio, agora - descarregou > 60, juntos)
                    if agora - descarregou > 60:
                        descarregou = agora
                    if not motivo and self._entra():
                        if dito:
                            diz("chegou a vez, começando")
                        return
                elif not motivo and rodando and not juntos and agora - olhou >= pausa and curto_perto_de(
                        rodando, next(t for t in fila if t["id"] == self.id), hist, agora):
                    olhou = agora
                    if self._pega_carona():
                        diz(f"rodando junto com {rodando['nome']}, que ainda demora")
                        return
                if agora - mediu >= travado.MEDE_A_CADA:
                    mediu = agora
                    try:
                        travado.observa()
                    except Exception as e:  # medir nunca derruba quem espera
                        diz(f"não deu para medir o trabalho da vez: {e}")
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
                time.sleep(pausa if onde > 1 else min(pausa, 0.5))
        except BaseException:
            self._sai("cancelado")
            raise

    def _entra(self):
        agora = time.time()
        with tx() as con:
            rodando, fila, _ = le(con, agora)
            if jogo_ligado(con) or not _pode_tentar(self.id, rodando, fila, de_carona(con)):
                return False
            eu = next(t for t in fila if t["id"] == self.id)
            muda(con, self.id, estado="rodando", comecou=eu["comecou"] or agora, trecho=agora, unidade=agora,
                  frente=0, motivo=None)
        self._comeca()
        return True

    def _pega_carona(self):
        """Roda já, junto com o da vez, se for curto perto do que falta para ele e a memória der para os dois."""
        p = None if self.usa_voicestudio else placa()
        if not p:
            return False
        agora = time.time()
        with tx() as con:
            rodando, fila, hist = le(con, agora)
            if jogo_ligado(con) or not rodando or de_carona(con):
                return False
            dele = precisa(con, rodando)
            if not dele:  # sem saber quanto o outro ocupa, não arrisca
                return False
            t = carona(rodando, fila, hist, agora, p[1] - p[0], _falta_ocupar(dele, rodando), lambda t: precisa(con, t))
            if not t or t["id"] != self.id:
                return False
            muda(con, self.id, estado="carona", comecou=t["comecou"] or agora, trecho=agora, unidade=agora, frente=0, motivo=None)
        self._comeca()
        return True

    def _comeca(self):
        os.environ[VAR] = str(self.id)
        if not self._mede:
            self._mede = threading.Event()
            threading.Thread(target=self._mede_sempre, daemon=True).start()

    def _em_uso(self):
        """Está com a placa agora? Quem deu a vez, travou ou foi congelado pelo modo jogo não é medido."""
        with tx(so_tranca=True) as con:
            t = con.execute("SELECT estado, pid FROM trabalhos WHERE id=?", (self.id,)).fetchone()
            return t["estado"] in ("rodando", "carona") and not con.execute("SELECT 1 FROM congelados WHERE pid=?", (t["pid"],)).fetchone()

    def _mede_sempre(self):
        """Anota o máximo de memória que o trabalho usou, para os próximos parecidos, e a telemetria de tempos em tempos."""
        pico, medidor, limpou, amostra = 0, telemetria.Medidor(), False, 0
        a_cada = float(os.environ.get("FILA_GPU_AMOSTRA", 5))
        while not self._mede.wait(min(1, a_cada)):
            try:
                mb = 0 if self.usa_voicestudio else vram_da_familia(self.pid)  # a memória do Voice Studio é de outro processo
                if mb > pico + 50 and mb > 300:  # abaixo disso é só a janela, ou o modelo está em outro programa
                    pico = mb
                    with tx() as con:
                        muda(con, self.id, pico=round(pico))
            except Exception:  # medir nunca derruba o trabalho
                pass
            try:
                if time.time() - amostra < (a_cada if medidor.antes else 0):
                    continue
                amostra = time.time()
                if not self._em_uso():
                    medidor.antes = None  # o tempo parado não entra na conta
                    continue
                m = medidor.mede(self.pid)
                if m:
                    telemetria.grava(self.id, *m)
                if not limpou:
                    limpou = True
                    telemetria.limpa()
            except Exception:
                pass

    def progresso(self, n=1):
        """Marca mais n unidades prontas."""
        if self.id is None:
            return
        agora = time.time()
        with tx() as con:
            t = con.execute("SELECT * FROM trabalhos WHERE id=?", (self.id,)).fetchone()
            feitas = t["feitas"] + n
            muda(con, self.id, feitas=feitas, unidades=max(feitas, t["unidades"]), trecho=agora, unidade=agora,
                  gasto=t["gasto"] + (agora - t["trecho"] if t["estado"] != "travado" else 0))
        self._retoma(t)

    def acrescenta(self, n):
        """Mais n unidades para quem ficou com a vez e o modelo carregado."""
        if self.id is None:
            return
        agora = time.time()
        with tx() as con:
            t = con.execute("SELECT * FROM trabalhos WHERE id=?", (self.id,)).fetchone()
            muda(con, self.id, unidades=t["unidades"] + n, **({"trecho": agora, "unidade": agora} if t["feitas"] >= t["unidades"] else {}))
        self._retoma(t)

    def alguem_espera(self):
        """Tem gente na fila? Quem está parado com o modelo carregado deve sair."""
        with tx() as con:
            return bool(jogo_ligado(con) or le(con, time.time())[1] or self.id in [t["id"] for t in travados(con)])

    def ceder(self, liberar=None):
        """Entre unidades: se outro deve passar, chama liberar() (soltar a memória), espera a vez voltar e devolve True."""
        if self.id is None:
            return False
        with tx() as con:
            t = dict(con.execute("SELECT * FROM trabalhos WHERE id=?", (self.id,)).fetchone())
        self._retoma(t)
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
                v.pid = p.pid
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
