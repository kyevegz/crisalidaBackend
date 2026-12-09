"""Ruta de ventas de la vendedora (issue 15.1a).

GET /pagos/ventas  (solo vendedoras con sesión)
  Todas SUS ventas, la más reciente primero, con un resumen de cuántas hay en cada grupo. Es lo que usa la pestaña
  «Mis ventas» de la app (15.6b). Solo lee: no llama a Stripe ni escribe nada, así que no necesita que los pagos estén
  encendidos (no responde 503).

Parámetros
  grupo   por_pagar | en_curso | concluidas | reembolsadas | sin_efecto   (sin él, todas)
  limite  1 a 100 (30 por omisión)      desde  cuántas saltar (0 por omisión) para pedir más

Grupos (según el estado del pedido)
  por_pagar     pendiente                         la compradora todavía no paga
  en_curso      entregado, en_custodia (antiguo)  ya pagó; el dinero está retenido y todavía no llega a la vendedora
  concluidas    completado                        el pago ya se le transfirió
  reembolsadas  reembolsado                       se devolvió el dinero a la compradora
  sin_efecto    cancelado, vencido, fallido       el pago nunca se completó

Privacidad: la respuesta NO trae nada de la compradora (ni nombre, ni seudónimo, ni correo, ni lo que escribió al pedir un
reembolso). Solo trae lo de la venta: publicación, precio, estado, fechas y, si hubo reembolso, su estado, causa y fechas.
"""
from typing import Literal

from fastapi import APIRouter, Depends, Query

from db import obtener_conexion
from dependencias import usuaria_vendedora

router = APIRouter(tags=["pagos"])

GRUPOS = {
    "por_pagar": ("pendiente",),
    "en_curso": ("entregado", "en_custodia"),
    "concluidas": ("completado",),
    "reembolsadas": ("reembolsado",),
    "sin_efecto": ("cancelado", "vencido", "fallido"),
}
GRUPO_DE_ESTADO = {estado: grupo for grupo, estados in GRUPOS.items() for estado in estados}
TODOS_LOS_ESTADOS = list(GRUPO_DE_ESTADO)

SQL_CONTEO_VENTAS = """SELECT pe.estado, COUNT(*) AS total
                         FROM pedidos pe
                        WHERE pe.vendedora_id = %s
                        GROUP BY pe.estado"""
# Un pedido puede tener varios pagos (uno vence y se intenta otro) y varias solicitudes de reembolso: se toma el más reciente.
SQL_VENTAS = """SELECT pe.id AS pedido_id, pe.estado, pe.creado_en,
                       (pe.reto_id IS NOT NULL) AS es_reto,
                       COALESCE(pu.titulo, rt.titulo) AS publicacion,
                       pa.precio_centavos, pa.comision_centavos, pa.pagado_en, pa.retenido_hasta, pa.liberado_en,
                       re.estado AS reembolso_estado, re.causa AS reembolso_causa,
                       re.solicitado_en AS reembolso_solicitado_en, re.resuelto_en AS reembolso_resuelto_en
                  FROM pedidos pe
                  LEFT JOIN publicaciones pu ON pu.id = pe.publicacion_id
                  LEFT JOIN retos rt ON rt.id = pe.reto_id
                  LEFT JOIN LATERAL (SELECT * FROM pagos WHERE pedido_id = pe.id
                                      ORDER BY creado_en DESC LIMIT 1) pa ON TRUE
                  LEFT JOIN LATERAL (SELECT * FROM reembolsos WHERE pedido_id = pe.id
                                      ORDER BY solicitado_en DESC LIMIT 1) re ON TRUE
                 WHERE pe.vendedora_id = %s AND pe.estado = ANY(%s)
                 ORDER BY COALESCE(pa.pagado_en, pe.creado_en) DESC, pe.id
                 LIMIT %s OFFSET %s"""


def _iso(valor) -> str | None:
    return valor.isoformat() if valor is not None and hasattr(valor, "isoformat") else None


def _venta(f: dict) -> dict:
    hecho = f["reembolso_estado"] == "reembolsado"
    venta = {
        "pedido_id": str(f["pedido_id"]),
        "tipo": "reto" if f["es_reto"] else "publicacion",
        "publicacion": f["publicacion"],
        "grupo": GRUPO_DE_ESTADO[f["estado"]],
        "estado": f["estado"],
        "precio_centavos": f["precio_centavos"],
        "comision_centavos": f["comision_centavos"],
        "fecha": _iso(f["pagado_en"] or f["creado_en"]),
        "pagado_en": _iso(f["pagado_en"]),
        "retenido_hasta": _iso(f["retenido_hasta"]) if f["estado"] in GRUPOS["en_curso"] else None,
        "liberado_en": _iso(f["liberado_en"]),
        "reembolso": None,
    }
    if f["reembolso_estado"] is not None:
        venta["reembolso"] = {
            "estado": f["reembolso_estado"],
            "en_curso": f["reembolso_estado"] in ("solicitado", "aprobado"),
            "causa": f["reembolso_causa"] if hecho else None,
            "solicitado_en": _iso(f["reembolso_solicitado_en"]),
            "resuelto_en": _iso(f["reembolso_resuelto_en"]),
        }
    return venta


@router.get("/pagos/ventas")
def mis_ventas(usuaria: dict = Depends(usuaria_vendedora),
               grupo: Literal["por_pagar", "en_curso", "concluidas", "reembolsadas", "sin_efecto"] | None = Query(None),
               limite: int = Query(30, ge=1, le=100), desde: int = Query(0, ge=0)):
    """Las ventas de la vendedora con sesión (solo las suyas), la más reciente primero, y cuántas hay en cada grupo."""
    estados = list(GRUPOS[grupo]) if grupo else TODOS_LOS_ESTADOS
    with obtener_conexion() as conn:
        with conn.cursor() as cur:
            cur.execute(SQL_CONTEO_VENTAS, (usuaria["id"],))
            conteo = cur.fetchall()
            cur.execute(SQL_VENTAS, (usuaria["id"], estados, limite + 1, desde))
            filas = cur.fetchall()
    resumen = {g: 0 for g in GRUPOS}
    for f in conteo:
        if f["estado"] in GRUPO_DE_ESTADO:
            resumen[GRUPO_DE_ESTADO[f["estado"]]] += f["total"]
    return {"resumen": {**resumen, "total": sum(resumen.values())},
            "ventas": [_venta(f) for f in filas[:limite]],
            "hay_mas": len(filas) > limite}