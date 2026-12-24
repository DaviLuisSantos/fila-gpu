"""Entrada única: python gpu.py <ação>. O atalho `gpu` criado por `python gpu.py instalar` chama este arquivo."""
import sys

if sys.argv[1:2] == ["trava"]:  # roda antes de cada comando do Claude: carrega só o que precisa
    from fila_gpu.trava import main
else:
    from fila_gpu.cli import main

sys.exit(main())
