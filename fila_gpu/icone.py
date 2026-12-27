"""Ícone na bandeja do Windows: o número é quantos esperam, e um clique abrem a fila numa janela.

Três linhas de execução: a janela (tkinter), o ícone (que recebe os cliques) e a consulta. Lê a fila e liga ou desliga o modo
jogo; não entra na fila."""
import ctypes
import queue
import sys
import threading
import time
import winreg
from ctypes import wintypes
from pathlib import Path

from . import jogo
from .comum import RAIZ, duracao, em_segundo_plano
from .placa import detalha_fora
from .consulta import partes, status

NOME = "fila-gpu-icone"  # classe da janela invisível e nome da trava de "um ícone só"
INICIO = r"Software\Microsoft\Windows\CurrentVersion\Run"  # o que o Windows abre quando você entra, só para este usuário
FECHADA, ABERTA = 10, 3  # segundos entre consultas; com a janela fechada nem a placa é consultada
VERDE, CINZA, LARANJA, VERMELHO = (22, 128, 60), (95, 99, 104), (194, 94, 0), (200, 30, 30)
DIGITOS = ("75557", "26227", "71747", "71717", "55711", "74717", "74757", "71111", "75757", "75717")  # 3x5, cada algarismo é uma linha, em binário


# O que mostrar: funções puras sobre o status()

def gb(mb):
    return "—" if mb is None else f"{mb / 1024:.2f} GB"


def resumo(s):
    """O texto ao passar o mouse; o Windows corta em 127 caracteres."""
    r, n = s["rodando"], len(s["fila"])
    linhas = ["Fila da GPU: " + (f"{n} esperando" if n else "ninguém esperando")]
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

    def _menu(self):
        m, onde = self.u.CreatePopupMenu(), wintypes.POINT()
        self.u.AppendMenuW(m, 0, 1, "Abrir")
        texto, pode = botao_jogo(self.jogo, self.mudando)
        ligar = not self.jogo  # o que o texto promete, mesmo que a fila mude com o menu aberto
        self.u.AppendMenuW(m, 0 if pode else 1, 3, texto)  # 1: cinza
        self.u.AppendMenuW(m, 0, 2, "Sair")
        self.u.SetMenuDefaultItem(m, 1, 0)
        self.u.GetCursorPos(ctypes.byref(onde))
        self.u.SetForegroundWindow(self.a.janela)  # sem isto o menu não fecha ao clicar fora
        escolha = self.u.TrackPopupMenu(m, 0x0102, onde.x, onde.y, 0, self.a.janela, None)  # devolve a escolha; botão direito vale
        self.u.DestroyMenu(m)
        if escolha:
            self.pedidos.put({1: "abrir", 2: "sair", 3: ("jogo", ligar)}[escolha])

    def _recebe(self, janela, msg, w, l):
        if msg == ABRIR or msg == CLIQUE and l == 0x0202:  # WM_LBUTTONUP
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

    def run(self):
        while True:
            self.ja.clear()
            aberta = self.aberta
            try:
                s = status(ver_placa=aberta)
                if aberta:
                    detalha_fora(s["fora_da_fila"])
                self.icone.jogo = bool(s["jogo"])
                self.icone.mostra(len(s["fila"]), cor(s), resumo(s))
                if aberta:
                    self.pedidos.put(s)
            except Exception as e:  # banco ocupado ou com defeito: avisa e tenta de novo
                self.icone.mostra((self.icone.visto or (0,))[0], CINZA, f"Fila da GPU: não consegui ler ({e})"[:127])
                self.pedidos.put(e)
            self.ja.wait(ABERTA if self.aberta else FECHADA)


# Janela

class Janela:
    def __init__(self, icone, pedidos):
        import tkinter as tk
        from tkinter import font, ttk
        self.icone, self.pedidos, self.saindo, self.erro = icone, pedidos, False, ""
        self.tk = tk.Tk()
        self.tk.withdraw()
        self.tk.title("Fila da GPU")
        self.px = self.tk.winfo_fpixels("1i") / 96  # escala da tela
        self.tk.geometry(f"{round(820 * self.px)}x{round(640 * self.px)}")
        self.tk.minsize(round(560 * self.px), round(380 * self.px))
        self.tk.protocol("WM_DELETE_WINDOW", self.fecha)
        self.tk.bind("<Escape>", lambda _: self.fecha())
        normal = font.nametofont("TkDefaultFont")
        grande = normal.copy()
        grande.configure(size=round(normal.cget("size") * 1.3), weight="bold")
        self.grande = grande
        estilo = ttk.Style(self.tk)
        estilo.theme_use("clam")
        estilo.configure(".", background="#f3f6fa", foreground="#16283e", font=("Segoe UI", 10))
        estilo.configure("Treeview", background="white", fieldbackground="white", borderwidth=0,
                         rowheight=normal.metrics("linespace") + round(16 * self.px))
        estilo.configure("Treeview.Heading", background="#e2eaf3", padding=6, font=("Segoe UI", 9, "bold"))
        estilo.configure("Horizontal.TProgressbar", background="#087d68", troughcolor="#dce5ee", borderwidth=0)
        estilo.configure("TButton", background="#183955", foreground="white")
        estilo.map("TButton", background=[("disabled", "#56687b"), ("active", "#255478")])
        self.tk.bind("<F5>", lambda _: self.consulta.ja.set())
        f = ttk.Frame(self.tk, padding=round(14 * self.px))
        f.pack(fill="both", expand=True)

        def rotulo(**k):
            r = ttk.Label(f, justify="left", **k)
            r.pack(fill="x", pady=(0, round(6 * self.px)))
            return r
        self.alerta = ttk.Label(f, justify="left", foreground="#b3261e")  # só ocupa espaço quando há o que avisar
        self.topo = ttk.Frame(f)
        self.topo.pack(fill="x", pady=(0, round(6 * self.px)))
        self.botao = ttk.Button(self.topo, padding=(round(12 * self.px), round(5 * self.px)), command=lambda: self._jogo(not self.icone.jogo))
        self.botao.pack(side="right", anchor="n", padx=(round(12 * self.px), 0))
        self.nome = ttk.Label(self.topo, justify="left", font=grande)
        self.nome.pack(side="left", fill="x", expand=True)
        self.barra = ttk.Progressbar(f, maximum=100)
        self.barra.pack(fill="x", pady=(0, round(6 * self.px)))
        self.rodando = rotulo()
        self.placa = rotulo(font=("Segoe UI", 10, "bold"), foreground="#245479")
        estilo.configure("VRAM.Horizontal.TProgressbar", background="#3979cb")
        self.memoria = ttk.Progressbar(f, style="VRAM.Horizontal.TProgressbar")
        self.memoria.pack(fill="x", pady=(0, 8))
        self.externos = ttk.Frame(f)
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
        self.rodape = ttk.Label(f, justify="left", foreground="#5f6368")
        self.rodape.pack(side="bottom", fill="x", pady=(round(8 * self.px), 0))
        quadro = ttk.Frame(f)
        quadro.pack(fill="both", expand=True)
        colunas = (("pos", "", 40), ("nome", "Trabalho", 380), ("prioridade", "Prioridade", 90), ("comeca", "Começa em", 120), ("termina", "Termina em", 120))
        self.lista = ttk.Treeview(quadro, columns=[c[0] for c in colunas], show="headings", height=4, selectmode="none")
        for c, nome, larg in colunas:
            self.lista.heading(c, text=nome, anchor="w")
            self.lista.column(c, width=round(larg * self.px), stretch=c == "nome")
        rola = ttk.Scrollbar(quadro, command=self.lista.yview)
        self.lista.configure(yscrollcommand=rola.set)
        rola.pack(side="right", fill="y")
        self.lista.pack(side="left", fill="both", expand=True)
        for r in (self.alerta, self.nome, self.rodando, self.placa, self.rodape):
            r.bind("<Configure>", lambda e: e.widget.configure(wraplength=e.width))
        self.nome.configure(text="Lendo a fila…")
        self.consulta = Consulta(icone, pedidos)
        self._botao()

    def abre(self):
        self.consulta.aberta = True
        self.consulta.ja.set()
        self.tk.deiconify()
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
        self._botao()
        self._avisa("\n".join(x for x in (self.erro, junta("jogo", "travado")) if x))
        self.nome.configure(text=r["nome"] if r else "Nada rodando")
        self.barra.configure(value=(andamento(r) or 0) if r else 0)
        self.rodando.configure(text=junta("rodando", "carona") if r else junta("carona"))
        p = s["placa"]
        memoria = "Leitura da GPU indisponível"
        if p and p["total_mb"]:
            livre = p["total_mb"] - p["usada_mb"]
            memoria = f"GPU  {p['uso_pct']}%     •     VRAM  {p['usada_mb']/1024:.1f} / {p['total_mb']/1024:.1f} GB     •     {livre/1024:.1f} GB livres"
            self.memoria.configure(value=100 * p["usada_mb"] / p["total_mb"])
        else:
            self.memoria.configure(value=0)
        self.placa.configure(text=memoria)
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
        itens = self.lista.get_children()
        for i, linha in enumerate(tabela(s)):
            if i < len(itens):
                self.lista.item(itens[i], values=linha)
            else:
                self.lista.insert("", "end", values=linha)
        if len(itens) > n:
            self.lista.delete(*itens[n:])
        self.rodape.configure(text=junta("antes"))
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
                self._jogo(p[1]) if p[0] == "jogo" else self._mudou(p[1])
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
