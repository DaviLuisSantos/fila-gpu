"""A telemetria: o que cada trabalho grava de si mesmo e o que o relatório tira disso."""
import os
import time
import unittest
from unittest import mock

from apoio import ComProcessos

from fila_gpu import banco, telemetria, turno


def feito(id_, **k):
    return dict(dict(id=id_, nome="Voz", tipo=None, estado="fim", vram=None, pico=None, minutos=None, gasto=100,
                     chegou=1000, comecou=1000, terminou=1100, medicao=None), **k)


def medicao(**k):
    return dict(dict(segundos=600, gpu=95, watts=150, cpu=20, nucleos=0.5, disco=1, temp_max=70, vram_max=6000, total_mb=12000,
                     ram_max=9000, compartilhada_max=100, wh=25), **k)


def tipos(trabalhos):
    return [a["tipo"] for a in telemetria.achados(trabalhos)]


class Achados(unittest.TestCase):
    def test_sem_nada_a_dizer(self):
        self.assertEqual(telemetria.achados([]), [])
        self.assertEqual(tipos([feito(i, vram=5000, pico=4800, medicao=medicao()) for i in range(3)]), [])

    def test_vram_pedida_demais(self):
        a, = telemetria.achados([feito(i, vram=8000, pico=p) for i, p in enumerate((3000, 3100, 2900))])
        self.assertEqual(a["tipo"], "vram_demais")
        self.assertIn("--vram 3500", a["sugestao"])
        self.assertEqual(tipos([feito(i, vram=8000, pico=3000) for i in range(2)]), [])  # poucas vezes para afirmar

    def test_vram_pedida_de_menos(self):
        a, = telemetria.achados([feito(i, vram=3000, pico=6000) for i in range(2)])
        self.assertEqual(a["tipo"], "vram_de_menos")
        self.assertIn("--vram 6000", a["sugestao"])

    def test_vale_o_pedido_mais_recente(self):
        self.assertEqual(tipos([feito(1, vram=8000, pico=3000), feito(2, vram=8000, pico=3000), feito(3, vram=3300, pico=3000)]), [])

    def test_gargalo(self):
        for causa, m in (("transbordou", dict(vram_max=11800, compartilhada_max=3000)), ("disco", dict(disco=300)),
                         ("processador inteiro", dict(cpu=95)), ("processador", dict(nucleos=1.1)), ("lote", dict(nucleos=0.1))):
            a, = telemetria.achados([feito(1, medicao=medicao(gpu=40, **m))])
            self.assertEqual(a["tipo"], "gargalo")
            self.assertIn(causa, a["texto"] + a["sugestao"])
        self.assertEqual(tipos([feito(1, medicao=medicao(gpu=40, segundos=20))]), [])  # medição curta demais

    def test_media_pesa_pelo_tempo(self):
        self.assertEqual(tipos([feito(1, medicao=medicao(gpu=10, segundos=60)), feito(2, medicao=medicao(gpu=95, segundos=6000))]), [])

    def test_quente_e_falhas(self):
        self.assertEqual(tipos([feito(1, medicao=medicao(temp_max=86))]), ["quente"])
        self.assertEqual(tipos([feito(1), feito(2, estado="erro"), feito(3, estado="erro"), feito(4, estado="morto")]), ["falhas"])

    def test_nomes_que_nao_se_repetem(self):
        soltos = [feito(i, nome=f"Clipe {chr(97 + i) * 3}", minutos=10, gasto=100) for i in range(12)]
        self.assertEqual(tipos(soltos), ["sem_tipo"])
        self.assertEqual(tipos([dict(t, tipo="clipe") for t in soltos]), [])
        self.assertEqual(tipos([dict(t, nome=f"Clipe {t['id']}") for t in soltos]), [])  # só muda o número: a fila aprende
        self.assertEqual(tipos([dict(t, gasto=590) for t in soltos]), [])  # sem tipo, mas a estimativa acertou


class Grava(ComProcessos):
    def test_amostras_viram_resumo(self):
        for seg, uso, temp in ((5, 40, 60), (5, 80, 71)):
            telemetria.grava(7, dict(gpu=uso, vram=6000, total_mb=12000, temp=temp, watts=100, cpu=10, ram=8000, nucleos=1.0, disco=2,
                                     compartilhada=50), seg)
        r = telemetria.resumos()[7]
        self.assertEqual((r["segundos"], r["gpu"], r["temp_max"], r["vram_max"]), (10, 60, 71, 6000))
        self.assertAlmostEqual(r["wh"], 100 * 10 / 3600)
        self.assertEqual([p[1] for p in telemetria.recentes(600)], [40, 80])

    def test_sensor_ausente_nao_vira_zero(self):
        telemetria.grava(1, dict(gpu=50, vram=1, total_mb=2, temp=None, watts=None, cpu=None, ram=1, nucleos=0, disco=0, compartilhada=0), 5)
        r = telemetria.resumos()[1]
        self.assertIsNone(r["temp_max"])
        self.assertIsNone(r["watts"])
        self.assertIsNone(r["cpu"])

    def test_apaga_amostra_velha_e_guarda_o_resumo(self):
        d = dict(gpu=50, vram=1, total_mb=2, temp=1, watts=1, cpu=1, ram=1, nucleos=0, disco=0, compartilhada=0)
        with mock.patch.object(telemetria.time, "time", return_value=time.time() - 31 * 86400):
            telemetria.grava(1, d, 5)
        telemetria.limpa()
        self.assertEqual(telemetria.recentes(90 * 86400), [])
        self.assertIn(1, telemetria.resumos())

    def test_trabalho_mede_a_si_mesmo_so_enquanto_roda(self):
        with mock.patch.dict(os.environ, FILA_GPU_AMOSTRA="0.2"):
            with turno.vez("mede", tipo="t", minutos=1) as v:
                self.ate(lambda: v.id in telemetria.resumos())
                with banco.tx() as con:
                    banco.muda(con, v.id, estado="travado")
                self.assertFalse(v._em_uso())
                with banco.tx() as con:
                    banco.muda(con, v.id, estado="rodando")
                    self.assertTrue(con.execute("SELECT 1").fetchone())
                self.assertTrue(v._em_uso())
                with banco.tx() as con:
                    con.execute("INSERT INTO congelados (pid, criado, nome, desde) VALUES (?, 0, 'x', 0)", (v.pid,))
                self.assertFalse(v._em_uso())
                with banco.tx() as con:
                    con.execute("DELETE FROM congelados")
        t = telemetria.historico()[0]
        self.assertEqual((t["nome"], t["estado"], t["medicao"]["total_mb"]), ("mede", "fim", 12000))
        self.assertIn("1 trabalho", telemetria.relatorio())

    def test_falha_ao_medir_nao_derruba(self):
        with mock.patch.dict(os.environ, FILA_GPU_AMOSTRA="0.2"), mock.patch.object(telemetria, "grava", side_effect=OSError) as g:
            with turno.vez("firme", minutos=1):
                self.ate(lambda: g.called)
        self.assertEqual(telemetria.historico()[0]["estado"], "fim")

    def test_relatorio_vazio(self):
        self.assertIn("Nenhum trabalho", telemetria.relatorio())


if __name__ == "__main__":
    unittest.main()
