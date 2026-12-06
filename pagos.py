"""Pagos con Stripe: configuración y clave publicable (issue 13.2).

Por ahora SOLO existe el modo de prueba: el dinero nunca es real. Este módulo no cobra nada todavía; deja listo
el terreno para los issues siguientes (webhooks, compra, reembolsos).

Variables de entorno (ver README, «Pagos con Stripe»)
- PAGOS_MODO               "prueba" (por defecto). Cualquier otro valor deja los pagos apagados.
- STRIPE_SECRET_KEY        clave secreta de PRUEBA (empieza con sk_test_). Solo vive en Render, nunca en el repositorio.
- STRIPE_PUBLISHABLE_KEY   clave publicable de PRUEBA (empieza con pk_test_). La app la usa para el formulario de pago.
- STRIPE_WEBHOOK_SECRET    secreto de firma de los webhooks (empieza con whsec_).
- COMISION_PORCENTAJE      comisión de Crisálida sobre el precio (8 por defecto; de 0 a 100, hasta 2 decimales).

Reglas
- Si falta una variable o la configuración no es la permitida, los pagos quedan APAGADOS: los endpoints de este
  módulo responden 503 con un mensaje claro y el resto del servidor sigue funcionando.
- Las claves NUNCA se escriben en los logs ni en las respuestas. El log dice QUÉ variable está mal, no su valor.
"""
import logging
import os
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Depends, HTTPException, status

from dependencias import usuaria_modo_normal

log = logging.getLogger("crisalida.pagos")

router = APIRouter(tags=["pagos"])

MENSAJE_NO_DISPONIBLE = "Los pagos no están disponibles por ahora"
VARIABLES = ("STRIPE_SECRET_KEY", "STRIPE_PUBLISHABLE_KEY", "STRIPE_WEBHOOK_SECRET")
COMISION_POR_DEFECTO = "8"   # % sobre el precio; se cambia con la variable COMISION_PORCENTAJE, no en el código


class PagosNoDisponibles(Exception):
    """Los pagos están apagados. `motivo` es para el log del equipo y nunca lleva el valor de una clave."""

    def __init__(self, motivo: str):
        super().__init__(motivo)
        self.motivo = motivo


@dataclass(frozen=True)
class ConfiguracionPagos:
    modo: str
    # repr=False: aunque alguien imprima este objeto por error, las claves no salen.
    clave_secreta: str = field(repr=False)
    clave_publicable: str = field(repr=False)
    secreto_webhook: str = field(repr=False)
    comision_porcentaje: Decimal = Decimal(COMISION_POR_DEFECTO)


def comision_porcentaje() -> Decimal:
    """Porcentaje de comisión de Crisálida, leído de COMISION_PORCENTAJE (8 si no existe o está vacía).
    Debe ser un número de 0 a 100 con hasta 2 decimales (como lo guarda la columna pagos.comision_porcentaje);
    si no, levanta PagosNoDisponibles en vez de cobrar con un porcentaje equivocado."""
    texto = os.getenv("COMISION_PORCENTAJE", "").strip() or COMISION_POR_DEFECTO
    error = PagosNoDisponibles("COMISION_PORCENTAJE debe ser un número de 0 a 100 con hasta 2 decimales")
    try:
        valor = Decimal(texto)
    except InvalidOperation:
        raise error
    if not valor.is_finite() or not (Decimal(0) <= valor <= Decimal(100)) or valor != valor.quantize(Decimal("0.01")):
        raise error
    return valor


def leer_configuracion() -> ConfiguracionPagos:
    """Lee y valida las variables de entorno cada vez que se llama (así se puede probar y cambiar sin reiniciar el código).
    Si algo no cuadra levanta PagosNoDisponibles."""
    modo = os.getenv("PAGOS_MODO", "prueba").strip().lower()
    if modo != "prueba":
        raise PagosNoDisponibles("PAGOS_MODO debe ser «prueba»: los pagos reales todavía no están activados")

    valores = {nombre: os.getenv(nombre, "").strip() for nombre in VARIABLES}
    faltan = [nombre for nombre, valor in valores.items() if not valor]
    if faltan:
        raise PagosNoDisponibles("Falta configurar: " + ", ".join(faltan))

    if not valores["STRIPE_SECRET_KEY"].startswith("sk_test_"):
        raise PagosNoDisponibles(
            "STRIPE_SECRET_KEY no empieza con sk_test_: en modo prueba solo se aceptan claves de prueba")
    if not valores["STRIPE_PUBLISHABLE_KEY"].startswith("pk_test_"):
        raise PagosNoDisponibles(
            "STRIPE_PUBLISHABLE_KEY no empieza con pk_test_: en modo prueba solo se aceptan claves de prueba")
    if not valores["STRIPE_WEBHOOK_SECRET"].startswith("whsec_"):
        raise PagosNoDisponibles("STRIPE_WEBHOOK_SECRET no empieza con whsec_")

    return ConfiguracionPagos(
        modo=modo,
        clave_secreta=valores["STRIPE_SECRET_KEY"],
        clave_publicable=valores["STRIPE_PUBLISHABLE_KEY"],
        secreto_webhook=valores["STRIPE_WEBHOOK_SECRET"],
        comision_porcentaje=comision_porcentaje(),
    )


def cliente_stripe():
    """Cliente de Stripe con la clave secreta de prueba. Lo usarán los issues siguientes (cobros, reembolsos...)."""
    configuracion = leer_configuracion()
    try:
        import stripe
    except ImportError:
        raise PagosNoDisponibles("La librería stripe no está instalada (pip install -r requirements.txt)")
    return stripe.StripeClient(configuracion.clave_secreta)


def configuracion_o_503() -> ConfiguracionPagos:
    """Dependencia de FastAPI: da la configuración o responde 503 sin revelar nada de las claves."""
    try:
        return leer_configuracion()
    except PagosNoDisponibles as e:
        log.error("Pagos apagados: %s", e.motivo)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, MENSAJE_NO_DISPONIBLE)


def verificar_al_arrancar() -> None:
    """Deja en el log, al arrancar, si los pagos quedaron listos o apagados y por qué. Nunca detiene el servidor."""
    try:
        leer_configuracion()
        log.info("Pagos en modo prueba: listos")
    except PagosNoDisponibles as e:
        log.warning("Pagos apagados: %s", e.motivo)


@router.get("/pagos/config")
def configuracion_publica(
    _usuaria: dict = Depends(usuaria_modo_normal),
    configuracion: ConfiguracionPagos = Depends(configuracion_o_503),
):
    """Lo que la app necesita para mostrar el formulario de pago: el modo y la clave PUBLICABLE (que es pública
    por diseño). La clave secreta y el secreto de los webhooks nunca salen del servidor."""
    return {"modo": configuracion.modo, "clave_publicable": configuracion.clave_publicable}