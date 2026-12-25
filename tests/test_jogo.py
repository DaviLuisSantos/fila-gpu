"""Modo jogo."""
import os
import sqlite3
import subprocess
import sys
import time
import unittest
from unittest import mock

from apoio import RAIZ, ComProcessos
from fila_gpu import banco, consulta, jogo


class Jogo(ComProcessos):
    def joga(self):
        self.addCleanup(jogo.desliga)  # antes de apagar a pasta: solta quem ficou congelado e encerra a vigia
        return jogo.liga()

    def test_jogo_congela_quem_nao_sabe_ceder_e_volta_de_onde_parou(self):
        conta = "import time,sys\nfor i in range(40):\n    open(sys.argv[1],'a').write('x\\n'); time.sleep(0.1)"
        p = subprocess.Popen([sys.executable, str(RAIZ / "gpu.py"), "run", "--nome", "x", "--vram", "0", "--", sys.executable, "-c", conta, str(self.diario)])
        self.ate(lambda: len(self.linhas()) > 3)
        self.assertIn("Congelados", self.joga())
        n = len(self.linhas())
        self.solta("with vez('outro'): nota('outro')\n")
        self.ate(lambda: consulta.status()["fila"] and consulta.status()["fila"][0]["motivo"])
        time.sleep(1.5)
        self.assertEqual(len(self.linhas()), n)
        s = consulta.status()
        self.assertTrue(s["rodando"]["congelado"])
        self.assertIn("MODO JOGO", consulta.texto(s))
        self.assertIn("já estava ligado", jogo.liga())
        self.assertIn("desligado", jogo.desliga())
        self.assertEqual(p.wait(20), 0)
        self.fecha()
        self.assertEqual(self.linhas(), ["x"] * 40 + ["outro"])
        x = next(u for u in consulta.status()["ultimos"] if u["nome"] == "x")
        self.assertLess(x["durou_s"], 7)

    def test_jogo_espera_quem_sabe_ceder_soltar_a_memoria(self):
        self.solta("with vez('partes', unidades=9, minutos=9) as v:\n    for i in range(9):\n"
                   "        if v.ceder(lambda: nota('solta')): nota('volta')\n        nota('p'); time.sleep(0.5); v.progresso()\n")
        self.ate(lambda: "p" in self.linhas())
        self.assertNotIn("Congelados", self.joga())
        self.assertEqual(self.linhas()[-1], "solta")
        self.assertIsNone(consulta.status()["rodando"])
        time.sleep(1)
        self.assertEqual(self.linhas()[-1], "solta")
        jogo.desliga()
        self.fecha()
        self.assertEqual((self.linhas().count("p"), self.linhas().count("volta")), (9, 1))

    def test_jogo_congela_modelo_de_fora_e_poupa_o_resto(self):
        ps = [self.solta(f"while True:\n    nota('{n}'); time.sleep(0.1)\n") for n in "ab"]
        self.ate(lambda: {"a", "b"} <= set(self.linhas()))
        fora = [("python.exe (WanGP)", ps[0].pid, 4000), ("jogo.exe", ps[1].pid, 6000)]
        with mock.patch.dict(os.environ, FILA_GPU_FORA=""), mock.patch.object(jogo, "de_fora", lambda *a: fora), mock.patch.object(jogo, "em_segundo_plano"):
            self.joga()
            jogo.aperta()  # segunda passada não congela de novo: um "volta" solta tudo
        n = self.linhas().count("a")
        m = self.linhas().count("b")
        self.ate(lambda: self.linhas().count("b") > m + 5)
        self.assertEqual(self.linhas().count("a"), n)
        jogo.desliga()
        self.ate(lambda: self.linhas().count("a") > n + 3)
        for p in ps:
            p.kill(), p.wait(), p.stderr.close()

    def test_jogo_solta_e_tenta_de_novo_quem_parou_lendo_o_banco(self):
        self.solta("with vez('leitor', cede=False):\n    nota('entrou')\n    time.sleep(6)\n")
        self.ate(lambda: self.linhas() == ["entrou"])
        leitura, vezes, de_verdade = sqlite3.connect(banco.arquivo(), isolation_level=None), [], jogo.suspende
        self.addCleanup(leitura.close)

        def suspende(pid, sim=True):  # na primeira vez, o processo para com uma leitura aberta
            vezes.append(sim)
            if len(vezes) == 1:
                leitura.execute("BEGIN")
                leitura.execute("SELECT * FROM trabalhos").fetchone()
            elif not sim and leitura.in_transaction:
                leitura.execute("ROLLBACK")
            de_verdade(pid, sim)

        with mock.patch.object(jogo, "suspende", suspende):
            t0 = time.time()
            self.assertIn("Congelados", self.joga())
            self.assertLess(time.time() - t0, 10)
            self.assertEqual(vezes, [True, False, True])
        jogo.desliga()
        self.fecha()

    def test_jogo_congela_tambem_quem_esta_de_carona(self):
        self.solta("with vez('longo', minutos=30, vram=5000, cede=False):\n    nota('longo')\n    time.sleep(5)\n")
        self.ate(lambda: self.linhas() == ["longo"])
        self.solta("with vez('curto', minutos=1, vram=3000):\n    for i in range(20): nota('c'); time.sleep(0.1)\n")
        self.ate(lambda: "c" in self.linhas())
        self.joga()
        n = len(self.linhas())
        time.sleep(1)
        self.assertEqual(len(self.linhas()), n)
        jogo.desliga()
        self.fecha()
        self.assertEqual(self.linhas().count("c"), 20)

    def test_jogo_religado_no_meio_do_congelamento_nao_perde_a_conta(self):
        p = self.solta("while True:\n    nota('a'); time.sleep(0.05)\n")
        self.ate(lambda: self.linhas())
        paradas, de_verdade, tx = [], jogo.suspende, jogo.tx

        def religa(*a, **k):  # entre anotar e congelar, o usuário desliga e liga de novo
            if k.get("so_tranca") and not paradas:
                paradas.append(0)
                jogo.desliga()
                with tx() as con:
                    con.execute("INSERT INTO jogo VALUES (?)", (time.time(),))
            return tx(*a, **k)

        def suspende(pid, sim=True):
            paradas.append(1 if sim else -1)
            de_verdade(pid, sim)

        self.addCleanup(lambda: [de_verdade(p.pid, False) for _ in range(3)])
        fora = [("python.exe", p.pid, 4000)]
        with mock.patch.dict(os.environ, FILA_GPU_FORA=""), mock.patch.object(jogo, "de_fora", lambda *a: fora), \
                mock.patch.object(jogo, "em_segundo_plano"), mock.patch.object(jogo, "tx", religa), mock.patch.object(jogo, "suspende", suspende):
            self.joga()
            jogo.aperta()
            self.assertEqual(paradas.count(1), 1)  # suspender duas vezes exigiria soltar duas
            jogo.desliga()
        n = len(self.linhas())
        self.ate(lambda: len(self.linhas()) > n + 3)
        p.kill(), p.wait(), p.stderr.close()

    def test_jogo_nao_trava_o_banco_com_quem_grava_sem_parar(self):
        self.solta("with vez('grava', unidades=10**6, cede=False) as v:\n    fim = time.time() + 6\n    while time.time() < fim: v.progresso()\n")
        self.ate(lambda: consulta.status()["rodando"])
        for _ in range(5):
            self.joga()
            t0 = time.time()
            with banco.tx() as con:
                con.execute("UPDATE trabalhos SET motivo=NULL")
            self.assertLess(time.time() - t0, 2)
            jogo.desliga()
        self.fecha()


if __name__ == "__main__":
    unittest.main()
