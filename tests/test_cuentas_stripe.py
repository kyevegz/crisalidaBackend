"""Cuentas de vendedoras en Stripe Connect (issue 13.5a).

No llama a Stripe ni usa la base real: Stripe y la base de datos son falsos (en memoria). Cubre los tres estados
(sin cuenta / pendiente / verificada), el webhook `account.updated`, que no se manden datos personales a Stripe y
que una vendedora sin cuenta verificada pueda publicar pero no recibir transferencias.
"""
import inspect
import logging
from contextlib import contextmanager
from datetime import datetime, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import cuentas_stripe
import dependencias
import pagos

SECRETA = "sk_" + "test_" + "a" * 24
PUBLICABLE = "pk_" + "test_" + "b" * 24
WEBHOOK = "whsec_" + "c" * 24
BASE_URL = "https://crisalida.example.com"
UID = "11111111-1111-1111-1111-111111111111"


# ---------------------------------------------------------------- base de datos falsa (una sola tabla)

class BaseFalsa:
    def __init__(self):
        self.filas = {}          # usuaria_id -> {"stripe_account_id", "estado", "evento_en"}
        self.usuarias = {UID: {"correo": "vende@example.com", "correo_verificado": True}}
        self.confirmaciones = 0

    @contextmanager
    def conexion(self):
        yield ConexionFalsa(self)


class ConexionFalsa:
    def __init__(self, base):
        self.base = base

    def cursor(self):
        return CursorFalso(self.base)

    def commit(self):
        self.base.confirmaciones += 1

    def rollback(self):
        pass


class CursorFalso:
    def __init__(self, base):
        self.base = base
        self.fila = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def fetchone(self):
        return self.fila

    def execute(self, sql, params=None):
        sql = " ".join(sql.split())
        filas = self.base.filas
        if sql.startswith("SELECT correo, correo_verificado FROM usuarias"):
            self.fila = self.base.usuarias.get(params[0])
        elif sql.startswith("SELECT stripe_account_id, estado FROM cuentas_stripe"):
            f = filas.get(params[0])
            self.fila = {"stripe_account_id": f["stripe_account_id"], "estado": f["estado"]} if f else None
        elif sql.startswith("SELECT stripe_account_id FROM cuentas_stripe WHERE usuaria_id = %s AND estado"):
            f = filas.get(params[0])
            self.fila = {"stripe_account_id": f["stripe_account_id"]} if f and f["estado"] == params[1] else None
        elif sql.startswith("INSERT INTO cuentas_stripe"):
            uid, acct = params
            filas.setdefault(uid, {"stripe_account_id": acct, "estado": "sin_verificar", "evento_en": None})
        elif sql.startswith("UPDATE cuentas_stripe SET estado = %s, evento_en"):
            estado, cuando, acct, tope = params
            for f in filas.values():
                if f["stripe_account_id"] == acct and (f["evento_en"] is None or f["evento_en"] <= tope):
                    f["estado"], f["evento_en"] = estado, cuando
        elif sql.startswith("UPDATE cuentas_stripe SET estado = %s, actualizado_en"):
            filas[params[1]]["estado"] = params[0]
        else:
            raise AssertionError(f"consulta no prevista: {sql}")


def cuenta_v2(estado, acct="acct_prueba1"):
    """Una cuenta de la API v2 de Stripe con el estado de su capacidad de recibir transferencias."""
    return {"id": acct, "object": "v2.core.account",
            "configuration": {"recipient": {"capabilities": {"stripe_balance": {"stripe_transfers": {"status": estado}}}}}}


# ---------------------------------------------------------------- Stripe falso

class ObjetoStripe:
    """Como los objetos del SDK de Stripe: se leen con [..] y to_dict(), pero NO tienen .get ni son diccionarios."""

    def __init__(self, datos):
        self._datos = datos

    def __getitem__(self, clave):
        return self._datos[clave]

    def to_dict(self):
        return self._datos


class StripeFalso:
    """Imita `cliente.v2.core.accounts` y `cliente.v2.core.account_links` (API v2 de Stripe)."""

    def __init__(self):
        self.creadas = []          # (params, options)
        self.enlaces = []          # params
        self.cuenta = cuenta_v2("restricted")
        self.falla = False
        self.v2 = type("V2", (), {"core": self})()

    @property
    def accounts(self):
        return type("A", (), {"create": self._crear, "retrieve": self._leer})

    @property
    def account_links(self):
        return type("L", (), {"create": self._enlace})

    def _crear(self, params, options=None):
        if self.falla:
            raise RuntimeError("Stripe caído: sk_test_secreto")
        self.creadas.append((params, options))
        return ObjetoStripe({"id": self.cuenta["id"]})

    def _leer(self, id_, params=None):
        if self.falla:
            raise RuntimeError("Stripe caído")
        return ObjetoStripe(self.cuenta)

    def _enlace(self, params):
        if self.falla:
            raise RuntimeError("Stripe caído")
        self.enlaces.append(params)
        return ObjetoStripe({"url": f"https://accounts.stripe.com/r/acct_prueba1#alu_{len(self.enlaces)}",
                             "expires_at": "2026-12-06T22:00:00.000Z"})


@pytest.fixture(autouse=True)
def entorno(monkeypatch):
    for nombre in ("PAGOS_MODO", "COMISION_PORCENTAJE", "PAGOS_URL_BASE", *pagos.VARIABLES):
        monkeypatch.delenv(nombre, raising=False)
    monkeypatch.setenv("STRIPE_SECRET_KEY", SECRETA)
    monkeypatch.setenv("STRIPE_PUBLISHABLE_KEY", PUBLICABLE)
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", WEBHOOK)
    monkeypatch.setenv("PAGOS_URL_BASE", BASE_URL)


@pytest.fixture
def mundo(monkeypatch):
    base, stripe = BaseFalsa(), StripeFalso()
    monkeypatch.setattr(cuentas_stripe, "obtener_conexion", base.conexion)
    monkeypatch.setattr(cuentas_stripe, "cliente_stripe", lambda: stripe)
    app = FastAPI()
    app.include_router(cuentas_stripe.router)
    sesion = {"id": UID, "modo": "normal", "rol": "vendedora"}
    app.dependency_overrides[dependencias.usuaria_actual] = lambda: sesion
    return type("M", (), {"cliente": TestClient(app), "base": base, "stripe": stripe, "sesion": sesion})


def evento_de_cuenta(acct="acct_prueba1", transfers="inactive", enviados=False, creado=1_800_000_000):
    return {"id": "evt_1", "type": "account.updated", "created": creado, "livemode": False,
            "data": {"object": {"id": acct, "object": "account", "details_submitted": enviados,
                                "capabilities": {"transfers": transfers}}}}


def evento_v2(estado, acct="acct_prueba1", creado=1_800_000_000):
    """El aviso trae la cuenta con la forma de la API v2."""
    return {"id": "evt_2", "type": "account.updated", "created": creado, "livemode": False,
            "data": {"object": cuenta_v2(estado, acct)}}


def aplicar(base, evento):
    cur = CursorFalso(base)
    cuentas_stripe.manejar_account_updated(cur, evento)


# ---------------------------------------------------------------- estado_de_cuenta (lógica pura)

@pytest.mark.parametrize("cuenta,esperado", [
    ({}, "sin_verificar"),
    (None, "sin_verificar"),
    ({"details_submitted": False, "capabilities": {"transfers": "inactive"}}, "sin_verificar"),
    ({"details_submitted": True, "capabilities": {"transfers": "inactive"}}, "pendiente"),
    ({"details_submitted": False, "capabilities": {"transfers": "pending"}}, "pendiente"),
    ({"details_submitted": True, "capabilities": {"transfers": "pending"}}, "pendiente"),
    ({"details_submitted": True, "capabilities": {"transfers": "active"}}, "verificada"),
    ({"capabilities": {"transfers": "active"}}, "verificada"),
    (cuenta_v2("active"), "verificada"),
    (cuenta_v2("pending"), "pendiente"),
    (cuenta_v2("restricted"), "sin_verificar"),
    (cuenta_v2("rejected"), "sin_verificar"),
    (cuenta_v2("algo_nuevo"), "sin_verificar"),
])
def test_estado_de_cuenta(cuenta, esperado):
    assert cuentas_stripe.estado_de_cuenta(cuenta) == esperado


# ---------------------------------------------------------------- sin cuenta

def test_sin_cuenta_el_estado_es_sin_verificar(mundo):
    r = mundo.cliente.get("/pagos/cuenta")
    assert r.status_code == 200
    assert r.json() == {"tiene_cuenta": False, "estado": "sin_verificar", "puede_recibir_dinero": False}
    assert mundo.stripe.creadas == []


def test_el_enlace_crea_la_cuenta_y_da_el_enlace_de_stripe(mundo):
    r = mundo.cliente.post("/pagos/cuenta/enlace")
    assert r.status_code == 200
    cuerpo = r.json()
    assert cuerpo["enlace"].startswith("https://accounts.stripe.com/")
    assert isinstance(cuerpo["expira_en"], str)
    assert cuerpo["estado"] == "sin_verificar" and cuerpo["tiene_cuenta"] is True
    assert mundo.base.filas[UID]["stripe_account_id"] == "acct_prueba1"
    enlace = mundo.stripe.enlaces[0]
    assert enlace["account"] == "acct_prueba1"
    assert enlace["use_case"]["type"] == "account_onboarding"
    assert enlace["use_case"]["account_onboarding"] == {
        "return_url": BASE_URL + "/pagos/cuenta/regreso", "refresh_url": BASE_URL + "/pagos/cuenta/expirado"}


def test_a_stripe_solo_se_manda_lo_minimo(mundo):
    mundo.cliente.post("/pagos/cuenta/enlace")
    params, opciones = mundo.stripe.creadas[0]
    assert set(params) == {"contact_email", "identity", "dashboard", "defaults", "configuration", "include", "metadata"}
    assert params["contact_email"] == "vende@example.com"
    assert params["identity"] == {"country": "MX"}                      # solo el país: nada de nombre ni documentos
    assert params["dashboard"] == "express"
    assert params["defaults"]["responsibilities"] == {"fees_collector": "application", "losses_collector": "application"}
    assert params["configuration"]["recipient"]["capabilities"]["stripe_balance"]["stripe_transfers"] == {"requested": True}
    assert params["metadata"] == {"usuaria_id": UID}
    assert opciones == {"idempotency_key": f"crisalida-cuenta-{UID}"}
    for prohibido in ("contact_phone", "display_name", "business_profile", "individual", "company"):
        assert prohibido not in params


@pytest.mark.parametrize("usuaria", [None, {"correo": None, "correo_verificado": False},
                                     {"correo": "vende@example.com", "correo_verificado": False}])
def test_sin_correo_verificado_no_se_crea_la_cuenta(mundo, usuaria):
    if usuaria is None:
        del mundo.base.usuarias[UID]
    else:
        mundo.base.usuarias[UID] = usuaria
    r = mundo.cliente.post("/pagos/cuenta/enlace")
    assert r.status_code == 409 and "correo" in r.json()["detail"]
    assert mundo.stripe.creadas == [] and UID not in mundo.base.filas


def test_la_base_solo_guarda_el_id_y_el_estado(mundo):
    mundo.cliente.post("/pagos/cuenta/enlace")
    assert set(mundo.base.filas[UID]) == {"stripe_account_id", "estado", "evento_en"}


# ---------------------------------------------------------------- pendiente

def test_pendiente_el_webhook_actualiza_y_el_enlace_no_crea_otra_cuenta(mundo):
    mundo.cliente.post("/pagos/cuenta/enlace")
    aplicar(mundo.base, evento_de_cuenta(enviados=True, transfers="pending"))
    assert mundo.base.filas[UID]["estado"] == "pendiente"

    r = mundo.cliente.post("/pagos/cuenta/enlace")
    assert r.status_code == 200 and r.json()["estado"] == "pendiente"
    assert len(mundo.stripe.creadas) == 1                         # la cuenta es la misma
    assert len(mundo.stripe.enlaces) == 2                         # pero el enlace es nuevo
    assert mundo.stripe.enlaces[0] == mundo.stripe.enlaces[1]       # se pide con los mismos datos...
    assert r.json()["enlace"].endswith("alu_2")                     # ...pero Stripe da un enlace NUEVO (el primero era alu_1)
    assert r.json()["puede_recibir_dinero"] is False


def test_get_consulta_a_stripe_si_no_esta_verificada(mundo):
    mundo.cliente.post("/pagos/cuenta/enlace")
    mundo.stripe.cuenta = cuenta_v2("pending")
    r = mundo.cliente.get("/pagos/cuenta")
    assert r.json()["estado"] == "pendiente"
    assert mundo.base.filas[UID]["estado"] == "pendiente"


def test_get_si_stripe_falla_responde_con_lo_guardado(mundo):
    mundo.cliente.post("/pagos/cuenta/enlace")
    mundo.stripe.falla = True
    r = mundo.cliente.get("/pagos/cuenta")
    assert r.status_code == 200 and r.json()["estado"] == "sin_verificar"


# ---------------------------------------------------------------- verificada

def test_verificada_puede_recibir_y_ya_no_necesita_enlace(mundo):
    mundo.cliente.post("/pagos/cuenta/enlace")
    aplicar(mundo.base, evento_de_cuenta(enviados=True, transfers="active"))
    r = mundo.cliente.get("/pagos/cuenta")
    assert r.json() == {"tiene_cuenta": True, "estado": "verificada", "puede_recibir_dinero": True}
    enlaces_antes = len(mundo.stripe.enlaces)
    r = mundo.cliente.post("/pagos/cuenta/enlace")
    assert r.status_code == 200 and r.json()["enlace"] is None
    assert len(mundo.stripe.enlaces) == enlaces_antes


def test_cuenta_verificada_da_el_id_solo_si_esta_verificada(mundo):
    cur = CursorFalso(mundo.base)
    assert cuentas_stripe.cuenta_verificada(cur, UID) is None             # sin cuenta
    mundo.cliente.post("/pagos/cuenta/enlace")
    assert cuentas_stripe.cuenta_verificada(cur, UID) is None             # sin verificar
    aplicar(mundo.base, evento_de_cuenta(enviados=True, transfers="pending"))
    assert cuentas_stripe.cuenta_verificada(cur, UID) is None             # pendiente
    aplicar(mundo.base, evento_de_cuenta(enviados=True, transfers="active", creado=1_800_000_100))
    assert cuentas_stripe.cuenta_verificada(cur, UID) == "acct_prueba1"   # verificada


def test_una_vendedora_sin_verificar_puede_publicar():
    """Publicar no depende de la cuenta de Stripe: solo se exige para transferir dinero."""
    import publicaciones
    assert "cuentas_stripe" not in inspect.getsource(publicaciones)
    assert "cuenta_verificada" not in inspect.getsource(publicaciones)


# ---------------------------------------------------------------- webhook

def test_un_aviso_viejo_no_pisa_a_uno_nuevo(mundo):
    mundo.cliente.post("/pagos/cuenta/enlace")
    aplicar(mundo.base, evento_de_cuenta(enviados=True, transfers="active", creado=1_800_000_200))
    aplicar(mundo.base, evento_de_cuenta(enviados=True, transfers="pending", creado=1_800_000_100))   # llegó tarde
    assert mundo.base.filas[UID]["estado"] == "verificada"
    assert mundo.base.filas[UID]["evento_en"] == datetime.fromtimestamp(1_800_000_200, tz=timezone.utc)


def test_el_aviso_con_forma_v2_tambien_actualiza(mundo):
    mundo.cliente.post("/pagos/cuenta/enlace")
    aplicar(mundo.base, evento_v2("active"))
    assert mundo.base.filas[UID]["estado"] == "verificada"


def test_aviso_de_una_cuenta_que_no_es_de_ninguna_vendedora_se_ignora(mundo):
    mundo.cliente.post("/pagos/cuenta/enlace")
    aplicar(mundo.base, evento_de_cuenta(acct="acct_de_la_plataforma", enviados=True, transfers="active"))
    assert mundo.base.filas[UID]["estado"] == "sin_verificar"


@pytest.mark.parametrize("evento", [{}, {"data": {}}, {"data": {"object": {}}}, {"data": {"object": {"id": 5}}}])
def test_aviso_mal_formado_no_truena(mundo, evento):
    aplicar(mundo.base, {"id": "evt_x", "type": "account.updated", **evento})


def test_el_manejador_esta_conectado_al_webhook():
    import webhook_stripe
    assert webhook_stripe.MANEJADORES["account.updated"] is cuentas_stripe.manejar_account_updated


# ---------------------------------------------------------------- permisos y fallas

def test_una_compradora_no_puede_usarlo(mundo):
    mundo.sesion["rol"] = "compradora"
    assert mundo.cliente.get("/pagos/cuenta").status_code == 403
    assert mundo.cliente.post("/pagos/cuenta/enlace").status_code == 403
    assert mundo.stripe.creadas == []


def test_en_modo_camuflaje_no_funciona(mundo):
    mundo.sesion["modo"] = "camuflaje"
    assert mundo.cliente.post("/pagos/cuenta/enlace").status_code == 403


def test_con_pagos_apagados_responde_503(mundo, monkeypatch):
    monkeypatch.delenv("STRIPE_SECRET_KEY")
    assert mundo.cliente.get("/pagos/cuenta").status_code == 503
    assert mundo.cliente.post("/pagos/cuenta/enlace").status_code == 503


@pytest.mark.parametrize("valor", [None, "", "http://crisalida.example.com"])
def test_sin_url_https_no_se_crea_nada(mundo, monkeypatch, valor):
    if valor is None:
        monkeypatch.delenv("PAGOS_URL_BASE")
    else:
        monkeypatch.setenv("PAGOS_URL_BASE", valor)
    assert mundo.cliente.post("/pagos/cuenta/enlace").status_code == 503
    assert mundo.stripe.creadas == []


def test_si_stripe_falla_responde_502_sin_filtrar_nada(mundo, caplog):
    mundo.stripe.falla = True
    with caplog.at_level(logging.DEBUG):
        r = mundo.cliente.post("/pagos/cuenta/enlace")
    assert r.status_code == 502
    assert "sk_test" not in r.text and "caído" not in r.text
    assert UID not in mundo.base.filas


def test_si_falla_el_enlace_la_cuenta_ya_queda_guardada_y_se_reutiliza(mundo):
    original = mundo.stripe._enlace
    llamadas = []

    def falla_una_vez(params):
        llamadas.append(params)
        if len(llamadas) == 1:
            raise RuntimeError("Stripe caído")
        return original(params)

    mundo.stripe._enlace = falla_una_vez
    assert mundo.cliente.post("/pagos/cuenta/enlace").status_code == 502
    assert mundo.base.filas[UID]["stripe_account_id"] == "acct_prueba1"
    assert mundo.cliente.post("/pagos/cuenta/enlace").status_code == 200
    assert len(mundo.stripe.creadas) == 1


def test_las_paginas_de_regreso_son_publicas_y_no_llevan_datos(mundo):
    mundo.cliente.app.dependency_overrides.clear()                       # sin sesión
    for ruta in ("/pagos/cuenta/regreso", "/pagos/cuenta/expirado"):
        r = mundo.cliente.get(ruta)
        assert r.status_code == 200 and "text/html" in r.headers["content-type"]
        assert "acct_" not in r.text