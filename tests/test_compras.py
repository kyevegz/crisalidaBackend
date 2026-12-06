"""Compra con tarjeta (issue 13.7a).

No llama a Stripe ni usa la base real. La base es una copia en memoria que imita las TRANSACCIONES (lo que no se
confirma con commit() se deshace) y reconoce las consultas por su texto exacto (las constantes SQL_* de compras.py).
Stripe es un objeto falso que imita al SDK (sus respuestas no son diccionarios) y recuerda las claves de idempotencia.
"""
import copy
import logging
import uuid
from contextlib import contextmanager
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import compras
import dependencias
import pagos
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
            "pedidos": {}, "pagos": {}, "ops": {},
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

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def fetchone(self):
        return self.fila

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
                               "stripe_charge_id": None, "horas": 0}
            self.fila = {"id": gid}
        elif sql == norm(compras.SQL_GUARDAR_INTENTO):
            t["pagos"][params[1]]["stripe_payment_intent_id"] = params[0]
        elif sql == norm(compras.SQL_ESTADO_DE_COMPRA):
            for pa in t["pagos"].values():
                pe = t["pedidos"][pa["pedido_id"]]
                if pe["id"] == params[0] and pe["compradora_id"] == params[1]:
                    self.fila = {"pedido_id": pe["id"], "pedido_estado": pe["estado"], "pago_estado": pa["estado"],
                                 "total_centavos": pa["total_centavos"]}
        elif sql == norm(compras.SQL_PEDIDO_DE_COMPRADORA):
            for pa in t["pagos"].values():
                pe = t["pedidos"][pa["pedido_id"]]
                if pe["id"] == params[0] and pe["compradora_id"] == params[1]:
                    self.fila = {"pedido_id": pe["id"], "pedido_estado": pe["estado"], "pago_id": pa["id"],
                                 "pago_estado": pa["estado"], "stripe_payment_intent_id": pa["stripe_payment_intent_id"]}
        # ---- webhook
        elif sql == norm(compras.SQL_PAGO_POR_INTENTO):
            for pa in t["pagos"].values():
                if pa["stripe_payment_intent_id"] == params[0]:
                    self.fila = {k: pa[k] for k in ("id", "pedido_id", "estado", "total_centavos")}
        elif sql == norm(compras.SQL_PAGO_PAGADO):
            t["pagos"][params[1]].update(estado="pagado", stripe_charge_id=params[0])
        elif sql == norm(compras.SQL_PEDIDO_ENTREGADO):
            if t["pedidos"][params[0]]["estado"] in ("pendiente", "fallido", "cancelado"):
                t["pedidos"][params[0]]["estado"] = "entregado"
        elif sql == norm(compras.SQL_PAGO_FALLIDO):
            self._si(t["pagos"][params[0]], "pendiente", "fallido")
        elif sql == norm(compras.SQL_PEDIDO_FALLIDO):
            self._si(t["pedidos"][params[0]], "pendiente", "fallido")
        elif sql == norm(compras.SQL_PAGO_VENCIDO):
            self._si(t["pagos"][params[0]], "pendiente", "vencido")
        elif sql == norm(compras.SQL_PEDIDO_CANCELADO):
            self._si(t["pedidos"][params[0]], "pendiente", "cancelado")
        else:
            raise AssertionError(f"consulta no prevista: {sql}")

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
        self.cancelados = []
        self.falla = False
        self.payment_intents = self

    def create(self, params, options=None):
        if self.falla:
            raise RuntimeError("Stripe caído: sk_test_secreto")
        clave = (options or {}).get("idempotency_key")
        if clave in self.por_clave:
            return ObjetoStripe(self.por_clave[clave])
        intento = {"id": f"pi_test_{len(self.creados) + 1}", "client_secret": f"pi_test_{len(self.creados) + 1}_secret_xyz"}
        self.creados.append((params, options))
        self.por_clave[clave] = intento
        return ObjetoStripe(intento)

    def retrieve(self, id_):
        if self.falla:
            raise RuntimeError("Stripe caído")
        return ObjetoStripe({"id": id_, "client_secret": f"{id_}_secret_xyz"})

    def cancel(self, id_):
        if self.falla:
            raise RuntimeError("no se pudo cancelar")
        self.cancelados.append(id_)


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


def comprar(mundo, clave=CLAVE, publicacion=PUBLICACION, encabezados=True):
    cabeza = {"Idempotency-Key": clave} if encabezados else {}
    return mundo.cliente.post("/pagos/compras", json={"publicacion_id": publicacion, "metodo": "tarjeta"}, headers=cabeza)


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
    assert r.json() == {"pedido_id": pedido_id, "estado": "pendiente", "pago_estado": "pendiente",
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


def test_un_metodo_que_todavia_no_existe_se_rechaza(mundo):
    r = mundo.cliente.post("/pagos/compras", json={"publicacion_id": PUBLICACION, "metodo": "oxxo"},
                           headers={"Idempotency-Key": CLAVE})
    assert r.status_code == 422 and mundo.stripe.creados == []


def test_una_publicacion_con_id_invalido_da_422(mundo):
    assert comprar(mundo, publicacion="no-es-uuid").status_code == 422


# ---------------------------------------------------------------- el comprador no recibe datos de más

def test_la_respuesta_no_trae_datos_de_la_vendedora(mundo):
    cuerpo = comprar(mundo).json()
    assert set(cuerpo) == {"pedido_id", "pago_id", "payment_intent_id", "moneda", "precio_centavos",
                           "comision_centavos", "total_centavos", "client_secret"}


# ---------------------------------------------------------------- conexión con el webhook

def test_los_manejadores_estan_conectados_al_webhook():
    m = webhook_stripe.MANEJADORES
    assert m["payment_intent.succeeded"] is compras.pago_confirmado
    assert m["payment_intent.payment_failed"] is compras.pago_fallido
    assert m["payment_intent.canceled"] is compras.pago_cancelado
