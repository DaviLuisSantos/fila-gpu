"""Ícone na bandeja do Windows: o número é quantos esperam, e um clique abrem a fila numa janela.

Três linhas de execução: a janela (tkinter), o ícone (que recebe os cliques) e a consulta. Lê a fila e liga ou desliga o modo
jogo; não entra na fila."""
import ctypes
import queue
import sys
from collections import deque
import threading
import time
import winreg
from ctypes import wintypes
from pathlib import Path

from . import jogo, telemetria
from .banco import arquivo
from .comum import RAIZ, duracao, em_segundo_plano
from .consulta import ajusta, partes, status
from .escalonador import NIVEIS
from .placa import detalha_fora, sensores

NOME = "fila-gpu-icone"  # classe da janela invisível e nome da trava de "um ícone só"
INICIO = r"Software\Microsoft\Windows\CurrentVersion\Run"  # o que o Windows abre quando você entra, só para este usuário
FECHADA, ABERTA = 10, 3  # segundos entre consultas; com a janela fechada só os sensores são lidos
LONGO = 10 * 60  # segundos de trabalho a partir dos quais vale avisar que terminou
CURTO = 60       # abaixo disso, um erro não vira aviso
JANELA_GRAFICO = 10 * 60
VERDE, CINZA, LARANJA, VERMELHO = (22, 128, 60), (95, 99, 104), (194, 94, 0), (200, 30, 30)
DIGITOS = ("75557", "26227", "71747", "71717", "55711", "74717", "74757", "71111", "75757", "75717")  # 3x5, cada algarismo é uma linha, em binário


# O que mostrar: funções puras sobre o status()

def gb(mb):
    return "—" if mb is None else f"{mb / 1024:.2f} GB"


def resumo(s):
    """O texto ao passar o mouse; o Windows corta em 127 caracteres."""
    r, n = s["rodando"], len(s["fila"])
    linhas = ["Fila da GPU: " + (f"{n} esperando" if n else "ninguém esperando")]
    p = s.get("sensores")
    if p:
        linhas.append(f"VRAM {p['usada_mb'] / 1024:.1f} de {p['total_mb'] / 1024:.0f} GB" + (f", {p['temp']} °C" if p["temp"] else ""))
    if s["jogo"]:
        linhas.append("Modo jogo ligado")
    if s["travados"]:
        linhas.append(f"{len(s['travados'])} parece travado" if len(s["travados"]) == 1 else f"{len(s['travados'])} parecem travados")
    if r:
        falta = ("sem estimativa" if r["falta_s"] is None else "passou da estimativa" if r["passou_da_estimativa"]
                 else f"faltam {duracao(r['falta_s'])}")
        sobra = 127 - len("\n".join(linhas)) - len(f"\nRodando: , {falta}")
        linhas.append(f"Rodando: {r['nome'] if len(r['nome']) <= sobra else r['nome'][:sobra - 1] + '…'}, {falta}")
    else:
        linhas.append("Nada rodando")
    return "\n".join(linhas)


def cor(s):
    return VERMELHO if s["travados"] else LARANJA if s["jogo"] else VERDE if s["rodando"] else CINZA


def andamento(r):
    """De 0 a 100, ou None se não dá para saber."""
    if r["unidades"] > 1:
        return 100 * r["feitas"] / r["unidades"]
    if r["falta_s"] is None or r["passou_da_estimativa"]:
        return None
    return 100 * r["rodando_ha_s"] / max(1, r["rodando_ha_s"] + r["falta_s"])


def tabela(s):
    """Uma linha por trabalho que espera."""
    return [(f"{i}º", f"#{t['id']} {t['nome']}", t["prioridade"],
             *((t["motivo"], "") if t["motivo"] else (duracao(t["comeca_em_s"]), duracao(t["termina_em_s"]))))
            for i, t in enumerate(s["fila"], 1)]


def novidades(vistos, s):
    """[(título, texto, gravidade)] do que aconteceu desde a última leitura. Atualiza `vistos`; a primeira leitura não avisa."""
    primeira, saida = not vistos, []
    for t in reversed(s["ultimos"]):
        durou = t["durou_s"] or t["correu_s"]  # quem morre no meio não chega a somar o tempo
        if ("saiu", t["id"]) not in vistos and t["estado"] != "cancelado":
            if t["estado"] == "fim" and durou >= LONGO:
                saida.append(("Trabalho terminado", f"{t['nome']}, em {duracao(durou)}", 1))
            elif t["estado"] == "erro" and durou >= CURTO:
                saida.append(("Trabalho deu erro", f"{t['nome']}, depois de {duracao(durou)}", 3))
            elif t["estado"] == "morto" and durou >= CURTO:
                saida.append(("Trabalho encerrado no meio", f"{t['nome']}, depois de {duracao(durou)}", 2))
        vistos.add(("saiu", t["id"]))
    presos = {("travado", t["id"]) for t in s["travados"]}
    saida += [("Parece travado", f"{t['nome']}: a vez passou adiante e o programa continua aberto", 2)
              for t in s["travados"] if ("travado", t["id"]) not in vistos]
    vistos.difference_update({v for v in vistos if v[0] == "travado"} - presos)  # se travar de novo, avisa de novo
    vistos.update(presos | {("lido", 0)})
    return [] if primeira else saida


def _sem_avisos():
    return arquivo().with_name("sem-avisos")


def avisos(ligar=None):
    """Os avisos da bandeja estão ligados? Com ligar, muda antes; a escolha fica guardada na pasta estado."""
    marca = _sem_avisos()
    if ligar:
        marca.unlink(missing_ok=True)
    elif ligar is not None:
        marca.parent.mkdir(parents=True, exist_ok=True)
        marca.touch()
    return not marca.exists()


def linhas_historico(ts):
    """{id: colunas} da aba Histórico."""
    def gb1(mb):
        return f"{mb / 1024:.1f}" if mb else "–"
    saida = {}
    for t in ts:
        m, durou = t["medicao"], t["gasto"] or (t["terminou"] - t["comecou"] if t["comecou"] else 0)
        uso = m and m["gpu"]
        saida[str(t["id"])] = (
            f"#{t['id']} {t['nome']}", {"fim": "ok"}.get(t["estado"], t["estado"]), time.strftime("%d/%m %H:%M", time.localtime(t["terminou"])),
            duracao(t["comecou"] - t["chegou"]) if t["comecou"] else "–", duracao(t["minutos"] * 60) if t["minutos"] else "–",
            duracao(durou) if durou else "–", gb1(t["vram"]), gb1(t["pico"]), "–" if uso is None else f"{uso:.0f}%")
    return saida


def tracos(pontos, agora, larg, alt, segundos=JANELA_GRAFICO, buraco=30):
    """[[x, y, x, y, …]] de pontos (quando, 0 a 100): um traço por período sem interrupção."""
    saida, antes = [], None
    for quando, valor in pontos:
        x = larg * (1 - (agora - quando) / segundos)
        if x < 0:
            continue
        if antes is None or quando - antes > buraco:
            saida.append([])
        saida[-1] += [x, alt * (1 - min(100, max(0, valor)) / 100)]
        antes = quando
    return [t for t in saida if len(t) > 2]


def botao_jogo(ligado, mudando=None):
    """(texto, dá para clicar) do botão. mudando: True enquanto liga, False enquanto desliga."""
    if mudando is not None:
        return ("Liberando a placa…" if mudando else "Devolvendo a placa…"), False
    if ligado is None:  # ainda não leu a fila
        return "Modo jogo", False
    return ("Desligar modo jogo" if ligado else "Ligar modo jogo"), True


def desenho(n, fundo):
    """32x32 pixels BGRA: o número em branco sobre um quadrado de cantos cortados."""
    simbolos = {CINZA: "0007700", VERDE: "4467644", LARANJA: "5555555", VERMELHO: "2222202"}
    texto = str(min(n, 99))
    lado = 4  # par, e tudo em posição par: continua nítido reduzido a 16x16
    larg = lado * (4 * len(texto) - 1)
    x0, y0 = (32 - larg) // 2 // 2 * 2, (32 - 5 * lado) // 2 // 2 * 2
    pixels = bytearray()
    for y in range(32):
        for x in range(32):
            canto = min(x, 31 - x) + min(y, 31 - y) < 4
            i, lin = divmod(x - x0, lado * 4), (y - y0) // lado
            aceso = (x >= x0 and i[0] < len(texto) and i[1] < 3 * lado and y >= y0 and lin < 5
                     and int(DIGITOS[int(texto[i[0]])][lin]) >> (2 - i[1] // lado) & 1)
            if not n:
                dx, dy = (x - 4) // 8, (y - 2) // 4
                aceso = 0 <= dx < 3 and 0 <= dy < 7 and int(simbolos[fundo][dy]) & (4 >> dx)
            pixels += bytes(4) if canto else bytes((255,) * 4) if aceso else bytes((*fundo[::-1], 255))
    return bytes(pixels)


# Windows

_PROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
CLIQUE, ABRIR, FECHAR = 0x8001, 0x8002, 0x0010  # WM_APP+1, WM_APP+2, WM_CLOSE
CLICOU_NO_AVISO = 0x0405  # NIN_BALLOONUSERCLICK


class _Classe(ctypes.Structure):
    _fields_ = [("estilo", wintypes.UINT), ("proc", _PROC), ("extra", ctypes.c_int), ("extra2", ctypes.c_int),
                ("programa", wintypes.HINSTANCE), ("icone", wintypes.HICON), ("cursor", wintypes.HANDLE),
                ("fundo", wintypes.HBRUSH), ("menu", wintypes.LPCWSTR), ("nome", wintypes.LPCWSTR)]


class _Aviso(ctypes.Structure):  # NOTIFYICONDATAW
    _fields_ = [("tamanho", wintypes.DWORD), ("janela", wintypes.HWND), ("id", wintypes.UINT), ("tem", wintypes.UINT),
                ("mensagem", wintypes.UINT), ("icone", wintypes.HICON), ("dica", wintypes.WCHAR * 128),
                ("estado", wintypes.DWORD), ("mascara", wintypes.DWORD), ("info", wintypes.WCHAR * 256), ("versao", wintypes.UINT),
                ("titulo", wintypes.WCHAR * 64), ("info_tipo", wintypes.DWORD), ("guid", ctypes.c_byte * 16), ("balao", wintypes.HICON)]


def _u32():
    u = ctypes.WinDLL("user32")
    H, U, P = wintypes.HWND, wintypes.UINT, ctypes.c_void_p
    for nome, volta, args in (
            ("DefWindowProcW", ctypes.c_ssize_t, [H, U, wintypes.WPARAM, wintypes.LPARAM]),
            ("SendMessageW", ctypes.c_ssize_t, [H, U, wintypes.WPARAM, wintypes.LPARAM]),
            ("PostMessageW", wintypes.BOOL, [H, U, wintypes.WPARAM, wintypes.LPARAM]),
            ("CreateWindowExW", H, [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, *[ctypes.c_int] * 4, H, P, P, P]),
            ("DestroyWindow", wintypes.BOOL, [H]),
            ("FindWindowW", H, [wintypes.LPCWSTR, wintypes.LPCWSTR]),
            ("SetForegroundWindow", wintypes.BOOL, [H]),
            ("AllowSetForegroundWindow", wintypes.BOOL, [wintypes.DWORD]),
            ("CreateIcon", wintypes.HICON, [P, ctypes.c_int, ctypes.c_int, wintypes.BYTE, wintypes.BYTE, ctypes.c_char_p, ctypes.c_char_p]),
            ("DestroyIcon", wintypes.BOOL, [wintypes.HICON]),
            ("CreatePopupMenu", P, []),
            ("DestroyMenu", wintypes.BOOL, [P]),
            ("AppendMenuW", wintypes.BOOL, [P, U, ctypes.c_size_t, wintypes.LPCWSTR]),
            ("SetMenuDefaultItem", wintypes.BOOL, [P, U, U]),
            ("TrackPopupMenu", ctypes.c_int, [P, U, ctypes.c_int, ctypes.c_int, ctypes.c_int, H, P])):
        f = getattr(u, nome)
        f.restype, f.argtypes = volta, args
    return u


def unico(nome=NOME):
    """Uma trava do Windows que some com o processo, ou None se outro já está com ela."""
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.restype, k.CreateMutexW.argtypes = wintypes.HANDLE, [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    h = k.CreateMutexW(None, False, "Local\\" + nome)
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        k.CloseHandle(h)
        return None
    return h


class Icone(threading.Thread):
    """O ícone e a janela invisível que recebe os cliques. Só avisa: quem age é a janela, pela fila `pedidos`."""

    def __init__(self, pedidos):
        super().__init__(daemon=True)
        self.pedidos, self.u, self.hicon, self.visto = pedidos, _u32(), None, None
        self.shell = ctypes.WinDLL("shell32")
        self.shell.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(_Aviso)]
        self.a = _Aviso(tamanho=ctypes.sizeof(_Aviso), id=1, tem=7, mensagem=CLIQUE)  # mensagem, ícone e dica
        self.pronto, self.trava = threading.Event(), threading.Lock()
        self.jogo = self.mudando = None  # modo jogo ligado? e se está ligando (True) ou desligando (False)

    def mostra(self, n, fundo, dica):
        with self.trava:
            if (n, fundo) != self.visto:
                velho, self.hicon = self.hicon, self.u.CreateIcon(None, 32, 32, 1, 32, bytes(128), desenho(n, fundo))
                self.a.icone, self.visto = self.hicon, (n, fundo)
            else:
                velho = None
            if velho is None and self.a.dica == dica:
                return
            self.a.dica = dica
            self.shell.Shell_NotifyIconW(1, self.a)  # NIM_MODIFY
            if velho:
                self.u.DestroyIcon(velho)

    def avisa(self, titulo, texto, gravidade):
        """Um aviso do Windows. gravidade: 1 informação, 2 atenção, 3 erro."""
        with self.trava:
            self.a.titulo, self.a.info, self.a.info_tipo = titulo[:63], texto[:255], gravidade
            self.a.tem = 7 | 0x10  # NIF_INFO
            self.shell.Shell_NotifyIconW(1, self.a)
            self.a.tem = 7

    def _menu(self):
        m, onde = self.u.CreatePopupMenu(), wintypes.POINT()
        self.u.AppendMenuW(m, 0, 1, "Abrir")
        texto, pode = botao_jogo(self.jogo, self.mudando)
        ligar = not self.jogo  # o que o texto promete, mesmo que a fila mude com o menu aberto
        self.u.AppendMenuW(m, 0 if pode else 1, 3, texto)  # 1: cinza
        avisando = avisos()
        self.u.AppendMenuW(m, 8 if avisando else 0, 4, "Avisar quando terminar ou der problema")  # 8: marcado
        self.u.AppendMenuW(m, 0, 2, "Sair")
        self.u.SetMenuDefaultItem(m, 1, 0)
        self.u.GetCursorPos(ctypes.byref(onde))
        self.u.SetForegroundWindow(self.a.janela)  # sem isto o menu não fecha ao clicar fora
        escolha = self.u.TrackPopupMenu(m, 0x0102, onde.x, onde.y, 0, self.a.janela, None)  # devolve a escolha; botão direito vale
        self.u.DestroyMenu(m)
        if escolha:
            if escolha == 4:
                avisos(not avisando)
            else:
                self.pedidos.put({1: "abrir", 2: "sair", 3: ("jogo", ligar)}[escolha])

    def _recebe(self, janela, msg, w, l):
        if msg == ABRIR or msg == CLIQUE and l in (0x0202, CLICOU_NO_AVISO):  # WM_LBUTTONUP
            self.u.SetForegroundWindow(janela)  # o clique dá a este processo o direito de vir para a frente
            self.pedidos.put("abrir")
        elif msg == CLIQUE and l == 0x0205:  # WM_RBUTTONUP
            self._menu()
        elif msg == FECHAR:
            self.pedidos.put("sair")
        elif msg == self.barra_nova:  # o Explorer reiniciou e esqueceu os ícones
            with self.trava:
                self.shell.Shell_NotifyIconW(0, self.a)
        else:
            return self.u.DefWindowProcW(janela, msg, w, l)
        return 0

    def run(self):
        self.barra_nova = self.u.RegisterWindowMessageW("TaskbarCreated")
        self.proc = _PROC(self._recebe)  # guardado: o Windows chama enquanto a janela existir
        classe = _Classe(proc=self.proc, nome=NOME)
        self.u.RegisterClassW(ctypes.byref(classe))
        self.a.janela = self.u.CreateWindowExW(0, NOME, NOME, 0, 0, 0, 0, 0, None, None, None, None)
        self.shell.Shell_NotifyIconW(0, self.a)  # NIM_ADD
        self.pronto.set()
        m = wintypes.MSG()
        while self.u.GetMessageW(ctypes.byref(m), None, 0, 0) > 0:
            self.u.DispatchMessageW(ctypes.byref(m))

    def tira(self):
        with self.trava:
            self.shell.Shell_NotifyIconW(2, self.a)  # NIM_DELETE


class Consulta(threading.Thread):
    """Lê a fila de tempos em tempos, fora da janela para ela nunca travar esperando o banco."""

    def __init__(self, icone, pedidos):
        super().__init__(daemon=True)
        self.icone, self.pedidos, self.aberta, self.ja = icone, pedidos, False, threading.Event()
        self.aba, self.vistos = "agora", set()
        self.pontos = deque(maxlen=JANELA_GRAFICO // ABERTA + 1)  # (quando, % da placa, % da VRAM)

    def _le_aba(self):
        if self.aba == "historico":
            self.pedidos.put(("historico", linhas_historico(telemetria.historico())))
        elif self.aba == "otimizar":
            self.pedidos.put(("otimizar", *telemetria.analise()))

    def run(self):
        try:
            self.pontos.extend(telemetria.recentes(JANELA_GRAFICO))  # o ícone acabou de abrir: começa do que já foi medido
        except Exception:
            pass
        while True:
            self.ja.clear()
            aberta = self.aberta
            try:
                s = status(ver_placa=aberta)
                s["sensores"] = p = s["placa"] or sensores()
                if p and p["total_mb"]:
                    self.pontos.append((time.time(), p["uso_pct"], 100 * p["usada_mb"] / p["total_mb"]))
                s["pontos"] = list(self.pontos)
                if aberta:
                    detalha_fora(s["fora_da_fila"])
                self.icone.jogo = bool(s["jogo"])
                self.icone.mostra(len(s["fila"]), cor(s), resumo(s))
                novas = novidades(self.vistos, s)
                if novas and avisos():
                    for n in novas[-3:]:
                        self.icone.avisa(*n)
                if aberta:
                    self.pedidos.put(s)
                    self._le_aba()
            except Exception as e:  # banco ocupado ou com defeito: avisa e tenta de novo
                self.icone.mostra((self.icone.visto or (0,))[0], CINZA, f"Fila da GPU: não consegui ler ({e})"[:127])
                self.pedidos.put(e)
            self.ja.wait(ABERTA if self.aberta else FECHADA)


# Janela

CLARO = dict(fundo="#f3f6fa", painel="#ffffff", texto="#16283e", suave="#5f6368", borda="#c3cfdb", cabecalho="#e2eaf3", ativo="#cfdcea",
             apagado="#eef2f7", texto_apagado="#8a97a5", escolhido="#cfe3f7", trilho="#dce5ee", botao="#183955", botao_ativo="#255478",
             botao_apagado="#56687b", verde="#087d68", verde_fundo="#d5ebe6", azul="#3979cb", azul_fundo="#dbe7f7", erro="#b3261e")
ESCURO = dict(fundo="#141b24", painel="#1c2530", texto="#e4ebf3", suave="#9aa8b7", borda="#34424f", cabecalho="#263342", ativo="#35475a",
              apagado="#1a222c", texto_apagado="#66758a", escolhido="#2c4a69", trilho="#2b3845", botao="#2b6596", botao_ativo="#387bb4",
              botao_apagado="#3a4a5b", verde="#3fc7a8", verde_fundo="#1d4a44", azul="#6aa9f0", azul_fundo="#223f60", erro="#ff8a80")
TEMAS = {"auto": "Igual ao Windows", "claro": "Claro", "escuro": "Escuro"}


def tema(novo=None):
    """auto, claro ou escuro. Com novo, muda antes; a escolha fica guardada na pasta estado."""
    arq = arquivo().with_name("tema")
    if novo:
        arq.parent.mkdir(parents=True, exist_ok=True)
        arq.write_text(novo, encoding="utf-8")
    try:
        lido = arq.read_text(encoding="utf-8").strip()
    except OSError:
        lido = ""
    return lido if lido in TEMAS else "auto"


def windows_escuro():
    """O Windows está com os aplicativos no modo escuro?"""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return not winreg.QueryValueEx(k, "AppsUseLightTheme")[0]
    except OSError:
        return False


class Janela:
    def __init__(self, icone, pedidos):
        import tkinter as tk
        from tkinter import font, messagebox, ttk
        self.pergunta = messagebox.askyesno
        self.icone, self.pedidos, self.saindo, self.erro = icone, pedidos, False, ""
        self.tk = tk.Tk()
        self.tk.withdraw()
        self.tk.title("Fila da GPU")
        self.px = self.tk.winfo_fpixels("1i") / 96  # escala da tela
        self.tk.geometry(f"{round(900 * self.px)}x{round(680 * self.px)}")
        self.tk.minsize(round(640 * self.px), round(460 * self.px))
        self.tk.protocol("WM_DELETE_WINDOW", self.fecha)
        self.tk.bind("<Escape>", lambda _: self.fecha())
        normal = font.nametofont("TkDefaultFont")
        grande = normal.copy()
        grande.configure(size=round(normal.cget("size") * 1.3), weight="bold")
        self.grande = grande
        self.estilo = estilo = ttk.Style(self.tk)
        estilo.theme_use("clam")
        estilo.configure(".", font=("Segoe UI", 10))
        estilo.configure("Treeview", borderwidth=0, rowheight=normal.metrics("linespace") + round(16 * self.px))
        estilo.configure("Treeview.Heading", padding=6, font=("Segoe UI", 9, "bold"))
        estilo.configure("Horizontal.TProgressbar", borderwidth=0)
        for nome in ("Acao.TButton", "Acao.TMenubutton"):
            estilo.configure(nome, padding=(round(10 * self.px), round(3 * self.px)))
        estilo.configure("TNotebook", borderwidth=0, tabmargins=0)
        estilo.configure("TNotebook.Tab", padding=(round(16 * self.px), round(6 * self.px)))
        estilo.map("TNotebook.Tab", padding=[("selected", (round(16 * self.px), round(6 * self.px)))], expand=[("selected", (0, 0, 0, 0))])
        self.tk.bind("<F5>", lambda _: self.consulta.ja.set())
        f = ttk.Frame(self.tk, padding=round(14 * self.px))
        f.pack(fill="both", expand=True)

        def rotulo(**k):
            r = ttk.Label(agora, justify="left", **k)
            r.pack(fill="x", pady=(0, round(6 * self.px)))
            return r
        self.alerta = ttk.Label(f, justify="left", style="Erro.TLabel")  # só ocupa espaço quando há o que avisar
        self.topo = ttk.Frame(f)
        self.topo.pack(fill="x", pady=(0, round(6 * self.px)))
        self.botao = ttk.Button(self.topo, padding=(round(12 * self.px), round(5 * self.px)), command=lambda: self._jogo(not self.icone.jogo))
        self.botao.pack(side="right", anchor="n", padx=(round(12 * self.px), 0))
        self.tema = tk.StringVar(self.tk, tema())
        self.menu_tema = tk.Menu(self.tk, tearoff=False)
        for valor, texto in TEMAS.items():
            self.menu_tema.add_radiobutton(label=texto, value=valor, variable=self.tema, command=lambda: self._pinta(tema(self.tema.get())))
        ttk.Menubutton(self.topo, text="Tema", style="Acao.TMenubutton", menu=self.menu_tema).pack(side="right", anchor="n", fill="y")
        self.nome = ttk.Label(self.topo, justify="left", font=grande)
        self.nome.pack(side="left", fill="x", expand=True)
        self.abas = ttk.Notebook(f)
        self.abas.pack(fill="both", expand=True)
        agora, historico, otimizar = (ttk.Frame(self.abas, padding=(0, round(10 * self.px), 0, 0)) for _ in range(3))
        for quadro, nome in ((agora, "Agora"), (historico, "Histórico"), (otimizar, "Otimizar")):
            self.abas.add(quadro, text=nome)
        self.abas.bind("<<NotebookTabChanged>>", self._mudou_aba)
        self.barra = ttk.Progressbar(agora, maximum=100)
        self.barra.pack(fill="x", pady=(0, round(6 * self.px)))
        self.rodando = rotulo()
        graficos = ttk.Frame(agora)
        graficos.pack(fill="x", pady=(round(4 * self.px), round(10 * self.px)))
        self.graficos = []
        for i, cor_linha in enumerate(("verde", "azul")):
            graficos.columnconfigure(i, weight=1, uniform="g")
            q = ttk.Frame(graficos)
            q.grid(row=0, column=i, sticky="ew", padx=(0, round(6 * self.px)) if i == 0 else (round(6 * self.px), 0))
            r = ttk.Label(q, font=("Segoe UI", 10, "bold"), style=cor_linha.capitalize() + ".TLabel")
            r.pack(fill="x", pady=(0, round(3 * self.px)))
            tela = tk.Canvas(q, height=round(72 * self.px), width=1, highlightthickness=1)
            tela.pack(fill="x")
            tela.bind("<Configure>", lambda _: self._desenha())
            self.graficos.append((r, tela, cor_linha))
        self.pontos = []
        self.externos = ttk.Frame(agora)
        rotulos = ("Modelo / processo", "PID", "VRAM", "GPU compartilhada", "RAM residente")
        self.tabela_gpu = ttk.Treeview(self.externos, columns=rotulos, show="headings", height=2, selectmode="none")
        for chave, largura in zip(rotulos, (310, 72, 94, 155, 137)):
            self.tabela_gpu.heading(chave, text=chave, anchor="w")
            self.tabela_gpu.column(chave, width=round(largura * self.px), stretch=chave == rotulos[0])
        rolagem = ttk.Scrollbar(self.externos, command=self.tabela_gpu.yview)
        self.tabela_gpu.configure(yscrollcommand=rolagem.set)
        rolagem.pack(side="right", fill="y")
        self.tabela_gpu.pack(fill="both", expand=True)
        self.titulo = rotulo(font=grande)
        acoes = ttk.Frame(agora)
        acoes.pack(side="bottom", fill="x", pady=(round(8 * self.px), 0))
        self.menu_nivel = nivel = tk.Menu(self.tk, tearoff=False)
        for n in NIVEIS:
            nivel.add_command(label=n.capitalize(), command=lambda n=n: self._ajusta("prioridade", n))
        self.acoes = [ttk.Button(acoes, text="Passar na frente", style="Acao.TButton", command=lambda: self._ajusta("frente")),
                      ttk.Menubutton(acoes, text="Prioridade", style="Acao.TMenubutton", menu=nivel),
                      ttk.Button(acoes, text="Tirar da fila", style="Acao.TButton", command=self._cancela)]
        for b in self.acoes:
            b.pack(side="left", padx=(0, round(6 * self.px)))
        self.feito = ttk.Label(acoes, style="Suave.TLabel")
        self.feito.pack(side="left", fill="x", expand=True, padx=(round(6 * self.px), 0))
        quadro = ttk.Frame(agora)
        quadro.pack(fill="both", expand=True)
        colunas = (("pos", "", 40), ("nome", "Trabalho", 380), ("prioridade", "Prioridade", 90), ("comeca", "Começa em", 120), ("termina", "Termina em", 120))
        self.lista = ttk.Treeview(quadro, columns=[c[0] for c in colunas], show="headings", height=4, selectmode="browse")
        self.lista.bind("<<TreeviewSelect>>", lambda _: self._acoes())
        for c, nome, larg in colunas:
            self.lista.heading(c, text=nome, anchor="w")
            self.lista.column(c, width=round(larg * self.px), stretch=c == "nome")
        rola = ttk.Scrollbar(quadro, command=self.lista.yview)
        self.lista.configure(yscrollcommand=rola.set)
        rola.pack(side="right", fill="y")
        self.lista.pack(side="left", fill="both", expand=True)
        self._monta_historico(historico, ttk)
        self._monta_otimizar(otimizar, tk, ttk)
        for r in (self.alerta, self.nome, self.rodando):
            r.bind("<Configure>", lambda e: e.widget.configure(wraplength=e.width))
        self.nome.configure(text="Lendo a fila…")
        self.consulta = Consulta(icone, pedidos)
        self.cores = None
        self._pinta()
        self._botao()
        self._acoes()

    def _pinta(self, _=None):
        """Aplica o tema escolhido; em auto, o do Windows agora. Não faz nada se já está com ele."""
        escolha = tema()
        self.tema.set(escolha)
        cores = ESCURO if escolha == "escuro" or escolha == "auto" and windows_escuro() else CLARO
        if cores is self.cores:
            return
        self.cores, c, e = cores, cores, self.estilo
        e.configure(".", background=c["fundo"], foreground=c["texto"], bordercolor=c["borda"], lightcolor=c["fundo"], darkcolor=c["fundo"],
                    troughcolor=c["trilho"], arrowcolor=c["texto"], focuscolor=c["azul"])
        e.configure("Treeview", background=c["painel"], fieldbackground=c["painel"], foreground=c["texto"])
        e.map("Treeview", background=[("selected", c["escolhido"])], foreground=[("selected", c["texto"])])
        e.configure("Treeview.Heading", background=c["cabecalho"], foreground=c["texto"])
        e.map("Treeview.Heading", background=[("active", c["ativo"])])
        e.configure("Horizontal.TProgressbar", background=c["verde"], lightcolor=c["verde"], darkcolor=c["verde"])
        e.configure("TScrollbar", background=c["cabecalho"])
        e.map("TScrollbar", background=[("disabled", c["fundo"]), ("active", c["ativo"])], arrowcolor=[("disabled", c["texto_apagado"])])
        e.configure("TButton", background=c["botao"], foreground="white")
        e.map("TButton", background=[("disabled", c["botao_apagado"]), ("active", c["botao_ativo"])], foreground=[("disabled", "white")])
        for nome in ("Acao.TButton", "Acao.TMenubutton"):
            e.configure(nome, background=c["cabecalho"], foreground=c["texto"])
            e.map(nome, background=[("disabled", c["apagado"]), ("active", c["ativo"])],
                  foreground=[("disabled", c["texto_apagado"])], arrowcolor=[("disabled", c["texto_apagado"])])
        e.configure("TNotebook.Tab", background=c["cabecalho"])
        e.map("TNotebook.Tab", background=[("selected", c["fundo"])], foreground=[("!selected", c["suave"])],
              lightcolor=[("selected", c["fundo"]), ("", c["cabecalho"])])
        for nome in ("verde", "azul", "erro", "suave"):
            e.configure(nome.capitalize() + ".TLabel", foreground=c[nome])
        self.tk.configure(background=c["fundo"])
        for m in (self.menu_nivel, self.menu_tema):
            m.configure(background=c["painel"], foreground=c["texto"], activebackground=c["escolhido"], activeforeground=c["texto"],
                        selectcolor=c["texto"])
        self.passados.tag_configure("ruim", foreground=c["erro"])
        self.dicas.configure(background=c["painel"], foreground=c["texto"], highlightthickness=0)
        self.dicas.tag_configure("topo", foreground=c["suave"])
        self.dicas.tag_configure("tente", foreground=c["verde"])
        for _, tela, _ in self.graficos:
            tela.configure(background=c["painel"], highlightbackground=c["borda"])
        self._desenha()
        self._barra_de_titulo()

    def _barra_de_titulo(self):
        self.tk.update_idletasks()
        escura = ctypes.c_int(self.cores is ESCURO)
        ctypes.WinDLL("dwmapi").DwmSetWindowAttribute(wintypes.HWND(int(self.tk.wm_frame(), 16)), 20, ctypes.byref(escura), 4)

    def _monta_historico(self, pai, ttk):
        colunas = (("Trabalho", 200), ("Resultado", 74), ("Terminou", 88), ("Esperou", 82), ("Previsto", 70), ("Levou", 78),
                   ("GB pedidos", 84), ("GB usados", 78), ("GPU média", 80))
        self.passados = ttk.Treeview(pai, columns=[c for c, _ in colunas], show="headings", selectmode="none")
        for c, larg in colunas:
            self.passados.heading(c, text=c, anchor="w")
            self.passados.column(c, width=round(larg * self.px), minwidth=round(50 * self.px), stretch=c == "Trabalho")
        rola = ttk.Scrollbar(pai, command=self.passados.yview)
        self.passados.configure(yscrollcommand=rola.set)
        rola.pack(side="right", fill="y")
        self.passados.pack(fill="both", expand=True)

    def _monta_otimizar(self, pai, tk, ttk):
        self.dicas = tk.Text(pai, wrap="word", relief="flat", font=("Segoe UI", 10), cursor="arrow",
                             padx=round(14 * self.px), pady=round(10 * self.px), state="disabled")
        self.dicas.tag_configure("topo", spacing3=round(6 * self.px))
        self.dicas.tag_configure("nome", font=("Segoe UI", 11, "bold"), spacing1=round(10 * self.px))
        self.dicas.tag_configure("tente", font=("Segoe UI", 10, "bold"))
        rola = ttk.Scrollbar(pai, command=self.dicas.yview)
        self.dicas.configure(yscrollcommand=rola.set)
        rola.pack(side="right", fill="y")
        self.dicas.pack(fill="both", expand=True)
        self.dito = None

    def _mudou_aba(self, _=None):
        if hasattr(self, "consulta"):
            self.consulta.aba = ("agora", "historico", "otimizar")[self.abas.index("current")]
            self.consulta.ja.set()

    def _mostra_historico(self, linhas):
        atuais = self.passados.get_children()
        sobra = [i for i in atuais if i not in linhas]
        if sobra:
            self.passados.delete(*sobra)
        for pos, (id_, valores) in enumerate(linhas.items()):
            if self.passados.exists(id_):
                self.passados.item(id_, values=valores)
                self.passados.move(id_, "", pos)
            else:
                self.passados.insert("", pos, iid=id_, values=valores, tags=("ruim",) if valores[1] in ("erro", "morto") else ())

    def _mostra_otimizar(self, topo, achados):
        if (topo, achados) == self.dito:  # não perde a rolagem à toa
            return
        self.dito, onde = (topo, achados), self.dicas.yview()[0]
        self.dicas.configure(state="normal")
        self.dicas.delete("1.0", "end")
        self.dicas.insert("end", topo + "\n", "topo")
        for a in achados:
            self.dicas.insert("end", a["trabalho"] + "\n", "nome", a["texto"][0].upper() + a["texto"][1:] + ".\n", "",
                              "→ " + a["sugestao"] + "\n", "tente")
        if not achados:
            self.dicas.insert("end", "Nada a otimizar por enquanto.", "nome")
        self.dicas.configure(state="disabled")
        self.dicas.yview_moveto(onde)

    def _desenha(self):
        if not self.cores:  # ainda montando a janela
            return
        agora = time.time()
        for i, (_, tela, cor_linha) in enumerate(self.graficos, 1):
            larg, alt = tela.winfo_width(), tela.winfo_height()
            tela.delete("all")
            for t in tracos([(p[0], p[i]) for p in self.pontos], agora, larg, alt - 4):
                t = [v + 2 if n % 2 else v for n, v in enumerate(t)]
                tela.create_polygon(t[0], alt, *t, t[-2], alt, fill=self.cores[cor_linha + "_fundo"], outline="")
                tela.create_line(*t, fill=self.cores[cor_linha], width=max(2, round(1.5 * self.px)))
            tela.create_line(0, alt // 2, larg, alt // 2, fill=self.cores["borda"], dash=(2, 4))
            tela.create_text(4, alt - 3, text="10 min atrás", anchor="sw", fill=self.cores["suave"], font=("Segoe UI", 8))

    def _escolhido(self):
        s = self.lista.selection()
        return int(s[0]) if s else None

    def _acoes(self):
        for b in self.acoes:
            b.configure(state="normal" if self._escolhido() else "disabled")

    def _cancela(self):
        id_ = self._escolhido()
        if id_ and self.pergunta("Fila da GPU", f"Tirar da fila o trabalho {self.lista.set(id_, 'nome')}?", parent=self.tk):
            self._ajusta("cancelar", id_=id_)

    def _ajusta(self, acao, nivel=None, id_=None):
        """Mexe na fila fora da janela: o banco pode estar ocupado."""
        id_ = id_ or self._escolhido()
        if not id_:
            return

        def muda():
            try:
                texto = ajusta(id_, acao, nivel)
            except Exception as e:
                texto = f"Não deu: {e}"
            self.pedidos.put(("feito", texto))
        threading.Thread(target=muda, daemon=True).start()

    def abre(self):
        self.consulta.aberta = True
        self.consulta.ja.set()
        self._pinta()
        self.tk.deiconify()
        self._barra_de_titulo()
        self.tk.lift()
        self.tk.focus_force()

    def fecha(self):
        self.consulta.aberta = False
        self.tk.withdraw()

    def _botao(self):
        texto, pode = botao_jogo(self.icone.jogo, self.icone.mudando)
        self.botao.configure(text=texto, state="normal" if pode else "disabled")

    def _jogo(self, ligar):
        """Liga ou desliga fora da janela: ligar pode levar 45 s, esperando quem está rodando soltar a memória."""
        if self.icone.mudando is not None:
            return
        self.icone.mudando = ligar
        self._botao()

        def muda():
            erro = None
            try:
                jogo.liga() if ligar else jogo.desliga()
            except Exception as e:
                erro = e
            self.pedidos.put(("mudou", erro))
        threading.Thread(target=muda).start()

    def _mudou(self, erro):
        ligar, self.icone.mudando = self.icone.mudando, None
        self.erro = f"Não consegui {'ligar' if ligar else 'desligar'} o modo jogo: {erro}" if erro else ""
        if erro:
            self.abre()  # o pedido pode ter vindo do menu, com a janela fechada
            self._avisa(self.erro)
        else:
            self.icone.jogo = ligar
            self.consulta.ja.set()
        self._botao()

    def _feito(self, texto):
        self.feito.configure(text=texto)
        self.consulta.ja.set()

    def _avisa(self, texto):
        self.alerta.configure(text=texto)
        if texto:
            self.alerta.pack(fill="x", before=self.topo, pady=(0, round(6 * self.px)))
        else:
            self.alerta.pack_forget()

    def mostra(self, s):
        if isinstance(s, Exception):
            self._avisa(f"Não consegui ler a fila, tentando de novo: {s}")
            return
        por = {}
        for assunto, linha in partes(s):
            por.setdefault(assunto, []).append(linha)

        def junta(*assuntos):
            return "\n".join(x for a in assuntos for x in por.get(a, []))
        r = s["rodando"]
        self._pinta()  # o Windows pode ter trocado de tema
        self._botao()
        self._avisa("\n".join(x for x in (self.erro, junta("jogo", "travado")) if x))
        self.nome.configure(text=r["nome"] if r else "Nada rodando")
        self.barra.configure(value=(andamento(r) or 0) if r else 0)
        self.rodando.configure(text=junta("rodando", "carona") if r else junta("carona"))
        p = s["placa"]
        uso, memoria = "GPU: leitura indisponível", "VRAM: leitura indisponível"
        if p and p["total_mb"]:
            uso = f"GPU trabalhando  {p['uso_pct']}%" + (f"  •  {p['temp']} °C" if p["temp"] else "") + (f"  •  {p['watts']:.0f} W" if p["watts"] else "")
            memoria = (f"VRAM ocupada  {100 * p['usada_mb'] / p['total_mb']:.0f}%  •  {p['usada_mb'] / 1024:.1f} de {p['total_mb'] / 1024:.0f} GB"
                       f"  •  sobra {(p['total_mb'] - p['usada_mb']) / 1024:.1f}")
        for (rotulo, *_), texto in zip(self.graficos, (uso, memoria)):
            rotulo.configure(text=texto)
        self.pontos = s.get("pontos", [])
        self._desenha()
        fora = s["fora_da_fila"]
        if fora:
            self.externos.pack(before=self.titulo, fill="x", pady=(0, 8))
        else:
            self.externos.pack_forget()
        self.tabela_gpu.configure(height=max(1, min(4, len(fora))))
        antigos = set(self.tabela_gpu.get_children())
        for pos, item in enumerate(fora):
            chave = str(item["pid"])
            valores = (item.get("modelo") or item["nome"], chave, gb(item["mb"]),
                       gb(item.get("compartilhada_mb")), gb(item.get("ram_mb")))
            if chave in antigos:
                antigos.remove(chave)
                self.tabela_gpu.item(chave, values=valores)
                self.tabela_gpu.move(chave, "", pos)
            else:
                self.tabela_gpu.insert("", pos, iid=chave, values=valores)
        if antigos:
            self.tabela_gpu.delete(*antigos)
        n = len(s["fila"])
        self.titulo.configure(text=f"Esperando: {n}" if n else "Ninguém esperando")
        novos = {str(t["id"]): linha for t, linha in zip(s["fila"], tabela(s))}  # pelo número: a escolha segue o trabalho, não a posição
        sairam = [i for i in self.lista.get_children() if i not in novos]
        if sairam:
            self.lista.delete(*sairam)
        for pos, (id_, linha) in enumerate(novos.items()):
            if self.lista.exists(id_):
                self.lista.item(id_, values=linha)
                self.lista.move(id_, "", pos)
            else:
                self.lista.insert("", pos, iid=id_, values=linha)
        self._acoes()
        if self.icone.hicon:
            for tamanho in (0, 1):  # WM_SETICON: título e barra de tarefas
                self.icone.u.SendMessageW(int(self.tk.wm_frame(), 16), 0x80, tamanho, self.icone.hicon)

    def _atende(self):
        while True:
            try:
                p = self.pedidos.get_nowait()
            except queue.Empty:
                break
            if isinstance(p, tuple):
                {"jogo": self._jogo, "mudou": self._mudou, "historico": self._mostra_historico, "otimizar": self._mostra_otimizar,
                 "feito": self._feito}[p[0]](*p[1:])
            elif p == "sair":
                self.saindo = True
            elif p == "abrir":
                self.abre()
            else:
                self.mostra(p)
        if self.saindo and self.icone.mudando is None:  # no meio de ligar o modo jogo, termina antes de sair
            self.icone.tira()
            self.tk.destroy()
            return
        self.tk.after(200, self._atende)

    def roda(self):
        self.consulta.start()
        self._atende()
        self.tk.mainloop()


def fica():
    """O processo do ícone. Volta só no Sair."""
    trava = unico()
    if not trava:
        return 0
    for dll, funcao, valor in (("shcore", "SetProcessDpiAwareness", 1), ("shell32", "SetCurrentProcessExplicitAppUserModelID", ctypes.c_wchar_p(NOME))):
        getattr(ctypes.WinDLL(dll), funcao)(valor)  # letra nítida em tela com escala; não agrupar com outros Pythons
    pedidos = queue.Queue()
    icone = Icone(pedidos)
    icone.start()
    icone.pronto.wait(10)
    Janela(icone, pedidos).roda()
    return 0


def com_windows(ligar):
    """Passa a abrir o ícone junto com o Windows, ou deixa de abrir."""
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, INICIO) as chave:
        if ligar:
            py = Path(sys.executable).with_name("pythonw.exe")  # o python.exe abriria uma janela preta
            winreg.SetValueEx(chave, NOME, 0, winreg.REG_SZ, f'"{py}" "{RAIZ / "gpu.py"}" bandeja')
            return "o ícone abre junto com o Windows"
        try:
            winreg.DeleteValue(chave, NOME)
        except FileNotFoundError:
            pass
        return "o ícone não abre junto com o Windows"


def abre():
    """`gpu icone`: põe o ícone na bandeja, ou abre a janela do que já está lá."""
    u = _u32()
    janela = u.FindWindowW(NOME, None)
    if janela:
        u.AllowSetForegroundWindow(0xFFFFFFFF)
        u.PostMessageW(janela, ABRIR, 0, 0)
        print("O ícone já estava na bandeja; abri a janela.")
        return 0
    p = em_segundo_plano("bandeja")
    fim = time.time() + 15
    while p and time.time() < fim:
        if u.FindWindowW(NOME, None):
            print("Ícone na bandeja. Um clique nele abre a fila; se não aparecer, está na setinha ^ ao lado do relógio.")
            return 0
        if p.poll() is not None:
            break
        time.sleep(0.1)
    print("O ícone não abriu. Para ver o erro: gpu bandeja")
    return 1
