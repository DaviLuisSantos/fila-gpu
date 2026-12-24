"""O que o hook barra e o que deixa passar."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from apoio import RAIZ
from fila_gpu import trava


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
        self.confere(True, "python voz.py", "python usa_voz.py a b", "python -c 'import meu_whisper'", f'S="{d}"; PYTHONUTF8=1 timeout 60 .venv/Scripts/python.exe -u "$S/voz.py" 2>&1 | tail -3',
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
            r = subprocess.run([sys.executable, str(RAIZ / "gpu.py"), "trava"], input=entrada.encode(), capture_output=True, timeout=30,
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


if __name__ == "__main__":
    unittest.main()
