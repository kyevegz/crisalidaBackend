"""Tarifa base por hora que usa la app para sugerir un precio (issue 12.6).

Vive en la variable de entorno TARIFA_HORA_BASE para poder ajustarla en Render sin sacar una versión nueva de la app.
Este módulo no toca la base de datos, así que se puede probar sin ella.
"""
import logging
import math
import os

logger = logging.getLogger(__name__)

TARIFA_HORA_POR_DEFECTO = 75.0
# mismo tope que el precio de una publicación (publicaciones.py: precio <= 100000)
TARIFA_HORA_MAXIMA = 100_000.0


def tarifa_hora_base() -> float:
    """Pesos por hora de dedicación. Si TARIFA_HORA_BASE falta, se usa 75; si no es un número mayor a cero
    (o pasa del tope), también se usa 75 y se deja un aviso en el log para que se corrija en Render."""
    crudo = os.getenv("TARIFA_HORA_BASE")
    if crudo is None or not crudo.strip():
        return TARIFA_HORA_POR_DEFECTO
    try:
        valor = float(crudo.strip())
    except ValueError:
        valor = float("nan")
    if not math.isfinite(valor) or valor <= 0 or valor > TARIFA_HORA_MAXIMA:
        logger.warning(
            "TARIFA_HORA_BASE=%r no es válida (debe ser un número mayor a 0 y de hasta %.0f); se usa %.0f.",
            crudo, TARIFA_HORA_MAXIMA, TARIFA_HORA_POR_DEFECTO,
        )
        return TARIFA_HORA_POR_DEFECTO
    return round(valor, 2)


def configuracion_marketplace() -> dict:
    """Lo que responde GET /marketplace/configuracion."""
    return {"tarifa_hora_base": tarifa_hora_base()}