"""Quem passa primeiro. Só funções puras: recebem os trabalhos como dicionários e não tocam em nada."""

NIVEIS = {"baixa": 0, "normal": 1, "alta": 2, "urgente": 3}
NOMES = {v: k for k, v in NIVEIS.items()}
SOBE_A_CADA = 30 * 60  # quem espera ganha um nível a cada 30 min, até "alta"
MAX_CEDIDAS = 3        # quantas vezes um trabalho cede para outro do mesmo nível
CARONA_MAX = 5 * 60    # duração máxima de quem roda junto com outro
CARONA_FOLGA = 1000    # MB que sobram depois de os dois caberem


def chave(t):
    """Com que trabalhos anteriores este se parece: os do mesmo tipo, senão os do mesmo nome."""
    return t["tipo"] or "nome:" + t["nome"]


def ritmo(t, hist):
    """Segundos por unidade: o medido neste trabalho, senão a mediana do histórico do tipo, senão o informado."""
    if t["feitas"]:
        return t["gasto"] / t["feitas"]
    if chave(t) in hist:
        return hist[chave(t)]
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
    def posto(t):
        r = resto(t, hist, agora)
        return -t["frente"], -nivel(t, agora), float("inf") if r is None else r, t["chegou"], t["id"]
    return sorted(fila, key=posto)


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


def curto_perto_de(rodando, t, hist, agora):
    """Curto o bastante para rodar junto: no máximo um terço do que falta para o outro."""
    falta, dele = resto(rodando, hist, agora), resto(t, hist, agora)
    return bool(falta and dele and dele <= CARONA_MAX and 3 * dele <= falta)


def carona(rodando, fila, hist, agora, livre, falta_ocupar, precisa):
    """O primeiro da fila que pode rodar junto com `rodando`, ou None.

    Dois juntos dividem a placa e não produzem mais que um depois do outro. Só vale para um curto não esperar um longo:
    ele tem de caber na memória com folga e ser curto perto do que falta para o outro.
    livre: MB livres agora. falta_ocupar: MB que `rodando` ainda pode pedir. precisa: função que diz os MB de um trabalho."""
    if not fila or deve_ceder(rodando, fila[0], hist, agora):
        return None
    for t in fila:
        if t["prioridade"] < rodando["prioridade"] or nivel(t, agora) < nivel(fila[0], agora):
            continue  # a carona atrasa quem roda: não pode ser menos importante que ele nem que o próximo
        mb = precisa(t)
        if mb and curto_perto_de(rodando, t, hist, agora) and mb + falta_ocupar + CARONA_FOLGA <= livre:
            return t
    return None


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
