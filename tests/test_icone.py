"""O ícone da bandeja: o que ele mostra e a garantia de um só. A tela em si não é testada aqui."""
import gc
import os
import queue
import subprocess
import sys
import threading
import time
import unittest
import winreg
from unittest import mock

from apoio import RAIZ, ComProcessos

from fila_gpu import consulta, icone, jogo


def trabalho(**k):
    return dict(dict(id=1, nome="Voz", prioridade="normal", unidades=1, feitas=0, falta_s=600, rodando_ha_s=200,
                     passou_da_estimativa=False, motivo=None, comeca_em_s=60, termina_em_s=120), **k)


def estado(**k):
    return dict(dict(jogo=None, rodando=None, travados=[], fila=[], ultimos=[]), **k)


def saiu(id_, estado="fim", **k):
    return dict(dict(id=id_, nome="Voz", estado=estado, durou_s=900, correu_s=900), **k)


class Mostra(unittest.TestCase):
    def test_resumo(self):
        self.assertEqual(icone.resumo(estado()), "Fila da GPU: ninguém esperando\nNada rodando")
        s = estado(rodando=trabalho(), fila=[trabalho(id=2), trabalho(id=3)])
        self.assertEqual(icone.resumo(s), "Fila da GPU: 2 esperando\nRodando: Voz, faltam 10 min")

    def test_resumo_cabe_no_limite_do_windows(self):
        s = estado(rodando=trabalho(nome="x" * 300), travados=[{}], jogo={"ha_s": 1})
        self.assertEqual(len(icone.resumo(s)), 127)
        self.assertTrue(icone.resumo(s).endswith("…, faltam 10 min"))

    def test_resumo_com_sensores(self):
        s = estado(sensores=dict(usada_mb=11776, total_mb=12288, temp=74), rodando=trabalho(nome="x" * 300))
        self.assertIn("\nVRAM 11.5 de 12 GB, 74 °C\n", icone.resumo(s))
        self.assertEqual(len(icone.resumo(s)), 127)

    def test_novidades(self):
        vistos = set()
        self.assertEqual(icone.novidades(vistos, estado(ultimos=[saiu(1)], travados=[trabalho(id=9)])), [])  # ao abrir, nada é novo
        self.assertEqual(icone.novidades(vistos, estado(ultimos=[saiu(1)], travados=[trabalho(id=9)])), [])
        s = estado(ultimos=[saiu(6, "cancelado"), saiu(5, "erro", durou_s=5, correu_s=5), saiu(4, "morto", durou_s=0), saiu(3, "erro"),
                            saiu(2), saiu(1)])
        self.assertEqual([n[0] for n in icone.novidades(vistos, s)], ["Trabalho terminado", "Trabalho deu erro", "Trabalho encerrado no meio"])
        self.assertEqual(icone.novidades(vistos, s), [])
        self.assertEqual(icone.novidades(vistos, estado(ultimos=[saiu(7, durou_s=30)])), [])  # curto
        self.assertEqual([n[0] for n in icone.novidades(vistos, estado(travados=[trabalho(id=9)]))], ["Parece travado"])

    def test_novidades_com_a_fila_vazia_no_comeco(self):
        vistos = set()
        icone.novidades(vistos, estado())
        self.assertEqual(len(icone.novidades(vistos, estado(ultimos=[saiu(1)]))), 1)

    def test_tracos(self):
        self.assertEqual(icone.tracos([(0, 50), (50, 0), (60, 100)], 100, 100, 10, segundos=100), [[50, 10, 60, 0]])  # o ponto solto some
        self.assertEqual(icone.tracos([(-50, 50), (-40, 50)], 100, 100, 10, segundos=100), [])

    def test_linhas_do_historico(self):
        t = dict(id=3, nome="Voz", estado="fim", vram=2048, pico=None, minutos=2, gasto=60, chegou=0, comecou=30, terminou=90, medicao=dict(gpu=71.6))
        linha = icone.linhas_historico([t])["3"]
        self.assertEqual((linha[0], linha[1], *linha[3:]), ("#3 Voz", "ok", "30 s", "2 min", "1 min", "2.0", "–", "72%"))
        fora = icone.linhas_historico([dict(t, estado="cancelado", comecou=None, gasto=0, medicao=None)])["3"]
        self.assertEqual((fora[1], fora[3], fora[5], fora[8]), ("cancelado", "–", "–", "–"))

    def test_cor(self):
        self.assertEqual(icone.cor(estado()), icone.CINZA)
        self.assertEqual(icone.cor(estado(rodando=trabalho())), icone.VERDE)
        self.assertEqual(icone.cor(estado(rodando=trabalho(), jogo={"ha_s": 1})), icone.LARANJA)
        self.assertEqual(icone.cor(estado(travados=[{}], jogo={"ha_s": 1})), icone.VERMELHO)

    def test_andamento(self):
        self.assertEqual(icone.andamento(trabalho(unidades=4, feitas=1)), 25)
        self.assertEqual(icone.andamento(trabalho()), 25)
        self.assertIsNone(icone.andamento(trabalho(falta_s=None)))

    def test_tabela(self):
        s = estado(fila=[trabalho(id=7), trabalho(id=8, motivo="falta memória")])
        self.assertEqual(icone.tabela(s), [("1º", "#7 Voz", "normal", "1 min", "2 min"), ("2º", "#8 Voz", "normal", "falta memória", "")])

    def test_desenho(self):
        feitos = {icone.desenho(n, icone.VERDE) for n in range(100)}
        self.assertEqual(len(feitos), 100)
        self.assertEqual({len(d) for d in feitos}, {32 * 32 * 4})
        self.assertEqual(icone.desenho(500, icone.VERDE), icone.desenho(99, icone.VERDE))


class BotaoJogo(ComProcessos):
    def janela(self):
        """A janela de verdade, escondida, com um ícone que não vai para a bandeja."""
        try:
            j = icone.Janela(icone.Icone(queue.Queue()), queue.Queue())
        except Exception as e:  # sem área de trabalho
            self.skipTest(str(e))
        self.addCleanup(self.fecha_janela, j)
        return j

    @staticmethod
    def fecha_janela(j):
        try:
            j.tk.destroy()
        except Exception:  # já fechada pelo Sair
            pass
        j.__dict__.clear()
        gc.collect()  # aqui, e não numa outra linha de execução: o Tcl derruba o processo

    def anda(self, j, cond, seg=10):
        fim = time.time() + seg
        while not cond():
            self.assertLess(time.time(), fim, j.botao.cget("text"))
            j.tk.update()
            time.sleep(0.02)

    def test_texto(self):
        self.assertEqual(icone.botao_jogo(None), ("Modo jogo", False))
        self.assertEqual(icone.botao_jogo(False), ("Ligar modo jogo", True))
        self.assertEqual(icone.botao_jogo(True), ("Desligar modo jogo", True))
        self.assertEqual(icone.botao_jogo(False, True), ("Liberando a placa…", False))
        self.assertEqual(icone.botao_jogo(True, False), ("Devolvendo a placa…", False))

    def test_um_clique_liga_e_outro_desliga(self):
        self.addCleanup(jogo.desliga)
        j = self.janela()
        j.icone.jogo = False
        j.mostra(consulta.status())
        j._atende()
        j.botao.invoke()
        self.assertEqual((j.botao.cget("text"), str(j.botao.cget("state"))), ("Liberando a placa…", "disabled"))
        self.anda(j, lambda: j.icone.mudando is None)
        self.assertTrue(consulta.status()["jogo"])
        self.assertEqual(j.botao.cget("text"), "Desligar modo jogo")
        j.botao.invoke()
        self.anda(j, lambda: j.icone.mudando is None)
        self.assertFalse(consulta.status()["jogo"])
        self.assertEqual(j.botao.cget("text"), "Ligar modo jogo")

    def test_erro_aparece_e_sair_espera_terminar(self):
        j = self.janela()
        j.icone.jogo, j.icone.tira = False, mock.Mock()
        j._botao()
        solta = threading.Event()

        def falha():
            solta.wait(10)
            raise RuntimeError("banco ocupado")
        with mock.patch.object(jogo, "liga", falha), mock.patch.object(j, "_avisa") as avisa, mock.patch.object(j, "abre") as abre:
            j._atende()
            j.botao.invoke()
            j.pedidos.put("sair")
            self.anda(j, lambda: j.saindo)
            j.icone.tira.assert_not_called()
            solta.set()
            fim = time.time() + 10
            while not j.icone.tira.called and time.time() < fim:
                j.tk.update()
        avisa.assert_called_once_with("Não consegui ligar o modo jogo: banco ocupado")
        j.icone.tira.assert_called_once()
        abre.assert_called_once()


class Abas(BotaoJogo):
    test_texto = test_um_clique_liga_e_outro_desliga = test_erro_aparece_e_sair_espera_terminar = None

    def test_botoes_mexem_no_trabalho_escolhido(self):
        self.solta("with vez('dono', minutos=9, cede=False):\n    nota('dono')\n    ate('vai')\n")
        self.ate(lambda: self.linhas() == ["dono"])
        for n in "ab":
            self.solta(f"from fila_gpu import Cancelado\ntry:\n    with vez('{n}', minutos=1): nota('{n}')\nexcept Cancelado: nota('fora')\n")
            self.ate(lambda: len(consulta.status()["fila"]) == "ab".index(n) + 1)
        j = self.janela()
        j.mostra(consulta.status())
        self.assertEqual(str(j.acoes[0].cget("state")), "disabled")
        b = next(i for i in j.lista.get_children() if j.lista.set(i, "nome").endswith(" b"))
        j.lista.selection_set(b)
        j.tk.update()
        self.assertEqual(str(j.acoes[0].cget("state")), "normal")
        j._atende()
        j.acoes[0].invoke()
        self.anda(j, lambda: "é o próximo" in j.feito.cget("text"))
        j.mostra(consulta.status())
        self.assertEqual((j.lista.get_children()[0], j.lista.selection()), (b, (b,)))  # mudou de lugar e continua escolhido
        j.pergunta = lambda *_, **__: False
        j.acoes[2].invoke()
        self.assertEqual(len(consulta.status()["fila"]), 2)
        j.pergunta = lambda *_, **__: True
        j.acoes[2].invoke()
        self.anda(j, lambda: "saiu da fila" in j.feito.cget("text"))
        j.mostra(consulta.status())
        self.assertEqual((len(j.lista.get_children()), str(j.acoes[0].cget("state"))), (1, "disabled"))
        with open(self.diario, "a") as d:
            d.write("vai\n")
        self.fecha()

    def test_historico_e_otimizar(self):
        j = self.janela()
        for i, nome in enumerate(("historico", "otimizar", "agora")):
            j.abas.select((i + 1) % 3)
            j.tk.update()
            self.assertEqual(j.consulta.aba, nome)
        linha = ("#1 Voz", "erro", "", "", "", "", "", "", "")
        j._mostra_historico({"1": linha, "2": linha})
        j._mostra_historico({"3": linha, "2": linha})
        self.assertEqual(j.passados.get_children(), ("3", "2"))
        j._mostra_otimizar("topo", [dict(trabalho="Voz", texto="pede muito", sugestao="use --vram 1000")])
        self.assertEqual(j.dicas.get("1.0", "end").split("\n")[:4], ["topo", "Voz", "Pede muito.", "→ use --vram 1000"])

    def test_tema(self):
        with mock.patch.object(icone, "windows_escuro", return_value=True) as escuro:
            j = self.janela()
            self.assertIs(j.cores, icone.ESCURO)
            escuro.return_value = False
            j.mostra(consulta.status())  # o Windows trocou com a janela aberta
            self.assertIs(j.cores, icone.CLARO)
            j.menu_tema.invoke(2)
            self.assertEqual((j.cores is icone.ESCURO, icone.tema()), (True, "escuro"))
            self.assertEqual(str(j.dicas.cget("background")), icone.ESCURO["painel"])
            self.assertIs(self.janela().cores, icone.ESCURO)  # a escolha fica guardada
        self.assertEqual(icone.CLARO.keys(), icone.ESCURO.keys())

    def test_tema_guardado_com_defeito(self):
        icone.tema("roxo")
        self.assertEqual(icone.tema(), "auto")

    def test_avisos_ligam_e_desligam(self):
        self.assertTrue(icone.avisos())
        self.assertFalse(icone.avisos(False))
        self.assertFalse(icone.avisos())
        self.assertTrue(icone.avisos(True))


class ComWindows(unittest.TestCase):
    def test_liga_e_desliga(self):
        chave = rf"Software\fila-gpu-teste-{os.getpid()}"
        self.addCleanup(winreg.DeleteKey, winreg.HKEY_CURRENT_USER, chave)
        with mock.patch.object(icone, "INICIO", chave):
            icone.com_windows(True)
            icone.com_windows(True)
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, chave) as k:
                valor = winreg.QueryValueEx(k, icone.NOME)[0]
            self.assertRegex(valor, r'^".+pythonw\.exe" ".+gpu\.py" bandeja$')
            icone.com_windows(False)
            icone.com_windows(False)
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, chave) as k:
                self.assertRaises(FileNotFoundError, winreg.QueryValueEx, k, icone.NOME)


class ComFila(ComProcessos):
    def test_status_sem_medir_a_placa(self):
        self.solta("with vez('A', minutos=1, vram=0):\n    nota('a')\n    ate('fim')\n")
        self.ate(lambda: self.linhas())
        s = consulta.status(ver_placa=False)
        self.assertIsNone(s["placa"])
        self.assertEqual(s["rodando"]["nome"], "A")
        self.assertIn("Rodando: A", icone.resumo(s))
        self.assertEqual(consulta.status()["placa"]["total_mb"], 12000)
        self.diario.write_text("fim")
        self.fecha()

    def test_um_so(self):
        nome = f"fila-gpu-teste-{os.getpid()}"
        self.assertTrue(icone.unico(nome))
        outro = f"import sys; sys.path.insert(0, r'{RAIZ}'); from fila_gpu.icone import unico; print(bool(unico({nome!r})))"
        r = subprocess.run([sys.executable, "-c", outro], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.stdout.strip(), "False", r.stderr)


if __name__ == "__main__":
    unittest.main()
