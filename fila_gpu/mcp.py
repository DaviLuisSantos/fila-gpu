"""Servidor MCP (stdio) para o Claude ver e mexer na fila."""
import json
import sys

from . import __version__, jogo
from .comum import CONFIG
from .consulta import ajusta, status, texto
from .escalonador import NIVEIS

INSTRUCOES = """Fila única da placa de vídeo desta máquina, compartilhada por todas as sessões do Claude.
Antes de qualquer trabalho pesado na GPU (voz, vídeo, imagem, treino, Whisper na GPU, modelo local), veja gpu_status e diga ao usuário quem está rodando e quanto falta. Dois trabalhos juntos que não cabem na placa ficam muito mais lentos que um depois do outro.
Para rodar: gpu run --nome "..." --min <estimativa> [--prioridade baixa|normal|alta|urgente] [--frente] [--vram <MB>] -- <programa> <argumentos>, em segundo plano. Ele entra na fila, espera a vez e começa sozinho; não espere em laço e não peça autorização para usar a fila.
Diga --min e --vram perto do real: um trabalho curto que cabe na memória roda junto com um longo, sem esperar. O gpu_status mostra quanto os últimos usaram.
--frente: próximo da fila, sem interromper quem roda. urgente: também toma a vez no próximo intervalo de quem aceita ceder.
PARECE TRAVADO no gpu_status: avise o usuário. Se for desta sessão, veja o que houve, encerre o programa e rode de novo.
Só mude, fure ou cancele trabalho de outra sessão se o usuário pedir.
Modo jogo (gpu jogo / gpu volta, ou gpu_jogo): o usuário quer a placa livre para jogar. Ligue quando ele disser que vai jogar e desligue só quando ele disser que terminou. Ligado, os trabalhos continuam entrando na fila e começam sozinhos depois; avise e não contorne."""
if CONFIG.get("scripts_integrados"):
    INSTRUCOES += (f"\nJá entram na fila sozinhos, não os ponha dentro de gpu run: {', '.join(CONFIG['scripts_integrados'])}. "
                   "Para dar prioridade a eles, defina GPU_PRIORIDADE.")


def _ferramenta(nome, descricao, **campos):
    return dict(name=nome, description=descricao, inputSchema={"type": "object", "properties": campos, "required": list(campos)})


_ID = {"type": "integer", "description": "Número do trabalho em gpu_status"}
FERRAMENTAS = [
    _ferramenta("gpu_status", "O que roda na placa agora, quanto falta, a fila com previsão de início e fim, e quem usa a placa fora da fila."),
    _ferramenta("gpu_frente", "Põe um trabalho que espera como o próximo da fila, sem interromper o que está rodando.", id=_ID),
    _ferramenta("gpu_prioridade", "Muda a prioridade de um trabalho. Maior que a do que está rodando: toma a vez no próximo intervalo, se ele aceita ceder.",
                id=_ID, prioridade={"type": "string", "enum": list(NIVEIS)}),
    _ferramenta("gpu_jogo", "Modo jogo, só a pedido do usuário. ligar=true libera a placa: segura a fila e congela o que está rodando, sem perder nada. "
                "ligar=false devolve.", ligar={"type": "boolean"}),
    _ferramenta("gpu_cancelar", "Tira da fila um trabalho que ainda espera.", id=_ID),
]


def _chama(nome, a):
    if nome not in {f["name"] for f in FERRAMENTAS}:
        raise ValueError(f"ferramenta {nome} não existe")
    if nome == "gpu_status":
        return texto(status())
    if nome == "gpu_jogo":
        return jogo.liga() if a["ligar"] else jogo.desliga()
    return ajusta(int(a["id"]), nome[4:], a.get("prioridade"))


def _responde(m):
    metodo, p = m["method"], m.get("params") or {}
    if metodo == "initialize":
        return dict(protocolVersion=p.get("protocolVersion", "2025-06-18"), capabilities={"tools": {}},
                    serverInfo={"name": "fila-gpu", "version": __version__}, instructions=INSTRUCOES)
    if metodo == "ping":
        return {}
    if metodo == "tools/list":
        return {"tools": FERRAMENTAS}
    if metodo == "tools/call":
        try:
            return {"content": [{"type": "text", "text": _chama(p["name"], p.get("arguments") or {})}]}
        except (KeyError, ValueError, TypeError) as e:
            return {"content": [{"type": "text", "text": f"Não deu: {e}"}], "isError": True}
    return None


def serve():
    sys.stdin.reconfigure(encoding="utf-8")
    for linha in sys.stdin:
        if not linha.strip():
            continue
        m = json.loads(linha)
        if "id" not in m or "method" not in m:
            continue  # notificação
        r = dict(jsonrpc="2.0", id=m["id"])
        try:
            res = _responde(m)
            r.update({"result": res} if res is not None else {"error": {"code": -32601, "message": f"método {m['method']} não existe"}})
        except Exception as e:
            r["error"] = {"code": -32603, "message": f"{type(e).__name__}: {e}"}
        print(json.dumps(r, ensure_ascii=False), flush=True)
