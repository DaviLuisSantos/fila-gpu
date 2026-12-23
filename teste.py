"""Testes da fila com trabalhos de mentira: não usam a placa nem falam com o Voice Studio."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
from pathlib import Path

os.environ["FILA_GPU_VOICESTUDIO"] = "nenhum"
os.environ["FILA_GPU_PAUSA"] = "0.1"
os.environ["FILA_GPU_FORA"] = "nenhum"  # o modo jogo dos testes não toca em processo de verdade
os.environ["FILA_GPU_GRACA"] = "3"
os.environ.pop("FILA_GPU_VEZ", None)
os.environ.pop("GPU_PRIORIDADE", None)
import fila_gpu as f
import trava

AQUI = Path(__file__).resolve().parent
AGORA = 1_000_000.0


def t(id_, **k):
    return dict(dict(id=id_, nome=f"t{id_}", tipo=None, estado="esperando", prioridade=1, unidades=1, feitas=0, minutos=10,
                     custo=90, cede=1, frente=0, cedidas=0, parou=0, gasto=0, chegou=AGORA + id_, espera_desde=AGORA,
                     unidade=AGORA, trecho=AGORA), **k)


def ids(fila, hist={}, agora=AGORA):
    return [x["id"] for x in f.ordem(fila, hist, agora)]


class Escalonador(unittest.TestCase):
    def test_mais_curto_primeiro_e_sem_estimativa_por_ultimo(self):
        self.assertEqual(ids([t(1, minutos=None), t(2, minutos=20), t(3, minutos=5)]), [3, 2, 1])

    def test_prioridade_vence_duracao_e_frente_vence_tudo(self):
        self.assertEqual(ids([t(1, minutos=1), t(2, prioridade=2, minutos=60), t(3, prioridade=0, frente=5.0)]), [3, 2, 1])

    def test_espera_longa_sobe_mas_nao_passa_de_urgente(self):
        velho = t(1, minutos=90, espera_desde=AGORA - 31 * 60)
        self.assertEqual(ids([velho, t(2, minutos=1)]), [1, 2])
        velho["espera_desde"] -= 10 * 3600
        self.assertEqual(ids([velho, t(2, prioridade=3, minutos=99)]), [2, 1])

    def test_estimativa_usa_medido_depois_historico_depois_informado(self):
        self.assertEqual(f.ritmo(t(1, tipo="x", unidades=2, minutos=2), {}), 60)
        self.assertEqual(f.ritmo(t(1, tipo="x", unidades=2, minutos=2), {"x": 7}), 7)
        self.assertEqual(f.ritmo(t(1, tipo="x", feitas=2, gasto=30), {"x": 7}), 15)

    def test_cede_para_o_que_termina_antes_contando_a_recarga(self):
        longo = t(1, estado="rodando", unidades=10, minutos=60)
        self.assertTrue(f.deve_ceder(longo, t(2, minutos=5), {}, AGORA))
        quase = t(1, estado="rodando", unidades=10, minutos=6)
        self.assertFalse(f.deve_ceder(quase, t(2, minutos=5), {}, AGORA))  # 5 min + 1,5 de recarga > 6
        self.assertFalse(f.deve_ceder(dict(longo, cede=0), t(2, minutos=5), {}, AGORA))
        self.assertFalse(f.deve_ceder(dict(longo, cedidas=f.MAX_CEDIDAS), t(2, minutos=5), {}, AGORA))

    def test_cede_para_mais_importante_salvo_se_quase_no_fim(self):
        longo = t(1, estado="rodando", unidades=10, minutos=60, cedidas=9)
        self.assertTrue(f.deve_ceder(longo, t(2, prioridade=3, minutos=500), {}, AGORA))
        self.assertFalse(f.deve_ceder(longo, t(2, prioridade=0, minutos=1), {}, AGORA))
        fim = t(1, estado="rodando", unidades=10, feitas=9, gasto=540)
        self.assertFalse(f.deve_ceder(fim, t(2, prioridade=3), {}, AGORA))

    def test_quem_cede_fica_atras_do_escolhido(self):
        longo = t(1, estado="rodando", unidades=10, minutos=60)
        curto = t(2, minutos=5)
        p = f.previsao(longo, [curto], {}, AGORA)
        self.assertEqual([(x["id"], round(c), round(e)) for x, c, e in p], [(2, 360, 660), (1, 660, 4350)])

    def test_previsao_soma_na_ordem_e_para_no_desconhecido(self):
        roda = t(1, estado="rodando", minutos=10, unidade=AGORA - 240)
        fila = f.ordem([t(2, minutos=20), t(3, minutos=8), t(4, minutos=None), t(5, prioridade=0)], {}, AGORA)
        p = [(x["id"], c, e) for x, c, e in f.previsao(roda, fila, {}, AGORA)]
        self.assertEqual(p, [(3, 360, 840), (2, 840, 2040), (4, 2040, None), (5, None, None)])


class Trava(unittest.TestCase):
    """Nenhum destes comandos roda: a trava só lê o texto."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        self.grava("voz.py", "from faster_whisper import WhisperModel\nm = WhisperModel('medium')\n")
        self.grava("cpu.py", "from faster_whisper import WhisperModel\nm = WhisperModel('medium', device='cpu')\n")
        self.grava("fila.py", "from fila_gpu import vez\nx = m.to('cuda')\n")
        self.grava("usa_voz.py", "import voz\n")
        self.grava("edita.py", "s = s.replace(\"device='cuda'\", 'http')\nprint('WhisperModel(', \"'cuda'\")\n")
        self.grava("voz.cmd", '@echo off\nrem voz\n"%~dp0py\\python.exe" "%~dp0voz.py" %*\n')
        self.grava("fila.cmd", '@python "%~dp0fila.py" %*\n')

    def grava(self, nome, texto):
        (self.d / nome).write_text(texto, encoding="utf-8")

    def confere(self, esperado, *comandos):
        for c in comandos:
            with self.subTest(c):
                self.assertEqual(trava.usa_gpu(c, str(self.d)), esperado)

    def test_barra_o_que_carrega_modelo(self):
        d = self.d.as_posix()
        self.confere(True, "python voz.py", "python usa_voz.py a b", f'S="{d}"; PYTHONUTF8=1 timeout 60 .venv/Scripts/python.exe -u "$S/voz.py" 2>&1 | tail -3',
                     f"$s='{d}'; & $py -W ignore \"$s\\voz.py\" x", "uv run --with faster-whisper python voz.py", "cmd //c voz.cmd", "& .\\voz.cmd",
                     f"cd / && cd {d} && python voz.py", f'python "$(cygpath -m {d}/voz.py)"',
                     "C:/ia/llama-server.exe -m x.gguf -ngl 99", "ollama run gemma", "curl -s http://127.0.0.1:3900/generate -F text=oi",
                     "cd E:/IA/WanGP && venv/Scripts/python.exe wgp.py --process a.json", "bash -c 'python voz.py'")

    def test_barra_codigo_escrito_no_proprio_comando(self):
        codigo = "import torch\nx = torch.randn(9, device='cuda')\n"
        self.confere(True, f"python - <<'E'\n{codigo}E\n", f"cat > novo.py <<'E'\n{codigo}E\npython novo.py",
                     f"@'\n{codigo}'@ | & python -", "python -c \"import torch; torch.randn(9, device='cuda')\"")

    def test_deixa_passar_o_resto(self):
        self.confere(False, "cat voz.py", "grep -n cuda voz.py", "python cpu.py", "python fila.py", "cmd /c fila.cmd", "python edita.py", "git commit -m 'voz na cuda'",
                     "gpu run --nome x -- python voz.py", "gpu.cmd run --nome x -- python voz.py", "SEM_GPU=1 python voz.py", "$env:SEM_GPU=1; python voz.py",
                     "CUDA_VISIBLE_DEVICES=-1 python voz.py", "python voz.py --help", "llama-server --version", "llama-cli -m x.gguf -ngl 0", "ollama ps",
                     "python -m pip install torch", "python -m unittest voz", "nvidia-smi", "python nao_existe.py", "cat > novo.py <<'E'\nx.cuda()\nE\n",
                     "Get-Process llama-server | Stop-Process", "echo 'aspas sem fim", "")

    def test_hook_nega_com_o_comando_certo_e_nunca_quebra(self):
        def hook(entrada):
            r = subprocess.run([sys.executable, str(AQUI / "trava.py")], input=entrada.encode(), capture_output=True, timeout=30,
                               env=dict(os.environ, FILA_GPU_DB=str(self.d / "fila.db")))
            self.assertEqual((r.returncode, r.stderr), (0, b""))
            return r.stdout.decode()
        e = dict(tool_name="Bash", cwd=str(self.d), tool_input={"command": "python voz.py"})
        saida = json.loads(hook(json.dumps(e)))["hookSpecificOutput"]
        self.assertEqual(saida["permissionDecision"], "deny")
        self.assertIn("gpu run --nome", saida["permissionDecisionReason"])
        self.assertIn("Fila vazia", saida["permissionDecisionReason"])
        for outra in (json.dumps(dict(e, tool_input={"command": "ls"})), "{}", "lixo", ""):
            self.assertEqual(hook(outra), "")


class ComProcessos(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.pasta = Path(self.tmp.name)
        self.diario = self.pasta / "diario.txt"
        os.environ["FILA_GPU_DB"] = str(self.pasta / "fila.db")
        self.addCleanup(os.environ.pop, "FILA_GPU_DB", None)
        self.vivos = []
        self.addCleanup(lambda: [p.kill() or p.wait() for p in self.vivos if p.poll() is None])

    def solta(self, corpo):
        arq = self.pasta / f"p{len(self.vivos)}.py"
        arq.write_text(f"import sys, time, os\nsys.path.insert(0, r'{AQUI}')\nfrom fila_gpu import vez, main\n"
                       f"def nota(x):\n    with open(r'{self.diario}', 'a') as d: d.write(x + '\\n')\n" + corpo, encoding="utf-8")
        p = subprocess.Popen([sys.executable, str(arq)], stderr=subprocess.PIPE)
        self.vivos.append(p)
        return p

    def ate(self, cond, seg=20):
        fim = time.time() + seg
        while time.time() < fim:
            if cond():
                return
            time.sleep(0.05)
        self.fail("tempo esgotado: " + f.texto(f.status()))

    def linhas(self):
        return self.diario.read_text().split() if self.diario.exists() else []

    def fecha(self):
        for p in self.vivos:
            self.assertEqual(p.wait(30), 0, p.stderr.read().decode(errors="replace"))
        for p in self.vivos:
            p.stderr.close()

    def test_um_por_vez_com_muitos_ao_mesmo_tempo(self):
        for n in range(8):
            self.solta(f"with vez('p{n}', minutos=1):\n    nota('entra')\n    time.sleep(0.15)\n    nota('sai')\n")
        self.fecha()
        self.assertEqual(self.linhas(), ["entra", "sai"] * 8)

    def test_curto_passa_na_frente_do_que_esta_rodando(self):
        longo = ("with vez('longo', unidades=20, minutos=60) as v:\n"
                 "    for i in range(20):\n"
                 "        if v.ceder(lambda: nota('solta')): nota('volta')\n"
                 "        if i == 0: nota('longo')\n"
                 "        time.sleep(0.2)\n"
                 "    nota('fim-longo')\n")
        self.solta(longo)
        self.ate(lambda: self.linhas() == ["longo"])
        self.solta("with vez('curto', minutos=1):\n    nota('curto')\n")
        self.fecha()
        self.assertEqual(self.linhas(), ["longo", "solta", "curto", "volta", "fim-longo"])

    def test_frente_prioridade_e_cancelar(self):
        dono = self.solta("with vez('dono', minutos=9, cede=False):\n    nota('dono')\n    time.sleep(3)\n")
        self.ate(lambda: self.linhas() == ["dono"])
        for n, m in (("a", 1), ("b", 2), ("c", 3), ("d", 4)):
            self.solta(f"from fila_gpu import Cancelado\ntry:\n    with vez('{n}', minutos={m}): nota('{n}')\n"
                       f"except Cancelado: nota('fora-{n}')\n")
        self.ate(lambda: len(f.status()["fila"]) == 4)
        num = {x["nome"]: x["id"] for x in f.status()["fila"]}
        f.ajusta(num["c"], "prioridade", "alta")
        f.ajusta(num["d"], "frente")
        f.ajusta(num["a"], "cancelar")
        self.assertEqual([x["nome"] for x in f.status()["fila"]], ["d", "c", "b"])
        with self.assertRaises(ValueError):
            f.ajusta(f.status()["rodando"]["id"], "cancelar")
        dono.wait()
        self.fecha()
        self.assertEqual([x for x in self.linhas() if x != "fora-a"], ["dono", "d", "c", "b"])
        self.assertIn("fora-a", self.linhas())

    def test_parado_com_modelo_carregado_nao_conta_tempo_e_aceita_mais(self):
        with f.vez("morno", tipo="m", unidades=2) as v:
            v.progresso(2)
            with f._tx() as con:
                f._muda(con, v.id, gasto=10, trecho=time.time() - 500)
            self.assertFalse(v.alguem_espera())
            v.acrescenta(3)
            self.assertLess(f.status()["rodando"]["rodando_ha_s"], 13)
            v.progresso(3)
            with f._tx() as con:
                f._muda(con, v.id, trecho=time.time() - 500)
        self.assertLess(f.status()["ultimos"][0]["durou_s"], 13)

    def test_quem_morre_libera_a_vez(self):
        p = self.solta("with vez('morre'):\n    nota('morre')\n    time.sleep(60)\n")
        self.ate(lambda: self.linhas() == ["morre"])
        p.kill()
        p.wait()
        p.stderr.close()
        self.vivos.remove(p)
        self.solta("with vez('b'): nota('b')\n")
        self.fecha()
        self.assertEqual(self.linhas(), ["morre", "b"])
        self.assertIn("morto", [x["estado"] for x in f.status()["ultimos"]])

    def test_filho_usa_a_vez_do_pai_e_historico_aprende(self):
        self.solta("import subprocess\nwith vez('pai', tipo='x', unidades=2) as v:\n"
                   f"    subprocess.run([sys.executable, r'{AQUI / 'fila_gpu.py'}', 'run', '--nome', 'filho', '--', sys.executable, '-c', 'pass'], check=True, timeout=15)\n"
                   "    v.progresso(); v.progresso(); nota('ok')\nassert 'FILA_GPU_VEZ' not in os.environ\n")
        self.fecha()
        s = f.status()
        self.assertEqual([x["nome"] for x in s["ultimos"]], ["pai"])
        with f._tx() as con:
            self.assertGreater(f._le(con, time.time())[2]["x"], 0)

    def test_run_devolve_o_codigo_e_segura_a_vez_se_o_gpu_run_for_morto(self):
        cmd = [sys.executable, str(AQUI / "fila_gpu.py"), "run", "--nome", "x", "--vram", "0", "--", sys.executable, "-c"]
        self.assertEqual(subprocess.run(cmd + ["raise SystemExit(7)"]).returncode, 7)
        self.assertEqual(f.status()["ultimos"][0]["estado"], "erro")
        p = subprocess.Popen(cmd + ["import time; time.sleep(3)"])
        self.ate(lambda: (f.status()["rodando"] or {}).get("pid") not in (None, p.pid))
        p.kill()
        p.wait()
        self.assertEqual(f.status()["rodando"]["nome"], "x")
        self.ate(lambda: f.status()["rodando"] is None)

    def joga(self):
        self.addCleanup(f.volta)  # antes de apagar a pasta: solta quem ficou congelado e encerra a vigia
        return f.jogo()

    def test_jogo_congela_quem_nao_sabe_ceder_e_volta_de_onde_parou(self):
        conta = "import time,sys\nfor i in range(40):\n    open(sys.argv[1],'a').write('x\\n'); time.sleep(0.1)"
        p = subprocess.Popen([sys.executable, str(AQUI / "fila_gpu.py"), "run", "--nome", "x", "--vram", "0", "--", sys.executable, "-c", conta, str(self.diario)])
        self.ate(lambda: len(self.linhas()) > 3)
        self.assertIn("Congelados", self.joga())
        n = len(self.linhas())
        self.solta("with vez('outro'): nota('outro')\n")
        self.ate(lambda: f.status()["fila"] and f.status()["fila"][0]["motivo"])
        time.sleep(1.5)
        self.assertEqual(len(self.linhas()), n)
        s = f.status()
        self.assertTrue(s["rodando"]["congelado"])
        self.assertIn("MODO JOGO", f.texto(s))
        self.assertIn("já estava ligado", f.jogo())
        self.assertIn("desligado", f.volta())
        self.assertEqual(p.wait(20), 0)
        self.fecha()
        self.assertEqual(self.linhas(), ["x"] * 40 + ["outro"])
        x = next(u for u in f.status()["ultimos"] if u["nome"] == "x")
        self.assertLess(x["durou_s"], 7)

    def test_jogo_espera_quem_sabe_ceder_soltar_a_memoria(self):
        self.solta("with vez('partes', unidades=9, minutos=9) as v:\n    for i in range(9):\n"
                   "        if v.ceder(lambda: nota('solta')): nota('volta')\n        nota('p'); time.sleep(0.5); v.progresso()\n")
        self.ate(lambda: "p" in self.linhas())
        self.assertNotIn("Congelados", self.joga())
        self.assertEqual(self.linhas()[-1], "solta")
        self.assertIsNone(f.status()["rodando"])
        time.sleep(1)
        self.assertEqual(self.linhas()[-1], "solta")
        f.volta()
        self.fecha()
        self.assertEqual((self.linhas().count("p"), self.linhas().count("volta")), (9, 1))

    def test_jogo_congela_modelo_de_fora_e_poupa_o_resto(self):
        ps = [self.solta(f"while True:\n    nota('{n}'); time.sleep(0.1)\n") for n in "ab"]
        self.ate(lambda: {"a", "b"} <= set(self.linhas()))
        fora = [("python.exe (WanGP)", ps[0].pid, 4000), ("jogo.exe", ps[1].pid, 6000)]
        with mock.patch.dict(os.environ, FILA_GPU_FORA=""), mock.patch.object(f, "de_fora", lambda *a: fora), mock.patch.object(f.subprocess, "Popen"):
            self.joga()
            f._aperta()  # segunda passada não congela de novo: um "volta" solta tudo
        n = self.linhas().count("a")
        m = self.linhas().count("b")
        self.ate(lambda: self.linhas().count("b") > m + 5)
        self.assertEqual(self.linhas().count("a"), n)
        f.volta()
        self.ate(lambda: self.linhas().count("a") > n + 3)
        for p in ps:
            p.kill(), p.wait(), p.stderr.close()

    def test_jogo_nao_trava_o_banco_com_quem_grava_sem_parar(self):
        self.solta("with vez('grava', unidades=10**6, cede=False) as v:\n    fim = time.time() + 6\n    while time.time() < fim: v.progresso()\n")
        self.ate(lambda: f.status()["rodando"])
        for _ in range(5):
            self.joga()
            t0 = time.time()
            with f._tx() as con:
                con.execute("UPDATE trabalhos SET motivo=NULL")
            self.assertLess(time.time() - t0, 2)
            f.volta()
        self.fecha()

    def test_falta_de_memoria_segura_e_mostra_o_motivo(self):
        self.solta("with vez('grande', vram=10**7): nota('nunca')\n")
        self.ate(lambda: f.status()["fila"] and f.status()["fila"][0]["motivo"])
        self.assertIn("precisa de", f.texto(f.status()))
        f.ajusta(f.status()["fila"][0]["id"], "cancelar")
        self.assertNotEqual(self.vivos[0].wait(15), 0)
        self.vivos.pop().stderr.close()
        self.assertEqual(self.linhas(), [])

    def test_mcp(self):
        pedidos = [dict(jsonrpc="2.0", id=1, method="initialize", params={"protocolVersion": "2025-06-18"}),
                   dict(jsonrpc="2.0", method="notifications/initialized"),
                   dict(jsonrpc="2.0", id=2, method="tools/list"),
                   dict(jsonrpc="2.0", id=3, method="tools/call", params={"name": "gpu_status"}),
                   dict(jsonrpc="2.0", id=4, method="tools/call", params={"name": "gpu_frente", "arguments": {"id": 99}}),
                   dict(jsonrpc="2.0", id=5, method="nada")]
        r = subprocess.run([sys.executable, str(AQUI / "fila_gpu.py"), "mcp"], input="\n".join(map(json.dumps, pedidos)),
                           capture_output=True, text=True, encoding="utf-8", timeout=30)
        s = {x["id"]: x for x in map(json.loads, r.stdout.splitlines())}
        self.assertEqual(sorted(s), [1, 2, 3, 4, 5])
        self.assertIn("gpu run", s[1]["result"]["instructions"])
        self.assertEqual(len(s[2]["result"]["tools"]), 5)
        self.assertIn("Fila vazia", s[3]["result"]["content"][0]["text"])
        self.assertTrue(s[4]["result"]["isError"])
        self.assertIn("error", s[5])


if __name__ == "__main__":
    unittest.main()
