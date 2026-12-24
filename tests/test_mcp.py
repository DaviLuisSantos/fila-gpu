"""O servidor MCP responde ao protocolo."""
import json
import subprocess
import sys
import unittest

from apoio import RAIZ, ComProcessos


class Mcp(ComProcessos):
    def test_mcp(self):
        pedidos = [dict(jsonrpc="2.0", id=1, method="initialize", params={"protocolVersion": "2025-06-18"}),
                   dict(jsonrpc="2.0", method="notifications/initialized"),
                   dict(jsonrpc="2.0", id=2, method="tools/list"),
                   dict(jsonrpc="2.0", id=3, method="tools/call", params={"name": "gpu_status"}),
                   dict(jsonrpc="2.0", id=4, method="tools/call", params={"name": "gpu_frente", "arguments": {"id": 99}}),
                   dict(jsonrpc="2.0", id=5, method="nada")]
        r = subprocess.run([sys.executable, str(RAIZ / "gpu.py"), "mcp"], input="\n".join(map(json.dumps, pedidos)),
                           capture_output=True, text=True, encoding="utf-8", timeout=30)
        s = {x["id"]: x for x in map(json.loads, r.stdout.splitlines())}
        self.assertEqual(sorted(s), [1, 2, 3, 4, 5])
        self.assertIn("gpu run", s[1]["result"]["instructions"])
        self.assertEqual(len(s[2]["result"]["tools"]), 5)
        self.assertIn("Fila vazia", s[3]["result"]["content"][0]["text"])
        self.assertTrue(s[4]["result"]["isError"])
        self.assertIn("error", s[5])
        self.assertIn("narrar.cmd", s[1]["result"]["instructions"])


if __name__ == "__main__":
    unittest.main()
