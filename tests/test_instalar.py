"""O instalador mexe só no que é da fila, numa pasta temporária."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import apoio  # noqa: F401
from fila_gpu import icone, instalar


class Instalar(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        self.bin = str(self.d / "bin")
        p = mock.patch.dict(os.environ, CLAUDE_CONFIG_DIR=tmp.name)
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(instalar.shutil, "which", return_value=None)  # nunca chama o claude de verdade
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(icone, "com_windows", return_value="")  # não mexe na inicialização de verdade
        self.com_windows = p.start()
        self.addCleanup(p.stop)
        self.outro = {"matcher": "Bash", "hooks": [{"type": "command", "command": "outro.exe"}]}
        self.cfg, self.regras = self.d / "settings.json", self.d / "CLAUDE.md"

    def test_instala_duas_vezes_e_desinstala_sem_deixar_rastro(self):
        antes = {"model": "opus", "hooks": {"PreToolUse": [self.outro], "Stop": []}}
        self.cfg.write_text(json.dumps(antes), encoding="utf-8")
        self.regras.write_bytes("# Minhas regras\r\n- português\r\n".encode())
        instalar.instala(self.bin)
        um = self.cfg.read_text(encoding="utf-8"), self.regras.read_bytes()
        feito = instalar.instala(self.bin)
        self.assertEqual(um, (self.cfg.read_text(encoding="utf-8"), self.regras.read_bytes()))
        self.assertIn("claude mcp add", "\n".join(feito))
        d = json.loads(um[0])
        self.assertEqual((d["model"], len(d["hooks"]["PreToolUse"]), d["hooks"]["PreToolUse"][0]), ("opus", 2, self.outro))
        self.assertIn(b"gpu run --nome", um[1])
        self.assertNotIn(b"\n", um[1].replace(b"\r\n", b""))
        r = subprocess.run([str(Path(self.bin) / "gpu.cmd"), "status"], capture_output=True, text=True, encoding="utf-8",
                           env=dict(os.environ, FILA_GPU_DB=str(self.d / "fila.db")))
        self.assertIn("Fila vazia", r.stdout)
        self.com_windows.assert_not_called()
        instalar.desinstala(self.bin)
        self.com_windows.assert_called_once_with(False)
        self.assertEqual(json.loads(self.cfg.read_text(encoding="utf-8")), antes)
        self.assertEqual(self.regras.read_text(encoding="utf-8").strip(), "# Minhas regras\n- português")
        self.assertEqual(list(Path(self.bin).iterdir()), [])

    def test_sem_nada_antes_e_troca_a_trava_antiga(self):
        velha = {"matcher": "Bash", "hooks": [{"type": "command", "command": "py", "args": ["D:/x/fila-gpu/trava.py"]}]}
        self.cfg.write_text(json.dumps({"hooks": {"PreToolUse": [velha]}}), encoding="utf-8")
        instalar.instala(self.bin)
        l = json.loads(self.cfg.read_text(encoding="utf-8"))["hooks"]["PreToolUse"]
        self.assertEqual([x["hooks"][0]["args"][-1] for x in l], ["trava"])

    def test_respeita_o_que_e_do_usuario(self):
        self.regras.write_text("- GPU: `gpu run --nome x`", encoding="utf-8")
        instalar.instala(self.bin)
        self.assertEqual(self.regras.read_text(encoding="utf-8"), "- GPU: `gpu run --nome x`")
        self.cfg.write_text("{quebrado", encoding="utf-8")
        with self.assertRaises(ValueError):
            instalar.instala(self.bin)
        self.assertEqual(self.cfg.read_text(encoding="utf-8"), "{quebrado")
        (Path(self.bin) / "gpu.cmd").write_text("@outro programa", encoding="utf-8")
        with self.assertRaises(ValueError):
            instalar.instala(self.bin)


if __name__ == "__main__":
    unittest.main()
