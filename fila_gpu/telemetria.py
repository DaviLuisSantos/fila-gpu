"""O que cada trabalho mede de si mesmo, e o que dá para otimizar a partir disso.

Fica em estado/telemetria.db, separado da fila: ler meses de medição nunca segura quem está esperando a vez.
As amostras duram DIAS; o resumo de cada trabalho fica."""
import contextlib
import math
import sqlite3
import statistics
import time

from . import placa
from .banco import arquivo, tx
from .comum import duracao
from .escalonador import chave, familia

DIAS = 30
MEDIDAS = ("gpu", "vram", "total_mb", "temp", "watts", "cpu", "ram", "nucleos", "disco", "compartilhada")
MEDIAS = ("gpu", "watts", "cpu", "nucleos", "disco")  # no resumo: soma ponderada pelo tempo e o tempo em que houve leitura
MAXIMOS = {"temp": "temp_max", "vram": "vram_max", "ram": "ram_max", "compartilhada": "compartilhada_max", "total_mb": "total_mb"}

OCIOSA = 60        # % médio de uso da placa abaixo do qual vale procurar o gargalo
MEDICAO_MIN = 60   # segundos medidos para o gargalo valer alguma coisa
QUENTE = 83        # °C em que as placas NVIDIA costumam começar a baixar a velocidade


@contextlib.contextmanager
def _con():
    arq = arquivo().with_name("telemetria.db")
    arq.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(arq, timeout=5)
    con.row_factory = sqlite3.Row
    try:
        with con:
            con.execute(f"CREATE TABLE IF NOT EXISTS amostras (quando REAL, trabalho INTEGER, {', '.join(m + ' REAL' for m in MEDIDAS)})")
            con.execute("CREATE INDEX IF NOT EXISTS por_hora ON amostras (quando)")
            con.execute(f"""CREATE TABLE IF NOT EXISTS resumos (trabalho INTEGER PRIMARY KEY, segundos REAL,
                {', '.join(f'{m}_soma REAL, {m}_tempo REAL' for m in MEDIAS)}, {', '.join(m + ' REAL' for m in MAXIMOS.values())})""")
            yield con
    finally:
        con.close()


# Medir

class Medidor:
    """Mede a placa, o computador e o trabalho. Processador e disco são a diferença desde a medição anterior."""

    def __init__(self):
        self.antes = None

    def mede(self, pid):
        """(medidas, segundos desde a anterior), ou None na primeira vez e sem placa."""
        agora, dentro = time.time(), placa.familia(pid)
        partes = [placa._cpu_e_disco(p) for p in dentro]
        novo = dict(quando=agora, pid=pid, sistema=placa.tempo_do_sistema(), cpu=sum(c for c, _ in partes), disco=sum(d for _, d in partes))
        velho, self.antes = self.antes, novo
        s = placa.sensores()
        if not velho or velho["pid"] != pid or not s or agora <= velho["quando"]:
            return None
        seg, compartilhada = agora - velho["quando"], placa.compartilhada_por_processo()
        ocioso, total = (n - v for n, v in zip(novo["sistema"], velho["sistema"]))
        return dict(gpu=s["uso_pct"], vram=s["usada_mb"], total_mb=s["total_mb"], temp=s["temp"], watts=s["watts"],
                    cpu=100 * (1 - ocioso / total) if total else None, ram=placa.ram_usada(),
                    nucleos=max(0, novo["cpu"] - velho["cpu"]) / seg,  # um filho que terminou leva a conta dele embora
                    disco=max(0, novo["disco"] - velho["disco"]) / 2 ** 20 / seg,
                    compartilhada=sum(compartilhada.get(p, 0) for p in dentro)), seg


def grava(trabalho, medidas, segundos):
    """Guarda a amostra e soma no resumo já, para quem for morto no meio também ter resumo."""
    novo = dict(trabalho=trabalho, segundos=segundos)
    for m in MEDIAS:
        tem = medidas[m] is not None
        novo[m + "_soma"], novo[m + "_tempo"] = (medidas[m] * segundos, segundos) if tem else (0, 0)
    novo.update({coluna: medidas[m] for m, coluna in MAXIMOS.items()})
    maximos = MAXIMOS.values()
    junta = [f"{c}=" + (f"MAX(COALESCE({c}, excluded.{c}), COALESCE(excluded.{c}, {c}))" if c in maximos else f"{c}+excluded.{c}")
             for c in novo if c != "trabalho"]
    with _con() as con:
        con.execute(f"INSERT INTO amostras VALUES ({', '.join('?' * (2 + len(MEDIDAS)))})",
                    (time.time(), trabalho, *(medidas[m] for m in MEDIDAS)))
        con.execute(f"INSERT INTO resumos ({', '.join(novo)}) VALUES ({', '.join('?' * len(novo))}) "
                    f"ON CONFLICT (trabalho) DO UPDATE SET {', '.join(junta)}", tuple(novo.values()))


def limpa():
    with _con() as con:
        con.execute("DELETE FROM amostras WHERE quando < ?", (time.time() - DIAS * 86400,))


# Ler

def resumos():
    """{trabalho: médias, máximos e energia da placa enquanto ele rodava}."""
    saida = {}
    with _con() as con:
        for r in con.execute("SELECT * FROM resumos"):
            saida[r["trabalho"]] = dict(
                segundos=r["segundos"], wh=r["watts_soma"] / 3600, **{c: r[c] for c in MAXIMOS.values()},
                **{m: r[m + "_soma"] / r[m + "_tempo"] if r[m + "_tempo"] else None for m in MEDIAS})
    return saida


def recentes(segundos):
    """[(quando, % de uso, % da VRAM)] das últimas amostras."""
    with _con() as con:
        return [tuple(r) for r in con.execute("SELECT quando, gpu, 100 * vram / total_mb FROM amostras WHERE quando > ? ORDER BY quando",
                                              (time.time() - segundos,))]


def historico(limite=200, desde=0):
    """Os trabalhos que já saíram da fila, do mais novo para o mais velho, com o que foi medido em cada um."""
    with tx() as con:
        feitos = [dict(t) for t in con.execute("""SELECT id, nome, tipo, estado, vram, pico, minutos, gasto, chegou, comecou, terminou
            FROM trabalhos WHERE estado IN ('fim', 'erro', 'morto', 'cancelado') AND terminou >= ?
            ORDER BY terminou DESC LIMIT ?""", (desde, limite))]
    medidos = resumos()
    return [dict(t, medicao=medidos.get(t["id"])) for t in feitos]


# Concluir

def _pede(mb):
    """MB em centenas, para cima."""
    return math.ceil(mb / 100 - 1e-9) * 100


def _media(medicoes, campo):
    com = [m for m in medicoes if m[campo] is not None]
    tempo = sum(m["segundos"] for m in com)
    return sum(m[campo] * m["segundos"] for m in com) / tempo if tempo else None


def _gargalo(medicoes):
    """(o que parece segurar a placa, o que tentar)."""
    total, vram = max(m["total_mb"] or 0 for m in medicoes), max(m["vram_max"] or 0 for m in medicoes)
    if total and vram > 0.9 * total and max(m["compartilhada_max"] or 0 for m in medicoes) > 1000:
        return "a VRAM encheu e parece que transbordou para a RAM", "diminua o lote ou o modelo, ou feche o que mais usa a placa"
    if (_media(medicoes, "disco") or 0) > 100:
        return "ele lê ou grava muito em disco enquanto a placa espera", "deixe os dados prontos na RAM ou num disco mais rápido"
    if (_media(medicoes, "cpu") or 0) > 85:
        return "o processador inteiro está no limite", "prepare os dados antes, ou feche outros programas"
    if (_media(medicoes, "nucleos") or 0) > 0.8:
        return "o processador trabalha enquanto a placa espera", "prepare os dados em mais processos (num DataLoader, num_workers)"
    return "nem processador nem disco explicam", "tente um lote maior, e veja se ele não espera a rede ou outro programa"


def achados(trabalhos):
    """[dict(tipo, trabalho, texto, sugestao)] do que dá para melhorar, o que mais ocupou a placa primeiro. Só sugere."""
    grupos = {}
    for t in sorted(trabalhos, key=lambda t: t["id"]):
        if t["estado"] != "cancelado":
            grupos.setdefault(chave(t), []).append(t)
    saida = []
    for ts in grupos.values():
        nome, gasto = ts[-1]["tipo"] or ts[-1]["nome"], sum(t["gasto"] or 0 for t in ts)

        def acha(tipo, texto, sugestao):
            saida.append((gasto, dict(tipo=tipo, trabalho=nome, texto=texto, sugestao=sugestao)))
        com_pico = [t for t in ts if t["pico"]][-10:]
        if com_pico and ts[-1]["vram"]:
            pediu, usou = ts[-1]["vram"], max(t["pico"] for t in com_pico)
            if len(com_pico) >= 3 and pediu > 1.5 * usou and pediu - usou >= 1000:
                acha("vram_demais", f"pede {pediu / 1024:.1f} GB e nunca passou de {usou / 1024:.1f} GB; por isso espera ou perde carona à toa",
                     f"use --vram {_pede(1.1 * usou)}")
            elif len(com_pico) >= 2 and usou > 1.05 * pediu + 100:
                acha("vram_de_menos", f"pede {pediu / 1024:.1f} GB e já usou {usou / 1024:.1f} GB; pode começar sem caber na placa",
                     f"use --vram {_pede(usou)}")
        medicoes = [t["medicao"] for t in ts if t["medicao"]][-10:]
        if sum(m["segundos"] for m in medicoes) >= MEDICAO_MIN:
            uso = _media(medicoes, "gpu")
            if uso is not None and uso < OCIOSA:
                causa, tente = _gargalo(medicoes)
                acha("gargalo", f"a placa ficou em {uso:.0f}% em média; {causa}", tente)
        temp = max((m["temp_max"] or 0 for m in medicoes), default=0)
        if temp >= QUENTE:
            acha("quente", f"a placa chegou a {temp:.0f} °C, e perto disso ela costuma baixar a velocidade",
                 "confira poeira e ventilação, ou limite a potência da placa")
        falhas = sum(t["estado"] in ("erro", "morto") for t in ts)
        if falhas >= 3 and falhas >= 0.3 * len(ts):
            acha("falhas", f"{falhas} de {len(ts)} vezes deu erro ou foi encerrado no meio", "veja o erro antes de pôr na fila de novo")
    saida.sort(key=lambda x: -x[0])
    # a fila aprende a duração pelo tipo, pelo nome e pela família do nome: quem não tem nada disso fica quase só com o chute do --min
    parentes = {}
    for ts in grupos.values():
        for t in ts:
            parentes[familia(t["nome"]) or t["id"]] = parentes.get(familia(t["nome"]) or t["id"], 0) + 1
    soltos = [t for ts in grupos.values() if len(ts) < 3 for t in ts if parentes[familia(t["nome"]) or t["id"]] < 3
              and not t["tipo"] and t["estado"] == "fim" and t["minutos"] and t["gasto"]]
    errou = [t for t in soltos if not 0.5 <= t["gasto"] / 60 / t["minutos"] <= 1.5]
    if len(errou) >= 5 and len(errou) >= 0.25 * len(soltos):
        saida.insert(0, (0, dict(tipo="sem_tipo", trabalho="Estimativas de tempo",
                              texto=f"{len(errou)} de {len(soltos)} trabalhos sem outro parecido erraram feio o --min, e a fila não tem com que corrigir",
                              sugestao="dê o mesmo --tipo aos parecidos, ou nomes que só mudem no número")))
    return [a for _, a in saida]


def cabecalho(trabalhos, dias):
    """Uma ou duas linhas de resumo do período."""
    foram = [t for t in trabalhos if t["comecou"]]
    if not foram:
        return f"Nenhum trabalho nos últimos {dias} dias."
    esperas = sorted(max(0, t["comecou"] - t["chegou"]) for t in foram)
    medidos = [t["medicao"] for t in foram if t["medicao"]]
    linhas = [f"Últimos {dias} dias: {len(foram)} trabalho{'s' * (len(foram) > 1)}, {duracao(sum(t['gasto'] or 0 for t in foram))} de placa. "
              f"Espera: mediana de {duracao(statistics.median(esperas))}; 1 em cada 10 esperou {duracao(esperas[int(0.9 * len(esperas))])} ou mais."]
    if medidos:
        uso = _media(medidos, "gpu")
        linhas.append(f"Medidos: {len(medidos)}" + (f", placa em {uso:.0f}% em média" if uso is not None else "")
                      + f", {sum(m['wh'] for m in medidos) / 1000:.2f} kWh.")
    else:
        linhas.append("Uso da placa, temperatura e energia aparecem a partir dos próximos trabalhos.")
    return "\n".join(linhas)


def analise(dias=DIAS):
    """(resumo do período, achados)."""
    ts = historico(limite=-1, desde=time.time() - dias * 86400)
    return cabecalho(ts, dias), achados(ts)


def relatorio(dias=DIAS):
    topo, lista = analise(dias)
    if not lista:
        return topo + "\n\nNada a otimizar por enquanto."
    return "\n".join([topo, *(f"\n{a['trabalho']}\n  {a['texto']}\n  → {a['sugestao']}" for a in lista)])
