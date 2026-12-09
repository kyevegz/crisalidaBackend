"""Compra con tarjeta (issue 13.7a), OXXO y transferencia (issue 13.8a).

No llama a Stripe ni usa la base real. La base es una copia en memoria que imita las TRANSACCIONES (lo que no se
confirma con commit() se deshace) y reconoce las consultas por su texto exacto (las constantes SQL_* de compras.py).
Stripe es un objeto falso que imita al SDK (sus respuestas no son diccionarios) y recuerda las claves de idempotencia.
"""
import copy
import logging
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import compras
import dependencias
import liberacion
import pagos
import reembolsos
import ventas
import webhook_stripe

SECRETA = "sk_" + "test_" + "a" * 24
PUBLICABLE = "pk_" + "test_" + "b" * 24
WEBHOOK = "whsec_" + "c" * 24
COMPRADORA = "22222222-2222-2222-2222-222222222222"
VENDEDORA = "11111111-1111-1111-1111-111111111111"
PUBLICACION = "33333333-3333-3333-3333-333333333333"
CLAVE = "44444444-4444-4444-4444-444444444444"


def norm(sql: str) -> str:
    return " ".join(sql.split())


# ---------------------------------------------------------------- base de datos falsa

class BaseFalsa:
    def __init__(self):
        self.estado = {
            "publicaciones": {PUBLICACION: {"usuaria_id": VENDEDORA, "precio": Decimal("250.00"), "visible": True}},
            "pedidos": {}, "pagos": {}, "ops": {}, "cuentas": {}, "reembolsos": {}, "descuentos": {},
        }
        self.consultas = []

    @contextmanager
    def conexion(self):
        yield ConexionFalsa(self)

    # atajos para revisar
    @property
    def pedidos(self):
        return self.estado["pedidos"]

    @property
    def pagos(self):
        return self.estado["pagos"]

    @property
    def ops(self):
        return self.estado["ops"]


class ConexionFalsa:
    def __init__(self, base):
        self.base = base
        self.trabajo = copy.deepcopy(base.estado)      # la transacción trabaja en una copia

    def cursor(self):
        return CursorFalso(self)

    def commit(self):
        self.base.estado = copy.deepcopy(self.trabajo)

    def rollback(self):
        self.trabajo = copy.deepcopy(self.base.estado)


class CursorFalso:
    def __init__(self, conexion):
        self.c = conexion
        self.fila = None
        self.filas = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def fetchone(self):
        return self.fila

    def fetchall(self):
        return self.filas

    def execute(self, sql, params=None):
        t, sql = self.c.trabajo, norm(sql)
        self.c.base.consultas.append(sql)
        self.fila = None
        # ---- idempotencia (idempotencia.py)
        if sql.startswith("INSERT INTO operaciones_idempotentes"):
            llave = (params[0], params[1])
            if llave not in t["ops"]:
                t["ops"][llave] = {"operacion": params[2], "respuesta": None}
                self.fila = {"clave": params[1]}
        elif sql.startswith("SELECT operacion, respuesta FROM operaciones_idempotentes"):
            self.fila = t["ops"][(params[0], params[1])]
        elif sql.startswith("UPDATE operaciones_idempotentes SET respuesta"):
            t["ops"][(params[1], params[2])]["respuesta"] = params[0].adapted
        # ---- compra
        elif sql == norm(compras.SQL_VENCER_ABANDONADAS):
            for pago in t["pagos"].values():
                if pago["estado"] == "pendiente" and pago["metodo"] == "tarjeta" and pago["horas"] > params[0]:
                    pago["estado"] = "vencido"
                    if t["pedidos"][pago["pedido_id"]]["estado"] == "pendiente":
                        t["pedidos"][pago["pedido_id"]]["estado"] = "cancelado"
        elif sql == norm(compras.SQL_DUENA):
            p = t["publicaciones"].get(params[0])
            self.fila = {"usuaria_id": p["usuaria_id"]} if p else None
        elif sql == norm(compras.SQL_VISIBLE):
            p = t["publicaciones"].get(params[0])
            self.fila = {"id": params[0], "precio": p["precio"]} if p and p["visible"] else None
        elif sql == norm(compras.SQL_NUEVO_PEDIDO):
            pid = str(uuid.uuid4())
            t["pedidos"][pid] = {"id": pid, "compradora_id": params[0], "publicacion_id": params[1],
                                 "vendedora_id": t["publicaciones"][params[1]]["usuaria_id"], "estado": "pendiente"}
            self.fila = {"id": pid}
        elif sql == norm(compras.SQL_NUEVO_PAGO):
            gid = str(uuid.uuid4())
            t["pagos"][gid] = {"id": gid, "pedido_id": params[0], "metodo": params[1], "precio_centavos": params[2],
                               "comision_centavos": params[3], "comision_porcentaje": params[4],
                               "total_centavos": params[5], "estado": "pendiente", "stripe_payment_intent_id": None,
                               "stripe_charge_id": None, "horas": 0, "vence_en": None, "retenido_hasta": None,
                               "reembolso_en_curso": False, "stripe_transfer_id": None, "aviso_cuenta_en": None,
                               "liberacion_revisada_en": None, "pagado_en": None, "liberado_en": None,
                               "reembolsado_en": None, "stripe_refund_id": None, "tarifa_pasarela_centavos": None}
            self.fila = {"id": gid}
        elif sql == norm(compras.SQL_GUARDAR_INTENTO):
            t["pagos"][params[1]]["stripe_payment_intent_id"] = params[0]
        elif sql == norm(compras.SQL_GUARDAR_INTENTO_CON_VENCIMIENTO):
            t["pagos"][params[2]].update(stripe_payment_intent_id=params[0], vence_en=params[1])
        elif sql == norm(compras.SQL_ESTADO_DE_COMPRA):
            for pa in t["pagos"].values():
                pe = t["pedidos"][pa["pedido_id"]]
                if pe["id"] == params[0] and pe["compradora_id"] == params[1]:
                    self.fila = {"pedido_id": pe["id"], "pedido_estado": pe["estado"], "pago_estado": pa["estado"],
                                 "total_centavos": pa["total_centavos"], "metodo": pa["metodo"], "vence_en": pa["vence_en"],
                                 "stripe_payment_intent_id": pa["stripe_payment_intent_id"]}
        elif sql == norm(compras.SQL_PEDIDO_DE_COMPRADORA):
            for pa in t["pagos"].values():
                pe = t["pedidos"][pa["pedido_id"]]
                if pe["id"] == params[0] and pe["compradora_id"] == params[1]:
                    self.fila = {"pedido_id": pe["id"], "pedido_estado": pe["estado"], "pago_id": pa["id"],
                                 "metodo": pa["metodo"], "pago_estado": pa["estado"], "vence_en": pa["vence_en"],
                                 "stripe_payment_intent_id": pa["stripe_payment_intent_id"]}
        # ---- webhook
        elif sql == norm(compras.SQL_PAGO_POR_INTENTO):
            for pa in t["pagos"].values():
                if pa["stripe_payment_intent_id"] == params[0]:
                    self.fila = {k: pa[k] for k in ("id", "pedido_id", "metodo", "estado", "total_centavos")}
                    self.fila["vendedora_id"] = t["pedidos"][pa["pedido_id"]]["vendedora_id"]
        elif sql == norm(compras.SQL_PAGO_PAGADO):
            t["pagos"][params[3]].update(estado="pagado", pagado_en=params[0], retenido_hasta=params[1],
                                         stripe_charge_id=params[2])
        elif sql == norm(compras.SQL_PEDIDO_ENTREGADO):
            if t["pedidos"][params[0]]["estado"] in ("pendiente", "fallido", "cancelado", "vencido"):
                t["pedidos"][params[0]]["estado"] = "entregado"
        elif sql == norm(compras.SQL_PAGO_FALLIDO):
            self._si(t["pagos"][params[0]], "pendiente", "fallido")
        elif sql == norm(compras.SQL_PEDIDO_FALLIDO):
            self._si(t["pedidos"][params[0]], "pendiente", "fallido")
        elif sql == norm(compras.SQL_PAGO_VENCIDO):
            self._si(t["pagos"][params[0]], "pendiente", "vencido")
        elif sql == norm(compras.SQL_PEDIDO_CANCELADO):
            self._si(t["pedidos"][params[0]], "pendiente", "cancelado")
        elif sql == norm(compras.SQL_PEDIDO_VENCIDO):
            self._si(t["pedidos"][params[0]], "pendiente", "vencido")
        # ---- pago a la vendedora (liberacion.py)
        elif sql == norm(liberacion.SQL_VENTAS_CON_HISTORIAL):
            self.fila = {"ventas": sum(1 for pa in t["pagos"].values()
                                       if t["pedidos"][pa["pedido_id"]]["vendedora_id"] == params[0]
                                       and t["pedidos"][pa["pedido_id"]]["estado"] == "completado" and pa["estado"] == "liberado")}
        elif sql == norm(liberacion.SQL_POR_LIBERAR):
            listos = [pa for pa in t["pagos"].values() if self._liberable(t, pa, params[0])]
            listos.sort(key=lambda pa: (pa["liberacion_revisada_en"] is not None, pa["liberacion_revisada_en"] or 0,
                                        pa["retenido_hasta"]))
            self.filas = [{"id": pa["id"]} for pa in listos[:params[1]]]
        elif sql == norm(liberacion.SQL_PAGO_A_LIBERAR):
            pa = t["pagos"].get(params[0])
            if pa and self._liberable(t, pa, params[1]):
                self.fila = {k: pa[k] for k in ("id", "pedido_id", "precio_centavos", "stripe_charge_id", "aviso_cuenta_en")}
                self.fila["vendedora_id"] = t["pedidos"][pa["pedido_id"]]["vendedora_id"]
        elif sql.startswith("SELECT stripe_account_id FROM cuentas_stripe WHERE usuaria_id = %s AND estado"):
            c = t["cuentas"].get(params[0])
            self.fila = {"stripe_account_id": c["stripe_account_id"]} if c and c["estado"] == params[1] else None
        elif sql == norm(liberacion.SQL_REVISADO):
            t["pagos"][params[1]]["liberacion_revisada_en"] = params[0]
        elif sql == norm(liberacion.SQL_ESPERA_POR_CUENTA):
            pa = t["pagos"][params[2]]
            pa["liberacion_revisada_en"] = params[0]
            pa["aviso_cuenta_en"] = pa["aviso_cuenta_en"] or params[1]
        elif sql == norm(liberacion.SQL_PAGO_LIBERADO):
            pa = t["pagos"][params[2]]
            if pa["estado"] == "pagado":
                pa.update(estado="liberado", stripe_transfer_id=params[0], liberado_en=params[1])
        elif sql == norm(liberacion.SQL_PEDIDO_COMPLETADO):
            self._si(t["pedidos"][params[0]], "entregado", "completado")
        elif sql == norm(liberacion.SQL_DESCUENTOS_PENDIENTES):
            pendientes = sorted((d for d in t["descuentos"].values() if d["vendedora_id"] == params[0] and d["saldo_centavos"] > 0),
                                key=lambda d: d["creado_en"])
            self.filas = [{"id": d["id"], "saldo_centavos": d["saldo_centavos"]} for d in pendientes]
        elif sql == norm(liberacion.SQL_APLICAR_DESCUENTO):
            t["descuentos"][params[2]]["saldo_centavos"] -= params[0]
        # ---- reembolsos (reembolsos.py)
        elif sql in (norm(reembolsos.SQL_PEDIDO_PARA_REEMBOLSO), norm(reembolsos.SQL_ESTADO_PARA_REEMBOLSO)):
            propios = [pa for pa in t["pagos"].values() if t["pedidos"][pa["pedido_id"]]["id"] == params[0]
                       and t["pedidos"][pa["pedido_id"]]["compradora_id"] == params[1]]
            if propios:
                pa = propios[-1]
                self.fila = {"pedido_id": pa["pedido_id"], "pedido_estado": t["pedidos"][pa["pedido_id"]]["estado"],
                             "pago_id": pa["id"], "metodo": pa["metodo"], "pago_estado": pa["estado"],
                             "pagado_en": pa["pagado_en"], "precio_centavos": pa["precio_centavos"],
                             "total_centavos": pa["total_centavos"]}
        elif sql == norm(reembolsos.SQL_SOLICITUD_ABIERTA):
            self.fila = next(({k: r[k] for k in ("id", "motivo", "estado")} for r in t["reembolsos"].values()
                              if r["pago_id"] == params[0] and r["estado"] in ("solicitado", "aprobado")), None)
        elif sql == norm(reembolsos.SQL_ULTIMA_SOLICITUD):
            propias = [r for r in t["reembolsos"].values() if r["pago_id"] == params[0]]
            self.fila = dict(propias[-1]) if propias else None
        elif sql == norm(reembolsos.SQL_NUEVA_SOLICITUD):
            assert not any(r["pago_id"] == params[0] and r["estado"] in ("solicitado", "aprobado") for r in t["reembolsos"].values()), \
                "el índice único de la base no deja dos solicitudes abiertas"
            rid = str(uuid.uuid4())
            t["reembolsos"][rid] = {"id": rid, "pago_id": params[0], "pedido_id": params[1], "solicitante_id": params[2],
                                    "motivo": params[3], "detalle": params[4], "estado": "solicitado", "causa": None,
                                    "monto_reembolso_centavos": None, "tarifa_descontada_centavos": None,
                                    "descuento_centavos": None, "motivo_rechazo": None, "stripe_refund_id": None,
                                    "solicitado_en": params[5], "aprobado_en": None, "resuelto_en": None}
            self.fila = {"id": rid}
        elif sql == norm(reembolsos.SQL_PAGO_EN_REEMBOLSO):
            t["pagos"][params[0]]["reembolso_en_curso"] = True
        elif sql == norm(reembolsos.SQL_PAGO_SIN_REEMBOLSO):
            t["pagos"][params[0]]["reembolso_en_curso"] = False
        elif sql == norm(reembolsos.SQL_LISTA):
            filas = sorted((r for r in t["reembolsos"].values() if r["estado"] in params[0]), key=lambda r: r["solicitado_en"])
            for r in filas[params[2]:params[2] + params[1]]:
                pa, pe = t["pagos"][r["pago_id"]], t["pedidos"][r["pedido_id"]]
                self.filas.append({**{k: r[k] for k in ("id", "pedido_id", "pago_id", "motivo", "detalle", "estado", "causa", "solicitado_en")},
                                   "metodo": pa["metodo"], "pago_estado": pa["estado"], "precio_centavos": pa["precio_centavos"],
                                   "comision_centavos": pa["comision_centavos"], "total_centavos": pa["total_centavos"],
                                   "pagado_en": pa["pagado_en"], "ya_transferido": pa["stripe_transfer_id"] is not None,
                                   "publicacion": "Pulsera de chaquira", "compradora": "comprador", "vendedora": "vendedor"})
        elif sql == norm(reembolsos.SQL_MIS_COMPRAS):
            propios = [pa for pa in t["pagos"].values() if t["pedidos"][pa["pedido_id"]]["compradora_id"] == params[0]
                       and pa["estado"] in ("pagado", "liberado", "reembolsado")]
            propios.sort(key=lambda pa: pa["pagado_en"] or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
            for pa in propios[:params[1]]:
                pe = t["pedidos"][pa["pedido_id"]]
                solicitudes = sorted((r for r in t["reembolsos"].values() if r["pago_id"] == pa["id"]), key=lambda r: r["solicitado_en"])
                r = solicitudes[-1] if solicitudes else None
                self.filas.append({
                    "pedido_id": pe["id"], "pedido_estado": pe["estado"], "publicacion": "Pulsera de chaquira", "vendedora": "vendedor",
                    "metodo": pa["metodo"], "pago_estado": pa["estado"], "precio_centavos": pa["precio_centavos"],
                    "comision_centavos": pa["comision_centavos"], "total_centavos": pa["total_centavos"], "pagado_en": pa["pagado_en"],
                    "reembolso_id": r["id"] if r else None, "motivo": r["motivo"] if r else None,
                    "reembolso_estado": r["estado"] if r else None,
                    "monto_reembolso_centavos": r["monto_reembolso_centavos"] if r else None,
                    "motivo_rechazo": r["motivo_rechazo"] if r else None})
        elif sql == norm(reembolsos.SQL_VENTAS_CON_REEMBOLSO):
            for r in sorted(t["reembolsos"].values(), key=lambda r: r["solicitado_en"], reverse=True)[:params[2]]:
                pa, pe = t["pagos"][r["pago_id"]], t["pedidos"][r["pedido_id"]]
                if pe["vendedora_id"] != params[0]:
                    continue
                if r["estado"] in ("solicitado", "aprobado") or (r["estado"] == "reembolsado" and r["resuelto_en"] >= params[1]):
                    self.filas.append({"pedido_id": pe["id"], "publicacion": "Pulsera de chaquira", "estado": r["estado"],
                                       "causa": r["causa"], "descuento_centavos": r["descuento_centavos"],
                                       "solicitado_en": r["solicitado_en"], "resuelto_en": r["resuelto_en"],
                                       "precio_centavos": pa["precio_centavos"]})
        elif sql == norm(ventas.SQL_CONTEO_VENTAS):
            cuenta = {}
            for pe in t["pedidos"].values():
                if pe["vendedora_id"] == params[0]:
                    cuenta[pe["estado"]] = cuenta.get(pe["estado"], 0) + 1
            self.filas = [{"estado": e, "total": n} for e, n in cuenta.items()]
        elif sql == norm(ventas.SQL_VENTAS):
            # el pago y el reembolso MÁS RECIENTES de cada pedido (como los LATERAL de la consulta real)
            vendedora, estados, limite, desde = params
            filas = []
            for pe in t["pedidos"].values():
                if pe["vendedora_id"] != vendedora or pe["estado"] not in estados:
                    continue
                pagos_del_pedido = [p for p in t["pagos"].values() if p["pedido_id"] == pe["id"]]
                pa = max(pagos_del_pedido, key=lambda p: p.get("creado_en") or 0, default={})
                reembolsos_del_pedido = [r for r in t["reembolsos"].values() if r["pedido_id"] == pe["id"]]
                re = max(reembolsos_del_pedido, key=lambda r: r["solicitado_en"], default={})
                filas.append({
                    "pedido_id": pe["id"], "estado": pe["estado"], "creado_en": pe.get("creado_en"),
                    "es_reto": pe.get("reto_id") is not None, "publicacion": pe.get("titulo", "Pulsera de chaquira"),
                    "precio_centavos": pa.get("precio_centavos"), "comision_centavos": pa.get("comision_centavos"),
                    "pagado_en": pa.get("pagado_en"), "retenido_hasta": pa.get("retenido_hasta"),
                    "liberado_en": pa.get("liberado_en"),
                    "reembolso_estado": re.get("estado"), "reembolso_causa": re.get("causa"),
                    "reembolso_solicitado_en": re.get("solicitado_en"), "reembolso_resuelto_en": re.get("resuelto_en")})
            filas.sort(key=lambda f: f["pagado_en"] or f["creado_en"], reverse=True)
            self.filas = filas[desde:desde + limite]
        elif sql == norm(reembolsos.SQL_REEMBOLSO_A_RESOLVER):
            r = t["reembolsos"].get(params[0])
            if r:
                pa, pe = t["pagos"][r["pago_id"]], t["pedidos"][r["pedido_id"]]
                self.fila = {**{k: r[k] for k in ("id", "estado", "motivo", "causa", "solicitado_en", "monto_reembolso_centavos",
                                                  "tarifa_descontada_centavos")},
                             "pago_id": pa["id"], "pedido_id": pa["pedido_id"], "metodo": pa["metodo"], "pago_estado": pa["estado"],
                             "precio_centavos": pa["precio_centavos"], "total_centavos": pa["total_centavos"],
                             "pagado_en": pa["pagado_en"], "tarifa_pasarela_centavos": pa["tarifa_pasarela_centavos"],
                             "stripe_payment_intent_id": pa["stripe_payment_intent_id"], "stripe_charge_id": pa["stripe_charge_id"],
                             "stripe_transfer_id": pa["stripe_transfer_id"], "vendedora_id": pe["vendedora_id"],
                             "compradora_id": pe["compradora_id"]}
        elif sql == norm(reembolsos.SQL_APROBAR):
            r = t["reembolsos"][params[4]]
            if r["estado"] == "solicitado":
                r.update(estado="aprobado", causa=params[0], monto_reembolso_centavos=params[1],
                         tarifa_descontada_centavos=params[2], aprobado_en=params[3])
        elif sql == norm(reembolsos.SQL_GUARDAR_TARIFA):
            if t["pagos"][params[1]]["tarifa_pasarela_centavos"] is None:
                t["pagos"][params[1]]["tarifa_pasarela_centavos"] = params[0]
        elif sql == norm(reembolsos.SQL_RECHAZAR):
            r = t["reembolsos"][params[2]]
            if r["estado"] == "solicitado":
                r.update(estado="rechazado", motivo_rechazo=params[0], resuelto_en=params[1])
        elif sql == norm(reembolsos.SQL_PAGO_REEMBOLSADO):
            pa = t["pagos"][params[2]]
            if pa["estado"] in ("pagado", "liberado"):
                pa.update(estado="reembolsado", reembolsado_en=params[0], stripe_refund_id=params[1], reembolso_en_curso=False)
        elif sql == norm(reembolsos.SQL_PEDIDO_REEMBOLSADO):
            if t["pedidos"][params[0]]["estado"] in ("entregado", "completado"):
                t["pedidos"][params[0]]["estado"] = "reembolsado"
        elif sql == norm(reembolsos.SQL_REEMBOLSO_LISTO):
            r = t["reembolsos"][params[3]]
            if r["estado"] == "aprobado":
                r.update(estado="reembolsado", stripe_refund_id=params[0], descuento_centavos=params[1], resuelto_en=params[2])
        elif sql == norm(reembolsos.SQL_NUEVO_DESCUENTO):
            if not any(d["reembolso_id"] == params[1] for d in t["descuentos"].values()):
                did = str(uuid.uuid4())
                t["descuentos"][did] = {"id": did, "vendedora_id": params[0], "reembolso_id": params[1], "monto_centavos": params[2],
                                        "saldo_centavos": params[3], "creado_en": params[4]}
        else:
            raise AssertionError(f"consulta no prevista: {sql}")

    @staticmethod
    def _liberable(t, pa, ahora):
        pe = t["pedidos"][pa["pedido_id"]]
        return (pa["estado"] == "pagado" and pa["retenido_hasta"] is not None and pa["retenido_hasta"] <= ahora
                and not pa["reembolso_en_curso"] and pa["stripe_transfer_id"] is None and pe["estado"] == "entregado"
                and pe.get("vendedora_id") is not None)

    @staticmethod
    def _si(fila, de, a):
        if fila["estado"] == de:
            fila["estado"] = a


# ---------------------------------------------------------------- Stripe falso

class ObjetoStripe:
    """Como los objetos del SDK: se leen con [..] y to_dict(); NO tienen .get ni son diccionarios."""

    def __init__(self, datos):
        self._datos = datos

    def __getitem__(self, clave):
        return self._datos[clave]

    def to_dict(self):
        return self._datos


class StripeFalso:
    def __init__(self):
        self.creados = []           # (params, options) de cada cobro creado DE VERDAD
        self.por_clave = {}         # clave de idempotencia -> cobro (Stripe devuelve el mismo)
        self.intentos = {}          # id -> cobro tal como Stripe lo tendría (con su `status` y su `next_action`)
        self.clientes = []          # (params, options) de cada cliente creado
        self.cancelados = []
        self.falla = False
        self.payment_intents = self
        self.customers = ClientesFalsos(self)

    def create(self, params, options=None):
        if self.falla:
            raise RuntimeError("Stripe caído: sk_test_secreto")
        clave = (options or {}).get("idempotency_key")
        if clave in self.por_clave:
            return ObjetoStripe(self.por_clave[clave])
        n = len(self.creados) + 1
        intento = {"id": f"pi_test_{n}", "client_secret": f"pi_test_{n}_secret_xyz", "status": "requires_payment_method"}
        tipos = params.get("allowed_payment_method_types")
        if params.get("confirm") and tipos == ["oxxo"]:
            intento["status"] = "requires_action"
            intento["next_action"] = {"type": "oxxo_display_details", "oxxo_display_details": {
                "number": "12345678901234", "hosted_voucher_url": f"https://payments.stripe.com/oxxo/voucher/test_{n}",
                "expires_after": int(time.time()) + 5 * 86400}}
        elif params.get("confirm") and tipos == ["customer_balance"]:
            intento["status"] = "requires_action"
            intento["next_action"] = {"type": "display_bank_transfer_instructions", "display_bank_transfer_instructions": {
                "type": "mx_bank_transfer", "reference": "REF123", "hosted_instructions_url": f"https://payments.stripe.com/bank/test_{n}",
                "financial_addresses": [{"type": "spei", "spei": {"clabe": "646180111812345678", "bank_name": "STP", "bank_code": "90646"}}]}}
        self.creados.append((params, options))
        self.por_clave[clave] = intento
        self.intentos[intento["id"]] = intento
        return ObjetoStripe(intento)

    def retrieve(self, id_):
        if self.falla:
            raise RuntimeError("Stripe caído")
        return ObjetoStripe(copy.deepcopy(self.intentos.get(id_, {"id": id_, "client_secret": f"{id_}_secret_xyz"})))

    def cancel(self, id_):
        if self.falla:
            raise RuntimeError("no se pudo cancelar")
        self.cancelados.append(id_)
        if id_ in self.intentos:
            self.intentos[id_]["status"] = "canceled"
            self.intentos[id_].pop("next_action", None)


class ClientesFalsos:
    def __init__(self, stripe):
        self.stripe = stripe

    def create(self, params, options=None):
        if self.stripe.falla:
            raise RuntimeError("Stripe caído")
        self.stripe.clientes.append((params, options))
        return ObjetoStripe({"id": f"cus_test_{len(self.stripe.clientes)}"})


# ---------------------------------------------------------------- entorno

@pytest.fixture(autouse=True)
def entorno(monkeypatch):
    for nombre in ("PAGOS_MODO", "COMISION_PORCENTAJE", *pagos.VARIABLES):
        monkeypatch.delenv(nombre, raising=False)
    monkeypatch.setenv("STRIPE_SECRET_KEY", SECRETA)
    monkeypatch.setenv("STRIPE_PUBLISHABLE_KEY", PUBLICABLE)
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", WEBHOOK)


@pytest.fixture
def mundo(monkeypatch):
    base, stripe = BaseFalsa(), StripeFalso()
    monkeypatch.setattr(compras, "obtener_conexion", base.conexion)
    monkeypatch.setattr(compras, "cliente_stripe", lambda: stripe)
    app = FastAPI()
    app.include_router(compras.router)
    sesion = {"id": COMPRADORA, "modo": "normal", "rol": "compradora"}
    app.dependency_overrides[dependencias.usuaria_actual] = lambda: sesion
    return type("M", (), {"cliente": TestClient(app), "base": base, "stripe": stripe, "sesion": sesion})


def comprar(mundo, clave=CLAVE, publicacion=PUBLICACION, encabezados=True, metodo="tarjeta", **extra):
    cabeza = {"Idempotency-Key": clave} if encabezados else {}
    return mundo.cliente.post("/pagos/compras", json={"publicacion_id": publicacion, "metodo": metodo, **extra}, headers=cabeza)


def aviso(tipo, id_intento="pi_test_1", **objeto):
    return {"id": f"evt_{tipo}", "type": tipo, "livemode": False, "data": {"object": {"id": id_intento, **objeto}}}


def procesar(mundo, manejador, evento):
    """Corre un manejador de webhook en su propia transacción y la confirma."""
    conexion = ConexionFalsa(mundo.base)
    manejador(CursorFalso(conexion), evento)
    conexion.commit()


def unico(diccionario):
    assert len(diccionario) == 1
    return next(iter(diccionario.values()))


# ---------------------------------------------------------------- compra exitosa

def test_compra_crea_pedido_pago_y_cobro_con_el_total(mundo):
    r = comprar(mundo)
    assert r.status_code == 200, r.text
    cuerpo = r.json()
    assert cuerpo["client_secret"] == "pi_test_1_secret_xyz"
    assert cuerpo["payment_intent_id"] == "pi_test_1"
    assert (cuerpo["precio_centavos"], cuerpo["comision_centavos"], cuerpo["total_centavos"]) == (25000, 2000, 27000)
    assert cuerpo["moneda"] == "MXN"

    pedido, pago = unico(mundo.base.pedidos), unico(mundo.base.pagos)
    assert pedido["estado"] == "pendiente" and pago["estado"] == "pendiente"
    assert pedido["compradora_id"] == COMPRADORA and pedido["vendedora_id"] == VENDEDORA
    assert pago["metodo"] == "tarjeta" and pago["total_centavos"] == 27000
    assert pago["stripe_payment_intent_id"] == "pi_test_1"


def test_el_cobro_de_stripe_lleva_el_total_solo_tarjeta_y_la_clave(mundo):
    comprar(mundo)
    params, opciones = mundo.stripe.creados[0]
    assert params["amount"] == 27000 and params["currency"] == "mxn"
    assert params["allowed_payment_method_types"] == ["card"]
    assert "payment_method_types" not in params and "automatic_payment_methods" not in params   # Stripe ya no acepta el primero
    pedido, pago = unico(mundo.base.pedidos), unico(mundo.base.pagos)
    assert params["metadata"] == {"pedido_id": pedido["id"], "pago_id": pago["id"]}
    assert params["transfer_group"] == f"pedido_{pedido['id']}"
    assert opciones == {"idempotency_key": f"compra-{COMPRADORA}-{CLAVE}"}
    for dato_personal in ("email", "name", "customer", "receipt_email", "shipping"):
        assert dato_personal not in params


def test_el_client_secret_no_se_guarda_en_la_base(mundo):
    comprar(mundo)
    guardado = unico(mundo.base.ops)["respuesta"]
    assert "client_secret" not in guardado and "secret" not in str(guardado)


def test_el_pedido_no_pasa_a_pagado_hasta_que_llega_el_webhook(mundo):
    comprar(mundo)
    assert unico(mundo.base.pedidos)["estado"] == "pendiente"          # la app ya pagó, pero Stripe aún no avisó
    procesar(mundo, compras.pago_confirmado, aviso("payment_intent.succeeded", amount_received=27000, currency="mxn",
                                                    latest_charge="ch_test_1"))
    assert unico(mundo.base.pedidos)["estado"] == "entregado"
    pago = unico(mundo.base.pagos)
    assert pago["estado"] == "pagado" and pago["stripe_charge_id"] == "ch_test_1"


# ---------------------------------------------------------------- webhook

def test_un_aviso_repetido_no_cambia_nada(mundo):
    comprar(mundo)
    ev = aviso("payment_intent.succeeded", amount_received=27000, currency="mxn", latest_charge="ch_test_1")
    procesar(mundo, compras.pago_confirmado, ev)
    antes = copy.deepcopy(mundo.base.estado)
    procesar(mundo, compras.pago_confirmado, ev)
    assert mundo.base.estado == antes


def test_un_monto_distinto_al_calculado_no_confirma_el_pago(mundo, caplog):
    comprar(mundo)
    with caplog.at_level(logging.ERROR):
        procesar(mundo, compras.pago_confirmado, aviso("payment_intent.succeeded", amount_received=100, currency="mxn"))
    assert unico(mundo.base.pagos)["estado"] == "pendiente" and unico(mundo.base.pedidos)["estado"] == "pendiente"
    assert "no coincide" in caplog.text


def test_una_moneda_distinta_no_confirma_el_pago(mundo):
    comprar(mundo)
    procesar(mundo, compras.pago_confirmado, aviso("payment_intent.succeeded", amount_received=27000, currency="usd"))
    assert unico(mundo.base.pagos)["estado"] == "pendiente"


@pytest.mark.parametrize("manejador,tipo", [(compras.pago_confirmado, "payment_intent.succeeded"),
                                            (compras.pago_fallido, "payment_intent.payment_failed"),
                                            (compras.pago_cancelado, "payment_intent.canceled")])
def test_un_aviso_de_un_cobro_desconocido_o_mal_formado_no_truena(mundo, manejador, tipo):
    comprar(mundo)
    antes = copy.deepcopy(mundo.base.estado)
    procesar(mundo, manejador, aviso(tipo, id_intento="pi_de_otro_lado", amount_received=27000, currency="mxn"))
    procesar(mundo, manejador, {"id": "e", "type": tipo})
    procesar(mundo, manejador, {"id": "e", "type": tipo, "data": {"object": {"id": 5}}})
    assert mundo.base.estado == antes


# ---------------------------------------------------------------- tarjeta rechazada

def test_tarjeta_rechazada_deja_pedido_y_pago_fallidos(mundo):
    comprar(mundo)
    procesar(mundo, compras.pago_fallido, aviso("payment_intent.payment_failed"))
    assert unico(mundo.base.pedidos)["estado"] == "fallido" and unico(mundo.base.pagos)["estado"] == "fallido"


def test_la_publicacion_no_queda_bloqueada_tras_un_pago_fallido(mundo):
    comprar(mundo)
    procesar(mundo, compras.pago_fallido, aviso("payment_intent.payment_failed"))
    otra_clave = str(uuid.uuid4())
    r = comprar(mundo, clave=otra_clave)
    assert r.status_code == 200 and r.json()["payment_intent_id"] == "pi_test_2"
    assert len(mundo.base.pedidos) == 2


def test_si_reintenta_con_otra_tarjeta_y_paga_el_pedido_se_corrige(mundo):
    comprar(mundo)
    procesar(mundo, compras.pago_fallido, aviso("payment_intent.payment_failed"))
    procesar(mundo, compras.pago_confirmado, aviso("payment_intent.succeeded", amount_received=27000, currency="mxn"))
    assert unico(mundo.base.pedidos)["estado"] == "entregado" and unico(mundo.base.pagos)["estado"] == "pagado"


def test_un_aviso_de_rechazo_tardio_no_deshace_un_pago_confirmado(mundo):
    comprar(mundo)
    procesar(mundo, compras.pago_confirmado, aviso("payment_intent.succeeded", amount_received=27000, currency="mxn"))
    procesar(mundo, compras.pago_fallido, aviso("payment_intent.payment_failed"))
    assert unico(mundo.base.pedidos)["estado"] == "entregado" and unico(mundo.base.pagos)["estado"] == "pagado"


# ---------------------------------------------------------------- pago que no se completa

def test_un_cobro_cancelado_cancela_el_pedido(mundo):
    comprar(mundo)
    procesar(mundo, compras.pago_cancelado, aviso("payment_intent.canceled"))
    assert unico(mundo.base.pedidos)["estado"] == "cancelado" and unico(mundo.base.pagos)["estado"] == "vencido"


def test_un_pago_abandonado_se_cancela_solo_al_pasar_las_horas(mundo):
    comprar(mundo)
    unico(mundo.base.pagos)["horas"] = compras.HORAS_PARA_ABANDONAR + 1      # nadie lo completó
    comprar(mundo, clave=str(uuid.uuid4()))                                   # la siguiente compra limpia lo abandonado
    estados = sorted(p["estado"] for p in mundo.base.pedidos.values())
    assert estados == ["cancelado", "pendiente"]


def test_un_pago_reciente_no_se_cancela(mundo):
    comprar(mundo)
    unico(mundo.base.pagos)["horas"] = 1
    comprar(mundo, clave=str(uuid.uuid4()))
    assert sorted(p["estado"] for p in mundo.base.pedidos.values()) == ["pendiente", "pendiente"]


def test_si_pagan_un_pedido_que_ya_se_habia_cancelado_se_respeta_el_pago(mundo):
    comprar(mundo)
    procesar(mundo, compras.pago_cancelado, aviso("payment_intent.canceled"))
    procesar(mundo, compras.pago_confirmado, aviso("payment_intent.succeeded", amount_received=27000, currency="mxn"))
    assert unico(mundo.base.pedidos)["estado"] == "entregado"


def test_cancelar_desde_la_app_cancela_el_cobro_y_el_pedido(mundo):
    pedido_id = comprar(mundo).json()["pedido_id"]
    r = mundo.cliente.post(f"/pagos/compras/{pedido_id}/cancelar")
    assert r.status_code == 200 and r.json() == {"pedido_id": pedido_id, "estado": "cancelado"}
    assert mundo.stripe.cancelados == ["pi_test_1"]
    assert unico(mundo.base.pedidos)["estado"] == "cancelado" and unico(mundo.base.pagos)["estado"] == "vencido"


def test_no_se_puede_cancelar_un_pedido_ya_pagado(mundo):
    pedido_id = comprar(mundo).json()["pedido_id"]
    procesar(mundo, compras.pago_confirmado, aviso("payment_intent.succeeded", amount_received=27000, currency="mxn"))
    r = mundo.cliente.post(f"/pagos/compras/{pedido_id}/cancelar")
    assert r.status_code == 409 and mundo.stripe.cancelados == []
    assert unico(mundo.base.pedidos)["estado"] == "entregado"


def test_no_se_puede_cancelar_el_pedido_de_otra_compradora(mundo):
    pedido_id = comprar(mundo).json()["pedido_id"]
    mundo.sesion["id"] = "99999999-9999-9999-9999-999999999999"
    assert mundo.cliente.post(f"/pagos/compras/{pedido_id}/cancelar").status_code == 404
    assert mundo.stripe.cancelados == []


def test_si_stripe_no_puede_cancelar_el_pedido_sigue_pendiente(mundo):
    pedido_id = comprar(mundo).json()["pedido_id"]
    mundo.stripe.falla = True
    assert mundo.cliente.post(f"/pagos/compras/{pedido_id}/cancelar").status_code == 409
    assert unico(mundo.base.pedidos)["estado"] == "pendiente"


# ---------------------------------------------------------------- consultar el estado de una compra

def test_el_estado_de_la_compra_solo_dice_pagado_cuando_el_servidor_lo_confirma(mundo):
    pedido_id = comprar(mundo).json()["pedido_id"]
    r = mundo.cliente.get(f"/pagos/compras/{pedido_id}")
    assert r.status_code == 200
    assert r.json() == {"pedido_id": pedido_id, "estado": "pendiente", "pago_estado": "pendiente", "metodo": "tarjeta",
                        "total_centavos": 27000, "pagado": False}         # la hoja se cerró, pero Stripe aún no avisó
    procesar(mundo, compras.pago_confirmado, aviso("payment_intent.succeeded", amount_received=27000, currency="mxn"))
    r = mundo.cliente.get(f"/pagos/compras/{pedido_id}")
    assert r.json()["pagado"] is True and r.json()["estado"] == "entregado" and r.json()["pago_estado"] == "pagado"


def test_el_estado_de_un_pago_rechazado_no_es_pagado(mundo):
    pedido_id = comprar(mundo).json()["pedido_id"]
    procesar(mundo, compras.pago_fallido, aviso("payment_intent.payment_failed"))
    r = mundo.cliente.get(f"/pagos/compras/{pedido_id}")
    assert r.json()["pagado"] is False and r.json()["estado"] == "fallido"


def test_no_se_puede_ver_el_estado_de_la_compra_de_otra_compradora(mundo):
    pedido_id = comprar(mundo).json()["pedido_id"]
    mundo.sesion["id"] = "99999999-9999-9999-9999-999999999999"
    assert mundo.cliente.get(f"/pagos/compras/{pedido_id}").status_code == 404
    assert mundo.cliente.get(f"/pagos/compras/{uuid.uuid4()}").status_code == 404


# ---------------------------------------------------------------- reintentos e idempotencia

def test_reintento_con_la_misma_clave_no_cobra_dos_veces(mundo):
    primera = comprar(mundo).json()
    segunda = comprar(mundo)
    assert segunda.status_code == 200
    assert segunda.json() == primera                       # mismo pedido, mismo cobro, mismo secreto
    assert len(mundo.base.pedidos) == 1 and len(mundo.base.pagos) == 1
    assert len(mundo.stripe.creados) == 1                  # Stripe solo creó un cobro


def test_una_clave_distinta_es_otra_compra(mundo):
    comprar(mundo)
    r = comprar(mundo, clave=str(uuid.uuid4()))
    assert r.status_code == 200 and len(mundo.base.pedidos) == 2 and len(mundo.stripe.creados) == 2


def test_sin_idempotency_key_no_se_cobra(mundo):
    r = comprar(mundo, encabezados=False)
    assert r.status_code == 422 and "Idempotency-Key" in r.json()["detail"]
    assert mundo.base.pedidos == {} and mundo.stripe.creados == []


def test_una_clave_que_no_es_uuid_se_rechaza(mundo):
    assert comprar(mundo, clave="no-es-un-uuid").status_code == 422
    assert mundo.stripe.creados == []


def test_si_stripe_falla_no_queda_nada_y_se_puede_reintentar_con_la_misma_clave(mundo, caplog):
    mundo.stripe.falla = True
    with caplog.at_level(logging.DEBUG):
        r = comprar(mundo)
    assert r.status_code == 502
    assert "sk_test" not in r.text and "caído" not in r.text
    assert mundo.base.pedidos == {} and mundo.base.pagos == {} and mundo.base.ops == {}
    mundo.stripe.falla = False
    r = comprar(mundo)                                     # la misma clave: no quedó «reservada» por el fallo
    assert r.status_code == 200 and len(mundo.base.pedidos) == 1


def test_si_stripe_falla_al_recuperar_un_reintento_responde_502(mundo):
    comprar(mundo)
    mundo.stripe.falla = True
    assert comprar(mundo).status_code == 502
    assert len(mundo.base.pedidos) == 1


# ---------------------------------------------------------------- quién puede comprar qué

def test_no_se_puede_comprar_la_propia_publicacion(mundo):
    mundo.base.estado["publicaciones"][PUBLICACION]["usuaria_id"] = COMPRADORA     # fue vendedora y cambió de rol
    r = comprar(mundo)
    assert r.status_code == 403 and "propia" in r.json()["detail"]
    assert mundo.base.pedidos == {} and mundo.stripe.creados == []


def test_la_compra_propia_se_rechaza_aunque_la_publicacion_ya_no_se_vea(mundo):
    mundo.base.estado["publicaciones"][PUBLICACION].update(usuaria_id=COMPRADORA, visible=False)
    assert comprar(mundo).status_code == 403


def test_una_publicacion_que_no_existe_o_no_se_ve_da_404(mundo):
    assert comprar(mundo, publicacion=str(uuid.uuid4())).status_code == 404
    mundo.base.estado["publicaciones"][PUBLICACION]["visible"] = False
    assert comprar(mundo, clave=str(uuid.uuid4())).status_code == 404
    assert mundo.base.pedidos == {} and mundo.stripe.creados == []


def test_un_precio_menor_al_minimo_no_se_puede_pagar_con_tarjeta(mundo):
    mundo.base.estado["publicaciones"][PUBLICACION]["precio"] = Decimal("5.00")     # total $5.40 < $10
    r = comprar(mundo)
    assert r.status_code == 422 and "10.00" in r.json()["detail"]
    assert mundo.base.pedidos == {} and mundo.stripe.creados == []


def test_una_vendedora_no_puede_comprar(mundo):
    mundo.sesion["rol"] = "vendedora"
    assert comprar(mundo).status_code == 403
    assert mundo.stripe.creados == []


def test_en_modo_camuflaje_no_se_puede_comprar(mundo):
    mundo.sesion["modo"] = "camuflaje"
    assert comprar(mundo).status_code == 403


def test_con_pagos_apagados_responde_503(mundo, monkeypatch):
    monkeypatch.delenv("STRIPE_SECRET_KEY")
    assert comprar(mundo).status_code == 503
    assert mundo.base.pedidos == {}


def test_un_metodo_que_no_existe_se_rechaza(mundo):
    r = mundo.cliente.post("/pagos/compras", json={"publicacion_id": PUBLICACION, "metodo": "bitcoin"},
                           headers={"Idempotency-Key": CLAVE})
    assert r.status_code == 422 and mundo.stripe.creados == []


def test_una_publicacion_con_id_invalido_da_422(mundo):
    assert comprar(mundo, publicacion="no-es-uuid").status_code == 422


# ---------------------------------------------------------------- el comprador no recibe datos de más

def test_la_respuesta_no_trae_datos_de_la_vendedora(mundo):
    cuerpo = comprar(mundo).json()
    assert set(cuerpo) == {"pedido_id", "pago_id", "payment_intent_id", "metodo", "moneda", "precio_centavos",
                           "comision_centavos", "total_centavos", "client_secret"}


# ---------------------------------------------------------------- conexión con el webhook

def test_los_manejadores_estan_conectados_al_webhook():
    m = webhook_stripe.MANEJADORES
    assert m["payment_intent.succeeded"] is compras.pago_confirmado
    assert m["payment_intent.payment_failed"] is compras.pago_fallido
    assert m["payment_intent.canceled"] is compras.pago_cancelado


# ================================================================ OXXO y transferencia (13.8a)

NOMBRE = "Ana Pérez Núñez"
CORREO = "ana.perez@example.com"
OXXO_DATOS = {"nombre": NOMBRE, "correo": CORREO}


def oxxo(mundo, clave=CLAVE, **extra):
    return comprar(mundo, clave=clave, metodo="oxxo", **{**OXXO_DATOS, **extra})


def transferencia(mundo, clave=CLAVE, **extra):
    return comprar(mundo, clave=clave, metodo="transferencia", **extra)


def poner_precio(mundo, precio):
    mundo.base.estado["publicaciones"][PUBLICACION]["precio"] = Decimal(precio)


def vencimiento_en(mundo, dias):
    """Mueve la fecha de vencimiento del único pago a `dias` días de ahora (negativo = ya pasó)."""
    unico(mundo.base.pagos)["vence_en"] = datetime.now(timezone.utc) + timedelta(days=dias)


# ---------------------------------------------------------------- OXXO: la ficha

def test_oxxo_deja_el_pedido_pendiente_y_devuelve_la_ficha_con_la_referencia(mundo):
    r = oxxo(mundo)
    assert r.status_code == 200, r.text
    cuerpo = r.json()
    assert cuerpo["metodo"] == "oxxo" and cuerpo["estado"] == "pendiente"
    assert cuerpo["instrucciones"]["tipo"] == "oxxo"
    assert cuerpo["instrucciones"]["referencia"] == "12345678901234"
    assert cuerpo["instrucciones"]["url"].startswith("https://payments.stripe.com/oxxo/")
    assert (cuerpo["precio_centavos"], cuerpo["comision_centavos"], cuerpo["total_centavos"]) == (25000, 2000, 27000)
    assert "client_secret" not in cuerpo                       # la app no confirma nada: solo muestra la ficha

    pedido, pago = unico(mundo.base.pedidos), unico(mundo.base.pagos)
    assert pedido["estado"] == "pendiente" and pago["estado"] == "pendiente" and pago["metodo"] == "oxxo"
    assert pago["stripe_payment_intent_id"] == "pi_test_1"


def test_la_ficha_de_oxxo_vence_a_los_5_dias_y_se_guarda_ese_vencimiento(mundo):
    params_antes = time.time()
    r = oxxo(mundo)
    params, _ = mundo.stripe.creados[0]
    assert params["payment_method_options"] == {"oxxo": {"expires_after_days": 5}}
    vence = unico(mundo.base.pagos)["vence_en"]
    assert abs(vence.timestamp() - (params_antes + 5 * 86400)) < 60
    assert r.json()["vence_en"] == vence.isoformat()


def test_oxxo_se_cobra_con_el_total_y_pide_a_stripe_la_ficha_ya_confirmada(mundo):
    oxxo(mundo)
    params, opciones = mundo.stripe.creados[0]
    assert params["amount"] == 27000 and params["currency"] == "mxn"
    assert params["allowed_payment_method_types"] == ["oxxo"] and params["confirm"] is True
    assert "payment_method_types" not in params and "automatic_payment_methods" not in params
    assert params["payment_method_data"] == {"type": "oxxo", "billing_details": {"name": NOMBRE, "email": CORREO}}
    pedido, pago = unico(mundo.base.pedidos), unico(mundo.base.pagos)
    assert params["metadata"] == {"pedido_id": pedido["id"], "pago_id": pago["id"]}
    assert params["transfer_group"] == f"pedido_{pedido['id']}"
    assert opciones == {"idempotency_key": f"compra-{COMPRADORA}-{CLAVE}"}


@pytest.mark.parametrize("extra", [
    {"nombre": None}, {"nombre": ""}, {"nombre": "   "}, {"nombre": "x" * 101},
    {"correo": None}, {"correo": ""}, {"correo": "sin-arroba"}, {"correo": "a@b"}, {"correo": "a b@c.com"},
])
def test_oxxo_sin_nombre_o_con_un_correo_invalido_da_422_y_no_crea_nada(mundo, extra):
    r = oxxo(mundo, **extra)
    assert r.status_code == 422
    assert mundo.base.pedidos == {} and mundo.base.pagos == {} and mundo.stripe.creados == []


def test_oxxo_sin_ninguno_de_los_dos_datos_da_422(mundo):
    r = comprar(mundo, metodo="oxxo")
    assert r.status_code == 422 and mundo.stripe.creados == []


def test_el_nombre_y_el_correo_no_se_guardan_ni_se_devuelven_ni_se_escriben_en_el_log(mundo, caplog):
    with caplog.at_level(logging.DEBUG):
        r = oxxo(mundo)
        mundo.stripe.falla = True
        oxxo(mundo, clave="55555555-5555-5555-5555-555555555555")        # una falla de Stripe también se registra
        mundo.stripe.falla = False
        mundo.cliente.get(f"/pagos/compras/{r.json()['pedido_id']}")
    for dato in (NOMBRE, CORREO, "Pérez", "ana.perez"):
        assert dato not in r.text
        assert dato not in str(mundo.base.estado)               # ni en pedidos, pagos ni en la respuesta guardada
        assert dato not in caplog.text
    assert not any(dato in " ".join(mundo.base.consultas) for dato in (NOMBRE, CORREO))


def test_nombre_y_correo_solo_se_usan_con_oxxo(mundo):
    comprar(mundo, metodo="tarjeta", **OXXO_DATOS)
    params, _ = mundo.stripe.creados[0]
    assert NOMBRE not in str(params) and CORREO not in str(params)


# ---------------------------------------------------------------- OXXO: reglas de monto (13.6)

def test_oxxo_menor_a_10_pesos_se_rechaza(mundo):
    poner_precio(mundo, "9.25")                       # 925 + 74 = $9.99
    r = oxxo(mundo)
    assert r.status_code == 422 and "OXXO" in r.json()["detail"] and "10.00" in r.json()["detail"]
    assert mundo.base.pedidos == {} and mundo.stripe.creados == []


def test_oxxo_justo_en_10_pesos_se_acepta(mundo):
    poner_precio(mundo, "9.26")                       # 926 + 74 = $10.00
    assert oxxo(mundo).status_code == 200


def test_oxxo_mayor_a_10_mil_pesos_se_rechaza_pero_tarjeta_y_transferencia_si_pasan(mundo):
    poner_precio(mundo, "9259.27")                    # 925927 + 74074 = $10,000.01
    r = oxxo(mundo)
    assert r.status_code == 422 and "10,000.00" in r.json()["detail"]
    assert mundo.base.pedidos == {} and mundo.stripe.creados == []
    assert comprar(mundo, clave=str(uuid.uuid4())).status_code == 200                        # tarjeta
    assert transferencia(mundo, clave=str(uuid.uuid4())).status_code == 200                  # transferencia


def test_oxxo_justo_en_10_mil_pesos_se_acepta(mundo):
    poner_precio(mundo, "9259.26")                    # 925926 + 74074 = $10,000.00
    r = oxxo(mundo)
    assert r.status_code == 200 and r.json()["total_centavos"] == 1_000_000


def test_transferencia_menor_a_10_pesos_se_rechaza(mundo):
    poner_precio(mundo, "5.00")
    r = transferencia(mundo)
    assert r.status_code == 422 and "10.00" in r.json()["detail"]
    assert mundo.base.pedidos == {} and mundo.stripe.clientes == [] and mundo.stripe.creados == []


# ---------------------------------------------------------------- OXXO: confirmación, vencimiento

def test_oxxo_se_marca_pagado_solo_cuando_stripe_avisa(mundo):
    pedido_id = oxxo(mundo).json()["pedido_id"]
    assert mundo.cliente.get(f"/pagos/compras/{pedido_id}").json()["pagado"] is False        # tiene ficha, aún no paga
    procesar(mundo, compras.pago_confirmado, aviso("payment_intent.succeeded", amount_received=27000, currency="mxn",
                                                    latest_charge="ch_oxxo"))
    pedido, pago = unico(mundo.base.pedidos), unico(mundo.base.pagos)
    assert pedido["estado"] == "entregado" and pago["estado"] == "pagado" and pago["stripe_charge_id"] == "ch_oxxo"
    estado = mundo.cliente.get(f"/pagos/compras/{pedido_id}").json()
    assert estado["pagado"] is True and estado["instrucciones"] is None


def test_oxxo_pagado_con_un_monto_distinto_no_se_confirma(mundo):
    oxxo(mundo)
    procesar(mundo, compras.pago_confirmado, aviso("payment_intent.succeeded", amount_received=26000, currency="mxn"))
    assert unico(mundo.base.pagos)["estado"] == "pendiente" and unico(mundo.base.pedidos)["estado"] == "pendiente"


@pytest.mark.parametrize("hacer,tipo,manejador", [
    (oxxo, "payment_intent.payment_failed", compras.pago_fallido),     # OXXO avisa así que la ficha venció
    (oxxo, "payment_intent.canceled", compras.pago_cancelado),
    (transferencia, "payment_intent.payment_failed", compras.pago_fallido),
    (transferencia, "payment_intent.canceled", compras.pago_cancelado),
])
def test_si_la_ficha_vence_el_pago_y_el_pedido_quedan_vencidos(mundo, hacer, tipo, manejador):
    hacer(mundo)
    procesar(mundo, manejador, aviso(tipo))
    assert unico(mundo.base.pagos)["estado"] == "vencido"
    assert unico(mundo.base.pedidos)["estado"] == "vencido"            # no «fallido» ni «cancelado»


def test_un_pago_que_llega_despues_de_vencer_la_ficha_se_respeta(mundo):
    oxxo(mundo)
    procesar(mundo, compras.pago_fallido, aviso("payment_intent.payment_failed"))
    assert unico(mundo.base.pedidos)["estado"] == "vencido"
    procesar(mundo, compras.pago_confirmado, aviso("payment_intent.succeeded", amount_received=27000, currency="mxn"))
    assert unico(mundo.base.pedidos)["estado"] == "entregado" and unico(mundo.base.pagos)["estado"] == "pagado"


def test_un_aviso_de_vencimiento_tardio_no_deshace_un_pago_confirmado(mundo):
    oxxo(mundo)
    procesar(mundo, compras.pago_confirmado, aviso("payment_intent.succeeded", amount_received=27000, currency="mxn"))
    procesar(mundo, compras.pago_fallido, aviso("payment_intent.payment_failed"))
    procesar(mundo, compras.pago_cancelado, aviso("payment_intent.canceled"))
    assert unico(mundo.base.pedidos)["estado"] == "entregado" and unico(mundo.base.pagos)["estado"] == "pagado"


def test_si_el_aviso_de_vencimiento_no_llega_el_pedido_vence_al_consultarlo(mundo):
    pedido_id = oxxo(mundo).json()["pedido_id"]
    vencimiento_en(mundo, -4)                                           # pasaron más de los 3 días de gracia
    r = mundo.cliente.get(f"/pagos/compras/{pedido_id}")
    assert r.status_code == 200 and r.json()["estado"] == "vencido" and r.json()["pagado"] is False
    assert r.json()["instrucciones"] is None
    assert unico(mundo.base.pagos)["estado"] == "vencido"
    assert mundo.stripe.cancelados == ["pi_test_1"]                     # la ficha ya no se puede pagar


def test_una_ficha_recien_vencida_todavia_espera_por_si_pagaron_el_ultimo_dia(mundo):
    pedido_id = oxxo(mundo).json()["pedido_id"]
    vencimiento_en(mundo, -1)                                           # venció ayer: dentro de la gracia
    r = mundo.cliente.get(f"/pagos/compras/{pedido_id}")
    assert r.json()["estado"] == "pendiente" and mundo.stripe.cancelados == []


def test_el_vencimiento_por_nuestra_cuenta_respeta_un_cobro_que_stripe_ya_confirmo(mundo):
    pedido_id = oxxo(mundo).json()["pedido_id"]
    vencimiento_en(mundo, -4)
    mundo.stripe.intentos["pi_test_1"]["status"] = "succeeded"          # pagó pero su aviso aún no llega
    r = mundo.cliente.get(f"/pagos/compras/{pedido_id}")
    assert r.json()["estado"] == "pendiente" and mundo.stripe.cancelados == []
    assert unico(mundo.base.pagos)["estado"] == "pendiente"


def test_si_stripe_no_responde_el_pedido_no_se_vence_y_la_consulta_no_truena(mundo):
    pedido_id = oxxo(mundo).json()["pedido_id"]
    vencimiento_en(mundo, -4)
    mundo.stripe.falla = True
    r = mundo.cliente.get(f"/pagos/compras/{pedido_id}")
    assert r.status_code == 200 and r.json()["estado"] == "pendiente"
    mundo.stripe.falla = False
    assert mundo.cliente.get(f"/pagos/compras/{pedido_id}").json()["estado"] == "vencido"      # se reintenta solo


def test_la_tarjeta_no_se_vence_por_la_regla_de_las_fichas(mundo):
    pedido_id = comprar(mundo).json()["pedido_id"]
    unico(mundo.base.pagos)["vence_en"] = datetime.now(timezone.utc) - timedelta(days=30)
    assert mundo.cliente.get(f"/pagos/compras/{pedido_id}").json()["estado"] == "pendiente"


# ---------------------------------------------------------------- OXXO y transferencia: consultar, cancelar, reintentar

def test_la_consulta_vuelve_a_dar_la_ficha_mientras_espera_el_pago(mundo):
    pedido_id = oxxo(mundo).json()["pedido_id"]
    r = mundo.cliente.get(f"/pagos/compras/{pedido_id}").json()
    assert r["metodo"] == "oxxo" and r["estado"] == "pendiente" and r["pago_estado"] == "pendiente"
    assert r["instrucciones"]["referencia"] == "12345678901234" and r["vence_en"] is not None


def test_si_stripe_falla_la_consulta_sigue_dando_el_estado_sin_la_ficha(mundo):
    pedido_id = oxxo(mundo).json()["pedido_id"]
    mundo.stripe.falla = True
    r = mundo.cliente.get(f"/pagos/compras/{pedido_id}")
    assert r.status_code == 200 and r.json()["instrucciones"] is None and r.json()["estado"] == "pendiente"


@pytest.mark.parametrize("hacer", [oxxo, transferencia])
def test_una_ficha_no_se_cancela_desde_la_app(mundo, hacer):
    pedido_id = hacer(mundo).json()["pedido_id"]
    r = mundo.cliente.post(f"/pagos/compras/{pedido_id}/cancelar")
    assert r.status_code == 409
    assert mundo.stripe.cancelados == [] and unico(mundo.base.pedidos)["estado"] == "pendiente"


@pytest.mark.parametrize("hacer,tipo", [(oxxo, "oxxo"), (transferencia, "transferencia")])
def test_reintentar_con_la_misma_clave_devuelve_la_misma_ficha_sin_crear_otro_cobro(mundo, hacer, tipo):
    primera = hacer(mundo).json()
    segunda = hacer(mundo)
    assert segunda.status_code == 200
    assert segunda.json() == primera and primera["instrucciones"]["tipo"] == tipo
    assert len(mundo.base.pedidos) == 1 and len(mundo.stripe.creados) == 1


def test_si_stripe_falla_al_crear_la_ficha_no_queda_nada_y_se_puede_reintentar(mundo):
    mundo.stripe.falla = True
    r = oxxo(mundo)
    assert r.status_code == 502 and "sk_test" not in r.text and NOMBRE not in r.text
    assert mundo.base.pedidos == {} and mundo.base.pagos == {} and mundo.base.ops == {}
    mundo.stripe.falla = False
    assert oxxo(mundo).status_code == 200 and len(mundo.base.pedidos) == 1


def test_si_stripe_no_devuelve_la_ficha_no_se_deja_un_pedido_a_medias(mundo):
    original = mundo.stripe.create

    def sin_ficha(params, options=None):
        resultado = original(params, options)
        mundo.stripe.intentos[resultado["id"]].pop("next_action", None)
        return resultado
    mundo.stripe.create = sin_ficha
    r = oxxo(mundo)
    assert r.status_code == 502 and mundo.base.pedidos == {} and mundo.base.pagos == {}


# ---------------------------------------------------------------- transferencia

def test_transferencia_deja_el_pedido_pendiente_y_devuelve_las_instrucciones(mundo):
    r = transferencia(mundo)
    assert r.status_code == 200, r.text
    cuerpo = r.json()
    assert cuerpo["metodo"] == "transferencia" and cuerpo["estado"] == "pendiente"
    assert cuerpo["instrucciones"] == {"tipo": "transferencia", "clabe": "646180111812345678", "banco": "STP",
                                       "referencia": "REF123", "url": "https://payments.stripe.com/bank/test_1"}
    assert "client_secret" not in cuerpo
    assert unico(mundo.base.pedidos)["estado"] == "pendiente"
    pago = unico(mundo.base.pagos)
    assert pago["estado"] == "pendiente" and pago["metodo"] == "transferencia"
    assert abs((pago["vence_en"] - datetime.now(timezone.utc)).total_seconds() - 3 * 86400) < 60


def test_transferencia_usa_un_cliente_sin_datos_personales_y_pide_la_cuenta_mexicana(mundo):
    transferencia(mundo)
    (params_cliente, opciones_cliente), = mundo.stripe.clientes
    pedido, pago = unico(mundo.base.pedidos), unico(mundo.base.pagos)
    assert params_cliente == {"metadata": {"pedido_id": pedido["id"], "pago_id": pago["id"]}}
    assert opciones_cliente == {"idempotency_key": f"cliente-{COMPRADORA}-{CLAVE}"}
    params, opciones = mundo.stripe.creados[0]
    assert params["customer"] == "cus_test_1" and params["amount"] == 27000 and params["currency"] == "mxn"
    assert params["allowed_payment_method_types"] == ["customer_balance"] and params["confirm"] is True
    assert "payment_method_types" not in params and "automatic_payment_methods" not in params
    assert params["payment_method_data"] == {"type": "customer_balance"}
    assert params["payment_method_options"] == {"customer_balance": {
        "funding_type": "bank_transfer", "bank_transfer": {"type": "mx_bank_transfer"}}}
    assert params["transfer_group"] == f"pedido_{pedido['id']}"
    assert opciones == {"idempotency_key": f"compra-{COMPRADORA}-{CLAVE}"}


def test_transferencia_no_pide_ni_envia_nombre_ni_correo(mundo):
    transferencia(mundo, **OXXO_DATOS)
    assert NOMBRE not in str(mundo.stripe.clientes) and CORREO not in str(mundo.stripe.clientes)
    assert NOMBRE not in str(mundo.stripe.creados) and CORREO not in str(mundo.stripe.creados)
    assert transferencia(mundo, clave=str(uuid.uuid4())).status_code == 200            # y sin ellos también funciona


def test_transferencia_se_confirma_por_el_webhook(mundo):
    pedido_id = transferencia(mundo).json()["pedido_id"]
    procesar(mundo, compras.pago_confirmado, aviso("payment_intent.succeeded", amount_received=27000, currency="mxn",
                                                    latest_charge="ch_spei"))
    assert unico(mundo.base.pedidos)["estado"] == "entregado" and unico(mundo.base.pagos)["estado"] == "pagado"
    assert mundo.cliente.get(f"/pagos/compras/{pedido_id}").json()["pagado"] is True


def test_transferencia_vence_por_nuestra_cuenta_si_no_llega_el_aviso(mundo):
    pedido_id = transferencia(mundo).json()["pedido_id"]
    vencimiento_en(mundo, -4)
    assert mundo.cliente.get(f"/pagos/compras/{pedido_id}").json()["estado"] == "vencido"
    assert mundo.stripe.cancelados == ["pi_test_1"]


# ---------------------------------------------------------------- lo que no cambia

def test_oxxo_y_transferencia_no_son_abandonadas_por_la_regla_de_las_2_horas_de_tarjeta(mundo):
    oxxo(mundo)
    unico(mundo.base.pagos)["horas"] = 50
    assert comprar(mundo, clave=str(uuid.uuid4())).status_code == 200     # la compra de otra clave corre el barrido
    assert [p["estado"] for p in mundo.base.pagos.values() if p["metodo"] == "oxxo"] == ["pendiente"]


def test_una_ficha_pendiente_no_bloquea_la_publicacion(mundo):
    oxxo(mundo)
    assert comprar(mundo, clave=str(uuid.uuid4())).status_code == 200
    assert len(mundo.base.pedidos) == 2


def test_la_respuesta_de_oxxo_no_trae_datos_de_la_vendedora(mundo):
    cuerpo = oxxo(mundo).json()
    assert set(cuerpo) == {"pedido_id", "pago_id", "payment_intent_id", "metodo", "moneda", "precio_centavos",
                           "comision_centavos", "total_centavos", "vence_en", "estado", "instrucciones"}
    assert VENDEDORA not in str(cuerpo)