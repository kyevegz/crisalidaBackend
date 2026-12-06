"""Configuración de Stripe (issue 13.2).

No llama a Stripe real: el módulo `stripe` se reemplaza por uno falso y la sesión de la usuaria se simula.
Las claves de prueba se arman con «+» para que ningún escáner de secretos las confunda con claves de verdad.
"""
import logging
import sys
import types
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import pagos
from dependencias import usuaria_modo_normal

SECRETA = "sk_" + "test_" + "a" * 24
PUBLICABLE = "pk_" + "test_" + "b" * 24
WEBHOOK = "whsec_" + "c" * 24
SECRETA_REAL = "sk_" + "live_" + "d" * 24


@pytest.fixture(autouse=True)
def entorno_limpio(monkeypatch):
    """Cada prueba empieza sin ninguna variable de pagos."""
    for nombre in ("PAGOS_MODO", "COMISION_PORCENTAJE", *pagos.VARIABLES):
        monkeypatch.delenv(nombre, raising=False)


@pytest.fixture
def configurado(monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", SECRETA)
    monkeypatch.setenv("STRIPE_PUBLISHABLE_KEY", PUBLICABLE)
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", WEBHOOK)


@pytest.fixture
def cliente():
    app = FastAPI()
    app.include_router(pagos.router)

    @app.get("/ping")
    def ping():
        return {"ok": True}

    app.dependency_overrides[usuaria_modo_normal] = lambda: {"sub": "u1", "modo": "normal", "rol": "compradora"}
    return TestClient(app)


# --- validación de la configuración ---

def test_configuracion_valida(configurado):
    cfg = pagos.leer_configuracion()
    assert cfg.modo == "prueba"
    assert cfg.clave_secreta == SECRETA


def test_modo_por_defecto_es_prueba(configurado):
    assert pagos.leer_configuracion().modo == "prueba"


@pytest.mark.parametrize("modo", ["real", "produccion", "live", ""])
def test_otro_modo_apaga_los_pagos(configurado, monkeypatch, modo):
    monkeypatch.setenv("PAGOS_MODO", modo)
    with pytest.raises(pagos.PagosNoDisponibles) as e:
        pagos.leer_configuracion()
    assert "prueba" in e.value.motivo


def test_clave_secreta_que_no_es_de_prueba_no_se_acepta(configurado, monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", SECRETA_REAL)
    with pytest.raises(pagos.PagosNoDisponibles) as e:
        pagos.leer_configuracion()
    assert "sk_test_" in e.value.motivo          # explica por qué
    assert SECRETA_REAL not in e.value.motivo    # sin mostrar la clave


def test_clave_publicable_debe_ser_de_prueba(configurado, monkeypatch):
    monkeypatch.setenv("STRIPE_PUBLISHABLE_KEY", "pk_" + "live_" + "e" * 24)
    with pytest.raises(pagos.PagosNoDisponibles) as e:
        pagos.leer_configuracion()
    assert "pk_test_" in e.value.motivo


def test_secreto_de_webhook_debe_empezar_con_whsec(configurado, monkeypatch):
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "otra-cosa")
    with pytest.raises(pagos.PagosNoDisponibles) as e:
        pagos.leer_configuracion()
    assert "whsec_" in e.value.motivo
    assert "otra-cosa" not in e.value.motivo


@pytest.mark.parametrize("falta", pagos.VARIABLES)
def test_si_falta_una_clave_dice_cual(configurado, monkeypatch, falta):
    monkeypatch.delenv(falta)
    with pytest.raises(pagos.PagosNoDisponibles) as e:
        pagos.leer_configuracion()
    assert falta in e.value.motivo


def test_clave_con_espacios_se_limpia(configurado, monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", f"  {SECRETA}\n")
    assert pagos.leer_configuracion().clave_secreta == SECRETA


def test_la_configuracion_no_muestra_las_claves_al_imprimirla(configurado):
    texto = repr(pagos.leer_configuracion())
    for secreto in (SECRETA, PUBLICABLE, WEBHOOK):
        assert secreto not in texto


# --- comisión (issue 13.4) ---

def test_comision_por_defecto_es_8():
    assert pagos.comision_porcentaje() == Decimal("8")


def test_comision_vacia_usa_el_valor_por_defecto(monkeypatch):
    monkeypatch.setenv("COMISION_PORCENTAJE", "  ")
    assert pagos.comision_porcentaje() == Decimal("8")


@pytest.mark.parametrize("texto, esperado", [("10", "10"), ("7.5", "7.5"), ("0", "0"), ("100", "100"), (" 6.25 ", "6.25")])
def test_comision_se_lee_de_la_configuracion(monkeypatch, texto, esperado):
    monkeypatch.setenv("COMISION_PORCENTAJE", texto)
    assert pagos.comision_porcentaje() == Decimal(esperado)


@pytest.mark.parametrize("texto", ["abc", "-1", "100.01", "101", "8.123", "nan", "inf", "8%"])
def test_comision_invalida_no_se_acepta(monkeypatch, texto):
    monkeypatch.setenv("COMISION_PORCENTAJE", texto)
    with pytest.raises(pagos.PagosNoDisponibles) as e:
        pagos.comision_porcentaje()
    assert "COMISION_PORCENTAJE" in e.value.motivo


def test_la_configuracion_incluye_la_comision(configurado, monkeypatch):
    assert pagos.leer_configuracion().comision_porcentaje == Decimal("8")
    monkeypatch.setenv("COMISION_PORCENTAJE", "5")
    assert pagos.leer_configuracion().comision_porcentaje == Decimal("5")


def test_comision_invalida_apaga_los_pagos(configurado, monkeypatch, cliente):
    monkeypatch.setenv("COMISION_PORCENTAJE", "abc")
    assert cliente.get("/pagos/config").status_code == 503


# --- cliente de Stripe (falso) ---

def test_cliente_stripe_usa_la_clave_secreta_sin_llamar_a_stripe(configurado, monkeypatch):
    creados = []

    class ClienteFalso:
        def __init__(self, clave):
            creados.append(clave)

    monkeypatch.setitem(sys.modules, "stripe", types.SimpleNamespace(StripeClient=ClienteFalso))
    cliente = pagos.cliente_stripe()
    assert isinstance(cliente, ClienteFalso)
    assert creados == [SECRETA]


def test_cliente_stripe_sin_configuracion_no_se_crea(monkeypatch):
    monkeypatch.setitem(sys.modules, "stripe", types.SimpleNamespace(StripeClient=lambda clave: None))
    with pytest.raises(pagos.PagosNoDisponibles):
        pagos.cliente_stripe()


def test_cliente_stripe_sin_la_libreria_avisa(configurado, monkeypatch):
    monkeypatch.setitem(sys.modules, "stripe", None)  # import stripe -> ImportError
    with pytest.raises(pagos.PagosNoDisponibles) as e:
        pagos.cliente_stripe()
    assert "stripe" in e.value.motivo


# --- endpoint ---

def test_config_entrega_solo_modo_y_clave_publicable(configurado, cliente):
    r = cliente.get("/pagos/config")
    assert r.status_code == 200
    assert r.json() == {"modo": "prueba", "clave_publicable": PUBLICABLE}
    assert SECRETA not in r.text and WEBHOOK not in r.text


def test_config_sin_sesion_pide_iniciar_sesion(configurado):
    app = FastAPI()
    app.include_router(pagos.router)
    assert TestClient(app).get("/pagos/config").status_code == 401


def test_sin_claves_responde_503_claro_y_el_resto_sigue(cliente):
    r = cliente.get("/pagos/config")
    assert r.status_code == 503
    assert r.json()["detail"] == pagos.MENSAJE_NO_DISPONIBLE
    assert cliente.get("/ping").status_code == 200


def test_clave_no_de_prueba_responde_503_sin_revelarla(configurado, monkeypatch, cliente, caplog):
    monkeypatch.setenv("STRIPE_SECRET_KEY", SECRETA_REAL)
    with caplog.at_level(logging.DEBUG):
        r = cliente.get("/pagos/config")
    assert r.status_code == 503
    assert SECRETA_REAL not in r.text
    assert SECRETA_REAL not in caplog.text
    assert "STRIPE_SECRET_KEY" in caplog.text    # el log dice qué variable está mal


# --- arranque ---

def test_al_arrancar_se_avisa_en_el_log_sin_claves(configurado, caplog):
    with caplog.at_level(logging.DEBUG):
        pagos.verificar_al_arrancar()
    assert "listos" in caplog.text
    for secreto in (SECRETA, PUBLICABLE, WEBHOOK):
        assert secreto not in caplog.text


def test_al_arrancar_sin_claves_no_detiene_el_servidor(caplog):
    with caplog.at_level(logging.DEBUG):
        pagos.verificar_al_arrancar()   # no debe lanzar nada
    assert "apagados" in caplog.text