"""GET /pagos/desglose/{publicacion_id} (issue 13.6). La base de datos es falsa y Stripe no se usa."""
from contextlib import contextmanager
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import pagos
from dependencias import usuaria_modo_normal

SECRETA = "sk_" + "test_" + "a" * 24
PUBLICABLE = "pk_" + "test_" + "b" * 24
WEBHOOK = "whsec_" + "c" * 24
ID = "11111111-1111-1111-1111-111111111111"


class CursorFalso:
    def __init__(self, fila):
        self.fila = fila
        self.consultas = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        self.consultas.append((sql, params))

    def fetchone(self):
        return self.fila


class ConexionFalsa:
    def __init__(self, cursor):
        self._cursor = cursor

    def cursor(self):
        return self._cursor


@pytest.fixture(autouse=True)
def entorno_limpio(monkeypatch):
    for nombre in ("PAGOS_MODO", "COMISION_PORCENTAJE", *pagos.VARIABLES):
        monkeypatch.delenv(nombre, raising=False)


@pytest.fixture
def configurado(monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", SECRETA)
    monkeypatch.setenv("STRIPE_PUBLISHABLE_KEY", PUBLICABLE)
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", WEBHOOK)


@pytest.fixture
def servidor(monkeypatch):
    """Cliente de pruebas con una usuaria con sesión; `preparar(fila)` fija lo que responde la base."""
    app = FastAPI()
    app.include_router(pagos.router)
    app.dependency_overrides[usuaria_modo_normal] = lambda: {"id": "u-1", "modo": "normal", "rol": "compradora"}
    estado = type("S", (), {"cliente": TestClient(app), "cursor": None, "app": app})

    def preparar(fila):
        estado.cursor = CursorFalso(fila)

        @contextmanager
        def falsa():
            yield ConexionFalsa(estado.cursor)

        monkeypatch.setattr(pagos, "obtener_conexion", falsa)

    estado.preparar = preparar
    return estado


def test_precio_de_250_pesos_se_devuelve_desglosado(configurado, servidor):
    servidor.preparar({"precio": Decimal("250.00")})
    r = servidor.cliente.get(f"/pagos/desglose/{ID}")
    assert r.status_code == 200
    assert r.json() == {
        "publicacion_id": ID,
        "moneda": "MXN",
        "precio_centavos": 25_000,
        "comision_centavos": 2_000,
        "comision_porcentaje": 8.0,
        "total_centavos": 27_000,
        "metodos": ["tarjeta", "oxxo", "transferencia"],
    }


def test_la_consulta_usa_el_id_de_la_publicacion_y_el_de_la_usuaria(configurado, servidor):
    servidor.preparar({"precio": Decimal("250.00")})
    servidor.cliente.get(f"/pagos/desglose/{ID}")
    sql, params = servidor.cursor.consultas[0]
    assert params == (ID, "u-1", "u-1")
    assert "'activo'" in sql and "bloqueos" in sql      # solo lo que se ve en el catálogo


def test_sin_oxxo_cuando_el_total_pasa_de_10_mil_pesos(configurado, servidor):
    servidor.preparar({"precio": Decimal("9259.27")})   # + 8 % = $10,000.01
    r = servidor.cliente.get(f"/pagos/desglose/{ID}").json()
    assert r["total_centavos"] == 1_000_001
    assert r["metodos"] == ["tarjeta", "transferencia"]


def test_sin_ningun_metodo_cuando_el_total_es_menor_a_10_pesos(configurado, servidor):
    servidor.preparar({"precio": Decimal("9.25")})      # + 8 % = $9.99
    r = servidor.cliente.get(f"/pagos/desglose/{ID}").json()
    assert r["total_centavos"] == 999
    assert r["metodos"] == []


def test_la_comision_sale_de_la_configuracion(configurado, servidor, monkeypatch):
    monkeypatch.setenv("COMISION_PORCENTAJE", "10")
    servidor.preparar({"precio": Decimal("250.00")})
    r = servidor.cliente.get(f"/pagos/desglose/{ID}").json()
    assert (r["comision_centavos"], r["total_centavos"], r["comision_porcentaje"]) == (2_500, 27_500, 10.0)


def test_publicacion_que_no_existe_o_no_se_ve_responde_404(configurado, servidor):
    servidor.preparar(None)
    assert servidor.cliente.get(f"/pagos/desglose/{ID}").status_code == 404


def test_con_los_pagos_apagados_responde_503(servidor):
    servidor.preparar({"precio": Decimal("250.00")})
    r = servidor.cliente.get(f"/pagos/desglose/{ID}")
    assert r.status_code == 503
    assert servidor.cursor.consultas == []              # ni se consultó la base


def test_sin_sesion_responde_401(configurado, servidor):
    servidor.app.dependency_overrides.clear()
    assert servidor.cliente.get(f"/pagos/desglose/{ID}").status_code == 401