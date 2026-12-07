"""Reembolsos (issue 13.10a).

La compradora pide el reembolso desde su pedido; una administradora lo aprueba o lo rechaza; al aprobar, el servidor
devuelve el dinero con Stripe y recupera lo que corresponde de la vendedora. Las reglas están en `docs/reglas-de-pagos.md`
del repositorio de la app.

| Motivo que elige la compradora | Plazo (desde el pago confirmado) | Si se aprueba como...          | Se le devuelve | La vendedora devuelve            |
| arrepentimiento                | 2 días                           | arrepentimiento                | el precio      | el precio (Crisálida se queda la comisión) |
| falta_de_entrega               | 7 días                           | falla_vendedora                | el total       | el precio + la tarifa de la pasarela       |
La administradora registra la CAUSA al aprobar (`arrepentimiento` o `falla_vendedora`); puede ser distinta de lo que pidió la
compradora (una solicitud de «falta de entrega» puede resultar arrepentimiento y al revés, si llegó a tiempo).
Los pagos de OXXO no se pueden reembolsar (Stripe no lo permite): la solicitud responde 409.

Rutas
  POST /pagos/compras/{pedido_id}/reembolso   la compradora solicita (motivo + detalle opcional). 409 fuera de plazo.
  GET  /pagos/compras/{pedido_id}/reembolso   si puede solicitar, hasta cuándo y cómo va su solicitud.
  GET  /pagos/compras                         «Mis compras» (13.10b): sus pedidos pagados, cada uno con lo anterior.
  GET  /pagos/ventas/reembolsos               (vendedora, 13.10b) sus ventas con un reembolso en curso o recién hecho.
  GET  /admin/reembolsos                      (X-Admin-Key) solicitudes; por omisión las abiertas (solicitado y aprobado).
  POST /admin/reembolsos/{id}/aprobar         (X-Admin-Key) {"causa": "arrepentimiento" | "falla_vendedora"}.
  POST /admin/reembolsos/{id}/rechazar        (X-Admin-Key) {"motivo": "..."}.

Qué pasa con el dinero al aprobar
  1. Si el dinero YA se transfirió a la vendedora, se REVIERTE esa transferencia. Si ella no tiene saldo suficiente en
     Stripe, lo que no se pudo revertir queda como deuda (`descuentos_vendedora`) y se descuenta de sus pagos siguientes.
     Si todavía NO se había transferido, simplemente ya no se transfiere (el pago deja de ser «pagado»).
  2. Se hace el reembolso en Stripe por el monto que toca.
  3. Si ella falló, la tarifa de la pasarela (que Stripe no devuelve) también queda como deuda suya.
  4. Pago y pedido pasan a «reembolsado»: la venta deja de contar para su historial (retención de 13.9).
Mientras una solicitud está abierta, el pago NO se transfiere (`pagos.reembolso_en_curso`).

Es seguro reintentar: la aprobación se guarda primero («aprobado») y luego se hace lo de Stripe en UNA transacción con las
llamadas idempotentes (claves `reversa-<id>` y `reembolso-<id>` y búsqueda de lo ya hecho). Si Stripe falla, responde 502, el
pago sigue sin transferirse y basta con volver a aprobar.
"""
import logging
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from pydantic import BaseModel, field_validator

from admin import equipo
from avisos import avisar_publicadora
from cuentas_stripe import _como_dict
from db import obtener_conexion
from dependencias import usuaria_compradora, usuaria_vendedora
from pagos import ConfiguracionPagos, cliente_stripe, configuracion_o_503

log = logging.getLogger("crisalida.pagos.reembolsos")

router = APIRouter(tags=["pagos"])
router_admin = APIRouter(prefix="/admin", tags=["Administración (equipo)"])

DIAS_ARREPENTIMIENTO = 2
DIAS_FALTA_DE_ENTREGA = 7
DIAS_REEMBOLSO_VISIBLE_A_LA_VENDEDORA = 30     # un reembolso ya hecho se le sigue mostrando a la vendedora este tiempo
MENSAJE_STRIPE = "No pudimos comunicarnos con Stripe. La solicitud sigue aprobada: vuelve a intentarlo en unos minutos"
CODIGOS_SIN_SALDO = ("balance_insufficient", "insufficient_funds")
ESTADOS_DE_LISTA = {"abiertas": ["solicitado", "aprobado"], "solicitado": ["solicitado"], "aprobado": ["aprobado"],
                    "rechazado": ["rechazado"], "reembolsado": ["reembolsado"],
                    "todas": ["solicitado", "aprobado", "rechazado", "reembolsado"]}

# ---------------------------------------------------------------- consultas (constantes: las pruebas las reconocen)

_PEDIDO_Y_PAGO = """SELECT pe.id AS pedido_id, pe.estado AS pedido_estado, pa.id AS pago_id, pa.metodo, pa.estado AS pago_estado,
                           pa.pagado_en, pa.precio_centavos, pa.total_centavos
                      FROM pedidos pe JOIN pagos pa ON pa.pedido_id = pe.id
                     WHERE pe.id::text = %s AND pe.compradora_id = %s
                     ORDER BY pa.creado_en DESC LIMIT 1"""
SQL_PEDIDO_PARA_REEMBOLSO = _PEDIDO_Y_PAGO + " FOR UPDATE OF pe, pa"
SQL_ESTADO_PARA_REEMBOLSO = _PEDIDO_Y_PAGO
SQL_SOLICITUD_ABIERTA = ("SELECT id, motivo, estado FROM reembolsos WHERE pago_id = %s AND estado IN ('solicitado', 'aprobado')")
SQL_ULTIMA_SOLICITUD = ("""SELECT id, motivo, estado, causa, monto_reembolso_centavos, motivo_rechazo, solicitado_en
                             FROM reembolsos WHERE pago_id = %s ORDER BY solicitado_en DESC LIMIT 1""")
SQL_NUEVA_SOLICITUD = """INSERT INTO reembolsos (pago_id, pedido_id, solicitante_id, motivo, detalle, solicitado_en)
                         VALUES (%s, %s, %s, %s, %s, %s) RETURNING id"""
SQL_PAGO_EN_REEMBOLSO = "UPDATE pagos SET reembolso_en_curso = true WHERE id = %s"
SQL_PAGO_SIN_REEMBOLSO = "UPDATE pagos SET reembolso_en_curso = false WHERE id = %s"

SQL_MIS_COMPRAS = """SELECT pe.id AS pedido_id, pe.estado AS pedido_estado, COALESCE(pu.titulo, rt.titulo) AS publicacion, uv.seudonimo AS vendedora,
                            pa.metodo, pa.estado AS pago_estado, pa.precio_centavos, pa.comision_centavos, pa.total_centavos,
                            pa.pagado_en, re.id AS reembolso_id, re.motivo, re.estado AS reembolso_estado,
                            re.monto_reembolso_centavos, re.motivo_rechazo
                       FROM pedidos pe
                       JOIN pagos pa ON pa.pedido_id = pe.id
                       LEFT JOIN publicaciones pu ON pu.id = pe.publicacion_id
                       LEFT JOIN retos rt ON rt.id = pe.reto_id
                       LEFT JOIN usuarias uv ON uv.id = pe.vendedora_id
                       LEFT JOIN LATERAL (SELECT r.id, r.motivo, r.estado, r.monto_reembolso_centavos, r.motivo_rechazo
                                            FROM reembolsos r WHERE r.pago_id = pa.id
                                           ORDER BY r.solicitado_en DESC LIMIT 1) re ON true
                      WHERE pe.compradora_id = %s AND pa.estado IN ('pagado', 'liberado', 'reembolsado')
                      ORDER BY pa.pagado_en DESC NULLS LAST, pa.creado_en DESC LIMIT %s"""
SQL_VENTAS_CON_REEMBOLSO = """SELECT pe.id AS pedido_id, COALESCE(pu.titulo, rt.titulo) AS publicacion, re.estado, re.causa, re.descuento_centavos,
                                     re.solicitado_en, re.resuelto_en, pa.precio_centavos
                                FROM reembolsos re
                                JOIN pagos pa ON pa.id = re.pago_id
                                JOIN pedidos pe ON pe.id = re.pedido_id
                                LEFT JOIN publicaciones pu ON pu.id = pe.publicacion_id
                       LEFT JOIN retos rt ON rt.id = pe.reto_id
                               WHERE pe.vendedora_id = %s
                                 AND (re.estado IN ('solicitado', 'aprobado') OR (re.estado = 'reembolsado' AND re.resuelto_en >= %s))
                               ORDER BY re.solicitado_en DESC LIMIT %s"""
SQL_LISTA = """SELECT re.id, re.pedido_id, re.pago_id, re.motivo, re.detalle, re.estado, re.causa, re.solicitado_en,
                      pa.metodo, pa.estado AS pago_estado, pa.precio_centavos, pa.comision_centavos, pa.total_centavos,
                      pa.pagado_en, (pa.stripe_transfer_id IS NOT NULL) AS ya_transferido,
                      COALESCE(pu.titulo, rt.titulo) AS publicacion, uc.seudonimo AS compradora, uv.seudonimo AS vendedora
                 FROM reembolsos re
                 JOIN pagos pa ON pa.id = re.pago_id
                 JOIN pedidos pe ON pe.id = re.pedido_id
                 LEFT JOIN publicaciones pu ON pu.id = pe.publicacion_id
                       LEFT JOIN retos rt ON rt.id = pe.reto_id
                 LEFT JOIN usuarias uc ON uc.id = pe.compradora_id
                 LEFT JOIN usuarias uv ON uv.id = pe.vendedora_id
                WHERE re.estado = ANY(%s)
                ORDER BY re.solicitado_en LIMIT %s OFFSET %s"""
SQL_REEMBOLSO_A_RESOLVER = """SELECT re.id, re.estado, re.motivo, re.causa, re.solicitado_en, re.monto_reembolso_centavos,
                                     re.tarifa_descontada_centavos,
                                     pa.id AS pago_id, pa.pedido_id, pa.metodo, pa.estado AS pago_estado, pa.precio_centavos,
                                     pa.total_centavos, pa.pagado_en, pa.tarifa_pasarela_centavos, pa.stripe_payment_intent_id,
                                     pa.stripe_charge_id, pa.stripe_transfer_id,
                                     pe.vendedora_id, pe.compradora_id
                                FROM reembolsos re
                                JOIN pagos pa ON pa.id = re.pago_id
                                JOIN pedidos pe ON pe.id = re.pedido_id
                               WHERE re.id::text = %s
                                 FOR UPDATE OF re, pa"""
SQL_APROBAR = ("UPDATE reembolsos SET estado = 'aprobado', causa = %s, monto_reembolso_centavos = %s, "
               "tarifa_descontada_centavos = %s, aprobado_en = %s WHERE id = %s AND estado = 'solicitado'")
SQL_GUARDAR_TARIFA = "UPDATE pagos SET tarifa_pasarela_centavos = %s WHERE id = %s AND tarifa_pasarela_centavos IS NULL"
SQL_RECHAZAR = ("UPDATE reembolsos SET estado = 'rechazado', motivo_rechazo = %s, resuelto_en = %s "
                "WHERE id = %s AND estado = 'solicitado'")
SQL_PAGO_REEMBOLSADO = ("UPDATE pagos SET estado = 'reembolsado', reembolsado_en = %s, stripe_refund_id = %s, "
                        "reembolso_en_curso = false WHERE id = %s AND estado IN ('pagado', 'liberado')")
SQL_PEDIDO_REEMBOLSADO = "UPDATE pedidos SET estado = 'reembolsado' WHERE id = %s AND estado IN ('entregado', 'completado')"
SQL_REEMBOLSO_LISTO = ("UPDATE reembolsos SET estado = 'reembolsado', stripe_refund_id = %s, descuento_centavos = %s, "
                       "resuelto_en = %s WHERE id = %s AND estado = 'aprobado'")
SQL_NUEVO_DESCUENTO = """INSERT INTO descuentos_vendedora (vendedora_id, reembolso_id, monto_centavos, saldo_centavos, creado_en, actualizado_en)
                         VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (reembolso_id) DO NOTHING"""


def _ahora() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------- reglas

def plazos(pagado_en: datetime) -> dict:
    """Hasta cuándo se puede pedir cada tipo de reembolso (contado desde que se confirmó el pago)."""
    return {"arrepentimiento": pagado_en + timedelta(days=DIAS_ARREPENTIMIENTO),
            "falta_de_entrega": pagado_en + timedelta(days=DIAS_FALTA_DE_ENTREGA)}


def _pesos(centavos: int) -> str:
    return f"${centavos / 100:,.2f}"


def _fecha_iso(valor) -> str | None:
    return valor.isoformat() if isinstance(valor, datetime) else None


def razon_para_no_pedir(fila: dict) -> str | None:
    """Por qué este pedido no admite solicitud (mensaje para la compradora), o None si todavía se puede pedir."""
    if fila["metodo"] == "oxxo":
        return "Los pagos en OXXO no se pueden reembolsar"
    if fila["pago_estado"] == "reembolsado":
        return "Este pedido ya fue reembolsado"
    if fila["pago_estado"] not in ("pagado", "liberado") or fila["pagado_en"] is None:
        return "Este pedido todavía no está pagado"
    return None


def motivo_fuera_de_plazo(motivo: str, pagado_en: datetime, ahora: datetime) -> str | None:
    """Mensaje claro si ya pasó el plazo de ese motivo; None si todavía está en tiempo."""
    limite = plazos(pagado_en)
    if ahora <= limite[motivo]:
        return None
    if motivo == "arrepentimiento":
        mensaje = f"El plazo para arrepentirte terminó: son {DIAS_ARREPENTIMIENTO} días después de tu pago."
        if ahora <= limite["falta_de_entrega"]:
            mensaje += f" Si la vendedora no entregó, aún puedes pedir el reembolso por falta de entrega (hasta {DIAS_FALTA_DE_ENTREGA} días)."
        return mensaje
    return f"El plazo para pedir el reembolso terminó: son {DIAS_FALTA_DE_ENTREGA} días después de tu pago."


# ---------------------------------------------------------------- la compradora

class SolicitudIn(BaseModel):
    motivo: Literal["arrepentimiento", "falta_de_entrega"]
    detalle: str | None = None

    @field_validator("detalle")
    @classmethod
    def _detalle(cls, v):
        v = " ".join((v or "").split())
        if len(v) > 500:
            raise ValueError("El detalle puede tener hasta 500 caracteres")
        return v or None


def _resumen(fila: dict | None) -> dict | None:
    if not fila:
        return None
    return {"id": str(fila["id"]), "motivo": fila["motivo"], "estado": fila["estado"],
            "motivo_rechazo": fila.get("motivo_rechazo"), "reembolsado_centavos": fila.get("monto_reembolso_centavos")
            if fila["estado"] == "reembolsado" else None}


@router.post("/pagos/compras/{pedido_id}/reembolso")
def solicitar(pedido_id: str, datos: SolicitudIn, usuaria: dict = Depends(usuaria_compradora)):
    """La compradora pide el reembolso de su pedido. 404 no es suyo · 409 OXXO, sin pagar, ya reembolsado, fuera de plazo o con
    otra solicitud en revisión. Si repite la misma solicitud, se le regresa la que ya tiene (no se duplica)."""
    ahora = _ahora()
    with obtener_conexion() as conn:
        try:
            with conn.cursor() as cur:
                cur.execute(SQL_PEDIDO_PARA_REEMBOLSO, (pedido_id, usuaria["id"]))
                fila = cur.fetchone()
                if fila is None:
                    raise HTTPException(status.HTTP_404_NOT_FOUND, "Pedido no encontrado")
                razon = razon_para_no_pedir(fila)
                if razon:
                    raise HTTPException(status.HTTP_409_CONFLICT, razon)
                cur.execute(SQL_SOLICITUD_ABIERTA, (fila["pago_id"],))
                abierta = cur.fetchone()
                if abierta is not None:
                    if abierta["motivo"] == datos.motivo:
                        conn.rollback()
                        return {"reembolso_id": str(abierta["id"]), "estado": abierta["estado"], "motivo": abierta["motivo"]}
                    raise HTTPException(status.HTTP_409_CONFLICT, "Ya tienes una solicitud de reembolso en revisión")
                fuera = motivo_fuera_de_plazo(datos.motivo, fila["pagado_en"], ahora)
                if fuera:
                    raise HTTPException(status.HTTP_409_CONFLICT, fuera)
                cur.execute(SQL_NUEVA_SOLICITUD, (fila["pago_id"], fila["pedido_id"], usuaria["id"], datos.motivo,
                                                  datos.detalle, ahora))
                nueva = cur.fetchone()
                cur.execute(SQL_PAGO_EN_REEMBOLSO, (fila["pago_id"],))      # mientras se revisa, no se transfiere
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    return {"reembolso_id": str(nueva["id"]), "estado": "solicitado", "motivo": datos.motivo}


def _evaluar(fila: dict, ultima: dict | None, ahora: datetime) -> dict:
    """Lo que la app necesita saber de un pedido pagado: si puede pedir el reembolso (y si no, por qué), hasta cuándo y cómo
    va su última solicitud. Lo usan el detalle de un pedido y «Mis compras»."""
    razon = razon_para_no_pedir(fila)
    limites = plazos(fila["pagado_en"]) if razon is None else None
    vigentes = [m for m, hasta in (limites or {}).items() if ahora <= hasta]
    abierta = bool(ultima and ultima["estado"] in ("solicitado", "aprobado"))
    if razon is None and abierta:
        razon = "Ya tienes una solicitud de reembolso en revisión"
    elif razon is None and not vigentes:
        razon = "Ya pasó el plazo para pedir un reembolso"
    return {
        "puede_solicitar": razon is None,
        "motivo_no": razon,
        "motivos_vigentes": vigentes if razon is None else [],
        "arrepentimiento_hasta": _fecha_iso(limites["arrepentimiento"]) if limites else None,
        "falta_de_entrega_hasta": _fecha_iso(limites["falta_de_entrega"]) if limites else None,
        "solicitud": _resumen(ultima),
    }


@router.get("/pagos/compras/{pedido_id}/reembolso")
def estado_del_reembolso(pedido_id: str, usuaria: dict = Depends(usuaria_compradora)):
    """Si la compradora puede pedir el reembolso de su pedido, hasta cuándo, y cómo va su última solicitud."""
    ahora = _ahora()
    with obtener_conexion() as conn:
        with conn.cursor() as cur:
            cur.execute(SQL_ESTADO_PARA_REEMBOLSO, (pedido_id, usuaria["id"]))
            fila = cur.fetchone()
            if fila is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "Pedido no encontrado")
            cur.execute(SQL_ULTIMA_SOLICITUD, (fila["pago_id"],))
            ultima = cur.fetchone()
    return _evaluar(fila, ultima, ahora)


@router.get("/pagos/compras")
def mis_compras(usuaria: dict = Depends(usuaria_compradora), limite: int = Query(50, ge=1, le=100)):
    """«Mis compras»: los pedidos YA PAGADOS de la compradora, el más reciente primero, cada uno con el estado de su reembolso
    (puede pedirlo, por qué no, hasta cuándo, cómo va su solicitud). Los pedidos sin pagar, vencidos o cancelados no aparecen."""
    ahora = _ahora()
    with obtener_conexion() as conn:
        with conn.cursor() as cur:
            cur.execute(SQL_MIS_COMPRAS, (usuaria["id"], limite))
            filas = cur.fetchall()
    compras = []
    for f in filas:
        ultima = None
        if f["reembolso_id"] is not None:
            ultima = {"id": f["reembolso_id"], "motivo": f["motivo"], "estado": f["reembolso_estado"],
                      "motivo_rechazo": f["motivo_rechazo"], "monto_reembolso_centavos": f["monto_reembolso_centavos"]}
        compras.append({
            "pedido_id": str(f["pedido_id"]), "publicacion": f["publicacion"], "vendedora": f["vendedora"],
            "pedido_estado": f["pedido_estado"], "pago_estado": f["pago_estado"], "metodo": f["metodo"],
            "precio_centavos": f["precio_centavos"], "comision_centavos": f["comision_centavos"],
            "total_centavos": f["total_centavos"], "pagado_en": _fecha_iso(f["pagado_en"]),
            **_evaluar(f, ultima, ahora)})
    return {"compras": compras}


@router.get("/pagos/ventas/reembolsos")
def ventas_con_reembolso(usuaria: dict = Depends(usuaria_vendedora), limite: int = Query(30, ge=1, le=100)):
    """Para la vendedora: sus ventas con un reembolso EN CURSO (solicitado o aprobado) o hecho en los últimos 30 días.
    Es lo que le explica por qué un pago no le llega o se le revirtió. No trae nada de la compradora ni lo que escribió."""
    ahora = _ahora()
    with obtener_conexion() as conn:
        with conn.cursor() as cur:
            cur.execute(SQL_VENTAS_CON_REEMBOLSO,
                        (usuaria["id"], ahora - timedelta(days=DIAS_REEMBOLSO_VISIBLE_A_LA_VENDEDORA), limite))
            filas = cur.fetchall()
    ventas = []
    for f in filas:
        hecho = f["estado"] == "reembolsado"
        ventas.append({
            "pedido_id": str(f["pedido_id"]), "publicacion": f["publicacion"], "estado": f["estado"],
            "en_curso": not hecho, "precio_centavos": f["precio_centavos"],
            "causa": f["causa"] if hecho else None,
            "descuento_centavos": (f["descuento_centavos"] or 0) if hecho else 0,
            "solicitado_en": _fecha_iso(f["solicitado_en"]), "resuelto_en": _fecha_iso(f["resuelto_en"])})
    return {"ventas": ventas}


# ---------------------------------------------------------------- Stripe

def _tarifa_de_stripe(stripe, cargo_id: str) -> int:
    """Lo que Stripe cobró por este cargo (centavos), del movimiento de saldo del cargo."""
    cargo = _como_dict(stripe.charges.retrieve(cargo_id, {"expand": ["balance_transaction"]}))
    movimiento = cargo.get("balance_transaction")
    movimiento = _como_dict(movimiento) if movimiento is not None and not isinstance(movimiento, str) else {}
    tarifa = movimiento.get("fee")
    if not isinstance(tarifa, int) or tarifa < 0:
        raise ValueError("Stripe no informó la tarifa del cargo")
    return tarifa


def _revertir_transferencia(stripe, reembolso_id, transferencia_id: str) -> int:
    """Revierte lo que falta revertir de la transferencia a la vendedora. Devuelve los centavos que NO se pudieron revertir
    porque ella no tiene saldo (0 si todo se revirtió). Cualquier otro error se propaga (se reintenta)."""
    t = _como_dict(stripe.transfers.retrieve(transferencia_id))
    pendiente = t["amount"] - (t.get("amount_reversed") or 0)
    if pendiente <= 0:                               # ya estaba revertida (p. ej. un intento anterior)
        return 0
    try:
        stripe.transfers.reversals.create(transferencia_id,
                                          {"amount": pendiente, "metadata": {"reembolso_id": str(reembolso_id)}},
                                          {"idempotency_key": f"reversa-{reembolso_id}"})
    except Exception as e:
        if getattr(e, "code", None) in CODIGOS_SIN_SALDO:
            return pendiente
        raise
    return 0


def _reembolsar(stripe, fila: dict, monto: int) -> str:
    """Hace el reembolso en Stripe (o adopta el que ya existe de esta solicitud) y devuelve su id."""
    cobro = fila["stripe_payment_intent_id"]
    if not cobro:
        raise ValueError("El pago no tiene cobro de Stripe")
    previos = _como_dict(stripe.refunds.list({"payment_intent": cobro, "limit": 20}))
    for r in previos.get("data") or []:
        r = _como_dict(r)
        if (r.get("metadata") or {}).get("reembolso_id") == str(fila["id"]) and r.get("status") != "failed":
            return r["id"]
    nuevo = stripe.refunds.create(
        {"payment_intent": cobro, "amount": monto,
         "metadata": {"reembolso_id": str(fila["id"]), "pedido_id": str(fila["pedido_id"]), "pago_id": str(fila["pago_id"])}},
        {"idempotency_key": f"reembolso-{fila['id']}"})
    return _como_dict(nuevo)["id"]


# ---------------------------------------------------------------- administración

class AprobacionIn(BaseModel):
    causa: Literal["arrepentimiento", "falla_vendedora"]


class RechazoIn(BaseModel):
    motivo: str

    @field_validator("motivo")
    @classmethod
    def _motivo(cls, v: str) -> str:
        v = " ".join(v.split())
        if not 5 <= len(v) <= 300:
            raise ValueError("El motivo debe tener entre 5 y 300 caracteres")
        return v


@router_admin.get("/reembolsos", dependencies=[Depends(equipo)])
def listar(estado: str = Query("abiertas"), limite: int = Query(50, ge=1, le=200), desde: int = Query(0, ge=0)):
    """Solicitudes de reembolso, las más viejas primero. `estado`: abiertas (por omisión), solicitado, aprobado, rechazado,
    reembolsado o todas. Trae lo que la administradora necesita para decidir; nunca datos personales ni bancarios."""
    if estado not in ESTADOS_DE_LISTA:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "estado no válido")
    with obtener_conexion() as conn:
        with conn.cursor() as cur:
            cur.execute(SQL_LISTA, (ESTADOS_DE_LISTA[estado], limite, desde))
            filas = cur.fetchall()
    return [{
        "id": str(f["id"]), "pedido_id": str(f["pedido_id"]), "motivo": f["motivo"], "detalle": f["detalle"],
        "estado": f["estado"], "causa": f["causa"], "solicitado_en": _fecha_iso(f["solicitado_en"]),
        "pagado_en": _fecha_iso(f["pagado_en"]), "metodo": f["metodo"], "pago_estado": f["pago_estado"],
        "precio_centavos": f["precio_centavos"], "comision_centavos": f["comision_centavos"],
        "total_centavos": f["total_centavos"], "ya_transferido_a_la_vendedora": f["ya_transferido"],
        "puede_ser_arrepentimiento": bool(f["pagado_en"]) and f["solicitado_en"] <= plazos(f["pagado_en"])["arrepentimiento"],
        "publicacion": f["publicacion"], "compradora": f["compradora"], "vendedora": f["vendedora"],
    } for f in filas]


def _fila_o_404(cur, reembolso_id: str) -> dict:
    cur.execute(SQL_REEMBOLSO_A_RESOLVER, (reembolso_id,))
    fila = cur.fetchone()
    if fila is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Solicitud no encontrada")
    return fila


@router_admin.post("/reembolsos/{reembolso_id}/rechazar", dependencies=[Depends(equipo)])
def rechazar(reembolso_id: str, datos: RechazoIn, tareas: BackgroundTasks):
    """Rechaza una solicitud que sigue en «solicitado». El pago vuelve a poder transferirse a la vendedora."""
    ahora = _ahora()
    with obtener_conexion() as conn:
        try:
            with conn.cursor() as cur:
                fila = _fila_o_404(cur, reembolso_id)
                if fila["estado"] != "solicitado":
                    raise HTTPException(status.HTTP_409_CONFLICT, "Esta solicitud ya no está esperando respuesta")
                cur.execute(SQL_RECHAZAR, (datos.motivo, ahora, fila["id"]))
                cur.execute(SQL_PAGO_SIN_REEMBOLSO, (fila["pago_id"],))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    tareas.add_task(avisar_publicadora, fila["compradora_id"], "Tu solicitud de reembolso",
                    f"Revisamos tu solicitud de reembolso y no pudimos aprobarla.\n\nMotivo: {datos.motivo}")
    return {"reembolso_id": str(fila["id"]), "estado": "rechazado"}


def _validar_aprobacion(fila: dict, causa: str) -> None:
    if fila["pago_estado"] not in ("pagado", "liberado"):
        raise HTTPException(status.HTTP_409_CONFLICT, "Este pago ya no se puede reembolsar")
    if fila["metodo"] == "oxxo":
        raise HTTPException(status.HTTP_409_CONFLICT, "Los pagos en OXXO no se pueden reembolsar")
    limites = plazos(fila["pagado_en"])
    if causa == "arrepentimiento" and fila["solicitado_en"] > limites["arrepentimiento"]:
        raise HTTPException(status.HTTP_409_CONFLICT,
                            f"Esta solicitud llegó después de los {DIAS_ARREPENTIMIENTO} días del arrepentimiento: solo puede "
                            "aprobarse como falla de la vendedora o rechazarse")
    if causa == "falla_vendedora" and fila["solicitado_en"] > limites["falta_de_entrega"]:
        raise HTTPException(status.HTTP_409_CONFLICT, f"Esta solicitud llegó después de los {DIAS_FALTA_DE_ENTREGA} días: solo puede rechazarse")


@router_admin.post("/reembolsos/{reembolso_id}/aprobar", dependencies=[Depends(equipo)])
def aprobar(reembolso_id: str, datos: AprobacionIn, tareas: BackgroundTasks,
            _configuracion: ConfiguracionPagos = Depends(configuracion_o_503)):
    """Aprueba la solicitud, registra la causa y hace el reembolso. Si Stripe falla (502) la solicitud queda «aprobado» y se
    reintenta volviendo a llamar a esta ruta con la misma causa."""
    stripe = cliente_stripe()
    ahora = _ahora()
    with obtener_conexion() as conn:
        # 1) La decisión se guarda primero
        try:
            with conn.cursor() as cur:
                fila = _fila_o_404(cur, reembolso_id)
                if fila["estado"] == "solicitado":
                    _validar_aprobacion(fila, datos.causa)
                    falla = datos.causa == "falla_vendedora"
                    tarifa = 0
                    if falla:
                        tarifa = fila["tarifa_pasarela_centavos"]
                        if tarifa is None:
                            if not fila["stripe_charge_id"]:
                                raise ValueError("El pago no tiene cargo de Stripe")
                            tarifa = _tarifa_de_stripe(stripe, fila["stripe_charge_id"])
                            cur.execute(SQL_GUARDAR_TARIFA, (tarifa, fila["pago_id"]))
                    monto = fila["total_centavos"] if falla else fila["precio_centavos"]
                    cur.execute(SQL_APROBAR, (datos.causa, monto, tarifa, ahora, fila["id"]))
                elif fila["estado"] == "aprobado":
                    if fila["causa"] != datos.causa:
                        raise HTTPException(status.HTTP_409_CONFLICT, f"Ya se aprobó como «{fila['causa']}»: repite con esa causa")
                else:
                    raise HTTPException(status.HTTP_409_CONFLICT, "Esta solicitud ya fue resuelta")
            conn.commit()
        except HTTPException:
            conn.rollback()
            raise
        except Exception as e:
            conn.rollback()
            log.error("No se pudo preparar el reembolso %s (%s)", reembolso_id, type(e).__name__)
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, MENSAJE_STRIPE)

        # 2) Stripe y el registro final, en una sola transacción (todo lo de Stripe es idempotente)
        try:
            with conn.cursor() as cur:
                fila = _fila_o_404(cur, reembolso_id)
                if fila["estado"] != "aprobado":
                    raise HTTPException(status.HTTP_409_CONFLICT, "Esta solicitud ya fue resuelta")
                descuento = fila["tarifa_descontada_centavos"] or 0
                if fila["stripe_transfer_id"]:                                  # ya se le había transferido a la vendedora
                    descuento += _revertir_transferencia(stripe, fila["id"], fila["stripe_transfer_id"])
                reembolso = _reembolsar(stripe, fila, fila["monto_reembolso_centavos"])
                cur.execute(SQL_PAGO_REEMBOLSADO, (ahora, reembolso, fila["pago_id"]))
                cur.execute(SQL_PEDIDO_REEMBOLSADO, (fila["pedido_id"],))
                cur.execute(SQL_REEMBOLSO_LISTO, (reembolso, descuento, ahora, fila["id"]))
                if descuento > 0 and fila["vendedora_id"] is not None:
                    cur.execute(SQL_NUEVO_DESCUENTO, (fila["vendedora_id"], fila["id"], descuento, descuento, ahora, ahora))
            conn.commit()
        except HTTPException:
            conn.rollback()
            raise
        except Exception as e:
            conn.rollback()
            log.error("Stripe no terminó el reembolso %s (%s)", reembolso_id, type(e).__name__)   # sin mensajes de Stripe: podrían traer datos
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, MENSAJE_STRIPE)

    devuelto = fila["monto_reembolso_centavos"]
    tareas.add_task(avisar_publicadora, fila["compradora_id"], "Tu reembolso fue aprobado",
                    f"Aprobamos tu reembolso de {_pesos(devuelto)}. Con tarjeta, tu banco puede tardar unos días en mostrarlo; "
                    "con transferencia bancaria, hasta 5 días hábiles.")
    if fila["vendedora_id"] is not None:
        extra = (" Como la venta no se cumplió, se descontará la tarifa de la pasarela de tus próximos pagos."
                 if datos.causa == "falla_vendedora" else "")
        tareas.add_task(avisar_publicadora, fila["vendedora_id"], "Se reembolsó una de tus ventas",
                        "Una de tus ventas se reembolsó a la compradora, así que su pago se revirtió o ya no se te transferirá."
                        + extra + " Si tienes dudas, escríbenos.")
    return {"reembolso_id": str(fila["id"]), "estado": "reembolsado", "causa": datos.causa,
            "reembolsado_centavos": devuelto, "descuento_a_la_vendedora_centavos": descuento}