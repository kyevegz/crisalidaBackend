"""Retos con recompensa: se cobran al VALIDAR la entrega (issue 13.13a).

Las reglas son las de una compra (compras.py, liberacion.py, reembolsos.py); aquí solo está lo propio de un reto.

Quién es quién
  · la que PUBLICÓ el reto es la «compradora»: paga el precio (la recompensa) MÁS la comisión de Crisálida (8 %);
  · la que HIZO el reto es la «vendedora»: recibe el precio completo (13.9), después de la retención y con su cuenta de Stripe.

Cuándo se cobra
  · Al publicar un reto NO se cobra nada.
  · Al validar la entrega (POST /retos/aceptaciones/{id}/validar) de un reto con recompensa se crea el pedido, el pago y el
    cobro de Stripe, igual que en una compra. La respuesta trae `estado = "pendiente_de_pago"` y lo que la app necesita para
    pagar (`client_secret` de la tarjeta, o la ficha de OXXO / transferencia). La entrega SIGUE en «entregado»: el trabajo no
    se pierde y todavía no hay flores.
  · Cuando Stripe confirma el pago (webhook `payment_intent.succeeded`) la entrega pasa a «validado»: ahí, y solo ahí,
    se dan las flores (los triggers de la base) y se marca el reto como completado. Se avisa a quien hizo el reto.
  · Si el pago falla o vence, la entrega queda «entregado» con el cobro «fallido»/«vencido»/«cancelado»: es la entrega
    pendiente de pago. Se avisa por correo a quien publicó y puede volver a validar (crea un cobro nuevo).
  · Si todavía hay un cobro esperando pago, volver a validar devuelve ese mismo cobro (no se crea otro).
  · Un reto sin recompensa (compensación 0) se valida como siempre: al instante y sin cobro.

Rechazar la entrega
  · No se cobra nada. Si había un cobro con tarjeta esperando pago, se cancela. Si es una ficha de OXXO o de transferencia
    (que no se puede cancelar sin riesgo de perder un pago hecho en la tienda), no se deja rechazar hasta que se pague o venza.
  · Un reembolso de un reto ya pagado sigue las reglas de 13.10a (reembolsos.py): el pedido es de la que publicó. Las flores
    ya dadas no se quitan.

Después de cobrar, el pago a quien hizo el reto es el de 13.9 (`liberacion.py`): con retención de 2 días si es nueva y solo si
su cuenta de Stripe está verificada.
"""
import logging

from fastapi import HTTPException, status
from pydantic import BaseModel

import compras
import despues_del_commit
from avisos import avisar_publicadora
from calculo_pagos import OXXO, centavos_de_pesos, desglose
from compras import (METODOS_DIFERIDOS, MONEDA, SQL_GUARDAR_INTENTO, SQL_GUARDAR_INTENTO_CON_VENCIMIENTO, SQL_NUEVO_PAGO,
                     SQL_PAGO_VENCIDO, SQL_PEDIDO_CANCELADO, TARJETA, _con_metodo_de_pago, _crear_cobro, _datos_de_oxxo,
                     _fecha_iso, _por_que_no_alcanza, _vencimiento_de_oxxo)
from cuentas_stripe import _como_dict
from pagos import cliente_stripe

log = logging.getLogger("crisalida.pagos.retos")

SQL_NUEVO_PEDIDO_DE_RETO = """INSERT INTO pedidos (reto_id, compradora_id, vendedora_id, monto, estado)
                              VALUES (%s, %s, %s, %s, 'pendiente') RETURNING id"""
# El cobro que sigue esperando pago de un reto (como mucho uno: lo exige el índice pedidos_reto_vivo_uq)
SQL_COBRO_PENDIENTE_DEL_RETO = """SELECT pe.id AS pedido_id, pa.id AS pago_id, pa.metodo, pa.stripe_payment_intent_id, pa.vence_en,
                                         pa.precio_centavos, pa.comision_centavos, pa.total_centavos
                                    FROM pedidos pe JOIN pagos pa ON pa.pedido_id = pe.id
                                   WHERE pe.reto_id = %s AND pe.estado = 'pendiente' AND pa.estado = 'pendiente'
                                   ORDER BY pa.creado_en DESC LIMIT 1 FOR UPDATE OF pe, pa"""
# Al confirmarse el pago: la entrega de ESA persona pasa a «validado» (los triggers dan las flores y completan el reto)
# Cobros con tarjeta de este reto que fallaron: se cancelan en Stripe al intentar de nuevo, para que uno viejo no se pague después
SQL_COBROS_FALLIDOS_DEL_RETO = """SELECT pa.stripe_payment_intent_id FROM pedidos pe JOIN pagos pa ON pa.pedido_id = pe.id
                                    WHERE pe.reto_id = %s AND pa.estado = 'fallido' AND pa.metodo = 'tarjeta'
                                      AND pa.stripe_payment_intent_id IS NOT NULL"""
SQL_VALIDAR_POR_PAGO = """UPDATE reto_aceptaciones SET estado = 'validado'
                           WHERE reto_id = %s AND usuaria_id = %s AND estado = 'entregado' RETURNING id"""
SQL_TITULO_DE_RETO = "SELECT titulo FROM retos WHERE id = %s"
SQL_FLORES_DE_ENTREGA = "SELECT COALESCE(sum(flores), 0) AS n FROM eventos_progreso WHERE tipo = 'reto' AND referencia_id = %s"


class CobroRetoIn(BaseModel):
    """Cuerpo OPCIONAL de «validar»: cómo va a pagar quien publicó. Sin cuerpo se paga con tarjeta.
    Nombre y correo solo para OXXO; van directo a Stripe y no se guardan."""
    metodo: str = TARJETA
    nombre: str | None = None
    correo: str | None = None


def _es_reto_pagado(entrega: dict) -> bool:
    compensacion = entrega.get("compensacion")
    return compensacion is not None and centavos_de_pesos(compensacion) > 0


def _respuesta_del_cobro(aceptacion_id, pedido_id, pago_id, intento_id, metodo, d, vence=None) -> dict:
    """Lo que se guarda para reintentos y se devuelve: sin ningún secreto (el client_secret y la ficha se piden a Stripe)."""
    respuesta = {"aceptacion_id": str(aceptacion_id), "estado": "pendiente_de_pago", "flores_otorgadas": 0,
                 "pedido_id": str(pedido_id), "pago_id": str(pago_id), "payment_intent_id": intento_id, "metodo": metodo,
                 "moneda": MONEDA, "precio_centavos": d["precio_centavos"], "comision_centavos": d["comision_centavos"],
                 "total_centavos": d["total_centavos"]}
    if vence is not None:
        respuesta["vence_en"] = _fecha_iso(vence)
    return respuesta


def con_los_datos_de_pago(respuesta: dict) -> dict:
    """Agrega a la respuesta guardada el `client_secret` (tarjeta) o la ficha (OXXO / transferencia), pidiéndolos a Stripe."""
    try:
        intento = _como_dict(cliente_stripe().payment_intents.retrieve(respuesta["payment_intent_id"]))
    except Exception:
        log.exception("Stripe falló al recuperar el cobro de un reto")
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, compras.MENSAJE_STRIPE)
    return {**_con_metodo_de_pago(respuesta, intento), "estado": "pendiente_de_pago"}     # el estado es el de la entrega, no el de la ficha


def cobrar_entrega(cur, entrega: dict, uid, clave: str, datos: CobroRetoIn, configuracion) -> dict:
    """Crea (o retoma) el cobro de la recompensa de un reto cuya entrega se está validando. Dentro de la transacción de «validar».
    Devuelve la respuesta SIN secretos. 422 monto o método que no sirven · 502 Stripe no respondió."""
    aceptacion_id, reto_id = entrega["id"], entrega["reto_id"]
    d = desglose(centavos_de_pesos(entrega["compensacion"]), configuracion.comision_porcentaje)
    cur.execute(compras.SQL_VENCER_ABANDONADAS, (compras.HORAS_PARA_ABANDONAR,))
    cur.execute(SQL_COBRO_PENDIENTE_DEL_RETO, (reto_id,))
    previo = cur.fetchone()
    if previo is not None:      # ya hay un cobro esperando pago: se retoma, no se crea otro
        return _respuesta_del_cobro(aceptacion_id, previo["pedido_id"], previo["pago_id"], previo["stripe_payment_intent_id"],
                                    previo["metodo"], previo, previo.get("vence_en"))

    cur.execute(SQL_COBROS_FALLIDOS_DEL_RETO, (reto_id,))
    for viejo in cur.fetchall():
        try:
            cliente_stripe().payment_intents.cancel(viejo["stripe_payment_intent_id"])
        except Exception:      # si ya se había cancelado (o Stripe no responde) no impide el cobro nuevo
            log.warning("No se pudo cancelar un cobro viejo del reto %s", reto_id)

    metodo = datos.metodo
    if metodo not in d.metodos:
        if metodo not in (TARJETA, OXXO, "transferencia"):
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Método de pago no válido")
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, _por_que_no_alcanza(metodo, d.total_centavos))
    nombre = correo = None
    if metodo == OXXO:
        nombre, correo = _datos_de_oxxo(datos)

    cur.execute(SQL_NUEVO_PEDIDO_DE_RETO, (reto_id, uid, entrega["usuaria_id"], entrega["compensacion"]))
    pedido_id = cur.fetchone()["id"]
    cur.execute(SQL_NUEVO_PAGO, (pedido_id, metodo, d.precio_centavos, d.comision_centavos, d.comision_porcentaje, d.total_centavos))
    pago_id = cur.fetchone()["id"]
    intento = _crear_cobro(cliente_stripe(), metodo, d, uid, clave, pedido_id, pago_id, nombre, correo)

    vence = None
    if metodo == TARJETA:
        cur.execute(SQL_GUARDAR_INTENTO, (intento["id"], pago_id))
    else:
        ficha = compras._instrucciones(intento)
        if ficha is None:
            log.error("Stripe no devolvió la ficha del pago %s (%s)", pago_id, metodo)
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, compras.MENSAJE_STRIPE)
        vence = (_vencimiento_de_oxxo(ficha) if metodo == OXXO
                 else compras._ahora() + compras.timedelta(days=compras.DIAS_TRANSFERENCIA))
        cur.execute(SQL_GUARDAR_INTENTO_CON_VENCIMIENTO, (intento["id"], vence, pago_id))
    return _respuesta_del_cobro(aceptacion_id, pedido_id, pago_id, intento["id"], metodo,
                                {"precio_centavos": d.precio_centavos, "comision_centavos": d.comision_centavos,
                                 "total_centavos": d.total_centavos}, vence)


def soltar_cobro_pendiente(cur, reto_id) -> None:
    """Antes de RECHAZAR una entrega: si había un cobro esperando pago, se cancela para no cobrar nada.
    Tarjeta: se cancela en Stripe (si Stripe dice que no se pudo —quizá ya pagó—, 409 y no se rechaza).
    OXXO / transferencia: 409 (la ficha vence sola; cancelarla podría perder un pago ya hecho en la tienda)."""
    cur.execute(SQL_COBRO_PENDIENTE_DEL_RETO, (reto_id,))
    cobro = cur.fetchone()
    if cobro is None:
        return
    if cobro["metodo"] in METODOS_DIFERIDOS:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            "Hay una ficha de pago esperando. Espera a que se pague o venza para rechazar esta entrega")
    if cobro["stripe_payment_intent_id"]:
        try:
            cliente_stripe().payment_intents.cancel(cobro["stripe_payment_intent_id"])
        except Exception:
            log.exception("Stripe no pudo cancelar el cobro del reto %s", reto_id)
            raise HTTPException(status.HTTP_409_CONFLICT,
                                "No pudimos cancelar el pago pendiente. Si ya pagaste, espera su confirmación")
    cur.execute(SQL_PAGO_VENCIDO, (cobro["pago_id"],))
    cur.execute(SQL_PEDIDO_CANCELADO, (cobro["pedido_id"],))


# ---------------------------------------------------------------- lo que dispara el webhook (se llama desde compras.py)

def entrega_pagada(cur, pago: dict) -> None:
    """El pago de un reto quedó confirmado: la entrega pasa a «validado» (flores y reto completado por la base) y se avisa
    a quien lo hizo, ya con todo guardado. Si la entrega ya no está «entregado» no se toca nada y se deja constancia:
    el dinero está cobrado y se resuelve a mano o con un reembolso (13.10a)."""
    cur.execute(SQL_VALIDAR_POR_PAGO, (pago["reto_id"], pago["vendedora_id"]))
    entrega = cur.fetchone()
    if entrega is None:
        log.error("Se cobró el pedido %s pero su entrega ya no estaba pendiente: se revisa a mano", pago["pedido_id"])
        return
    cur.execute(SQL_FLORES_DE_ENTREGA, (entrega["id"],))
    flores = int(cur.fetchone()["n"])
    cur.execute(SQL_TITULO_DE_RETO, (pago["reto_id"],))
    titulo = cur.fetchone()["titulo"]
    despues_del_commit.agregar(
        avisar_publicadora, pago["vendedora_id"], "Crisálida: validaron tu entrega",
        f"¡Felicidades! Validaron tu entrega del reto «{titulo}» y ganaste {flores} flores para Lilu. 🌸\n\n"
        "Tu pago se transfiere a tu cuenta de cobros en cuanto termine su periodo de espera.")


def cobro_sin_completar(cur, pago: dict, vencio: bool) -> None:
    """El pago de un reto falló, venció o se canceló: la entrega queda pendiente de pago (no se pierde nada) y se avisa
    por correo a quien publicó, ya guardado todo. Solo si el cobro seguía esperando pago (un aviso repetido no avisa otra vez)."""
    if pago["estado"] != "pendiente":
        return
    cur.execute(SQL_TITULO_DE_RETO, (pago["reto_id"],))
    titulo = cur.fetchone()["titulo"]
    motivo = "La ficha de pago venció sin pagarse" if vencio else "No se pudo completar el pago"
    despues_del_commit.agregar(
        avisar_publicadora, pago["compradora_id"], "Crisálida: falta el pago de tu reto",
        f"{motivo} del reto «{titulo}».\n\nLa entrega sigue guardada y pendiente de pago. Entra a «Mis retos publicados», "
        "abre la entrega y vuelve a validarla para intentar de nuevo. Mientras no se pague, quien hizo el reto no recibe sus flores.")