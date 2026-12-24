"""Fila da placa de vídeo: um trabalho por vez, visível para qualquer sessão ou script da máquina.

    from fila_gpu import vez

    with vez("Vozes ep 3", tipo="vozes", unidades=8, minutos=6) as v:
        for fala in falas:
            v.ceder(soltar_modelo)   # entre partes: dá a vez se algo mais urgente ou bem mais curto espera
            gera(fala)
            v.progresso()

Sem servidor: o estado fica num SQLite e quem espera confere a vez a cada 2 s. Só biblioteca padrão."""

__all__ = ["vez", "Cancelado"]
__version__ = "1.0.0"


def __getattr__(nome):  # só carrega quando alguém pede: a trava roda a cada comando e não precisa da fila
    if nome in __all__:
        from . import turno
        return getattr(turno, nome)
    raise AttributeError(nome)
