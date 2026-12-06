"""Cálculo de lo que paga la compradora y de los métodos de pago disponibles (issue 13.6).

UNA sola función (`desglose`) decide el precio, la comisión, el total y los métodos de pago; el servidor y la app
usan su resultado y nunca vuelven a calcularlo, para que no puedan salir cuentas distintas.
Este módulo no usa base de datos ni Stripe, así que se prueba solo.

Todo va en CENTAVOS (enteros). La comisión se calcula sobre el precio que puso la vendedora y la paga la compradora:
    total = precio + comisión       (la vendedora recibe el precio completo)

REGLA DE REDONDEO de la comisión
    comisión = precio × porcentaje ÷ 100, redondeada al centavo más cercano; si queda justo a la mitad
    (0.5 de centavo) se sube («mitad hacia arriba», el redondeo de siempre; no el «bancario»).
    Ejemplos al 8 %:  $250.00 → $20.00 · $19.99 → $1.60 (1.5992) · $0.06 → $0.00 (0.0048).

MÉTODOS DE PAGO (según el TOTAL, que es lo que se cobra), en pesos mexicanos
    tarjeta        desde $10.00 (el mínimo que Stripe cobra en MXN)
    transferencia  desde $10.00
    oxxo           de $10.00 a $10,000.00, ambos incluidos (límites de Stripe para OXXO)
    Por debajo de $10.00 no hay ningún método disponible.
"""
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

MONEDA = "MXN"
MINIMO_CENTAVOS = 1_000              # $10.00
MAXIMO_OXXO_CENTAVOS = 1_000_000     # $10,000.00

TARJETA = "tarjeta"
OXXO = "oxxo"
TRANSFERENCIA = "transferencia"


@dataclass(frozen=True)
class Desglose:
    precio_centavos: int
    comision_centavos: int
    total_centavos: int
    comision_porcentaje: Decimal
    metodos: tuple


def centavos_de_pesos(pesos: Decimal) -> int:
    """Pasa un precio en pesos (como lo guarda la base: NUMERIC con 2 decimales) a centavos, sin errores de punto flotante.
    Si trae fracciones de centavo levanta ValueError en vez de redondear a escondidas."""
    centavos = Decimal(pesos) * 100
    if centavos != centavos.to_integral_value():
        raise ValueError("el precio no puede tener fracciones de centavo")
    return int(centavos)


def calcular_comision(precio_centavos: int, porcentaje: Decimal) -> int:
    """Comisión en centavos, con la regla de redondeo escrita arriba."""
    _validar(precio_centavos, porcentaje)
    exacta = Decimal(precio_centavos) * Decimal(porcentaje) / Decimal(100)
    return int(exacta.quantize(Decimal(1), rounding=ROUND_HALF_UP))


def metodos_disponibles(total_centavos: int) -> tuple:
    """Métodos de pago que se pueden ofrecer para ese total (en centavos)."""
    if total_centavos < MINIMO_CENTAVOS:
        return ()
    if total_centavos <= MAXIMO_OXXO_CENTAVOS:
        return (TARJETA, OXXO, TRANSFERENCIA)
    return (TARJETA, TRANSFERENCIA)


def desglose(precio_centavos: int, porcentaje: Decimal) -> Desglose:
    """Precio, comisión, total y métodos de pago de una compra."""
    comision = calcular_comision(precio_centavos, porcentaje)
    total = precio_centavos + comision
    return Desglose(precio_centavos, comision, total, Decimal(porcentaje), metodos_disponibles(total))


def _validar(precio_centavos, porcentaje) -> None:
    if isinstance(precio_centavos, bool) or not isinstance(precio_centavos, int) or precio_centavos <= 0:
        raise ValueError("el precio debe ser un número entero de centavos mayor a cero")
    if not Decimal(porcentaje).is_finite() or not Decimal(0) <= Decimal(porcentaje) <= Decimal(100):
        raise ValueError("el porcentaje de comisión debe estar entre 0 y 100")