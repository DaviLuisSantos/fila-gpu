"""Windows e placa de vídeo: processos, memória por processo, congelar e soltar."""
import ctypes
import os
import subprocess
from ctypes import wintypes

from .comum import CONFIG, SEM_JANELA

# pasta no caminho do executável que vira apelido no status: "python.exe (ComfyUI)"
APELIDOS = ("VoiceStudio", "WanGP", "ComfyUI", *CONFIG.get("apelidos", []))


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


def processos():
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


def familia(raiz):
    """O processo e os descendentes. Filho mais velho que o pai é PID reaproveitado e não conta."""
    procs, dentro, novos = processos(), {raiz}, {raiz}
    while novos:
        novos = {p for p, (pai, _) in procs.items() if pai in novos and p not in dentro and (criado(p) or 0) >= (criado(pai) or 0)}
        dentro |= novos
    return dentro


def suspende(pid, sim=True):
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


def vram_por_processo():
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


def vram_da_familia(raiz):
    """MB na placa do processo e dos descendentes."""
    uso = vram_por_processo()
    return sum(uso.get(p, 0) for p in familia(raiz))


def de_fora(raizes=(), minimo=1000):
    """[(nome, pid, MB)] de quem usa a placa sem ser trabalho da fila. O dwm (janelas do Windows) não conta."""
    try:
        procs, dentro = processos(), set().union(*map(familia, raizes))
        saida = []
        for pid, mb in vram_por_processo().items():
            if mb >= minimo and pid in procs and pid not in dentro and procs[pid][1].lower() != "dwm.exe":
                caminho = _caminho(pid)
                marca = next((m for m in APELIDOS if m in caminho), "")
                saida.append((procs[pid][1] + (f" ({marca})" if marca else ""), pid, round(mb)))
        return sorted(saida, key=lambda x: -x[2])
    except Exception:
        return []


def placa():
    """(MB usados, MB totais, % de uso) ou None."""
    if os.environ.get("FILA_GPU_PLACA"):  # placa de mentira dos testes
        return tuple(map(int, os.environ["FILA_GPU_PLACA"].split(",")))
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=memory.used,memory.total,utilization.gpu", "--format=csv,noheader,nounits"],
                           capture_output=True, text=True, timeout=20, creationflags=SEM_JANELA)
        return tuple(int(x) for x in r.stdout.splitlines()[0].split(","))
    except Exception:
        return None
