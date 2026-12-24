"""A fila com processos de verdade disputando a vez."""
import os
import shutil
import subprocess
import sys
import time
import unittest

from apoio import RAIZ, ComProcessos
from fila_gpu import banco, consulta, turno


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
        dono = self.solta("with vez('dono', minutos=9, cede=False):\n    nota('dono')\n    time.sleep(3)\n")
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
        dono.wait()
        self.fecha()
        self.assertEqual([x for x in self.linhas() if x != "fora-a"], ["dono", "d", "c", "b"])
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
            self.assertGreater(banco.le(con, time.time())[2]["x"], 0)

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

    @unittest.skipUnless(shutil.which("nvidia-smi"), "sem placa NVIDIA")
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
