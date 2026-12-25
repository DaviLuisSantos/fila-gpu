"""Cria o atalho `gpu` e liga a fila no Claude Code: hook, regra no CLAUDE.md e servidor MCP.

Pode rodar de novo à vontade: só acrescenta o que falta e nunca mexe no que não é da fila."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from .comum import RAIZ, SEM_JANELA

PASTA = str(Path.home() / ".local" / "bin")
INICIO, FIM = "<!-- fila-gpu -->", "<!-- /fila-gpu -->"
REGRA = f"""{INICIO}
## GPU
- Tudo que usa a placa de vídeo (gerar voz, vídeo ou imagem, rodar modelo local, Whisper na GPU, treino) passa pela fila, sem eu pedir: `gpu run --nome "<o que é>" --min <minutos> --vram <MB> -- <programa> <argumentos>`, em segundo plano. Entrar na fila não precisa da minha autorização.
- Se for esperar, me dizer quem está na frente e quanto falta (`gpu status`). "Urgente" ou "passa na frente": `--frente` ou `--prioridade urgente`; em trabalho já na fila, `gpu frente <id>` ou `gpu prioridade <id> urgente`.
- Se eu disser que vou jogar ou que quero a placa livre: `gpu jogo`. Quando eu disser que terminei: `gpu volta`. Nunca desligar o modo jogo por conta própria.
- Servidor de modelo (llama-server, ComfyUI) segura a vez enquanto estiver aberto: fechar o que a própria sessão abriu assim que terminar.
- Script novo em Python que gera várias partes: `from fila_gpu import vez`, para poder dar a vez no meio (modelo em `{RAIZ / "README.md"}`).
{FIM}
"""


def _claude(arquivo):
    pasta = os.environ.get("CLAUDE_CONFIG_DIR")
    if arquivo == ".claude.json":
        return Path(pasta or Path.home()) / arquivo
    return Path(pasta or Path.home() / ".claude") / arquivo


def _json(arq):
    if not arq.exists():
        return {}
    try:
        return json.loads(arq.read_text(encoding="utf-8-sig"))
    except ValueError as e:
        raise ValueError(f"{arq} não é um JSON válido ({e}); conserte e rode de novo") from None


def _grava(arq, texto):
    """Troca o arquivo de uma vez, guardando a primeira versão ao lado."""
    arq.parent.mkdir(parents=True, exist_ok=True)
    copia = arq.with_name(arq.name + ".antes-da-fila-gpu")
    if arq.exists() and not copia.exists():
        shutil.copy2(arq, copia)
    novo = arq.with_name(arq.name + ".novo")
    novo.write_text(texto, encoding="utf-8", newline="")
    os.replace(novo, arq)


def _atalhos(pasta):
    py, gpu = sys.executable, str(RAIZ / "gpu.py")
    return {Path(pasta) / "gpu.cmd": f'@"{py}" "{gpu}" %*\r\n',
            Path(pasta) / "gpu": f'#!/bin/sh\nexec "{Path(py).as_posix()}" "{Path(gpu).as_posix()}" "$@"\n'}  # Git Bash


def _nosso(arq):
    t = arq.read_text(encoding="utf-8", errors="replace")
    return "gpu.py" in t or "fila_gpu" in t


def _da_trava(entrada):
    t = json.dumps(entrada)
    return "trava" in t and ("gpu.py" in t or "fila-gpu" in t)


def _hook(ligar):
    arq = _claude("settings.json")
    d = _json(arq)
    antes = json.dumps(d)
    lista = [e for e in d.get("hooks", {}).get("PreToolUse", []) if not _da_trava(e)]
    if ligar:
        lista.append({"matcher": "Bash|PowerShell", "hooks": [
            {"type": "command", "command": Path(sys.executable).as_posix(), "args": [(RAIZ / "gpu.py").as_posix(), "trava"], "timeout": 10}]})
    if lista or "PreToolUse" in d.get("hooks", {}):
        d.setdefault("hooks", {})["PreToolUse"] = lista
    if json.dumps(d) != antes:
        _grava(arq, json.dumps(d, indent=2, ensure_ascii=False) + "\n")
    return f"hook {'ligado' if ligar else 'desligado'} em {arq}"


def _regra(ligar):
    arq = _claude("CLAUDE.md")
    t = arq.read_bytes().decode("utf-8") if arq.exists() else ""
    nl = "\r\n" if "\r\n" in t else "\n"
    a, b = t.find(INICIO), t.find(FIM)
    if a >= 0 and b > a:
        fora = t[:a] + t[b + len(FIM):].lstrip("\r\n")
    else:
        fora = t
        if ligar and "gpu run --nome" in t:
            return f"{arq} já tem uma regra sua sobre a fila; não mexi"
    novo = (fora.rstrip() + nl * 2 if fora.strip() else "") + REGRA.replace("\n", nl) if ligar else fora
    if novo != t:
        _grava(arq, novo)
    return f"regra {'escrita em' if ligar else 'tirada de'} {arq}"


def _mcp(ligar, pasta):
    tem = "fila-gpu" in _json(_claude(".claude.json")).get("mcpServers", {})
    if tem == ligar:
        return f"servidor MCP {'já ligado' if ligar else 'já desligado'}"
    claude = shutil.which("claude")
    args = ["mcp", "add", "-s", "user", "fila-gpu", "--", str(Path(pasta) / "gpu.cmd"), "mcp"] if ligar else ["mcp", "remove", "-s", "user", "fila-gpu"]
    if claude:
        r = subprocess.run([claude, *args], capture_output=True, text=True, encoding="utf-8", errors="replace", creationflags=SEM_JANELA)
        if r.returncode == 0:
            return f"servidor MCP {'ligado' if ligar else 'desligado'}"
    return "servidor MCP: rode você mesmo: claude " + " ".join(args)


def instala(pasta=PASTA, claude=True):
    atalhos = _atalhos(pasta)
    for arq in atalhos:
        if arq.exists() and not _nosso(arq):
            raise ValueError(f"{arq} já existe e não é desta fila; escolha outra pasta com --pasta")
    for arq, t in atalhos.items():
        arq.parent.mkdir(parents=True, exist_ok=True)
        arq.write_text(t, encoding="utf-8", newline="")
    feito = [f"atalho gpu em {pasta}"]
    if os.path.normcase(os.path.normpath(pasta)) not in {os.path.normcase(os.path.normpath(p)) for p in os.environ.get("PATH", "").split(os.pathsep) if p}:
        feito.append(f"ATENÇÃO: {pasta} não está no PATH; acrescente e abra outro terminal")
    if claude:
        feito += [_hook(True), _regra(True), _mcp(True, pasta), "Sessões do Claude já abertas só leem a regra e o MCP depois de reabertas."]
    return feito


def desinstala(pasta=PASTA, claude=True):
    from . import icone
    feito = [icone.com_windows(False)]
    feito += [_hook(False), _regra(False), _mcp(False, pasta)] if claude else []  # antes do atalho: o hook não pode apontar para o nada
    for arq in _atalhos(pasta):
        if arq.exists() and _nosso(arq):
            arq.unlink()
    return feito + [f"atalho gpu tirado de {pasta}", f"O histórico da fila continua em {RAIZ / 'estado'}."]
