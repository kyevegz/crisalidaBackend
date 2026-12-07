"""Webhook de Stripe: POST /pagos/webhook (issue 13.3).

Stripe avisa aquí cuando un pago se confirma, falla o vence. Ese aviso, y no lo que diga la pantalla de la app,
es la fuente de verdad del dinero. Este módulo solo deja la ENTRADA lista y segura; cada tipo de evento se
conecta a su manejador en un issue posterior (ver `MANEJADORES`).

Cómo funciona
1. La FIRMA se verifica con el secreto del webhook (encabezado Stripe-Signature, HMAC-SHA256 sobre
   «marca de tiempo.cuerpo»). Se rechazan firmas incorrectas y avisos de hace más de 5 minutos (400).
   Se hace con la librería estándar para no depender de la versión del SDK de Stripe.
2. Cada evento trae un id único. Se guarda en `eventos_stripe` (migración 021) en la MISMA transacción que
   hace el manejador: si el manejador falla todo se deshace, el servidor responde 500 y Stripe reintenta; si el
   evento ya se había procesado, se responde 200 sin hacer nada (Stripe puede mandar el mismo aviso varias veces).
3. Se responde 2xx rápido: los manejadores solo deben hacer trabajo de base de datos corto. Lo lento (correos,
   llamadas a Stripe) se hace después de responder, nunca dentro del manejador.

Qué NO se guarda: el contenido del evento. Solo su id, su tipo y cuándo llegó (puede traer datos personales).
Los eventos de modo real (`livemode`) se ignoran mientras los pagos estén en modo de prueba.
"""
import hashlib
import hmac
import json
import logging
import os
import time

from fastapi import APIRouter, Header, HTTPException, Request, status
from starlette.concurrency import run_in_threadpool

import despues_del_commit
from db import obtener_conexion
from compras import pago_cancelado, pago_confirmado, pago_fallido
from cuentas_stripe import manejar_account_updated
from pagos import configuracion_o_503

log = logging.getLogger("crisalida.pagos.webhook")

router = APIRouter(tags=["pagos"])

TOLERANCIA_SEGUNDOS = 300   # Stripe recomienda 5 minutos: frena que alguien reenvíe un aviso viejo y verdadero


class FirmaInvalida(Exception):
    """La firma del aviso no se pudo comprobar. El mensaje es para el log del equipo."""


def verificar_firma(cuerpo: bytes, encabezado: str | None, secretos: list[str], ahora: float | None = None) -> None:
    """Comprueba el encabezado Stripe-Signature («t=marca,v1=firma[,v1=otra]»). Si algo no cuadra levanta FirmaInvalida.
    Acepta cualquiera de los `secretos` (el del webhook normal y, si existe, el de cuentas conectadas)."""
    if not encabezado:
        raise FirmaInvalida("falta el encabezado Stripe-Signature")
    pares = [p.strip().split("=", 1) for p in encabezado.split(",") if "=" in p]
    marcas = [v for k, v in pares if k == "t"]
    firmas = [v for k, v in pares if k == "v1"]
    if len(marcas) != 1 or not firmas:
        raise FirmaInvalida("el encabezado Stripe-Signature no tiene el formato esperado")
    try:
        marca = int(marcas[0])
    except ValueError:
        raise FirmaInvalida("la marca de tiempo no es un número")
    if abs((time.time() if ahora is None else ahora) - marca) > TOLERANCIA_SEGUNDOS:
        raise FirmaInvalida("el aviso es demasiado viejo o trae una fecha del futuro")
    firmado = marcas[0].encode() + b"." + cuerpo
    for secreto in secretos:
        esperada = hmac.new(secreto.encode(), firmado, hashlib.sha256).hexdigest()
        if any(hmac.compare_digest(esperada, f) for f in firmas):
            return
    raise FirmaInvalida("la firma no coincide")


# ---------------------------------------------------------------- manejadores por tipo de evento

def _pendiente(cur, evento: dict) -> None:
    """Manejador provisional: solo deja constancia. Los issues siguientes lo reemplazan."""
    log.info("Evento %s (%s) recibido; su manejador llega en un issue posterior", evento["id"], evento["type"])


# AQUÍ se conecta cada tipo de evento con lo que debe hacer. Un manejador es una función `f(cur, evento)`:
#   - `cur` es el cursor de la transacción que también guarda el id del evento (no hagas commit: lo hace este módulo);
#   - `evento` es el evento de Stripe ya verificado (diccionario con "id", "type", "data"...).
# Si lanza una excepción, todo se deshace y Stripe reintenta. Ejemplo de un issue posterior:
#   MANEJADORES["payment_intent.succeeded"] = pago_confirmado
MANEJADORES = {
    "payment_intent.succeeded": pago_confirmado,      # pago confirmado (13.7a)
    "payment_intent.payment_failed": pago_fallido,    # pago rechazado (13.7a)
    "payment_intent.canceled": pago_cancelado,        # cobro cancelado sin pagarse (13.7a)
    "payment_intent.requires_action": _pendiente,     # falta un paso de la compradora: 3D Secure, o ficha de OXXO / transferencia emitida (solo constancia)
    "charge.refunded": _pendiente,                    # reembolso hecho (13.10a)
    "charge.dispute.created": _pendiente,             # la compradora disputó el cargo con su banco (13.10a)
    "account.updated": manejar_account_updated,       # una vendedora avanzó en su verificación (13.5a)
}


# ---------------------------------------------------------------- la ruta

def _procesar(evento: dict) -> dict:
    """Guarda el id del evento y corre su manejador en UNA transacción. Es código «normal» (no async): se ejecuta en un hilo."""
    tipo, id_evento = evento["type"], evento["id"]
    if evento.get("livemode") is True:
        log.warning("Evento %s ignorado: es de modo real y los pagos están en modo prueba", id_evento)
        return {"recibido": True, "ignorado": "modo real"}
    manejador = MANEJADORES.get(tipo)
    if manejador is None:
        return {"recibido": True, "ignorado": "tipo sin manejador"}
    try:
        with obtener_conexion() as conn:
            try:
                with conn.cursor() as cur:
                    cur.execute("INSERT INTO eventos_stripe (id, tipo) VALUES (%s, %s) "
                                "ON CONFLICT (id) DO NOTHING RETURNING id", (id_evento, tipo))
                    if cur.fetchone() is None:        # ya se procesó antes (o lo está procesando otra petición)
                        conn.rollback()
                        return {"recibido": True, "duplicado": True}
                    despues_del_commit.iniciar()
                    manejador(cur, evento)
                conn.commit()
            except Exception:
                conn.rollback()
                despues_del_commit.descartar()
                raise
        despues_del_commit.ejecutar()       # correos y demás avisos: hasta que todo quedó guardado
    except Exception:
        log.exception("No se pudo procesar el evento %s (%s)", id_evento, tipo)   # sin el contenido del evento
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "No se pudo procesar el evento")
    return {"recibido": True}


@router.post("/pagos/webhook")
async def recibir_webhook(request: Request, stripe_signature: str | None = Header(default=None)):
    """Entrada de los avisos de Stripe. No lleva sesión de usuaria: la firma es la autenticación.
    400 firma o evento inválidos · 500 error al procesar (Stripe reintenta) · 503 pagos apagados · 200 recibido."""
    configuracion = configuracion_o_503()
    cuerpo = await request.body()

    secretos = [configuracion.secreto_webhook]
    secreto_conectadas = os.getenv("STRIPE_WEBHOOK_SECRET_CONNECT", "").strip()
    if secreto_conectadas:
        secretos.append(secreto_conectadas)
    try:
        verificar_firma(cuerpo, stripe_signature, secretos)
    except FirmaInvalida as e:
        log.warning("Webhook rechazado: %s", e)
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Firma inválida")

    try:
        evento = json.loads(cuerpo)
    except ValueError:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Evento inválido")
    if (not isinstance(evento, dict) or not isinstance(evento.get("id"), str) or not isinstance(evento.get("type"), str)
            or not 0 < len(evento["id"]) <= 80):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Evento inválido")

    return await run_in_threadpool(_procesar, evento)