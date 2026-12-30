"""O que a fila mostra e o que dá para mudar nela."""
import time

from .banco import de_carona, jogo_ligado, le, muda, travados, tx
from .comum import duracao
from .escalonador import NIVEIS, NOMES, deve_ceder, falta_provavel, previsao, resto
from .placa import de_fora, placa, sensores


def status(ver_placa=True):
    """Tudo o que a fila sabe. ver_placa=False pula o que é medido na placa (memória, uso e quem está fora da fila)."""
    agora = time.time()
    with tx() as con:
        rodando, fila, hist = le(con, agora)
        juntos, presos = de_carona(con), travados(con)
        ultimos = [dict(t) for t in con.execute("""SELECT id, nome, estado, gasto, comecou, terminou, vram, pico FROM trabalhos
                   WHERE estado NOT IN ('rodando', 'carona', 'travado', 'esperando') ORDER BY terminou DESC LIMIT 5""")]
        desde, gelo = jogo_ligado(con), [dict(c) for c in con.execute("SELECT * FROM congelados")]
    p = placa() if ver_placa else None
    extra = sensores() if p else None

    def base(t):
        return dict(id=t["id"], nome=t["nome"], prioridade=NOMES[t["prioridade"]], unidades=t["unidades"], feitas=t["feitas"],
                    pasta=t["pasta"], sessao=t["sessao"], pid=t["pid"])
    r = None
    if rodando:
        parou = next((c["desde"] for c in gelo if c["pid"] == rodando["pid"]), None)
        ate = parou or agora
        falta = resto(rodando, hist, ate)
        r = dict(base(rodando), rodando_ha_s=round(rodando["gasto"] + ate - rodando["trecho"]), congelado=bool(parou),
                 falta_s=None if falta is None else round(falta), passou_da_estimativa=falta == 0,
                 deve_faltar_s=round(falta_provavel(rodando, hist, ate) or 0), cede=bool(rodando["cede"]),
                 parado_ha_s=round(rodando["parado"] or 0),
                 vai_ceder_para=fila[0]["id"] if fila and deve_ceder(rodando, fila[0], hist, agora) else None)
    previstos = [(t, None, None) for t in fila] if desde else previsao(rodando, fila, hist, agora)
    return dict(
        jogo=desde and dict(ha_s=round(agora - desde), congelados=[f"{c['nome']} (PID {c['pid']})" for c in gelo]),
        placa=p and dict(usada_mb=p[0], total_mb=p[1], uso_pct=p[2], temp=extra and extra["temp"], watts=extra and extra["watts"]), rodando=r,
        de_carona=[dict(base(t), rodando_ha_s=round(agora - t["trecho"])) for t in juntos],
        travados=[dict(base(t), parado_ha_s=round((t["parado"] or 0) + agora - (t["medido"] or agora))) for t in presos],
        fila=[dict(base(t), espera_ha_s=round(agora - t["chegou"]), motivo=t["motivo"],
                   comeca_em_s=None if c is None else round(c), termina_em_s=None if f is None else round(f))
              for t, c, f in previstos if t["estado"] == "esperando" and not (rodando and t["id"] == rodando["id"])],
        fora_da_fila=[dict(nome=n, pid=pid, mb=mb) for n, pid, mb in
                      (de_fora([t["pid"] for t in [rodando, *juntos, *presos] if t]) if ver_placa else [])],
        ultimos=[dict(id=t["id"], nome=t["nome"], estado=t["estado"], durou_s=round(t["gasto"]),
                      correu_s=round(t["terminou"] - t["comecou"]) if t["comecou"] else 0,
                      ha_s=round(agora - t["terminou"]), pediu_mb=t["vram"], pico_mb=t["pico"]) for t in ultimos])


def texto(s):
    return "\n".join(linha for _, linha in partes(s))


def partes(s):
    """[(assunto, linha)] do status, para quem quer mostrar cada assunto de um jeito."""
    linhas, r = [], s["rodando"]
    if s["jogo"]:
        linhas.append(("jogo", f"MODO JOGO ligado há {duracao(s['jogo']['ha_s'])}: nada entra na placa até o usuário mandar gpu volta"
                      + (f". Congelados: {', '.join(s['jogo']['congelados'])}" if s["jogo"]["congelados"] else "")))
    if s["placa"]:
        p = s["placa"]
        linhas.append(("placa", f"Placa: {p['usada_mb'] / 1024:.1f} de {p['total_mb'] / 1024:.0f} GB, {p['uso_pct']}% de uso"
                      + (f", {p['temp']} °C" if p["temp"] else "") + (f", {p['watts']:.0f} W" if p["watts"] else "")))

    def nome(t):
        partes = f", {t['feitas']} de {t['unidades']}" if t["unidades"] > 1 else ""
        return f"#{t['id']} {t['nome']} (prioridade {t['prioridade']}{partes})"
    if r:
        falta = f"passou da estimativa, deve faltar {duracao(r['deve_faltar_s'])}" if r["passou_da_estimativa"] else f"faltam {duracao(r['falta_s'])}"
        linhas.append(("rodando", f"Rodando: {nome(r)}, há {duracao(r['rodando_ha_s'])}, {falta if r['falta_s'] is not None else 'sem estimativa'}"
                      + ("; congelado pelo modo jogo" if r["congelado"] else "")
                      + (f"; parado há {duracao(r['parado_ha_s'])}" if r["parado_ha_s"] >= 60 else "")
                      + (f"; no próximo intervalo dá a vez para #{r['vai_ceder_para']}" if r["vai_ceder_para"] else "")))
    else:
        linhas.append(("rodando", "Rodando: nada da fila"))
    for t in s["de_carona"]:
        linhas.append(("carona", f"Junto, por ser curto: {nome(t)}, há {duracao(t['rodando_ha_s'])}"))
    for t in s["travados"]:
        linhas.append(("travado", f"PARECE TRAVADO: {nome(t)}, parado há {duracao(t['parado_ha_s'])}. A vez passou adiante e o programa continua aberto. "
                      f"Para encerrar: taskkill /T /F /PID {t['pid']}"))
    for i, t in enumerate(s["fila"], 1):
        quando = f"esperando: {t['motivo']}" if t["motivo"] else f"começa em {duracao(t['comeca_em_s'])}, termina em {duracao(t['termina_em_s'])}"
        linhas.append(("fila", f"{i}º: {nome(t)}, {quando}"))
    if not s["fila"]:
        linhas.append(("fila", "Fila vazia"))
    for f in s["fora_da_fila"]:
        linhas.append(("fora", f"Fora da fila: {f['nome']}, PID {f['pid']}, {f['mb'] / 1024:.1f} GB"))
    for t in s["ultimos"]:
        linhas.append(("antes", f"Antes: #{t['id']} {t['nome']}, {t['estado']}, durou {duracao(t['durou_s'])}, há {duracao(t['ha_s'])}"
                      + (f"; usou até {t['pico_mb'] / 1024:.1f} GB" + (f" e pediu {t['pediu_mb'] / 1024:.1f}" if t["pediu_mb"] else "")
                         if t["pico_mb"] else "")))
    return linhas


def ajusta(id_, acao, prioridade=None):
    """frente | prioridade | cancelar. Devolve a frase do que aconteceu; ValueError se não dá."""
    with tx() as con:
        rodando, _, _ = le(con, time.time())
        t = con.execute("SELECT * FROM trabalhos WHERE id=?", (id_,)).fetchone()
        if not t or t["estado"] not in ("esperando", "rodando", "carona", "travado"):
            raise ValueError(f"o trabalho {id_} não está na fila")
        if acao == "prioridade":
            muda(con, id_, prioridade=NIVEIS[prioridade])
            return f"#{id_} {t['nome']}: prioridade {prioridade}"
        if t["estado"] != "esperando":
            raise ValueError(f"o trabalho {id_} já começou; " + ("ele não entra na frente de ninguém" if acao == "frente"
                             else "para interromper, encerre o programa dele"))
        if acao == "frente":
            muda(con, id_, frente=time.time())
            return f"#{id_} {t['nome']}: é o próximo" + (f", depois de {rodando['nome']}" if rodando else "")
        muda(con, id_, estado="cancelado", terminou=time.time())
        return f"#{id_} {t['nome']}: saiu da fila"
