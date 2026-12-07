"""Compra con tarjeta (13.7a), OXXO y transferencia (13.8a): POST /pagos/compras y los manejadores del webhook.

Cómo funciona una compra
1. La app llama `POST /pagos/compras` con la publicación y un `Idempotency-Key` (UUID que genera el teléfono).
2. El servidor calcula el total (precio + comisión, ver calculo_pagos.py), crea el PEDIDO y el PAGO en estado «pendiente»
   y el cobro (PaymentIntent) en Stripe, todo en una sola transacción: si algo falla no queda nada a medias.
3. Le devuelve a la app el `client_secret` del cobro: con él la app muestra la hoja de pago de Stripe (tarjeta o Google Pay).
   Los datos de la tarjeta van de la app directo a Stripe; este servidor nunca los ve.
4. El pedido NO se marca como pagado porque la app diga que pagó: solo cuando llega el aviso `payment_intent.succeeded`
   (webhook). Si el pago se rechaza llega `payment_intent.payment_failed` y el pedido queda «fallido».
5. El dinero queda en la cuenta de Crisálida; todavía no se transfiere a la vendedora (issue 13.9).

OXXO y transferencia (13.8a): no se pagan al instante. El servidor confirma el cobro con Stripe en el momento y devuelve la
ficha (OXXO: referencia y página con el código de barras) o las instrucciones (transferencia: CLABE y referencia). El pedido
queda «pendiente» y el pago «pendiente» hasta que Stripe avise `payment_intent.succeeded`: OXXO, al siguiente día hábil
de que paga en la tienda; transferencia, hasta 1 día hábil. No hay `client_secret`: la app no confirma nada, solo muestra la ficha.
  · OXXO: la ficha vence a los 5 días (`DIAS_FICHA_OXXO`; Stripe permite de 1 a 7). Solo de $10.00 a $10,000.00 de TOTAL.
    Stripe pide nombre y correo para emitirla: llegan en la petición, van directo a Stripe y NO se guardan en esta base
    de datos, ni en las respuestas, ni en el log.
  · Transferencia: se crea un «cliente» de Stripe vacío (solo con el id del pedido, sin nombre ni correo) para tener su CLABE.
    La ficha vence a los 3 días (`DIAS_TRANSFERENCIA`, plazo propio de Crisálida).
  · Si la ficha vence sin pago: Stripe avisa `payment_intent.payment_failed` (OXXO) o `payment_intent.canceled` y el pago y el
    pedido pasan a «vencido». Por si el aviso no llega, al consultar el pedido (GET) pasados `DIAS_DE_GRACIA` días de la
    fecha de vencimiento se cancela el cobro en Stripe (si no se pagó) y se marca «vencido». La gracia es larga a propósito: quien
    paga el último día en una tienda puede tardar días hábiles en confirmarse y su pago se respeta aunque llegue tarde.
  · OXXO no se puede reembolsar ni disputar (Stripe lo impide); eso lo resuelve 13.10. El dinero de OXXO y transferencia tarda
    hasta 4 y 3 días hábiles en estar disponible: la transferencia a la vendedora (13.9) debe usar `source_transaction`
    con el cargo (`pagos.stripe_charge_id`, que ya se guarda) para no depender de ese saldo.

Reintentos: la misma clave devuelve el mismo pedido y NO cobra otra vez (ni aquí ni en Stripe).
Una publicación nunca queda bloqueada por un pago que falla o que no se completa: comprar no aparta nada, y los pagos
que nadie completa se cancelan solos pasadas `HORAS_PARA_ABANDONAR` horas (o al tocar «cancelar» en la app).

Rutas: POST /pagos/compras · GET /pagos/compras/{pedido_id} (estado) · POST /pagos/compras/{pedido_id}/cancelar

Estados que usa este módulo (ver sql/migraciones/020_pagos.sql)
  pedido: pendiente → entregado (pago confirmado) · fallido (rechazado) · cancelado (no se completó o se canceló)
                    · vencido (la ficha de OXXO o de transferencia venció sin pago)
  pago:   pendiente → pagado · fallido · vencido (no se completó)
Si llega un pago exitoso de un pedido que se había marcado fallido o cancelado, se respeta el pago (la compradora sí pagó).
"""
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel

from calculo_pagos import MAXIMO_OXXO_CENTAVOS, MINIMO_CENTAVOS, MONEDA, OXXO, TARJETA, TRANSFERENCIA, centavos_de_pesos, desglose
from cuentas_stripe import _como_dict
from db import obtener_conexion
from dependencias import usuaria_compradora
from idempotencia import clave_idempotencia, guardar_respuesta, reservar
from liberacion import fecha_de_liberacion
from marketplace import _SIN_BLOQUEOS
from pagos import ConfiguracionPagos, cliente_stripe, configuracion_o_503

log = logging.getLogger("crisalida.pagos.compras")

router = APIRouter(tags=["pagos"])

OPERACION = "compra_tarjeta"        # nombre histórico: ahora cubre los tres métodos; no se cambia para no romper claves ya usadas
HORAS_PARA_ABANDONAR = 2            # solo tarjeta: un cobro que nadie completa se cancela solo
DIAS_FICHA_OXXO = 5                 # vencimiento de la ficha de OXXO (Stripe permite de 1 a 7; su valor por defecto es 5)
DIAS_TRANSFERENCIA = 3              # plazo de Crisálida para recibir una transferencia
DIAS_DE_GRACIA = 3                  # después del vencimiento, antes de dar por vencido un pedido por nuestra cuenta
METODOS_DIFERIDOS = (OXXO, TRANSFERENCIA)   # los que se pagan después y se confirman por webhook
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
SQL_GUARDAR_INTENTO_CON_VENCIMIENTO = "UPDATE pagos SET stripe_payment_intent_id = %s, vence_en = %s WHERE id = %s"
SQL_VENCER_ABANDONADAS = """WITH vencidos AS (
        UPDATE pagos SET estado = 'vencido'
         WHERE metodo = 'tarjeta' AND estado = 'pendiente'
           AND creado_en < now() - make_interval(hours => %s)
        RETURNING pedido_id)
    UPDATE pedidos SET estado = 'cancelado'
     WHERE id IN (SELECT pedido_id FROM vencidos) AND estado = 'pendiente'"""
SQL_PEDIDO_DE_COMPRADORA = """SELECT pe.id AS pedido_id, pe.estado AS pedido_estado, pa.id AS pago_id, pa.metodo,
                                     pa.estado AS pago_estado, pa.vence_en, pa.stripe_payment_intent_id
                                FROM pedidos pe JOIN pagos pa ON pa.pedido_id = pe.id
                               WHERE pe.id::text = %s AND pe.compradora_id = %s
                                 FOR UPDATE OF pe, pa"""
SQL_ESTADO_DE_COMPRA = """SELECT pe.id AS pedido_id, pe.estado AS pedido_estado, pa.estado AS pago_estado, pa.total_centavos,
                                 pa.metodo, pa.vence_en, pa.stripe_payment_intent_id
                            FROM pedidos pe JOIN pagos pa ON pa.pedido_id = pe.id
                           WHERE pe.id::text = %s AND pe.compradora_id = %s"""
SQL_PAGO_POR_INTENTO = """SELECT pa.id, pa.pedido_id, pa.metodo, pa.estado, pa.total_centavos, pe.vendedora_id,
                                  pe.compradora_id, pe.reto_id
                            FROM pagos pa JOIN pedidos pe ON pe.id = pa.pedido_id
                           WHERE pa.stripe_payment_intent_id = %s FOR UPDATE OF pa"""
SQL_PAGO_PAGADO = ("UPDATE pagos SET estado = 'pagado', pagado_en = %s, retenido_hasta = %s, stripe_charge_id = %s "
                   "WHERE id = %s")
SQL_PEDIDO_ENTREGADO = "UPDATE pedidos SET estado = 'entregado' WHERE id = %s AND estado IN ('pendiente', 'fallido', 'cancelado', 'vencido')"
SQL_PAGO_FALLIDO = "UPDATE pagos SET estado = 'fallido' WHERE id = %s AND estado = 'pendiente'"
SQL_PEDIDO_FALLIDO = "UPDATE pedidos SET estado = 'fallido' WHERE id = %s AND estado = 'pendiente'"
SQL_PAGO_VENCIDO = "UPDATE pagos SET estado = 'vencido' WHERE id = %s AND estado = 'pendiente'"
SQL_PEDIDO_CANCELADO = "UPDATE pedidos SET estado = 'cancelado' WHERE id = %s AND estado = 'pendiente'"
SQL_PEDIDO_VENCIDO = "UPDATE pedidos SET estado = 'vencido' WHERE id = %s AND estado = 'pendiente'"


class CompraIn(BaseModel):
    publicacion_id: uuid.UUID
    metodo: Literal["tarjeta", "oxxo", "transferencia"] = "tarjeta"
    # Solo para OXXO (Stripe los pide para emitir la ficha). Van directo a Stripe: no se guardan aquí ni se devuelven.
    nombre: str | None = None
    correo: str | None = None


_CORREO = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s]+$")


def _datos_de_oxxo(datos: "CompraIn") -> tuple[str, str]:
    """Nombre y correo para la ficha de OXXO, ya limpios. 422 si faltan o no sirven (sin repetir lo que escribió)."""
    nombre = " ".join((datos.nombre or "").split())
    correo = (datos.correo or "").strip()
    if not 1 <= len(nombre) <= 100:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Para pagar en OXXO escribe tu nombre (hasta 100 letras)")
    if len(correo) > 254 or not _CORREO.match(correo):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Para pagar en OXXO escribe un correo válido")
    return nombre, correo


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


def _fecha_iso(valor) -> str | None:
    return valor.isoformat() if isinstance(valor, datetime) else None


def _instrucciones(intento: dict) -> dict | None:
    """La ficha que ve la compradora, sacada de lo que Stripe puso en `next_action`. None si no hay (ya se pagó, venció...).
    OXXO: referencia de 14 dígitos y la página de Stripe con el código de barras. Transferencia: CLABE, banco y referencia."""
    accion = intento.get("next_action") or {}
    tipo = accion.get("type")
    detalle = accion.get(tipo) if isinstance(tipo, str) else None
    if not isinstance(detalle, dict):
        return None
    if tipo == "oxxo_display_details":
        vence = detalle.get("expires_after")
        return {"tipo": OXXO, "referencia": detalle.get("number"), "url": detalle.get("hosted_voucher_url"),
                "vence_en": _fecha_iso(datetime.fromtimestamp(vence, tz=timezone.utc)) if isinstance(vence, (int, float)) else None}
    if tipo == "display_bank_transfer_instructions":
        spei = next((f["spei"] for f in (detalle.get("financial_addresses") or [])
                     if isinstance(f, dict) and isinstance(f.get("spei"), dict)), {})
        return {"tipo": TRANSFERENCIA, "clabe": spei.get("clabe"), "banco": spei.get("bank_name"),
                "referencia": detalle.get("reference"), "url": detalle.get("hosted_instructions_url")}
    return None


def _vencimiento_de_oxxo(instrucciones: dict | None) -> datetime:
    """Cuándo vence la ficha de OXXO según Stripe; si no lo dijo, los días que pedimos."""
    texto = (instrucciones or {}).get("vence_en")
    return datetime.fromisoformat(texto) if texto else _ahora() + timedelta(days=DIAS_FICHA_OXXO)



def _crear_cobro(c, metodo, d, uid, clave, pedido_id, pago_id, nombre, correo) -> dict:
    """Crea el cobro en Stripe y lo devuelve como diccionario. Cualquier falla se vuelve 502 (sin detalles de Stripe)."""
    comun = {
        "amount": d.total_centavos,
        "currency": MONEDA.lower(),
        # `transfer_group` ata este cobro a la transferencia futura a la vendedora (13.9)
        "transfer_group": f"pedido_{pedido_id}",
        "metadata": {"pedido_id": str(pedido_id), "pago_id": str(pago_id)},
    }
    opciones = {"idempotency_key": f"compra-{uid}-{clave}"}
    try:
        if metodo == TARJETA:
            # `allowed_payment_method_types` (y no `payment_method_types`, que Stripe quitó): solo tarjeta, que incluye Google Pay
            return _como_dict(c.payment_intents.create(
                params={**comun, "allowed_payment_method_types": ["card"]}, options=opciones))
        if metodo == OXXO:
            # Se confirma aquí mismo: Stripe emite la ficha y la deja en `next_action`. Nombre y correo solo viajan a Stripe.
            return _como_dict(c.payment_intents.create(
                params={**comun, "allowed_payment_method_types": ["oxxo"], "confirm": True,
                        "payment_method_data": {"type": "oxxo", "billing_details": {"name": nombre, "email": correo}},
                        "payment_method_options": {"oxxo": {"expires_after_days": DIAS_FICHA_OXXO}}},
                options=opciones))
        # transferencia: la CLABE de Stripe es de un «cliente»; se crea uno por compra, sin nombre ni correo
        cliente = _como_dict(c.customers.create(
            params={"metadata": {"pedido_id": str(pedido_id), "pago_id": str(pago_id)}},
            options={"idempotency_key": f"cliente-{uid}-{clave}"}))
        return _como_dict(c.payment_intents.create(
            params={**comun, "customer": cliente["id"], "allowed_payment_method_types": ["customer_balance"],
                    "confirm": True, "payment_method_data": {"type": "customer_balance"},
                    "payment_method_options": {"customer_balance": {
                        "funding_type": "bank_transfer", "bank_transfer": {"type": "mx_bank_transfer"}}}},
            options=opciones))
    except Exception:
        log.exception("Stripe falló al crear el cobro (%s) de la usuaria %s", metodo, uid)   # sin datos de la compradora
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, MENSAJE_STRIPE)


def _con_metodo_de_pago(respuesta: dict, intento: dict) -> dict:
    """Lo que la app necesita para seguir: el `client_secret` (tarjeta) o la ficha (OXXO y transferencia)."""
    if respuesta.get("metodo", TARJETA) == TARJETA:
        return {**respuesta, "client_secret": intento["client_secret"]}
    ficha = _instrucciones(intento)       # solo existe mientras el pago sigue esperando a la compradora
    return {**respuesta, "estado": "pendiente" if ficha else None, "instrucciones": ficha}


# ---------------------------------------------------------------- rutas

@router.post("/pagos/compras")
def comprar(
    datos: CompraIn,
    usuaria: dict = Depends(usuaria_compradora),
    clave: str | None = Depends(clave_idempotencia),
    configuracion: ConfiguracionPagos = Depends(configuracion_o_503),
):
    """Crea el pedido, el pago y el cobro de Stripe de una compra con tarjeta (o Google Pay), OXXO o transferencia.
    Tarjeta: devuelve el `client_secret` para la hoja de pago. OXXO y transferencia: devuelven `instrucciones` (la ficha) y
    el pedido queda pendiente hasta que Stripe confirme el pago. Falta `Idempotency-Key` → 422.
    403 compra de su propia publicación · 404 la publicación no existe o no se ve · 422 monto fuera de las reglas del método
    o faltan nombre y correo de OXXO · 502 Stripe no respondió · 503 pagos apagados."""
    if clave is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Falta el encabezado Idempotency-Key")
    uid = usuaria["id"]
    publicacion_id = str(datos.publicacion_id)
    metodo = datos.metodo
    previa = None
    respuesta = None
    intento = None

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
                    if metodo not in d.metodos:
                        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, _por_que_no_alcanza(metodo, d.total_centavos))
                    nombre = correo = None
                    if metodo == OXXO:
                        nombre, correo = _datos_de_oxxo(datos)

                    cur.execute(SQL_NUEVO_PEDIDO, (uid, publicacion["id"]))
                    pedido_id = cur.fetchone()["id"]
                    cur.execute(SQL_NUEVO_PAGO, (pedido_id, metodo, d.precio_centavos, d.comision_centavos,
                                                 d.comision_porcentaje, d.total_centavos))
                    pago_id = cur.fetchone()["id"]

                    intento = _crear_cobro(cliente_stripe(), metodo, d, uid, clave, pedido_id, pago_id, nombre, correo)

                    respuesta = {
                        "pedido_id": str(pedido_id), "pago_id": str(pago_id), "payment_intent_id": intento["id"],
                        "metodo": metodo, "moneda": MONEDA, "precio_centavos": d.precio_centavos,
                        "comision_centavos": d.comision_centavos, "total_centavos": d.total_centavos,
                    }
                    if metodo == TARJETA:
                        cur.execute(SQL_GUARDAR_INTENTO, (intento["id"], pago_id))
                    else:
                        fichas = _instrucciones(intento)
                        if fichas is None:
                            log.error("Stripe no devolvió la ficha del pago %s (%s)", pago_id, metodo)
                            raise HTTPException(status.HTTP_502_BAD_GATEWAY, MENSAJE_STRIPE)
                        vence = _vencimiento_de_oxxo(fichas) if metodo == OXXO else _ahora() + timedelta(days=DIAS_TRANSFERENCIA)
                        cur.execute(SQL_GUARDAR_INTENTO_CON_VENCIMIENTO, (intento["id"], vence, pago_id))
                        respuesta["vence_en"] = _fecha_iso(vence)
                    # Ni el client_secret ni la ficha se guardan en la base: si la app reintenta, se vuelven a pedir a Stripe.
                    guardar_respuesta(cur, uid, clave, respuesta)
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    if previa is not None:      # reintento con la misma clave: mismo pedido, sin cobrar otra vez
        try:
            intento = _como_dict(cliente_stripe().payment_intents.retrieve(previa["payment_intent_id"]))
        except Exception:
            log.exception("Stripe falló al recuperar el cobro de un reintento de la usuaria %s", uid)
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, MENSAJE_STRIPE)
        respuesta = previa
    return _con_metodo_de_pago(respuesta, intento)


def _por_que_no_alcanza(metodo: str, total_centavos: int) -> str:
    """Explicación para el 422 cuando el total no entra en las reglas del método (calculo_pagos.metodos_disponibles)."""
    minimo = f"${MINIMO_CENTAVOS // 100}.00"
    if metodo == OXXO and total_centavos > MAXIMO_OXXO_CENTAVOS:
        return f"OXXO solo acepta pagos de {minimo} a ${MAXIMO_OXXO_CENTAVOS // 100:,}.00 (con la comisión incluida): usa tarjeta o transferencia"
    nombre = {OXXO: "OXXO", TRANSFERENCIA: "transferencia"}.get(metodo, "tarjeta")
    if metodo == OXXO:
        return f"OXXO solo acepta pagos de {minimo} a ${MAXIMO_OXXO_CENTAVOS // 100:,}.00 (con la comisión incluida)"
    return f"Este precio es menor al mínimo para pagar con {nombre} ({minimo})"


def _vencida(fila) -> bool:
    """¿Ya pasó la fecha de vencimiento de la ficha más los días de gracia?"""
    vence = fila.get("vence_en")
    return fila["metodo"] in METODOS_DIFERIDOS and isinstance(vence, datetime) and _ahora() > vence + timedelta(days=DIAS_DE_GRACIA)


def _vencer_si_corresponde(pedido_id: str, uid) -> None:
    """Red de seguridad por si Stripe no avisó el vencimiento: pasada la gracia, se cancela el cobro en Stripe (si no se pagó)
    y el pago y el pedido quedan «vencido». Si Stripe dice que SÍ se pagó, no se toca: ese aviso (webhook) lo confirma.
    Si Stripe no responde, no se cambia nada y se vuelve a intentar en la próxima consulta."""
    with obtener_conexion() as conn:
        try:
            with conn.cursor() as cur:
                cur.execute(SQL_PEDIDO_DE_COMPRADORA, (pedido_id, uid))
                fila = cur.fetchone()
                if fila is None or fila["pedido_estado"] != "pendiente" or fila["pago_estado"] != "pendiente" or not _vencida(fila):
                    conn.rollback()
                    return
                id_intento = fila["stripe_payment_intent_id"]
                if id_intento:
                    try:
                        estado = _como_dict(cliente_stripe().payment_intents.retrieve(id_intento)).get("status")
                        if estado == "succeeded":
                            conn.rollback()
                            return
                        if estado != "canceled":
                            cliente_stripe().payment_intents.cancel(id_intento)
                    except Exception:
                        log.exception("No se pudo cerrar la ficha vencida del pedido %s", pedido_id)
                        conn.rollback()
                        return
                cur.execute(SQL_PAGO_VENCIDO, (fila["pago_id"],))
                cur.execute(SQL_PEDIDO_VENCIDO, (fila["pedido_id"],))
            conn.commit()
        except Exception:
            conn.rollback()
            raise


@router.get("/pagos/compras/{pedido_id}")
def estado_de_compra(pedido_id: str, usuaria: dict = Depends(usuaria_compradora)):
    """En qué va una compra de la compradora. La app lo consulta después de cerrar la hoja de pago (tarjeta) o para volver a
    ver la ficha (OXXO y transferencia): el resultado se muestra cuando el SERVIDOR confirma el pago (`pagado` = true).
    `estado` es el del pedido: pendiente · entregado (pago confirmado) · fallido · cancelado · vencido · completado...
    Mientras una ficha de OXXO o de transferencia siga esperando el pago, trae también `instrucciones` y `vence_en`."""
    uid = usuaria["id"]
    for _ in range(2):
        with obtener_conexion() as conn:
            with conn.cursor() as cur:
                cur.execute(SQL_ESTADO_DE_COMPRA, (pedido_id, uid))
                fila = cur.fetchone()
        if fila is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Pedido no encontrado")
        if fila["pedido_estado"] == "pendiente" and fila["pago_estado"] == "pendiente" and _vencida(fila):
            _vencer_si_corresponde(pedido_id, uid)      # y se vuelve a leer para responder con lo que quedó
            continue
        break
    respuesta = {
        "pedido_id": str(fila["pedido_id"]),
        "estado": fila["pedido_estado"],
        "pago_estado": fila["pago_estado"],
        "metodo": fila["metodo"],
        "total_centavos": fila["total_centavos"],
        "pagado": fila["pedido_estado"] in ("entregado", "completado"),
    }
    if fila["metodo"] in METODOS_DIFERIDOS:
        respuesta["vence_en"] = _fecha_iso(fila.get("vence_en"))
        respuesta["instrucciones"] = None
        if fila["pedido_estado"] == "pendiente" and fila["pago_estado"] == "pendiente" and fila.get("stripe_payment_intent_id"):
            try:      # la ficha no se guarda en la base: se pide a Stripe. Si no responde, la app sigue mostrando el estado
                respuesta["instrucciones"] = _instrucciones(_como_dict(cliente_stripe().payment_intents.retrieve(
                    fila["stripe_payment_intent_id"])))
            except Exception:
                log.exception("Stripe falló al recuperar la ficha del pedido %s", pedido_id)
    return respuesta


@router.post("/pagos/compras/{pedido_id}/cancelar")
def cancelar_compra(
    pedido_id: str,
    usuaria: dict = Depends(usuaria_compradora),
    _c: ConfiguracionPagos = Depends(configuracion_o_503),
):
    """La compradora cerró la hoja de pago sin pagar: se cancela el cobro y el pedido queda «cancelado».
    Solo sirve mientras el pedido siga «pendiente» (si ya se pagó, 409). Las fichas de OXXO y de transferencia NO se cancelan
    desde aquí: vencen solas, porque quien ya pagó en la tienda todavía no aparece como pagado y su dinero se perdería."""
    with obtener_conexion() as conn:
        try:
            with conn.cursor() as cur:
                cur.execute(SQL_PEDIDO_DE_COMPRADORA, (pedido_id, usuaria["id"]))
                fila = cur.fetchone()
                if fila is None:
                    raise HTTPException(status.HTTP_404_NOT_FOUND, "Pedido no encontrado")
                if fila["pedido_estado"] != "pendiente" or fila["pago_estado"] != "pendiente":
                    raise HTTPException(status.HTTP_409_CONFLICT, "Este pedido ya no se puede cancelar")
                if fila["metodo"] in METODOS_DIFERIDOS:
                    raise HTTPException(status.HTTP_409_CONFLICT,
                                        "Esta ficha vence sola. Si ya pagaste, espera la confirmación; si no, simplemente no la pagues")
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

def _retos():
    """El módulo de retos pagados (13.13a). Se importa aquí porque él también importa este módulo."""
    import cobro_retos
    return cobro_retos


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
    También guarda desde cuándo se le puede transferir a la vendedora (`retenido_hasta`, ver liberacion.py).
    Solo si el monto y la moneda cobrados coinciden con lo que Crisálida calculó; si no, se deja constancia y no se toca nada."""
    pago, objeto = _pago_del_evento(cur, evento)
    if pago is None or pago["estado"] in ("pagado", "liberado", "reembolsado"):
        return
    if objeto.get("amount_received") != pago["total_centavos"] or str(objeto.get("currency", "")).lower() != MONEDA.lower():
        log.error("El cobro del pago %s no coincide con el total calculado: se revisa a mano", pago["id"])
        return
    cargo = objeto.get("latest_charge")
    ahora = _ahora()
    # 13.9: la vendedora nueva espera 2 días desde la confirmación; la que ya tiene historial, no
    retenido_hasta = fecha_de_liberacion(cur, pago["vendedora_id"], ahora)
    cur.execute(SQL_PAGO_PAGADO, (ahora, retenido_hasta, cargo if isinstance(cargo, str) else None, pago["id"]))
    cur.execute(SQL_PEDIDO_ENTREGADO, (pago["pedido_id"],))
    if pago.get("reto_id") is not None:       # 13.13a: el pago de un reto valida la entrega
        _retos().entrega_pagada(cur, pago)


def pago_fallido(cur, evento: dict) -> None:
    """`payment_intent.payment_failed`: la tarjeta se rechazó → pago y pedido «fallido». Un aviso tardío de un pago ya
    confirmado no lo cambia. Si la compradora reintenta con otra tarjeta y paga, `pago_confirmado` lo corrige.
    En OXXO y transferencia este aviso significa que la ficha venció sin pago → pago y pedido «vencido»."""
    pago, _ = _pago_del_evento(cur, evento)
    if pago is None:
        return
    if pago["metodo"] in METODOS_DIFERIDOS:
        cur.execute(SQL_PAGO_VENCIDO, (pago["id"],))
        cur.execute(SQL_PEDIDO_VENCIDO, (pago["pedido_id"],))
        if pago.get("reto_id") is not None:
            _retos().cobro_sin_completar(cur, pago, vencio=True)
        return
    cur.execute(SQL_PAGO_FALLIDO, (pago["id"],))
    cur.execute(SQL_PEDIDO_FALLIDO, (pago["pedido_id"],))
    if pago.get("reto_id") is not None:
        _retos().cobro_sin_completar(cur, pago, vencio=False)


def pago_cancelado(cur, evento: dict) -> None:
    """`payment_intent.canceled`: el cobro se canceló sin pagarse → pago «vencido» y pedido «cancelado».
    Una ficha de OXXO o de transferencia no la cancela la compradora (vence sola), así que ahí el pedido queda «vencido»."""
    pago, _ = _pago_del_evento(cur, evento)
    if pago is None:
        return
    cur.execute(SQL_PAGO_VENCIDO, (pago["id"],))
    cur.execute(SQL_PEDIDO_VENCIDO if pago["metodo"] in METODOS_DIFERIDOS else SQL_PEDIDO_CANCELADO, (pago["pedido_id"],))
    if pago.get("reto_id") is not None:
        _retos().cobro_sin_completar(cur, pago, vencio=pago["metodo"] in METODOS_DIFERIDOS)