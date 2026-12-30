"""A fila com processos de verdade disputando a vez."""
import os
import subprocess
import sys
import time
import unittest
from unittest import mock

from apoio import RAIZ, ComProcessos
from fila_gpu import banco, consulta, travado, turno, voicestudio


class Fila(ComProcessos):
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
        dono = self.solta("with vez('dono', minutos=9, cede=False):\n    nota('dono')\n    ate('vai')\n")
        self.ate(lambda: self.linhas() == ["dono"])
        for n, m in (("a", 1), ("b", 2), ("c", 3), ("d", 4)):
            self.solta(f"from fila_gpu import Cancelado\ntry:\n    with vez('{n}', minutos={m}): nota('{n}')\n"
                       f"except Cancelado: nota('fora-{n}')\n")
        self.ate(lambda: len(consulta.status()["fila"]) == 4)
        num = {x["nome"]: x["id"] for x in consulta.status()["fila"]}
        consulta.ajusta(num["c"], "prioridade", "alta")
        consulta.ajusta(num["d"], "frente")
        consulta.ajusta(num["a"], "cancelar")
        self.assertEqual([x["nome"] for x in consulta.status()["fila"]], ["d", "c", "b"])
        with self.assertRaises(ValueError):
            consulta.ajusta(consulta.status()["rodando"]["id"], "cancelar")
        with open(self.diario, "a") as d:
            d.write("vai\n")
        dono.wait()
        self.fecha()
        self.assertEqual([x for x in self.linhas() if x != "fora-a"], ["dono", "vai", "d", "c", "b"])
        self.assertIn("fora-a", self.linhas())

    def test_parado_com_modelo_carregado_nao_conta_tempo_e_aceita_mais(self):
        with turno.vez("morno", tipo="m", unidades=2) as v:
            v.progresso(2)
            with banco.tx() as con:
                banco.muda(con, v.id, gasto=10, trecho=time.time() - 500)
            self.assertFalse(v.alguem_espera())
            v.acrescenta(3)
            self.assertLess(consulta.status()["rodando"]["rodando_ha_s"], 13)
            v.progresso(3)
            with banco.tx() as con:
                banco.muda(con, v.id, trecho=time.time() - 500)
        self.assertLess(consulta.status()["ultimos"][0]["durou_s"], 13)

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
        self.assertIn("morto", [x["estado"] for x in consulta.status()["ultimos"]])

    def test_filho_usa_a_vez_do_pai_e_historico_aprende(self):
        self.solta("import subprocess\nwith vez('pai', tipo='x', unidades=2) as v:\n"
                   f"    subprocess.run([sys.executable, r'{RAIZ / 'gpu.py'}', 'run', '--nome', 'filho', '--', sys.executable, '-c', 'pass'], check=True, timeout=15)\n"
                   "    v.progresso(); v.progresso(); nota('ok')\nassert 'FILA_GPU_VEZ' not in os.environ\n")
        self.fecha()
        s = consulta.status()
        self.assertEqual([x["nome"] for x in s["ultimos"]], ["pai"])
        with banco.tx() as con:
            self.assertGreater(banco.le(con, time.time())[2].ritmo(dict(tipo="x", nome="", minutos=None, unidades=1)), 0)

    def test_run_devolve_o_codigo_e_segura_a_vez_se_o_gpu_run_for_morto(self):
        cmd = [sys.executable, str(RAIZ / "gpu.py"), "run", "--nome", "x", "--vram", "0", "--", sys.executable, "-c"]
        self.assertEqual(subprocess.run(cmd + ["raise SystemExit(7)"]).returncode, 7)
        self.assertEqual(consulta.status()["ultimos"][0]["estado"], "erro")
        p = subprocess.Popen(cmd + ["import time; time.sleep(3)"])
        self.ate(lambda: (consulta.status()["rodando"] or {}).get("pid") not in (None, p.pid))
        p.kill()
        p.wait()
        self.assertEqual(consulta.status()["rodando"]["nome"], "x")
        self.ate(lambda: consulta.status()["rodando"] is None)

    def test_curto_pega_carona_so_se_couber(self):
        self.solta("with vez('longo', minutos=30, vram=5000, cede=False):\n    nota('longo')\n    ate('fim-curto')\n    nota('fim-longo')\n")
        self.ate(lambda: self.linhas() == ["longo"])
        self.solta("with vez('gordo', minutos=1, vram=4500): nota('gordo')\n")
        self.ate(lambda: consulta.status()["fila"])
        self.solta("import subprocess\nwith vez('curto', minutos=1, vram=3000):\n    nota('curto')\n    time.sleep(1.5)\n"
                   f"    subprocess.run([sys.executable, r'{RAIZ / 'gpu.py'}', 'run', '--nome', 'filho', '--', sys.executable, '-c', 'pass'], check=True, timeout=15)\n"
                   "    nota('fim-curto')\n")
        self.ate(lambda: "curto" in self.linhas())
        s = consulta.status()
        self.assertEqual((s["rodando"]["nome"], [t["nome"] for t in s["de_carona"]], [t["nome"] for t in s["fila"]]), ("longo", ["curto"], ["gordo"]))
        self.assertIn("Junto, por ser curto: #3 curto", consulta.texto(s))
        self.fecha()
        self.assertEqual(self.linhas(), ["longo", "curto", "fim-curto", "fim-longo", "gordo"])

    def test_o_proximo_espera_a_carona_se_a_memoria_nao_der(self):
        self.solta("with vez('longo', minutos=30, vram=5000, cede=False):\n    nota('longo')\n    ate('todos')\n    nota('fim-longo')\n")
        self.ate(lambda: self.linhas() == ["longo"])
        self.solta("with vez('curto', minutos=1, vram=3000):\n    nota('curto')\n    ate('fim-longo')\n    time.sleep(1.5)\n    nota('fim-curto')\n")
        self.ate(lambda: "curto" in self.linhas())
        self.solta("with vez('grande', minutos=20, vram=8000): nota('grande')\n")
        self.solta("with vez('sem-conta', minutos=30): nota('sem-conta')\n")
        self.ate(lambda: len(consulta.status()["fila"]) == 2)
        with open(self.diario, "a") as d:
            d.write("todos\n")
        self.fecha()
        self.assertEqual(self.linhas(), ["longo", "curto", "todos", "fim-longo", "fim-curto", "grande", "sem-conta"])

    def test_mede_o_pico_e_passa_a_reservar_o_que_foi_usado(self):
        with mock.patch.object(turno, "vram_da_familia", lambda pid: 6100), turno.vez("guloso", vram=2000):
            time.sleep(1.5)
        s = consulta.status()
        self.assertIn("usou até 6.0 GB e pediu 2.0", consulta.texto(s))
        with banco.tx() as con:
            self.assertEqual(banco.precisa(con, dict(nome="guloso", tipo=None, vram=2000)), 6100)
            self.assertEqual(banco.precisa(con, dict(nome="outro", tipo=None, vram=2000)), 2000)

    def test_nome_repetido_corrige_a_estimativa_aos_poucos(self):
        previstos = []
        for n in range(4):
            with banco.tx() as con:
                previstos.append(banco.le(con, time.time())[2].ritmo(dict(tipo=None, nome="repetido", minutos=60, unidades=1)))
            with turno.vez("repetido", minutos=60):
                pass
        self.assertEqual(previstos[0], 3600)
        self.assertEqual(previstos, sorted(previstos, reverse=True))
        self.assertLess(previstos[3], 36)

    def test_banco_da_versao_anterior_ganha_a_coluna_nova(self):
        with banco.tx() as con:
            con.execute("ALTER TABLE trabalhos DROP COLUMN pico")
        with turno.vez("novo"):
            pass
        self.assertEqual(consulta.status()["ultimos"][0]["pico_mb"], None)

    def test_voice_studio_fechado_nao_atrasa_quem_comeca(self):
        with mock.patch.object(voicestudio, "URL", "http://127.0.0.1:9"):
            t0 = time.time()
            self.assertFalse(voicestudio.gerando())
            self.assertLess(time.time() - t0, 1)

    def test_quem_nao_cabe_nao_trava_quem_cabe(self):
        self.solta("with vez('enorme', minutos=1, vram=11000): nota('enorme')\n")
        self.ate(lambda: consulta.status()["fila"] and consulta.status()["fila"][0]["motivo"])
        self.solta("with vez('cabe', minutos=5, vram=4000): nota('cabe')\n")
        self.ate(lambda: self.linhas() == ["cabe"])
        self.assertEqual(consulta.status()["fila"][0]["nome"], "enorme")
        self.vivos[0].kill()
        self.vivos[0].wait()
        self.vivos.pop(0).stderr.close()
        self.fecha()

    def test_travado_perde_a_vez_e_volta_quando_acorda(self):
        with mock.patch.dict(os.environ, FILA_GPU_PARADO="1.5"):
            self.solta("with vez('trava', unidades=2, minutos=0.001) as v:\n    nota('trava')\n    ate('acorda')\n    v.progresso()\n    nota('voltou')\n")
            self.ate(lambda: self.linhas() == ["trava"])
            self.solta("with vez('outro', minutos=1, vram=2000):\n    nota('outro')\n    ate('acorda')\n    time.sleep(1)\n    nota('fim-outro')\n")
            self.ate(lambda: "outro" in self.linhas())
        s = consulta.status()
        self.assertEqual((s["rodando"]["nome"], [t["nome"] for t in s["travados"]]), ("outro", ["trava"]))
        self.assertIn(f"/PID {self.vivos[0].pid}", consulta.texto(s))
        with open(self.diario, "a") as d:
            d.write("acorda\n")
        self.fecha()
        self.assertEqual(self.linhas(), ["trava", "outro", "acorda", "fim-outro", "voltou"])
        self.assertEqual([t["estado"] for t in consulta.status()["ultimos"]], ["fim", "fim"])

    def test_atrasado_mas_trabalhando_nao_perde_a_vez(self):
        with mock.patch.dict(os.environ, FILA_GPU_PARADO="1.5"):
            self.solta("with vez('lento', minutos=0.001, cede=False):\n    nota('lento')\n    fim = time.time() + 6\n    while time.time() < fim: pass\n    nota('fim-lento')\n")
            self.ate(lambda: self.linhas() == ["lento"])
            self.solta("with vez('outro', minutos=1): nota('outro')\n")
        self.fecha()
        self.assertEqual(self.linhas(), ["lento", "fim-lento", "outro"])

    def test_parado_enquanto_o_voice_studio_gera_nao_e_travado(self):
        with turno.vez("voz", minutos=0.001) as v, mock.patch.multiple(travado, MEDE_A_CADA=0.1, LIMITE=0.5, NO_PRAZO=0.5), \
                mock.patch.object(travado, "esforco", lambda pid: 7):
            with mock.patch.object(voicestudio, "gerando", lambda: True):
                for _ in range(10):
                    time.sleep(0.12)
                    travado.observa()
                self.assertEqual(consulta.status()["rodando"]["nome"], "voz")
            for _ in range(10):
                time.sleep(0.12)
                travado.observa()
            self.assertEqual([t["nome"] for t in consulta.status()["travados"]], ["voz"])
            with mock.patch.object(travado, "esforco", lambda pid: 99):  # acordou e ninguém está com a vez
                time.sleep(0.12)
                travado.observa()
            self.assertEqual(consulta.status()["rodando"]["id"], v.id)

    def test_falta_de_memoria_segura_e_mostra_o_motivo(self):
        self.solta("with vez('grande', vram=10**7): nota('nunca')\n")
        self.ate(lambda: consulta.status()["fila"] and consulta.status()["fila"][0]["motivo"])
        self.assertIn("precisa de", consulta.texto(consulta.status()))
        consulta.ajusta(consulta.status()["fila"][0]["id"], "cancelar")
        self.assertNotEqual(self.vivos[0].wait(15), 0)
        self.vivos.pop().stderr.close()
        self.assertEqual(self.linhas(), [])


if __name__ == "__main__":
    unittest.main()
