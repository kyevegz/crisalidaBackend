"""Compra con tarjeta (issue 13.7a): POST /pagos/compras y los manejadores del webhook de pagos con tarjeta.

Cómo funciona una compra
1. La app llama `POST /pagos/compras` con la publicación y un `Idempotency-Key` (UUID que genera el teléfono).
2. El servidor calcula el total (precio + comisión, ver calculo_pagos.py), crea el PEDIDO y el PAGO en estado «pendiente»
   y el cobro (PaymentIntent) en Stripe, todo en una sola transacción: si algo falla no queda nada a medias.
3. Le devuelve a la app el `client_secret` del cobro: con él la app muestra la hoja de pago de Stripe (tarjeta o Google Pay).
   Los datos de la tarjeta van de la app directo a Stripe; este servidor nunca los ve.
4. El pedido NO se marca como pagado porque la app diga que pagó: solo cuando llega el aviso `payment_intent.succeeded`
   (webhook). Si el pago se rechaza llega `payment_intent.payment_failed` y el pedido queda «fallido».
5. El dinero queda en la cuenta de Crisálida; todavía no se transfiere a la vendedora (issue 13.9).

Reintentos: la misma clave devuelve el mismo pedido y NO cobra otra vez (ni aquí ni en Stripe).
Una publicación nunca queda bloqueada por un pago que falla o que no se completa: comprar no aparta nada, y los pagos
que nadie completa se cancelan solos pasadas `HORAS_PARA_ABANDONAR` horas (o al tocar «cancelar» en la app).

Rutas: POST /pagos/compras · GET /pagos/compras/{pedido_id} (estado) · POST /pagos/compras/{pedido_id}/cancelar

Estados que usa este módulo (ver sql/migraciones/020_pagos.sql)
  pedido: pendiente → entregado (pago confirmado) · fallido (rechazado) · cancelado (no se completó o se canceló)
  pago:   pendiente → pagado · fallido · vencido (no se completó)
Si llega un pago exitoso de un pedido que se había marcado fallido o cancelado, se respeta el pago (la compradora sí pagó).
"""
import logging
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from calculo_pagos import MONEDA, TARJETA, centavos_de_pesos, desglose
from cuentas_stripe import _como_dict
from db import obtener_conexion
from dependencias import usuaria_compradora
from idempotencia import clave_idempotencia, guardar_respuesta, reservar
from marketplace import _SIN_BLOQUEOS
from pagos import ConfiguracionPagos, cliente_stripe, configuracion_o_503

log = logging.getLogger("crisalida.pagos.compras")

router = APIRouter(tags=["pagos"])

OPERACION = "compra_tarjeta"
HORAS_PARA_ABANDONAR = 2
MENSAJE_STRIPE = "No pudimos comunicarnos con Stripe. Inténtalo de nuevo en unos minutos"

# ---------------------------------------------------------------- consultas (constantes: las pruebas las reconocen)

SQL_DUENA = "SELECT usuaria_id FROM publicaciones WHERE id::text = %s"
SQL_VISIBLE = ("""SELECT p.id, p.precio FROM publicaciones p JOIN usuarias u ON u.id = p.usuaria_id
                   WHERE p.id::text = %s AND p.estado = 'activo' AND u.estado = 'activa' AND u.rol = 'vendedora'
                     AND """ + _SIN_BLOQUEOS)
SQL_NUEVO_PEDIDO = """INSERT INTO pedidos (publicacion_id, compradora_id, vendedora_id, monto, estado)
                      SELECT p.id, %s, p.usuaria_id, p.precio, 'pendiente' FROM publicaciones p WHERE p.id = %s
                      RETURNING id"""
SQL_NUEVO_PAGO = """INSERT INTO pagos (pedido_id, metodo, precio_centavos, comision_centavos, comision_porcentaje, total_centavos)
                    VALUES (%s, %s, %s, %s, %s, %s) RETURNING id"""
SQL_GUARDAR_INTENTO = "UPDATE pagos SET stripe_payment_intent_id = %s WHERE id = %s"
SQL_VENCER_ABANDONADAS = """WITH vencidos AS (
        UPDATE pagos SET estado = 'vencido'
         WHERE metodo = 'tarjeta' AND estado = 'pendiente'
           AND creado_en < now() - make_interval(hours => %s)
        RETURNING pedido_id)
    UPDATE pedidos SET estado = 'cancelado'
     WHERE id IN (SELECT pedido_id FROM vencidos) AND estado = 'pendiente'"""
SQL_PEDIDO_DE_COMPRADORA = """SELECT pe.id AS pedido_id, pe.estado AS pedido_estado, pa.id AS pago_id,
                                     pa.estado AS pago_estado, pa.stripe_payment_intent_id
                                FROM pedidos pe JOIN pagos pa ON pa.pedido_id = pe.id
                               WHERE pe.id::text = %s AND pe.compradora_id = %s
                                 FOR UPDATE OF pe, pa"""
SQL_ESTADO_DE_COMPRA = """SELECT pe.id AS pedido_id, pe.estado AS pedido_estado, pa.estado AS pago_estado, pa.total_centavos
                            FROM pedidos pe JOIN pagos pa ON pa.pedido_id = pe.id
                           WHERE pe.id::text = %s AND pe.compradora_id = %s"""
SQL_PAGO_POR_INTENTO = """SELECT id, pedido_id, estado, total_centavos FROM pagos
                           WHERE stripe_payment_intent_id = %s FOR UPDATE"""
SQL_PAGO_PAGADO = "UPDATE pagos SET estado = 'pagado', pagado_en = now(), stripe_charge_id = %s WHERE id = %s"
SQL_PEDIDO_ENTREGADO = "UPDATE pedidos SET estado = 'entregado' WHERE id = %s AND estado IN ('pendiente', 'fallido', 'cancelado')"
SQL_PAGO_FALLIDO = "UPDATE pagos SET estado = 'fallido' WHERE id = %s AND estado = 'pendiente'"
SQL_PEDIDO_FALLIDO = "UPDATE pedidos SET estado = 'fallido' WHERE id = %s AND estado = 'pendiente'"
SQL_PAGO_VENCIDO = "UPDATE pagos SET estado = 'vencido' WHERE id = %s AND estado = 'pendiente'"
SQL_PEDIDO_CANCELADO = "UPDATE pedidos SET estado = 'cancelado' WHERE id = %s AND estado = 'pendiente'"


class CompraIn(BaseModel):
    publicacion_id: uuid.UUID
    metodo: Literal["tarjeta"] = "tarjeta"   # OXXO y transferencia llegan en 13.8a



def _con_secreto(respuesta: dict, secreto: str) -> dict:
    return {**respuesta, "client_secret": secreto}


# ---------------------------------------------------------------- rutas

@router.post("/pagos/compras")
def comprar(
    datos: CompraIn,
    usuaria: dict = Depends(usuaria_compradora),
    clave: str | None = Depends(clave_idempotencia),
    configuracion: ConfiguracionPagos = Depends(configuracion_o_503),
):
    """Crea el pedido, el pago y el cobro de Stripe de una compra con tarjeta (o Google Pay).
    Devuelve lo que la app necesita para mostrar la hoja de pago. Falta `Idempotency-Key` → 422.
    403 compra de su propia publicación · 404 la publicación no existe o no se ve · 422 precio menor al mínimo
    502 Stripe no respondió · 503 pagos apagados."""
    if clave is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Falta el encabezado Idempotency-Key")
    uid = usuaria["id"]
    publicacion_id = str(datos.publicacion_id)
    previa = None
    respuesta = None
    secreto = None

    with obtener_conexion() as conn:
        try:
            with conn.cursor() as cur:
                previa = reservar(cur, uid, clave, OPERACION)
                if previa is None:
                    cur.execute(SQL_VENCER_ABANDONADAS, (HORAS_PARA_ABANDONAR,))
                    cur.execute(SQL_DUENA, (publicacion_id,))
                    duena = cur.fetchone()
                    if duena is not None and str(duena["usuaria_id"]) == str(uid):
                        raise HTTPException(status.HTTP_403_FORBIDDEN, "No puedes comprar tu propia publicación")
                    cur.execute(SQL_VISIBLE, (publicacion_id, uid, uid))
                    publicacion = cur.fetchone()
                    if publicacion is None:
                        raise HTTPException(status.HTTP_404_NOT_FOUND, "Publicación no encontrada")

                    d = desglose(centavos_de_pesos(publicacion["precio"]), configuracion.comision_porcentaje)
                    if TARJETA not in d.metodos:
                        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY,
                                            "Este precio es menor al mínimo para pagar con tarjeta ($10.00)")

                    cur.execute(SQL_NUEVO_PEDIDO, (uid, publicacion["id"]))
                    pedido_id = cur.fetchone()["id"]
                    cur.execute(SQL_NUEVO_PAGO, (pedido_id, TARJETA, d.precio_centavos, d.comision_centavos,
                                                 d.comision_porcentaje, d.total_centavos))
                    pago_id = cur.fetchone()["id"]

                    try:
                        # `allowed_payment_method_types` (y no `payment_method_types`, que Stripe quitó): solo tarjeta,
                        # que incluye Google Pay. `transfer_group` ata este cobro a la transferencia futura a la vendedora.
                        intento = _como_dict(cliente_stripe().payment_intents.create(
                            params={
                                "amount": d.total_centavos,
                                "currency": MONEDA.lower(),
                                "allowed_payment_method_types": ["card"],
                                "transfer_group": f"pedido_{pedido_id}",
                                "metadata": {"pedido_id": str(pedido_id), "pago_id": str(pago_id)},
                            },
                            options={"idempotency_key": f"compra-{uid}-{clave}"}))
                    except Exception:
                        log.exception("Stripe falló al crear el cobro de la usuaria %s", uid)
                        raise HTTPException(status.HTTP_502_BAD_GATEWAY, MENSAJE_STRIPE)

                    cur.execute(SQL_GUARDAR_INTENTO, (intento["id"], pago_id))
                    respuesta = {
                        "pedido_id": str(pedido_id), "pago_id": str(pago_id), "payment_intent_id": intento["id"],
                        "moneda": MONEDA, "precio_centavos": d.precio_centavos,
                        "comision_centavos": d.comision_centavos, "total_centavos": d.total_centavos,
                    }
                    # El client_secret NO se guarda en la base: si la app reintenta, se vuelve a pedir a Stripe.
                    guardar_respuesta(cur, uid, clave, respuesta)
                    secreto = intento["client_secret"]
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    if previa is not None:      # reintento con la misma clave: mismo pedido, sin cobrar otra vez
        try:
            secreto = _como_dict(cliente_stripe().payment_intents.retrieve(previa["payment_intent_id"]))["client_secret"]
        except Exception:
            log.exception("Stripe falló al recuperar el cobro de un reintento de la usuaria %s", uid)
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, MENSAJE_STRIPE)
        respuesta = previa
    return _con_secreto(respuesta, secreto)


@router.get("/pagos/compras/{pedido_id}")
def estado_de_compra(pedido_id: str, usuaria: dict = Depends(usuaria_compradora)):
    """En qué va una compra de la compradora. La app lo consulta después de cerrar la hoja de pago: el resultado se
    muestra cuando el SERVIDOR confirma el pago (`pagado` = true), no cuando la hoja se cierra.
    `estado` es el del pedido: pendiente · entregado (pago confirmado) · fallido · cancelado · completado..."""
    with obtener_conexion() as conn:
        with conn.cursor() as cur:
            cur.execute(SQL_ESTADO_DE_COMPRA, (pedido_id, usuaria["id"]))
            fila = cur.fetchone()
    if fila is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Pedido no encontrado")
    return {
        "pedido_id": str(fila["pedido_id"]),
        "estado": fila["pedido_estado"],
        "pago_estado": fila["pago_estado"],
        "total_centavos": fila["total_centavos"],
        "pagado": fila["pedido_estado"] in ("entregado", "completado"),
    }


@router.post("/pagos/compras/{pedido_id}/cancelar")
def cancelar_compra(
    pedido_id: str,
    usuaria: dict = Depends(usuaria_compradora),
    _c: ConfiguracionPagos = Depends(configuracion_o_503),
):
    """La compradora cerró la hoja de pago sin pagar: se cancela el cobro y el pedido queda «cancelado».
    Solo sirve mientras el pedido siga «pendiente» (si ya se pagó, 409)."""
    with obtener_conexion() as conn:
        try:
            with conn.cursor() as cur:
                cur.execute(SQL_PEDIDO_DE_COMPRADORA, (pedido_id, usuaria["id"]))
                fila = cur.fetchone()
                if fila is None:
                    raise HTTPException(status.HTTP_404_NOT_FOUND, "Pedido no encontrado")
                if fila["pedido_estado"] != "pendiente" or fila["pago_estado"] != "pendiente":
                    raise HTTPException(status.HTTP_409_CONFLICT, "Este pedido ya no se puede cancelar")
                if fila["stripe_payment_intent_id"]:
                    try:
                        cliente_stripe().payment_intents.cancel(fila["stripe_payment_intent_id"])
                    except Exception:
                        log.exception("Stripe no pudo cancelar el cobro del pedido %s", pedido_id)
                        raise HTTPException(status.HTTP_409_CONFLICT,
                                            "No pudimos cancelar este pago. Si ya pagaste, espera su confirmación")
                cur.execute(SQL_PAGO_VENCIDO, (fila["pago_id"],))
                cur.execute(SQL_PEDIDO_CANCELADO, (fila["pedido_id"],))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    return {"pedido_id": str(fila["pedido_id"]), "estado": "cancelado"}


# ---------------------------------------------------------------- webhook (se conectan en webhook_stripe.MANEJADORES)

def _pago_del_evento(cur, evento: dict):
    """El pago (con la fila bloqueada) al que se refiere un aviso de PaymentIntent, y el objeto del aviso."""
    objeto = ((evento.get("data") or {}).get("object")) or {}
    id_intento = objeto.get("id")
    if not isinstance(id_intento, str):
        return None, objeto
    cur.execute(SQL_PAGO_POR_INTENTO, (id_intento,))
    pago = cur.fetchone()
    if pago is None:
        log.warning("Aviso %s de un cobro que no es de ningún pago (%s)", evento.get("id"), evento.get("type"))
    return pago, objeto


def pago_confirmado(cur, evento: dict) -> None:
    """`payment_intent.succeeded`: el pago quedó confirmado → pago «pagado» y pedido «entregado».
    Solo si el monto y la moneda cobrados coinciden con lo que Crisálida calculó; si no, se deja constancia y no se toca nada."""
    pago, objeto = _pago_del_evento(cur, evento)
    if pago is None or pago["estado"] in ("pagado", "liberado", "reembolsado"):
        return
    if objeto.get("amount_received") != pago["total_centavos"] or str(objeto.get("currency", "")).lower() != MONEDA.lower():
        log.error("El cobro del pago %s no coincide con el total calculado: se revisa a mano", pago["id"])
        return
    cargo = objeto.get("latest_charge")
    cur.execute(SQL_PAGO_PAGADO, (cargo if isinstance(cargo, str) else None, pago["id"]))
    cur.execute(SQL_PEDIDO_ENTREGADO, (pago["pedido_id"],))


def pago_fallido(cur, evento: dict) -> None:
    """`payment_intent.payment_failed`: la tarjeta se rechazó → pago y pedido «fallido». Un aviso tardío de un pago ya
    confirmado no lo cambia. Si la compradora reintenta con otra tarjeta y paga, `pago_confirmado` lo corrige."""
    pago, _ = _pago_del_evento(cur, evento)
    if pago is None:
        return
    cur.execute(SQL_PAGO_FALLIDO, (pago["id"],))
    cur.execute(SQL_PEDIDO_FALLIDO, (pago["pedido_id"],))


def pago_cancelado(cur, evento: dict) -> None:
    """`payment_intent.canceled`: el cobro se canceló sin pagarse → pago «vencido» y pedido «cancelado»."""
    pago, _ = _pago_del_evento(cur, evento)
    if pago is None:
        return
    cur.execute(SQL_PAGO_VENCIDO, (pago["id"],))
    cur.execute(SQL_PEDIDO_CANCELADO, (pago["pedido_id"],))
