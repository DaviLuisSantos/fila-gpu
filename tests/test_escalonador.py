"""Quem passa primeiro, sem processo nenhum."""
import unittest

import apoio  # noqa: F401
from fila_gpu import escalonador

AGORA = 1_000_000.0


def t(id_, **k):
    return dict(dict(id=id_, nome=f"t{id_}", tipo=None, estado="esperando", prioridade=1, unidades=1, feitas=0, minutos=10,
                     custo=90, cede=1, frente=0, cedidas=0, parou=0, gasto=0, chegou=AGORA + id_, espera_desde=AGORA,
                     unidade=AGORA, trecho=AGORA), **k)


H = escalonador.Historico()


def feito(**k):
    return dict(dict(tipo=None, nome="outro", minutos=None, unidades=1, feitas=1, gasto=60), **k)


def ids(fila, hist=H, agora=AGORA):
    return [x["id"] for x in escalonador.ordem(fila, hist, agora)]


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
        x = escalonador.Historico([feito(tipo="x", gasto=7)])
        self.assertEqual(escalonador.ritmo(t(1, tipo="x", unidades=2, minutos=2), H), 60)
        self.assertAlmostEqual(escalonador.ritmo(t(1, tipo="x", minutos=None), x), 7)
        self.assertEqual(escalonador.ritmo(t(1, tipo="x", feitas=2, gasto=30), x), 15)
        self.assertIsNone(escalonador.ritmo(t(1, minutos=None), x))

    def test_poucos_exemplos_puxam_e_muitos_mandam(self):
        def previsto(n):
            return escalonador.Historico([feito(tipo="x", gasto=60)] * n).ritmo(t(1, tipo="x", minutos=4))
        self.assertAlmostEqual(previsto(1), 120)  # meio caminho, em proporção, entre 60 e 240
        self.assertLess(previsto(5), 80)

    def test_calibra_o_min_pelos_do_mesmo_tamanho(self):
        h = escalonador.Historico([feito(nome=f"a{i}", minutos=1, gasto=15) for i in range(25)])
        self.assertLess(h.ritmo(t(1, minutos=1)), 20)
        self.assertEqual(h.ritmo(t(1, minutos=40)), 2400)  # curto não ensina nada sobre longo

    def test_familia_ignora_numero_e_parenteses(self):
        f = escalonador.familia
        self.assertEqual({f("Quadros parte5"), f("quadros parte6 (de novo)"), f("Quadros 12")}, {"quadros"})
        self.assertEqual(f("Refazer frase voz vídeo 21"), "refazer frase voz vídeo")
        h = escalonador.Historico([feito(nome="Quadros parte5", gasto=100)] * 5)
        self.assertAlmostEqual(h.ritmo(t(1, nome="Quadros parte6", minutos=None)), 100)
        self.assertIsNone(escalonador.Historico([feito(nome="12")]).ritmo(t(1, nome="13", minutos=None)))  # só número não é família

    def test_quem_passou_da_estimativa_ainda_demora(self):
        roda = t(1, estado="rodando", minutos=10, unidade=AGORA - 800)
        self.assertEqual(escalonador.resto(roda, H, AGORA), 0)  # as decisões não mudam
        self.assertEqual(escalonador.falta_provavel(roda, H, AGORA), 200)
        self.assertEqual(escalonador.previsao(roda, [t(2, minutos=1)], H, AGORA)[0][1:], (200, 260))

    def test_cede_para_o_que_termina_antes_contando_a_recarga(self):
        longo = t(1, estado="rodando", unidades=10, minutos=60)
        self.assertTrue(escalonador.deve_ceder(longo, t(2, minutos=5), H, AGORA))
        quase = t(1, estado="rodando", unidades=10, minutos=6)
        self.assertFalse(escalonador.deve_ceder(quase, t(2, minutos=5), H, AGORA))  # 5 min + 1,5 de recarga > 6
        self.assertFalse(escalonador.deve_ceder(dict(longo, cede=0), t(2, minutos=5), H, AGORA))
        self.assertFalse(escalonador.deve_ceder(dict(longo, cedidas=escalonador.MAX_CEDIDAS), t(2, minutos=5), H, AGORA))

    def test_cede_para_mais_importante_salvo_se_quase_no_fim(self):
        longo = t(1, estado="rodando", unidades=10, minutos=60, cedidas=9)
        self.assertTrue(escalonador.deve_ceder(longo, t(2, prioridade=3, minutos=500), H, AGORA))
        self.assertFalse(escalonador.deve_ceder(longo, t(2, prioridade=0, minutos=1), H, AGORA))
        fim = t(1, estado="rodando", unidades=10, feitas=9, gasto=540)
        self.assertFalse(escalonador.deve_ceder(fim, t(2, prioridade=3), H, AGORA))

    def test_quem_cede_fica_atras_do_escolhido(self):
        longo = t(1, estado="rodando", unidades=10, minutos=60)
        curto = t(2, minutos=5)
        p = escalonador.previsao(longo, [curto], H, AGORA)
        self.assertEqual([(x["id"], round(c), round(e)) for x, c, e in p], [(2, 360, 660), (1, 660, 4350)])

    def test_previsao_soma_na_ordem_e_para_no_desconhecido(self):
        roda = t(1, estado="rodando", minutos=10, unidade=AGORA - 240)
        fila = escalonador.ordem([t(2, minutos=20), t(3, minutos=8), t(4, minutos=None), t(5, prioridade=0)], H, AGORA)
        p = [(x["id"], c, e) for x, c, e in escalonador.previsao(roda, fila, H, AGORA)]
        self.assertEqual(p, [(3, 360, 840), (2, 840, 2040), (4, 2040, None), (5, None, None)])

    def test_carona_so_para_curto_que_cabe_e_nao_e_menos_importante(self):
        def quem(*fila, roda={}, livre=6000, falta_ocupar=0):
            longo = t(1, **dict(dict(estado="rodando", minutos=30, cede=0), **roda))
            r = escalonador.carona(longo, list(fila), H, AGORA, livre, falta_ocupar, lambda x: x["vram"])
            return r and r["id"]
        curto = t(3, minutos=2, vram=2000)
        self.assertEqual(quem(curto), 3)
        self.assertEqual(quem(t(2, minutos=1, vram=5500), curto), 3)              # o primeiro não cabe, o segundo sim
        self.assertIsNone(quem(curto, falta_ocupar=3500))                         # o longo ainda vai ocupar
        self.assertIsNone(quem(curto, livre=2900))                                # sem folga
        self.assertIsNone(quem(curto, roda=dict(minutos=5)))                      # falta pouco: espera
        self.assertIsNone(quem(t(3, minutos=6, vram=2000), roda=dict(minutos=600)))  # longo demais para rodar junto
        self.assertIsNone(quem(t(3, minutos=None, vram=2000)))
        self.assertIsNone(quem(t(3, minutos=2, vram=0)))
        self.assertIsNone(quem(t(3, minutos=2, vram=2000, prioridade=0)))         # menos importante que quem roda
        self.assertIsNone(quem(t(2, minutos=20, vram=9000, prioridade=2), curto))  # nem que o próximo
        self.assertIsNone(quem(curto, roda=dict(cede=1, custo=30)))               # vai receber a placa inteira


if __name__ == "__main__":
    unittest.main()
