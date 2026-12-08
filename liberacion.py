"""Pago a la vendedora (issue 13.9).

Cuando la compradora paga, el dinero queda en la cuenta de Crisálida en Stripe. Este módulo lo TRANSFIERE a la
vendedora (su cuenta conectada, 13.5a) cuando ya se puede, y no antes. Las reglas están en `docs/reglas-de-pagos.md`
del repositorio de la app.

Cuándo se transfiere (todo a la vez)
  1. Pasó `retenido_hasta`. Se guarda al confirmarse el pago (`fecha_de_liberacion`):
       · vendedora NUEVA (menos de 3 ventas completadas sin reclamos): confirmación + 2 días;
       · vendedora CON historial: la misma confirmación, o sea que no espera.
  2. No hay un reembolso en curso (`pagos.reembolso_en_curso`, la enciende el issue 13.10).
  3. El dinero ya está DISPONIBLE en el saldo de Crisálida (el cobro con tarjeta tarda unos 2 días; OXXO, hasta 4 días
     hábiles; transferencia, hasta 3). Se pregunta a Stripe (`available_on` del movimiento de saldo del cargo).
  4. La vendedora tiene su cuenta de Stripe VERIFICADA. Si no, el pago espera y se le avisa UNA vez por correo
     (si lo tiene verificado); en cuanto se verifique, la siguiente corrida lo transfiere.

Qué se transfiere: solo el PRECIO (`precio_centavos`), sin la comisión de Crisálida, MENOS lo que la vendedora le deba a
Crisálida por reembolsos anteriores (`descuentos_vendedora`, issue 13.10a). La transferencia lleva `source_transaction`
(el cargo de la compradora) para que Stripe la ligue a ese cobro. Si la deuda cubre todo el precio, no se transfiere nada:
el pago queda «liberado» y la deuda baja.

Nunca se paga dos veces el mismo pedido
  · cada pago se procesa en su propia transacción con la fila bloqueada (dos corridas a la vez no se pisan);
  · solo se procesan pagos «pagado» sin `stripe_transfer_id`, y al transferir pasan a «liberado» en la misma transacción;
  · la transferencia usa la clave de idempotencia `liberar-<id del pago>`, pero Stripe olvida las claves a las 24 h, así
    que antes de crear una se buscan las transferencias del `transfer_group` del pedido (`pedido_<id>`) y, si ya hay una
    a esa cuenta por ese monto, se ADOPTA en lugar de crear otra (caso: Stripe transfirió pero la base no alcanzó a guardarlo).

Quién la corre: no hay un servidor de tareas. `POST /pagos/liberar` (llave del equipo, igual que /admin) hace una
corrida y lo llama un reloj externo (`.github/workflows/liberar-pagos.yml`, cada hora). Se puede llamar a mano las veces
que se quiera: es seguro repetirla.

Al transferirse: el pago pasa a «liberado» y el pedido a «completado» (eso cuenta como venta y da flores, trigger de la 003).
"""
import logging
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends

from admin import llave_del_equipo
from avisos import avisar_publicadora
from calculo_pagos import MONEDA
from cuentas_stripe import _como_dict, cuenta_verificada
from db import obtener_conexion
from pagos import ConfiguracionPagos, cliente_stripe, configuracion_o_503

log = logging.getLogger("crisalida.pagos.liberacion")

router = APIRouter(tags=["pagos"])

VENTAS_PARA_HISTORIAL = 3     # con 3 ventas completadas sin reclamos, la vendedora ya no espera
DIAS_DE_RETENCION = 2         # lo que esperan las primeras ventas, contado desde que se confirma el pago
LIMITE_POR_CORRIDA = 25       # pagos que se revisan en cada corrida (cada uno son 1 o 2 llamadas a Stripe)

ASUNTO_CUENTA = "Tienes un pago esperando en Crisálida"
TEXTO_CUENTA = ("Una de tus ventas ya está pagada, pero todavía no podemos transferirte el dinero porque tu cuenta de "
                "cobros no está verificada.\n\n"
                "Entra a Crisálida, abre «Cobros» y termina el registro con Stripe. En cuanto quede verificada, el "
                "dinero se transfiere solo. Tu pago está guardado y no se pierde.")

# ---------------------------------------------------------------- consultas (constantes: las pruebas las reconocen)

# Ventas completadas de la vendedora que cuentan para su historial. Un reembolso saca la venta de aquí (el pago pasa a
# «reembolsado» y el pedido deja de ser «completado»); el issue 13.10 solo tiene que mantener ese cambio de estado.
SQL_VENTAS_CON_HISTORIAL = """SELECT count(*) AS ventas FROM pedidos pe JOIN pagos pa ON pa.pedido_id = pe.id
                               WHERE pe.vendedora_id = %s AND pe.estado = 'completado' AND pa.estado = 'liberado'"""

_LISTO_PARA_LIBERAR = """pa.estado = 'pagado' AND pa.retenido_hasta <= %s AND NOT pa.reembolso_en_curso
                         AND pa.stripe_transfer_id IS NULL AND pe.estado = 'entregado'
                         AND pe.vendedora_id IS NOT NULL"""
# Entran los pedidos de publicaciones y los de retos (13.13a): un reto se cobra al validar la entrega y se paga con las mismas reglas.
SQL_POR_LIBERAR = ("""SELECT pa.id FROM pagos pa JOIN pedidos pe ON pe.id = pa.pedido_id
                       WHERE """ + _LISTO_PARA_LIBERAR + """
                       ORDER BY pa.liberacion_revisada_en NULLS FIRST, pa.retenido_hasta LIMIT %s""")
SQL_PAGO_A_LIBERAR = ("""SELECT pa.id, pa.pedido_id, pa.precio_centavos, pa.stripe_charge_id, pa.aviso_cuenta_en, pe.vendedora_id
                          FROM pagos pa JOIN pedidos pe ON pe.id = pa.pedido_id
                         WHERE pa.id = %s AND """ + _LISTO_PARA_LIBERAR + """
                           FOR UPDATE OF pa SKIP LOCKED""")
SQL_DESCUENTOS_PENDIENTES = """SELECT id, saldo_centavos FROM descuentos_vendedora
                                WHERE vendedora_id = %s AND saldo_centavos > 0 ORDER BY creado_en, id FOR UPDATE"""
SQL_APLICAR_DESCUENTO = ("UPDATE descuentos_vendedora SET saldo_centavos = saldo_centavos - %s, actualizado_en = %s "
                         "WHERE id = %s")
SQL_REVISADO = "UPDATE pagos SET liberacion_revisada_en = %s WHERE id = %s"
SQL_ESPERA_POR_CUENTA = ("UPDATE pagos SET liberacion_revisada_en = %s, aviso_cuenta_en = COALESCE(aviso_cuenta_en, %s) "
                         "WHERE id = %s")
SQL_PAGO_LIBERADO = ("UPDATE pagos SET estado = 'liberado', stripe_transfer_id = %s, liberado_en = %s "
                     "WHERE id = %s AND estado = 'pagado'")
SQL_PEDIDO_COMPLETADO = "UPDATE pedidos SET estado = 'completado' WHERE id = %s AND estado = 'entregado'"


CLAVE_DE_RESULTADO = {"liberado": "liberados", "en_espera_de_cuenta": "en_espera_de_cuenta",
                      "aun_no_disponible": "aun_no_disponibles", "error": "con_error"}


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------- retención (la usa compras.pago_confirmado)

def fecha_de_liberacion(cur, vendedora_id, ahora: datetime) -> datetime:
    """Desde cuándo se puede transferir un pago recién confirmado: a la vendedora con historial (3 o más ventas
    completadas sin reclamos), de inmediato; a la nueva, 2 días después de la confirmación.
    Sin vendedora conocida se trata como nueva."""
    if vendedora_id is not None:
        cur.execute(SQL_VENTAS_CON_HISTORIAL, (vendedora_id,))
        fila = cur.fetchone()
        if fila and fila["ventas"] >= VENTAS_PARA_HISTORIAL:
            return ahora
    return ahora + timedelta(days=DIAS_DE_RETENCION)


# ---------------------------------------------------------------- Stripe

def _dinero_disponible(stripe, cargo_id: str, ahora: datetime) -> bool:
    """¿El dinero de este cargo ya está disponible en el saldo de Crisálida? Lo dice el movimiento de saldo del cargo."""
    cargo = _como_dict(stripe.charges.retrieve(cargo_id, {"expand": ["balance_transaction"]}))
    if cargo.get("refunded") or cargo.get("disputed"):
        log.warning("El cargo %s está reembolsado o en disputa: no se transfiere", cargo_id)
        return False
    movimiento = cargo.get("balance_transaction")
    movimiento = _como_dict(movimiento) if movimiento is not None and not isinstance(movimiento, str) else {}
    disponible_en = movimiento.get("available_on")
    return isinstance(disponible_en, (int, float)) and disponible_en <= ahora.timestamp()


def _transferencia_existente(stripe, pedido_id, cuenta: str, monto: int) -> str | None:
    """Id de una transferencia ya hecha de este pedido a esta cuenta por este monto (y no revertida), o None."""
    lista = _como_dict(stripe.transfers.list({"transfer_group": f"pedido_{pedido_id}", "limit": 20}))
    for elemento in lista.get("data") or []:
        t = _como_dict(elemento)
        if t.get("destination") == cuenta and t.get("amount") == monto and not t.get("reversed"):
            return t.get("id")
    return None


def aplicar_descuentos(precio_centavos: int, descuentos: list) -> tuple[int, list]:
    """Cuánto se le transfiere de verdad a la vendedora y qué descuentos se usan: [(id, centavos)], de la deuda más vieja
    a la más nueva. Nunca descuenta más que el precio."""
    restante, usados = precio_centavos, []
    for d in descuentos:
        tomar = min(d["saldo_centavos"], restante)
        if tomar > 0:
            usados.append((d["id"], tomar))
            restante -= tomar
    return restante, usados


def _transferir(stripe, pago: dict, cuenta: str, monto: int, descuento: int) -> str:
    """Crea la transferencia a la cuenta de la vendedora (el precio menos sus descuentos) y devuelve su id."""
    params = {
        "amount": monto,
        "currency": MONEDA.lower(),
        "destination": cuenta,
        "transfer_group": f"pedido_{pago['pedido_id']}",
        "source_transaction": pago["stripe_charge_id"],
        "metadata": {"pedido_id": str(pago["pedido_id"]), "pago_id": str(pago["id"]), "descuento_centavos": str(descuento)},
    }
    transferencia = _como_dict(stripe.transfers.create(params, {"idempotency_key": f"liberar-{pago['id']}"}))
    return transferencia["id"]


# ---------------------------------------------------------------- la corrida

def _liberar_uno(conn, stripe, pago_id, ahora: datetime):
    """Procesa un pago en su propia transacción. Devuelve (resultado, vendedora a avisar o None).
    resultado: liberado · en_espera_de_cuenta · aun_no_disponible · omitido · error."""
    try:
        with conn.cursor() as cur:
            cur.execute(SQL_PAGO_A_LIBERAR, (pago_id, ahora))
            pago = cur.fetchone()
            if pago is None:                       # otra corrida lo tomó, o ya no cumple (reembolso en curso, etc.)
                conn.rollback()
                return "omitido", None
            cuenta = cuenta_verificada(cur, str(pago["vendedora_id"]))
            if cuenta is None:
                cur.execute(SQL_ESPERA_POR_CUENTA, (ahora, ahora, pago["id"]))
                conn.commit()
                return "en_espera_de_cuenta", (pago["vendedora_id"] if pago["aviso_cuenta_en"] is None else None)
            if not pago["stripe_charge_id"]:
                log.error("El pago %s no tiene cargo de Stripe: se revisa a mano", pago["id"])
                cur.execute(SQL_REVISADO, (ahora, pago["id"]))
                conn.commit()
                return "error", None
            if not _dinero_disponible(stripe, pago["stripe_charge_id"], ahora):
                cur.execute(SQL_REVISADO, (ahora, pago["id"]))
                conn.commit()
                return "aun_no_disponible", None
            cur.execute(SQL_DESCUENTOS_PENDIENTES, (pago["vendedora_id"],))
            monto, usados = aplicar_descuentos(pago["precio_centavos"], cur.fetchall())
            if monto > 0:
                transferencia = (_transferencia_existente(stripe, pago["pedido_id"], cuenta, monto)
                                 or _transferir(stripe, pago, cuenta, monto, pago["precio_centavos"] - monto))
            else:
                transferencia = None             # la deuda cubrió todo el precio: no hay nada que mandar
            for descuento_id, centavos in usados:
                cur.execute(SQL_APLICAR_DESCUENTO, (centavos, ahora, descuento_id))
            cur.execute(SQL_PAGO_LIBERADO, (transferencia, ahora, pago["id"]))
            cur.execute(SQL_PEDIDO_COMPLETADO, (pago["pedido_id"],))
        conn.commit()
        return "liberado", None
    except Exception as e:
        conn.rollback()
        # solo el tipo de error: el mensaje de una excepción podría traer datos de la petición. El pago sigue «pagado»
        # y la siguiente corrida lo reintenta
        log.error("No se pudo transferir el pago %s (%s)", pago_id, type(e).__name__)
        return "error", None


def liberar_pagos(stripe, ahora: datetime | None = None, limite: int = LIMITE_POR_CORRIDA) -> dict:
    """Una corrida: transfiere a las vendedoras los pagos que ya se pueden pagar. Es seguro repetirla.
    Devuelve cuántos pagos hubo en cada resultado (sin ningún dato de las personas)."""
    ahora = ahora or _ahora()
    cuentas = {"revisados": 0, "liberados": 0, "en_espera_de_cuenta": 0, "aun_no_disponibles": 0, "con_error": 0}
    a_avisar = []
    with obtener_conexion() as conn:
        with conn.cursor() as cur:
            cur.execute(SQL_POR_LIBERAR, (ahora, limite))
            ids = [fila["id"] for fila in cur.fetchall()]
        conn.rollback()                       # solo se leyó
        for pago_id in ids:
            resultado, avisar = _liberar_uno(conn, stripe, pago_id, ahora)
            if resultado == "omitido":
                continue
            cuentas["revisados"] += 1
            cuentas[CLAVE_DE_RESULTADO[resultado]] += 1
            if avisar is not None and avisar not in a_avisar:
                a_avisar.append(avisar)
    for vendedora_id in a_avisar:              # ya con todo guardado; nunca rompe la corrida
        avisar_publicadora(vendedora_id, ASUNTO_CUENTA, TEXTO_CUENTA)
    return cuentas


@router.post("/pagos/liberar", dependencies=[Depends(llave_del_equipo)])
def liberar(_configuracion: ConfiguracionPagos = Depends(configuracion_o_503)):
    """Hace una corrida de pagos a vendedoras. Solo el equipo (encabezado X-Admin-Key); lo llama el reloj externo."""
    resultado = liberar_pagos(cliente_stripe())
    log.info("Corrida de pagos a vendedoras: %s", resultado)
    return resultado