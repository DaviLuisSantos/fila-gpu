"""O ícone da bandeja: o que ele mostra e a garantia de um só. A tela em si não é testada aqui."""
import os
import subprocess
import sys
import unittest
import winreg
from unittest import mock

from apoio import RAIZ, ComProcessos

from fila_gpu import consulta, icone


def trabalho(**k):
    return dict(dict(id=1, nome="Voz", prioridade="normal", unidades=1, feitas=0, falta_s=600, rodando_ha_s=200,
                     passou_da_estimativa=False, motivo=None, comeca_em_s=60, termina_em_s=120), **k)


def estado(**k):
    return dict(dict(jogo=None, rodando=None, travados=[], fila=[]), **k)


class Mostra(unittest.TestCase):
    def test_resumo(self):
        self.assertEqual(icone.resumo(estado()), "Fila da GPU: ninguém esperando\nNada rodando")
        s = estado(rodando=trabalho(), fila=[trabalho(id=2), trabalho(id=3)])
        self.assertEqual(icone.resumo(s), "Fila da GPU: 2 esperando\nRodando: Voz, faltam 10 min")

    def test_resumo_cabe_no_limite_do_windows(self):
        s = estado(rodando=trabalho(nome="x" * 300), travados=[{}], jogo={"ha_s": 1})
        self.assertEqual(len(icone.resumo(s)), 127)
        self.assertTrue(icone.resumo(s).endswith("…, faltam 10 min"))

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
