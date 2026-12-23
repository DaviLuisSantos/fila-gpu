"""Fila da placa de vídeo: um trabalho por vez, visível para qualquer sessão ou script da máquina.

Linha de comando:  gpu status | run | frente | prioridade | cancelar | jogo | volta   (gpu --help)
Python:            with vez("Vozes ep 3", tipo="omnivoice", unidades=8, minutos=6) as v:
                       for fala in falas:
                           v.ceder(liberar)   # entre unidades: dá a vez se algo mais urgente ou bem mais curto espera
                           gera(fala)
                           v.progresso()

Sem servidor: o estado fica num SQLite e quem espera confere a vez a cada 2 s. Só biblioteca padrão."""
import argparse
import contextlib
import ctypes
import json
import os
import re
import shutil
import sqlite3
import statistics
import subprocess
import sys
import time
import urllib.request
from ctypes import wintypes
from pathlib import Path

NIVEIS = {"baixa": 0, "normal": 1, "alta": 2, "urgente": 3}
NOMES = {v: k for k, v in NIVEIS.items()}
SOBE_A_CADA = 30 * 60      # quem espera ganha um nível a cada 30 min, até "alta"
MAX_CEDIDAS = 3            # quantas vezes um trabalho cede para outro do mesmo nível
SUMIU = 60                 # segundos sem sinal de quem espera até deixar de contar na fila
VAR = "FILA_GPU_VEZ"       # herdada pelos processos filhos: quem já está dentro da vez não entra na fila de novo
VOICESTUDIO = os.environ.get("FILA_GPU_VOICESTUDIO", "http://127.0.0.1:3900")
GRACA = float(os.environ.get("FILA_GPU_GRACA", 45))  # modo jogo: segundos para quem sabe ceder soltar a placa antes de ser congelado
# de quem está fora da fila, o modo jogo só congela programa de modelo: nunca o jogo, o navegador ou o Windows
DE_MODELO = re.compile(r"^(python[\d.]*w?|llama-.*|ollama.*|koboldcpp.*)\.exe$", re.I)
NO_JOGO = "modo jogo ligado; gpu volta devolve a placa"
SEM_JANELA = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class Cancelado(RuntimeError):
    """O trabalho foi tirado da fila enquanto esperava."""


# ---------- estado ----------

def _banco():
    return Path(os.environ.get("FILA_GPU_DB") or Path(__file__).resolve().parent / "estado" / "fila.db")


@contextlib.contextmanager
def _tx(espera=30):
    """Transação de escrita: só um processo por vez decide quem entra."""
    arq = _banco()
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
            chegou REAL, espera_desde REAL, visto REAL, comecou REAL, trecho REAL, unidade REAL, terminou REAL)""")
        con.execute("CREATE TABLE IF NOT EXISTS jogo (desde REAL)")
        con.execute("CREATE TABLE IF NOT EXISTS congelados (pid INTEGER, criado INTEGER, nome TEXT, desde REAL, parado INTEGER DEFAULT 0)")
        yield con
        con.execute("COMMIT")
    except BaseException:
        if con.in_transaction:
            con.execute("ROLLBACK")
        raise
    finally:
        con.close()


def _muda(con, id_, **campos):
    con.execute(f"UPDATE trabalhos SET {', '.join(c + '=?' for c in campos)} WHERE id=?", (*campos.values(), id_))


def _jogo(con):
    """Desde quando o modo jogo está ligado, ou None."""
    r = con.execute("SELECT desde FROM jogo").fetchone()
    return r and r[0]


def _le(con, agora):
    """(rodando ou None, fila em ordem, histórico), depois de dar baixa em quem morreu."""
    vivos = []
    for t in map(dict, con.execute("SELECT * FROM trabalhos WHERE estado IN ('rodando', 'esperando')")):
        if criado(t["pid"]) == t["criado"]:
            vivos.append(t)
        else:
            _muda(con, t["id"], estado="morto", terminou=agora)
    hist = {}
    for tipo, seg in con.execute("""SELECT tipo, gasto / feitas FROM trabalhos WHERE estado='fim' AND feitas > 0
                                    AND tipo IS NOT NULL ORDER BY id DESC LIMIT 400"""):
        if len(hist.setdefault(tipo, [])) < 10:
            hist[tipo].append(seg)
    hist = {k: statistics.median(v) for k, v in hist.items()}
    rodando = next((t for t in vivos if t["estado"] == "rodando"), None)
    fila = [t for t in vivos if t["estado"] == "esperando" and agora - t["visto"] < SUMIU]
    return rodando, ordem(fila, hist, agora), hist


# ---------- escalonador (funções puras) ----------

def ritmo(t, hist):
    """Segundos por unidade: o medido neste trabalho, senão a mediana do histórico do tipo, senão o informado."""
    if t["feitas"]:
        return t["gasto"] / t["feitas"]
    if t["tipo"] in hist:
        return hist[t["tipo"]]
    return t["minutos"] * 60 / t["unidades"] if t["minutos"] else None


def resto(t, hist, agora):
    """Segundos que faltam, ou None se não dá para estimar."""
    r = ritmo(t, hist)
    if r is None:
        return None
    falta = r * max(0, t["unidades"] - t["feitas"])
    if t["estado"] == "rodando":
        return max(0, falta - (agora - t["unidade"]))
    return falta + (t["custo"] if t["parou"] else 0)  # quem cedeu recarrega o modelo na volta


def nivel(t, agora):
    subiu = int((agora - t["espera_desde"]) // SOBE_A_CADA)
    return max(t["prioridade"], min(NIVEIS["alta"], t["prioridade"] + subiu))


def ordem(fila, hist, agora):
    """Furou a fila, depois nível, depois o mais curto, depois quem chegou antes."""
    def chave(t):
        r = resto(t, hist, agora)
        return -t["frente"], -nivel(t, agora), float("inf") if r is None else r, t["chegou"], t["id"]
    return sorted(fila, key=chave)


def deve_ceder(atual, outro, hist, agora):
    """O que está rodando para, no próximo intervalo, para `outro` (o primeiro da fila) passar?"""
    if not atual["cede"]:
        return False
    falta = resto(atual, hist, agora)
    if falta is not None and falta <= atual["custo"]:
        return False  # terminar sai mais barato que recarregar depois
    if outro["prioridade"] != atual["prioridade"]:
        return outro["prioridade"] > atual["prioridade"]
    dele = resto(outro, hist, agora)
    return (atual["cedidas"] < MAX_CEDIDAS and falta is not None and dele is not None
            and dele + atual["custo"] < falta)


def previsao(rodando, fila, hist, agora):
    """[(trabalho, começa em, termina em)] em segundos, na ordem prevista; None quando não dá para saber."""
    t, saida, fila = 0, [], list(fila)
    if rodando:
        if fila and deve_ceder(rodando, fila[0], hist, agora):
            r = ritmo(rodando, hist)
            t = None if r is None else max(0, r - (agora - rodando["unidade"]))
            volta = dict(rodando, estado="esperando", parou=1, espera_desde=agora, frente=0)
            fila = ordem(fila + [volta], hist, agora)
        else:
            t = resto(rodando, hist, agora)
    for f in fila:
        r = resto(f, hist, agora)
        fim = None if t is None or r is None else t + r
        saida.append((f, t, fim))
        t = fim
    return saida


# ---------- Windows, placa e Voice Studio ----------

def _k32():
    k = ctypes.WinDLL("kernel32")
    k.OpenProcess.restype = k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.c_void_p] * 4
    k.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.c_void_p]
    k.Process32FirstW.argtypes = k.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    return k


def criado(pid):
    """Hora de criação do processo (separa um PID reaproveitado), ou None se ele já terminou."""
    k = _k32()
    h = k.OpenProcess(0x101000, False, pid)  # SYNCHRONIZE | QUERY_LIMITED_INFORMATION
    if not h:
        return None
    try:
        t = [wintypes.FILETIME() for _ in range(4)]
        if k.WaitForSingleObject(h, 0) == 0 or not k.GetProcessTimes(h, *map(ctypes.byref, t)):
            return None
        return t[0].dwHighDateTime << 32 | t[0].dwLowDateTime
    finally:
        k.CloseHandle(h)


class _Processo(ctypes.Structure):
    _fields_ = [("tamanho", wintypes.DWORD), ("uso", wintypes.DWORD), ("pid", wintypes.DWORD), ("heap", ctypes.c_size_t),
                ("modulo", wintypes.DWORD), ("threads", wintypes.DWORD), ("pai", wintypes.DWORD),
                ("prioridade", wintypes.LONG), ("flags", wintypes.DWORD), ("nome", wintypes.WCHAR * 260)]


def _processos():
    """{pid: (pai, nome)}."""
    k, p, saida = _k32(), _Processo(), {}
    p.tamanho = ctypes.sizeof(p)
    foto = k.CreateToolhelp32Snapshot(2, 0)
    ok = k.Process32FirstW(foto, ctypes.byref(p))
    while ok:
        saida[p.pid] = (p.pai, p.nome)
        ok = k.Process32NextW(foto, ctypes.byref(p))
    k.CloseHandle(foto)
    return saida


def _familia(raiz):
    """O processo e os descendentes. Filho mais velho que o pai é PID reaproveitado e não conta."""
    procs, dentro, novos = _processos(), {raiz}, {raiz}
    while novos:
        novos = {p for p, (pai, _) in procs.items() if pai in novos and p not in dentro and (criado(p) or 0) >= (criado(pai) or 0)}
        dentro |= novos
    return dentro


def _suspende(pid, sim=True):
    """Para o processo onde está, sem perder nada, ou solta de novo."""
    k, nt = _k32(), ctypes.WinDLL("ntdll")
    h = k.OpenProcess(0x0800, False, pid)  # SUSPEND_RESUME
    if h:
        f = nt.NtSuspendProcess if sim else nt.NtResumeProcess
        f.argtypes = [wintypes.HANDLE]
        f(h)
        k.CloseHandle(h)


def _caminho(pid):
    k = _k32()
    h = k.OpenProcess(0x1000, False, pid)
    if not h:
        return ""
    buf, n = ctypes.create_unicode_buffer(1024), wintypes.DWORD(1024)
    ok = k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n))
    k.CloseHandle(h)
    return buf.value if ok else ""


class _Valor(ctypes.Structure):
    _fields_ = [("status", wintypes.DWORD), ("valor", ctypes.c_longlong)]


class _Item(ctypes.Structure):
    _fields_ = [("nome", wintypes.LPWSTR), ("v", _Valor)]


def _vram_por_processo():
    """{pid: MB dedicados}. O nvidia-smi não informa isso no Windows; vem do contador de desempenho."""
    pdh = ctypes.WinDLL("pdh")
    consulta, contador = ctypes.c_void_p(), ctypes.c_void_p()
    if pdh.PdhOpenQueryW(None, None, ctypes.byref(consulta)):
        return {}
    try:
        if (pdh.PdhAddEnglishCounterW(consulta, r"\GPU Process Memory(*)\Dedicated Usage", None, ctypes.byref(contador))
                or pdh.PdhCollectQueryData(consulta)):
            return {}
        tam, n = wintypes.DWORD(0), wintypes.DWORD(0)
        pdh.PdhGetFormattedCounterArrayW(contador, 0x400, ctypes.byref(tam), ctypes.byref(n), None)
        if not tam.value:
            return {}
        buf = ctypes.create_string_buffer(tam.value)
        if pdh.PdhGetFormattedCounterArrayW(contador, 0x400, ctypes.byref(tam), ctypes.byref(n), buf):
            return {}
        saida = {}
        for item in (_Item * n.value).from_buffer(buf):
            if item.v.status in (0, 1) and item.nome.startswith("pid_"):
                pid = int(item.nome.split("_")[1])
                saida[pid] = saida.get(pid, 0) + item.v.valor / 2 ** 20
        return saida
    finally:
        pdh.PdhCloseQuery(consulta)


def de_fora(raiz=None, minimo=1000):
    """[(nome, pid, MB)] de quem usa a placa sem ser o trabalho da vez. O dwm (janelas do Windows) não conta."""
    try:
        procs, dentro = _processos(), _familia(raiz) if raiz else set()
        saida = []
        for pid, mb in _vram_por_processo().items():
            if mb >= minimo and pid in procs and pid not in dentro and procs[pid][1].lower() != "dwm.exe":
                caminho = _caminho(pid)
                marca = next((m for m in ("VoiceStudio", "WanGP", "ComfyUI", "voz-davi-ps2", "whisper-gpu") if m in caminho), "")
                saida.append((procs[pid][1] + (f" ({marca})" if marca else ""), pid, round(mb)))
        return sorted(saida, key=lambda x: -x[2])
    except Exception:
        return []


def placa():
    """(MB usados, MB totais, % de uso) ou None."""
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=memory.used,memory.total,utilization.gpu", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=20, creationflags=SEM_JANELA)
        return tuple(int(x) for x in r.stdout.splitlines()[0].split(","))
    except Exception:
        return None


def _voicestudio(metodo, caminho):
    if VOICESTUDIO == "nenhum":  # testes; no Windows uma variável vazia não chega aos processos filhos
        return None
    try:
        with urllib.request.urlopen(urllib.request.Request(VOICESTUDIO + caminho, method=metodo), timeout=15) as r:
            return json.load(r)
    except Exception:
        return None  # fechado ou sem resposta: não segura a fila


def _voicestudio_gerando():
    d = _voicestudio("GET", "/system/api-activity") or {}
    return any(p.get("status") == "running" and p.get("path") == "/generate" for p in d.get("requests", []))


def _impede(t, usa_voicestudio, descarregar):
    """Por que a placa ainda não serve para este trabalho (alguém de fora da fila), ou None."""
    if not usa_voicestudio:
        if _voicestudio_gerando():
            return "o Voice Studio está gerando um áudio"
        if descarregar:  # modelo parado; o Voice Studio recusa sozinho se estiver em uso, e recarrega no próximo pedido
            _voicestudio("POST", "/system/flush-memory?unload_model=true")
    p = placa() if t["vram"] else None
    if p and p[1] - p[0] < t["vram"]:
        quem = ", ".join(f"{n} {mb / 1024:.1f} GB" for n, _, mb in de_fora()[:3])
        return f"só {(p[1] - p[0]) / 1024:.1f} GB livres e precisa de {t['vram'] / 1024:.1f}" + (f"; usando agora: {quem}" if quem else "")
    return None


# ---------- a vez ----------

def _diz(texto):
    print(f"[fila da GPU] {texto}", file=sys.stderr, flush=True)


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
        with _tx() as con:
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
        with _tx() as con:
            r = _le(con, time.time())[0]
            return bool(r and str(r["id"]) == pai)

    def _sai(self, estado):
        if self.id is None:
            return
        os.environ.pop(VAR, None)
        agora = time.time()
        with _tx() as con:
            t = con.execute("SELECT * FROM trabalhos WHERE id=?", (self.id,)).fetchone()
            if t["estado"] == "rodando":
                # sem progresso marcado, o trabalho inteiro conta como feito; com tudo pronto, o tempo parado depois não conta
                feitas = t["unidades"] if estado == "fim" and not t["feitas"] else t["feitas"]
                gasto = t["gasto"] + (agora - t["trecho"] if t["feitas"] < t["unidades"] else 0)
                _muda(con, self.id, estado=estado, terminou=agora, gasto=gasto, feitas=feitas)
            elif t["estado"] == "esperando":
                _muda(con, self.id, estado="cancelado", terminou=agora)

    def _espera(self):
        pausa = float(os.environ.get("FILA_GPU_PAUSA", 2))
        dito, quando, descarregou = None, 0, 0
        try:
            while True:
                agora = time.time()
                with _tx() as con:
                    estado = con.execute("SELECT estado FROM trabalhos WHERE id=?", (self.id,)).fetchone()[0]
                    if estado == "cancelado":
                        raise Cancelado(f"o trabalho {self.id} foi tirado da fila")
                    _muda(con, self.id, visto=agora, estado="esperando")
                    rodando, fila, hist = _le(con, agora)
                    motivo = NO_JOGO if _jogo(con) else None
                if not motivo and not rodando and fila[0]["id"] == self.id:
                    motivo = _impede(fila[0], self.usa_voicestudio, agora - descarregou > 60)
                    if agora - descarregou > 60:
                        descarregou = agora
                    if not motivo and self._entra():
                        if dito:
                            _diz("chegou a vez, começando")
                        return
                with _tx() as con:
                    _muda(con, self.id, motivo=motivo)
                onde = [t["id"] for t in fila].index(self.id) + 1
                chave = (onde, rodando and rodando["id"], bool(motivo), motivo == NO_JOGO)
                if chave != dito or time.time() - quando > 300:
                    dito, quando = chave, time.time()
                    comeca = next((c for t, c, _ in previsao(rodando, fila, hist, agora) if t["id"] == self.id), None)
                    _diz(f"trabalho {self.id}, {onde}º da fila"
                         + (f"; rodando agora: {rodando['nome']}" if rodando else "")
                         + (f"; esperando: {motivo}" if motivo else f"; começa em {duracao(comeca)}"))
                time.sleep(pausa)
        except BaseException:
            self._sai("cancelado")
            raise

    def _entra(self):
        agora = time.time()
        with _tx() as con:
            rodando, fila, _ = _le(con, agora)
            if _jogo(con) or rodando or not fila or fila[0]["id"] != self.id:
                return False
            _muda(con, self.id, estado="rodando", comecou=fila[0]["comecou"] or agora, trecho=agora, unidade=agora,
                  frente=0, motivo=None)
        os.environ[VAR] = str(self.id)
        return True

    def progresso(self, n=1):
        """Marca mais n unidades prontas."""
        if self.id is None:
            return
        agora = time.time()
        with _tx() as con:
            t = con.execute("SELECT * FROM trabalhos WHERE id=?", (self.id,)).fetchone()
            feitas = t["feitas"] + n
            _muda(con, self.id, feitas=feitas, unidades=max(feitas, t["unidades"]), gasto=t["gasto"] + agora - t["trecho"],
                  trecho=agora, unidade=agora)

    def acrescenta(self, n):
        """Mais n unidades para quem ficou com a vez e o modelo carregado."""
        if self.id is None:
            return
        agora = time.time()
        with _tx() as con:
            t = con.execute("SELECT * FROM trabalhos WHERE id=?", (self.id,)).fetchone()
            _muda(con, self.id, unidades=t["unidades"] + n, **({"trecho": agora, "unidade": agora} if t["feitas"] >= t["unidades"] else {}))

    def alguem_espera(self):
        """Tem gente na fila? Quem está parado com o modelo carregado deve sair."""
        with _tx() as con:
            return bool(_jogo(con) or _le(con, time.time())[1])

    def ceder(self, liberar=None):
        """Entre unidades: se outro deve passar, chama liberar() (soltar a memória), espera a vez voltar e devolve True."""
        if self.id is None:
            return False
        with _tx() as con:
            rodando, fila, hist = _le(con, time.time())
            if not rodando or rodando["id"] != self.id:
                return False
            if _jogo(con):
                outro = dict(nome="o jogo", prioridade=None)
            elif fila and deve_ceder(rodando, fila[0], hist, time.time()):
                outro = fila[0]
            else:
                return False
        _diz(f"dando a vez para {outro['nome']}; este volta depois")
        if liberar:
            liberar()
        os.environ.pop(VAR, None)
        agora = time.time()
        with _tx() as con:
            t = con.execute("SELECT * FROM trabalhos WHERE id=?", (self.id,)).fetchone()
            _muda(con, self.id, estado="esperando", espera_desde=agora, visto=agora, parou=1,
                  cedidas=t["cedidas"] + (outro["prioridade"] == t["prioridade"]), gasto=t["gasto"] + agora - t["trecho"])
        self._espera()
        return True


# ---------- modo jogo ----------

def _congela(pids):
    """Suspende os processos e anota quais foram, para soltar depois."""
    novos = [(p, criado(p), (_processos().get(p) or (0, "?"))[1]) for p in pids]
    novos = [n for n in novos if n[1]]
    for _ in range(5):
        with _tx() as con:  # anota antes: se este processo morrer no meio, "gpu volta" ainda solta todos
            if not novos or not _jogo(con):
                return
            con.executemany("INSERT INTO congelados (pid, criado, nome, desde) VALUES (?, ?, ?, ?)", [(*n, time.time()) for n in novos])
        with _tx() as con:  # com a transação na mão, nenhum deles é parado no meio de uma gravação na fila
            if not _jogo(con):
                return
            for n in novos:
                _suspende(n[0])
        try:
            with _tx(3) as con:
                con.executemany("UPDATE congelados SET parado=1 WHERE pid=?", [n[:1] for n in novos])
            return
        except sqlite3.OperationalError:  # um deles parou segurando a leitura do banco: solta e tenta de novo
            for n in novos:
                _suspende(n[0], False)
            with _tx() as con:
                con.executemany("DELETE FROM congelados WHERE pid=? AND parado=0", [n[:1] for n in novos])


def _aperta():
    """Uma passada do modo jogo: tira da placa quem ainda usa. Devolve quem falta sair, ou None se o modo está desligado."""
    with _tx() as con:
        desde, rodando = _jogo(con), _le(con, time.time())[0]
        parados = {p for p, c in con.execute("SELECT pid, criado FROM congelados") if criado(p) == c}
    if not desde:
        return None
    _voicestudio("POST", "/system/flush-memory?unload_model=true")  # modelo parado; se estiver gerando, ele recusa
    acabou, alvos, falta = time.time() - desde > GRACA, set(), []
    if rodando and rodando["pid"] not in parados and rodando["cede"] and not acabou:
        falta.append(rodando["nome"])
    elif rodando:
        alvos |= _familia(rodando["pid"])
    for nome, pid, _ in [] if os.environ.get("FILA_GPU_FORA") == "nenhum" else de_fora(rodando and rodando["pid"]):
        if pid in parados or not DE_MODELO.match(nome.split(" (")[0]):
            continue
        if "VoiceStudio" in nome and not acabou:
            falta.append("Voice Studio")
        else:
            alvos.add(pid)
    _congela(alvos - parados - {os.getpid()})
    return falta


def jogo():
    """Liga o modo jogo e só volta quando a placa está livre."""
    with _tx() as con:
        if _jogo(con):
            return "O modo jogo já estava ligado. Para devolver a placa: gpu volta"
        con.execute("INSERT INTO jogo VALUES (?)", (time.time(),))
    dito = None
    while falta := _aperta():
        if falta != dito:
            _diz(f"esperando terminar a parte atual, no máximo {GRACA:.0f} s: {', '.join(falta)}")
            dito = falta
        time.sleep(1)
    solto = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    for saindo in (0x01000000, 0):  # fora do grupo de quem chamou, se der: fechar o terminal não derruba a vigia
        try:
            subprocess.Popen([sys.executable, os.path.abspath(__file__), "vigia"], creationflags=SEM_JANELA | saindo, **solto)
            break
        except OSError:
            pass
    s = status()
    livre = f" {(s['placa']['total_mb'] - s['placa']['usada_mb']) / 1024:.1f} GB livres." if s["placa"] else ""
    return (f"Modo jogo ligado, pode jogar.{livre} Nada entra na placa até: gpu volta"
            + (f"\nCongelados, sem perder nada: {', '.join(s['jogo']['congelados'])}" if s["jogo"] and s["jogo"]["congelados"] else ""))


def vigia():
    """Enquanto o modo jogo durar, segura também quem aparecer depois."""
    while _banco().exists() and _aperta() is not None:
        time.sleep(5)


def volta():
    with _tx() as con:
        agora, desde = time.time(), _jogo(con)
        rodando = _le(con, agora)[0]
        for c in con.execute("SELECT * FROM congelados").fetchall():
            if criado(c["pid"]) != c["criado"]:
                continue
            _suspende(c["pid"], False)
            if rodando and c["pid"] == rodando["pid"]:  # o tempo congelado não conta na duração
                _muda(con, rodando["id"], trecho=rodando["trecho"] + agora - c["desde"], unidade=rodando["unidade"] + agora - c["desde"])
        con.execute("DELETE FROM congelados")
        con.execute("DELETE FROM jogo")
    return f"Modo jogo desligado depois de {duracao(agora - desde)}. A fila voltou a andar." if desde else "O modo jogo já estava desligado."


# ---------- consulta e ajuste ----------

def status():
    agora = time.time()
    with _tx() as con:
        rodando, fila, hist = _le(con, agora)
        ultimos = [dict(t) for t in con.execute("""SELECT id, nome, estado, gasto, terminou FROM trabalhos
                   WHERE estado NOT IN ('rodando', 'esperando') ORDER BY terminou DESC LIMIT 5""")]
        desde, gelo = _jogo(con), [dict(c) for c in con.execute("SELECT * FROM congelados")]
    p = placa()

    def base(t):
        return dict(id=t["id"], nome=t["nome"], prioridade=NOMES[t["prioridade"]], unidades=t["unidades"], feitas=t["feitas"],
                    pasta=t["pasta"], sessao=t["sessao"], pid=t["pid"])
    r = None
    if rodando:
        parou = next((c["desde"] for c in gelo if c["pid"] == rodando["pid"]), None)
        ate = parou or agora
        falta = resto(rodando, hist, ate)
        r = dict(base(rodando), rodando_ha_s=round(rodando["gasto"] + ate - rodando["trecho"]), congelado=bool(parou),
                 falta_s=None if falta is None else round(falta), passou_da_estimativa=falta == 0, cede=bool(rodando["cede"]),
                 vai_ceder_para=fila[0]["id"] if fila and deve_ceder(rodando, fila[0], hist, agora) else None)
    previstos = [(t, None, None) for t in fila] if desde else previsao(rodando, fila, hist, agora)
    return dict(
        jogo=desde and dict(ha_s=round(agora - desde), congelados=[f"{c['nome']} (PID {c['pid']})" for c in gelo]),
        placa=p and dict(usada_mb=p[0], total_mb=p[1], uso_pct=p[2]), rodando=r,
        fila=[dict(base(t), espera_ha_s=round(agora - t["chegou"]), motivo=t["motivo"],
                   comeca_em_s=None if c is None else round(c), termina_em_s=None if f is None else round(f))
              for t, c, f in previstos if t["estado"] == "esperando" and not (rodando and t["id"] == rodando["id"])],
        fora_da_fila=[dict(nome=n, pid=pid, mb=mb) for n, pid, mb in de_fora(rodando and rodando["pid"])],
        ultimos=[dict(id=t["id"], nome=t["nome"], estado=t["estado"], durou_s=round(t["gasto"]),
                      ha_s=round(agora - t["terminou"])) for t in ultimos])


def duracao(s):
    if s is None:
        return "tempo desconhecido"
    if s < 60:
        return f"{round(s)} s"
    m = round(s / 60)
    return f"{m} min" if m < 60 else f"{m // 60} h {m % 60:02d} min"


def texto(s):
    linhas, r = [], s["rodando"]
    if s["jogo"]:
        linhas.append(f"MODO JOGO ligado há {duracao(s['jogo']['ha_s'])}: nada entra na placa até o usuário mandar gpu volta"
                      + (f". Congelados: {', '.join(s['jogo']['congelados'])}" if s["jogo"]["congelados"] else ""))
    if s["placa"]:
        p = s["placa"]
        linhas.append(f"Placa: {p['usada_mb'] / 1024:.1f} de {p['total_mb'] / 1024:.0f} GB, {p['uso_pct']}% de uso")

    def nome(t):
        partes = f", {t['feitas']} de {t['unidades']}" if t["unidades"] > 1 else ""
        return f"#{t['id']} {t['nome']} (prioridade {t['prioridade']}{partes})"
    if r:
        falta = "passou da estimativa" if r["passou_da_estimativa"] else f"faltam {duracao(r['falta_s'])}"
        linhas.append(f"Rodando: {nome(r)}, há {duracao(r['rodando_ha_s'])}, {falta if r['falta_s'] is not None else 'sem estimativa'}"
                      + ("; congelado pelo modo jogo" if r["congelado"] else "")
                      + (f"; no próximo intervalo dá a vez para #{r['vai_ceder_para']}" if r["vai_ceder_para"] else ""))
    else:
        linhas.append("Rodando: nada da fila")
    for i, t in enumerate(s["fila"], 1):
        quando = f"esperando: {t['motivo']}" if t["motivo"] else f"começa em {duracao(t['comeca_em_s'])}, termina em {duracao(t['termina_em_s'])}"
        linhas.append(f"{i}º: {nome(t)}, {quando}")
    if not s["fila"]:
        linhas.append("Fila vazia")
    for f in s["fora_da_fila"]:
        linhas.append(f"Fora da fila: {f['nome']}, PID {f['pid']}, {f['mb'] / 1024:.1f} GB")
    for t in s["ultimos"]:
        linhas.append(f"Antes: #{t['id']} {t['nome']}, {t['estado']}, durou {duracao(t['durou_s'])}, há {duracao(t['ha_s'])}")
    return "\n".join(linhas)


def ajusta(id_, acao, prioridade=None):
    """frente | prioridade | cancelar. Devolve a frase do que aconteceu; ValueError se não dá."""
    with _tx() as con:
        rodando, _, _ = _le(con, time.time())
        t = con.execute("SELECT * FROM trabalhos WHERE id=?", (id_,)).fetchone()
        if not t or t["estado"] not in ("esperando", "rodando"):
            raise ValueError(f"o trabalho {id_} não está na fila")
        if acao == "prioridade":
            _muda(con, id_, prioridade=NIVEIS[prioridade])
            return f"#{id_} {t['nome']}: prioridade {prioridade}"
        if t["estado"] == "rodando":
            raise ValueError(f"o trabalho {id_} já está rodando; " + ("ele não entra na frente de ninguém" if acao == "frente"
                             else "para interromper, encerre o programa dele"))
        if acao == "frente":
            _muda(con, id_, frente=time.time())
            return f"#{id_} {t['nome']}: é o próximo" + (f", depois de {rodando['nome']}" if rodando else "")
        _muda(con, id_, estado="cancelado", terminou=time.time())
        return f"#{id_} {t['nome']}: saiu da fila"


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
                with _tx() as con:
                    _muda(con, v.id, pid=p.pid, criado=nasceu)
        try:
            codigo = p.wait()
        except BaseException:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, creationflags=SEM_JANELA)
            raise
        if codigo:
            v._sai("erro")
        return codigo


# ---------- servidor MCP ----------

INSTRUCOES = """Fila única da placa de vídeo desta máquina (RTX 2060, 12 GB), compartilhada por todas as sessões do Claude.
Antes de qualquer trabalho pesado na GPU (voz, vídeo, imagem, treino, Whisper na GPU, modelo local), veja gpu_status e diga ao usuário quem está rodando e quanto falta. Dois trabalhos juntos na placa ficam cerca de 10 vezes mais lentos.
Para rodar: gpu run --nome "..." --min <estimativa> [--prioridade baixa|normal|alta|urgente] [--frente] [--vram <MB>] -- <programa> <argumentos>, em segundo plano. Ele entra na fila, espera a vez e começa sozinho; não espere em laço e não peça autorização para usar a fila.
narrar.cmd, narrar_ps2.cmd, ps2 vozes, ps2 h3 e gerar_voz_v2.py já entram na fila sozinhos: não os ponha dentro de gpu run. Para dar prioridade a eles, defina GPU_PRIORIDADE.
--frente: próximo da fila, sem interromper quem roda. urgente: também toma a vez no próximo intervalo de quem aceita ceder.
Só mude, fure ou cancele trabalho de outra sessão se o usuário pedir.
Modo jogo (gpu jogo / gpu volta, ou gpu_jogo): o usuário quer a placa livre para jogar. Ligue quando ele disser que vai jogar e desligue só quando ele disser que terminou. Ligado, os trabalhos continuam entrando na fila e começam sozinhos depois; avise e não contorne."""

_ID = {"id": {"type": "integer", "description": "Número do trabalho em gpu_status"}}
FERRAMENTAS = [
    dict(name="gpu_status", description="O que roda na placa agora, quanto falta, a fila com previsão de início e fim, e quem usa a placa fora da fila.",
         inputSchema={"type": "object", "properties": {}}),
    dict(name="gpu_frente", description="Põe um trabalho que espera como o próximo da fila, sem interromper o que está rodando.",
         inputSchema={"type": "object", "properties": _ID, "required": ["id"]}),
    dict(name="gpu_prioridade", description="Muda a prioridade de um trabalho. Maior que a do que está rodando: toma a vez no próximo intervalo, se ele aceita ceder.",
         inputSchema={"type": "object", "properties": {**_ID, "prioridade": {"type": "string", "enum": list(NIVEIS)}}, "required": ["id", "prioridade"]}),
    dict(name="gpu_jogo", description="Modo jogo, só a pedido do usuário. ligar=true libera a placa: segura a fila e congela o que está rodando, sem perder nada. ligar=false devolve.",
         inputSchema={"type": "object", "properties": {"ligar": {"type": "boolean"}}, "required": ["ligar"]}),
    dict(name="gpu_cancelar", description="Tira da fila um trabalho que ainda espera.",
         inputSchema={"type": "object", "properties": _ID, "required": ["id"]}),
]


def _mcp_responde(m):
    metodo, p = m.get("method"), m.get("params") or {}
    if metodo == "initialize":
        return dict(protocolVersion=p.get("protocolVersion", "2025-06-18"), capabilities={"tools": {}},
                    serverInfo={"name": "fila-gpu", "version": "1.0"}, instructions=INSTRUCOES)
    if metodo == "ping":
        return {}
    if metodo == "tools/list":
        return {"tools": FERRAMENTAS}
    if metodo == "tools/call":
        a = p.get("arguments") or {}
        try:
            nome = p["name"]
            if nome not in {f["name"] for f in FERRAMENTAS}:
                raise ValueError(f"ferramenta {nome} não existe")
            if nome == "gpu_jogo":
                t = jogo() if a["ligar"] else volta()
            else:
                t = texto(status()) if nome == "gpu_status" else ajusta(int(a["id"]), nome[4:], a.get("prioridade"))
            return {"content": [{"type": "text", "text": t}]}
        except (KeyError, ValueError, TypeError) as e:
            return {"content": [{"type": "text", "text": f"Não deu: {e}"}], "isError": True}
    return None


def mcp():
    sys.stdin.reconfigure(encoding="utf-8")
    for linha in sys.stdin:
        if not linha.strip():
            continue
        m = json.loads(linha)
        if "id" not in m or "method" not in m:
            continue  # notificação
        r = dict(jsonrpc="2.0", id=m["id"])
        try:
            res = _mcp_responde(m)
            r.update({"result": res} if res is not None else {"error": {"code": -32601, "message": f"método {m['method']} não existe"}})
        except Exception as e:
            r["error"] = {"code": -32603, "message": f"{type(e).__name__}: {e}"}
        print(json.dumps(r, ensure_ascii=False), flush=True)


def main(argv=None):
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(prog="gpu", description="Fila da placa de vídeo.")
    sub = ap.add_subparsers(dest="acao", required=True)
    a = sub.add_parser("status", help="o que roda, quanto falta e quem espera")
    a.add_argument("--json", action="store_true")
    a = sub.add_parser("run", help="espera a vez e roda: gpu run --nome X --min 10 -- comando")
    a.add_argument("--nome", required=True)
    a.add_argument("--min", type=float, help="duração estimada, em minutos")
    a.add_argument("--prioridade", choices=NIVEIS)
    a.add_argument("--frente", action="store_true", help="entra como o próximo da fila")
    a.add_argument("--tipo", help="nome comum a trabalhos parecidos; a duração passa a sair do histórico deles")
    a.add_argument("--vram", type=int, default=5000, help="MB que precisam estar livres para começar (padrão 5000; 0 não confere)")
    a.add_argument("--voicestudio", action="store_true", help="o comando usa o Voice Studio: não descarrega o modelo dele")
    a.add_argument("comando", nargs=argparse.REMAINDER)
    for nome, ajuda in (("frente", "põe um trabalho como o próximo"), ("cancelar", "tira da fila"), ("prioridade", "muda a prioridade")):
        a = sub.add_parser(nome, help=ajuda)
        a.add_argument("id", type=int)
        if nome == "prioridade":
            a.add_argument("nivel", choices=NIVEIS)
    sub.add_parser("jogo", help="libera a placa para jogar: segura a fila e congela o que está rodando")
    sub.add_parser("volta", help="acabou o jogo: tudo continua de onde parou")
    sub.add_parser("vigia")
    sub.add_parser("mcp", help="servidor MCP das sessões do Claude")
    o = ap.parse_args(argv)
    if o.acao == "mcp":
        return mcp()
    if o.acao == "vigia":
        return vigia()
    if o.acao in ("jogo", "volta"):
        print(jogo() if o.acao == "jogo" else volta())
        return 0
    if o.acao == "status":
        s = status()
        print(json.dumps(s, ensure_ascii=False, indent=2) if o.json else texto(s))
        return 0
    if o.acao == "run":
        comando = o.comando[1:] if o.comando[:1] == ["--"] else o.comando
        if not comando:
            ap.error("falta o comando depois de --")
        try:
            return roda(comando, nome=o.nome, tipo=o.tipo, minutos=o.min, prioridade=o.prioridade, vram=o.vram,
                        usa_voicestudio=o.voicestudio, frente=o.frente)
        except Cancelado as e:
            _diz(str(e))
            return 3
    try:
        print(ajusta(o.id, o.acao, getattr(o, "nivel", None)))
        return 0
    except ValueError as e:
        print(f"Não deu: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
