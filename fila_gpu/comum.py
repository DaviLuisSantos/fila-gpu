"""Configuração e o que todos os módulos usam."""
import json
import os
import sys
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
VAR = "FILA_GPU_VEZ"  # herdada pelos processos filhos: quem já está dentro da vez não entra na fila de novo
SEM_JANELA = 0x08000000  # subprocess.CREATE_NO_WINDOW, sem importar o subprocess na trava


def _config():
    try:
        return json.loads(Path(os.environ.get("FILA_GPU_CONFIG") or RAIZ / "config.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except ValueError as e:  # não derruba a fila de todo mundo por uma vírgula
        print(f"[fila da GPU] config.json ignorado: {e}", file=sys.stderr)
        return {}


CONFIG = _config()  # opcional; as chaves estão em config.exemplo.json


class Cancelado(RuntimeError):
    """O trabalho foi tirado da fila enquanto esperava."""


def duracao(s):
    if s is None:
        return "tempo desconhecido"
    if s < 60:
        return f"{round(s)} s"
    m = round(s / 60)
    return f"{m} min" if m < 60 else f"{m // 60} h {m % 60:02d} min"


def em_segundo_plano(acao):
    """Roda `gpu <acao>` sem janela e sem depender de quem chamou."""
    import subprocess  # só aqui: a trava importa este módulo a cada comando
    solto = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True, cwd=RAIZ)
    for saindo in (0x01000000, 0):  # fora do grupo de quem chamou, se der: fechar o terminal não derruba o processo
        try:
            return subprocess.Popen([sys.executable, str(RAIZ / "gpu.py"), acao], creationflags=SEM_JANELA | saindo, **solto)
        except OSError:
            pass


def diz(texto):
    print(f"[fila da GPU] {texto}", file=sys.stderr, flush=True)
