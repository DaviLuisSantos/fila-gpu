"""Prepara os testes: trabalhos de mentira, sem usar a placa, o Voice Studio nem a fila de verdade."""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))
os.environ.update(FILA_GPU_VOICESTUDIO="nenhum", FILA_GPU_PAUSA="0.1", FILA_GPU_GRACA="3",
                  FILA_GPU_PLACA="2000,12000,0",  # 10 GB livres
                  FILA_GPU_FORA="nenhum",  # o modo jogo dos testes não toca em processo de verdade
                  FILA_GPU_CONFIG=str(Path(__file__).with_name("config.json")))
for sobra in ("FILA_GPU_VEZ", "GPU_PRIORIDADE"):
    os.environ.pop(sobra, None)

from fila_gpu import consulta  # noqa: E402  depois do ambiente pronto


class ComProcessos(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)  # a vigia do modo jogo pode estar lendo
        self.addCleanup(self.tmp.cleanup)
        self.pasta = Path(self.tmp.name)
        self.diario = self.pasta / "diario.txt"
        os.environ["FILA_GPU_DB"] = str(self.pasta / "fila.db")
        self.addCleanup(os.environ.pop, "FILA_GPU_DB", None)
        self.vivos = []
        self.addCleanup(lambda: [p.kill() or p.wait() for p in self.vivos if p.poll() is None])

    def solta(self, corpo):
        arq = self.pasta / f"p{len(self.vivos)}.py"
        arq.write_text(f"import sys, time, os\nsys.path.insert(0, r'{RAIZ}')\nfrom fila_gpu import vez\n"
                       f"def nota(x):\n    with open(r'{self.diario}', 'a') as d: d.write(x + '\\n')\n"
                       f"def ate(x):\n    while x not in open(r'{self.diario}').read().split(): time.sleep(0.05)\n" + corpo, encoding="utf-8")
        p = subprocess.Popen([sys.executable, str(arq)], stderr=subprocess.PIPE)
        self.vivos.append(p)
        return p

    def ate(self, cond, seg=20):
        fim = time.time() + seg
        while time.time() < fim:
            if cond():
                return
            time.sleep(0.05)
        self.fail("tempo esgotado: " + consulta.texto(consulta.status()))

    def linhas(self):
        return self.diario.read_text().split() if self.diario.exists() else []

    def fecha(self):
        for p in self.vivos:
            self.assertEqual(p.wait(30), 0, p.stderr.read().decode(errors="replace"))
        for p in self.vivos:
            p.stderr.close()
