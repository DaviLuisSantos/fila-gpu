"""Linha de comando."""
import argparse
import json
import os
import sys

from . import instalar, jogo, telemetria
from .comum import Cancelado, diz
from .consulta import ajusta, status, texto
from .escalonador import NIVEIS
from .turno import roda


def _opcoes():
    ap = argparse.ArgumentParser(prog="gpu", description="Fila da placa de vídeo.")
    sub = ap.add_subparsers(dest="acao", required=True, metavar="ação")
    a = sub.add_parser("status", help="o que roda, quanto falta e quem espera")
    a.add_argument("--json", action="store_true")
    a = sub.add_parser("relatorio", help="o que dá para otimizar, pelo que os trabalhos já feitos mediram")
    a.add_argument("--dias", type=int, default=telemetria.DIAS, help="período analisado (padrão %(default)s)")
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
    for nome, ajuda in (("instalar", "cria o atalho gpu e liga a fila no Claude Code"), ("desinstalar", "desfaz o instalar")):
        a = sub.add_parser(nome, help=ajuda)
        a.add_argument("--pasta", default=instalar.PASTA, help="onde fica o atalho; precisa estar no PATH (padrão %(default)s)")
        a.add_argument("--so-atalho", action="store_true", help="não mexe no Claude Code")
    sub.add_parser("mcp", help="servidor MCP das sessões do Claude")
    a = sub.add_parser("icone", help="ícone na bandeja do Windows; um clique abre a fila numa janela")
    a.add_argument("--com-windows", action=argparse.BooleanOptionalAction, help="passa a abrir junto com o Windows, ou deixa de abrir")
    sub.add_parser("bandeja")  # uso interno do icone: o processo que fica aberto
    sub.add_parser("vigia")  # uso interno do modo jogo; "trava", o hook, é tratada no gpu.py
    return ap


def main(argv=None):
    for s in (sys.stdout, sys.stderr):
        if s:  # o pythonw, que abre o ícone com o Windows, não tem saída
            s.reconfigure(encoding="utf-8", errors="replace")
    if os.name != "nt":
        sys.exit("A fila da GPU só funciona no Windows.")
    ap = _opcoes()
    o = ap.parse_args(argv)
    if o.acao == "mcp":
        from . import mcp
        return mcp.serve()
    if o.acao in ("icone", "bandeja"):
        from . import icone
        if o.acao == "bandeja":
            return icone.fica()
        if o.com_windows is not None:
            print(f"Pronto: {icone.com_windows(o.com_windows)}.")
            if not o.com_windows:
                return 0
        return icone.abre()
    if o.acao == "vigia":
        return jogo.vigia()
    if o.acao == "status":
        s = status()
        print(json.dumps(s, ensure_ascii=False, indent=2) if o.json else texto(s))
        return 0
    if o.acao == "relatorio":
        if o.json:
            resumo, achados = telemetria.analise(o.dias)
            print(json.dumps(dict(resumo=resumo, achados=achados), ensure_ascii=False, indent=2))
        else:
            print(telemetria.relatorio(o.dias))
        return 0
    if o.acao == "run":
        comando = o.comando[1:] if o.comando[:1] == ["--"] else o.comando
        if not comando:
            ap.error("falta o comando depois de --")
        try:
            return roda(comando, nome=o.nome, tipo=o.tipo, minutos=o.min, prioridade=o.prioridade, vram=o.vram,
                        usa_voicestudio=o.voicestudio, frente=o.frente)
        except Cancelado as e:
            diz(str(e))
            return 3
    try:
        if o.acao == "jogo":
            print(jogo.liga())
        elif o.acao == "volta":
            print(jogo.desliga())
        elif o.acao in ("instalar", "desinstalar"):
            print("\n".join(getattr(instalar, o.acao[:-1])(o.pasta, not o.so_atalho)))
        else:
            print(ajusta(o.id, o.acao, getattr(o, "nivel", None)))
        return 0
    except ValueError as e:
        print(f"Não deu: {e}", file=sys.stderr)
        return 1
