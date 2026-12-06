"""Pagos con Stripe: configuración, clave publicable y desglose de una compra (issues 13.2 y 13.6).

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

from calculo_pagos import MONEDA, centavos_de_pesos, desglose
from db import obtener_conexion
from dependencias import usuaria_modo_normal
from marketplace import _SIN_BLOQUEOS   # la misma regla de «lo bloqueado no se ve» que usa el catálogo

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


@router.get("/pagos/desglose/{publicacion_id}")
def desglose_de_publicacion(
    publicacion_id: str,
    usuaria: dict = Depends(usuaria_modo_normal),
    configuracion: ConfiguracionPagos = Depends(configuracion_o_503),
):
    """Lo que pagaría la compradora por una publicación, desglosado, y los métodos de pago que puede usar.
    Todo viene de calculo_pagos.desglose (en centavos): la app solo lo muestra, no calcula nada.
    Solo se pueden consultar las publicaciones que se ven en el catálogo (activas, de vendedoras activas y sin bloqueos)."""
    with obtener_conexion() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT p.precio
                     FROM publicaciones p JOIN usuarias u ON u.id = p.usuaria_id
                    WHERE p.id::text = %s AND p.estado = 'activo' AND u.estado = 'activa' AND u.rol = 'vendedora'
                      AND """ + _SIN_BLOQUEOS,
                (publicacion_id, usuaria["id"], usuaria["id"]))
            fila = cur.fetchone()
    if fila is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Publicación no encontrada")
    d = desglose(centavos_de_pesos(fila["precio"]), configuracion.comision_porcentaje)
    return {
        "publicacion_id": publicacion_id,
        "moneda": MONEDA,
        "precio_centavos": d.precio_centavos,
        "comision_centavos": d.comision_centavos,
        "comision_porcentaje": float(d.comision_porcentaje),
        "total_centavos": d.total_centavos,
        "metodos": list(d.metodos),
    }