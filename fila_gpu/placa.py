"""Windows e placa de vídeo: processos, memória por processo, congelar e soltar."""
import ctypes
import json
import os
from pathlib import Path
import re
import subprocess
from ctypes import wintypes

from .comum import CONFIG, SEM_JANELA

# programas que carregam modelo; o resto (jogo, navegador, Windows) nunca é congelado
DE_MODELO = re.compile(r"^(python[\d.]*w?|llama-.*|ollama.*|koboldcpp.*)\.exe$", re.I)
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


class _Item(ctypes.Structure):
    _fields_ = [("nome", wintypes.LPWSTR), ("status", wintypes.DWORD), ("hora", wintypes.FILETIME), ("valor", ctypes.c_longlong),
                ("segundo", ctypes.c_longlong), ("multiplo", wintypes.DWORD)]


def _contador(caminho):
    """{pid: soma} de um contador de desempenho do Windows com instâncias por processo."""
    pdh = ctypes.WinDLL("pdh")
    consulta, contador = ctypes.c_void_p(), ctypes.c_void_p()
    if pdh.PdhOpenQueryW(None, None, ctypes.byref(consulta)):
        return {}
    try:
        if pdh.PdhAddEnglishCounterW(consulta, caminho, None, ctypes.byref(contador)) or pdh.PdhCollectQueryData(consulta):
            return {}
        tam, n = wintypes.DWORD(0), wintypes.DWORD(0)
        pdh.PdhGetRawCounterArrayW(contador, ctypes.byref(tam), ctypes.byref(n), None)
        if not tam.value:
            return {}
        buf = ctypes.create_string_buffer(tam.value)
        if pdh.PdhGetRawCounterArrayW(contador, ctypes.byref(tam), ctypes.byref(n), buf):
            return {}
        saida = {}
        for item in (_Item * n.value).from_buffer(buf):
            if item.status in (0, 1) and item.nome.startswith("pid_"):
                pid = int(item.nome.split("_")[1])
                saida[pid] = saida.get(pid, 0) + item.valor
        return saida
    finally:
        pdh.PdhCloseQuery(consulta)


def vram_por_processo():
    """{pid: MB dedicados}. O nvidia-smi não informa isso no Windows."""
    return {p: v / 2 ** 20 for p, v in _contador(r"\GPU Process Memory(*)\Dedicated Usage").items()}


def _cpu_e_disco(pid):
    """Segundos de processador e bytes lidos e gravados desde que o processo nasceu."""
    k = _k32()
    k.GetProcessIoCounters.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
    h = k.OpenProcess(0x1000, False, pid)
    if not h:
        return 0, 0
    t, io = [wintypes.FILETIME() for _ in range(4)], (ctypes.c_ulonglong * 6)()
    k.GetProcessTimes(h, *map(ctypes.byref, t))
    k.GetProcessIoCounters(h, io)
    k.CloseHandle(h)
    return sum(x.dwHighDateTime << 32 | x.dwLowDateTime for x in t[2:]) / 1e7, sum(io[3:])


def esforco(raiz):
    """Quanto o trabalho já gastou, em segundos: processador, placa e disco (10 MB valem 1 s) dele e dos descendentes.

    Soma a placa de todo programa de modelo: um trabalho pode só mandar pedidos a um servidor, que é quem calcula."""
    dentro, uso = familia(raiz), _contador(r"\GPU Engine(*)\Running Time")
    fora = set() if os.environ.get("FILA_GPU_FORA") == "nenhum" else {p for p, (_, nome) in processos().items() if DE_MODELO.match(nome)}
    partes = [_cpu_e_disco(p) for p in dentro]
    return sum(c + io / 1e7 for c, io in partes) + sum(uso.get(p, 0) for p in dentro | fora) / 1e7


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


class _Memoria(ctypes.Structure):  # nvmlMemory_v2_t
    _fields_ = [("versao", ctypes.c_uint)] + [(c, ctypes.c_ulonglong) for c in ("total", "reservada", "livre", "usada")]


_nvml = None  # (biblioteca, placa) depois da primeira leitura


def sensores():
    """dict(usada_mb, total_mb, uso_pct, temp, watts) direto da biblioteca da NVIDIA, sem abrir o nvidia-smi, ou None."""
    global _nvml
    if os.environ.get("FILA_GPU_PLACA"):
        usada, total, uso = placa()
        return dict(usada_mb=usada, total_mb=total, uso_pct=uso, temp=None, watts=None)
    try:
        if not _nvml:
            n, h = ctypes.WinDLL("nvml"), ctypes.c_void_p()
            if n.nvmlInit_v2() or n.nvmlDeviceGetHandleByIndex_v2(0, ctypes.byref(h)):
                return None
            _nvml = n, h
        n, h = _nvml
        m, uso, temp, mw = _Memoria(), (ctypes.c_uint * 2)(), ctypes.c_uint(), ctypes.c_uint()
        m.versao = ctypes.sizeof(m) | 2 << 24
        if n.nvmlDeviceGetMemoryInfo_v2(h, ctypes.byref(m)) or n.nvmlDeviceGetUtilizationRates(h, uso):
            _nvml = None  # driver reiniciado: abre de novo na próxima
            return None
        return dict(usada_mb=round(m.usada / 2**20), total_mb=round(m.total / 2**20), uso_pct=uso[0],
                    temp=None if n.nvmlDeviceGetTemperature(h, 0, ctypes.byref(temp)) else temp.value,
                    watts=None if n.nvmlDeviceGetPowerUsage(h, ctypes.byref(mw)) else mw.value / 1000)
    except (OSError, AttributeError):  # sem driver, ou um antigo demais
        return None


def tempo_do_sistema():
    """(tempo ocioso, tempo total) somados de todos os núcleos, desde que o Windows ligou."""
    t = [wintypes.FILETIME() for _ in range(3)]
    ctypes.WinDLL("kernel32").GetSystemTimes(*map(ctypes.byref, t))
    ocioso, nucleo, usuario = (x.dwHighDateTime << 32 | x.dwLowDateTime for x in t)
    return ocioso, nucleo + usuario  # o do núcleo já inclui o ocioso


def ram_usada():
    """MB de RAM em uso no computador."""
    m = (ctypes.c_ulonglong * 8)()  # MEMORYSTATUSEX: tamanho e % no primeiro, depois total e livre
    m[0] = ctypes.sizeof(m)
    ctypes.WinDLL("kernel32").GlobalMemoryStatusEx(m)
    return (m[1] - m[2]) / 2**20


def compartilhada_por_processo():
    """{pid: MB de RAM usados como memória da placa}."""
    return {p: v / 2**20 for p, v in _contador(r"\GPU Process Memory(*)\Shared Usage").items()}


def _dados_pid(pid, modelo):
    """RAM residente e argumento do modelo. Nunca devolve a linha de comando inteira."""
    k = _k32()
    h = k.OpenProcess(0x1010, False, pid)
    if not h:
        return None, ""
    try:
        dados = (ctypes.c_size_t * 12)()
        ler = ctypes.WinDLL("psapi").GetProcessMemoryInfo
        ler.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD]
        ram = None
        if ler(h, dados, ctypes.sizeof(dados)):
            ram = dados[1 + ctypes.sizeof(ctypes.c_size_t) // 8] / 2**20
        if not modelo:
            return ram, ""
        consulta = ctypes.WinDLL("ntdll").NtQueryInformationProcess
        consulta.argtypes = [wintypes.HANDLE, wintypes.ULONG, ctypes.c_void_p, wintypes.ULONG, ctypes.c_void_p]
        buf = ctypes.create_string_buffer(132000)
        if consulta(h, 60, buf, len(buf), None):
            return ram, ""
        comando = ctypes.wstring_at(ctypes.addressof(buf) + 2 * ctypes.sizeof(ctypes.c_void_p),
                                     wintypes.USHORT.from_buffer(buf).value // 2)
        return ram, nome_modelo(comando)
    finally:
        k.CloseHandle(h)


def nome_modelo(comando):
    for opcao in ("--alias", "-m|--model"):
        achou = re.search(r'(?:^|\s)(?:' + opcao + r')(?:=|\s+)(?:"([^"]+)"|(\S+))', comando)
        if achou:
            arquivo = Path(achou[1] or achou[2])
            nome = arquivo.name
            if not nome.startswith("sha256-"):
                return nome
            if arquivo.parent.name == "blobs" and arquivo.is_absolute() and arquivo.drive.endswith(":"):
                return _nome_ollama(arquivo)
    return ""


def _nome_ollama(arquivo):
    digest = arquivo.name.replace("sha256-", "sha256:", 1)
    pasta = arquivo.parent.parent / "manifests"
    nomes = []
    for manifesto in pasta.glob("*/*/*/*"):
        try:
            dados = json.loads(manifesto.read_text(encoding="utf-8"))
            if any(camada.get("digest") == digest for camada in dados["layers"]):
                nomes.append(f"{manifesto.parent.name}:{manifesto.name}")
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return "Ollama · " + " / ".join(nomes) if nomes else "Ollama"


def detalha_fora(fora):
    if not fora:
        return
    compartilhada = compartilhada_por_processo()
    for item in fora:
        pid = item["pid"]
        ram, modelo = _dados_pid(pid, DE_MODELO.match(item["nome"].split(" (")[0]))
        item.update(modelo=modelo, ram_mb=ram,
                    compartilhada_mb=compartilhada.get(pid))
