"""Integração opcional com o Voice Studio: solta o modelo parado dele quando a placa é de outro.

Ligada por "voicestudio" no config.json. Fechado ou sem resposta, não segura a fila."""
import json
import os
import urllib.request

from .comum import CONFIG

URL = None if os.environ.get("FILA_GPU_VOICESTUDIO") == "nenhum" else CONFIG.get("voicestudio")


def pede(metodo, caminho):
    if not URL:
        return None
    try:
        with urllib.request.urlopen(urllib.request.Request(URL + caminho, method=metodo), timeout=15) as r:
            return json.load(r)
    except Exception:
        return None


def gerando():
    d = pede("GET", "/system/api-activity") or {}
    return any(p.get("status") == "running" and p.get("path") == "/generate" for p in d.get("requests", []))


def descarrega():
    """Solta o modelo parado; em uso, o Voice Studio recusa sozinho. Ele recarrega no próximo pedido."""
    pede("POST", "/system/flush-memory?unload_model=true")
