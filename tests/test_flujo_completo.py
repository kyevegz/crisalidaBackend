"""El recorrido completo del dinero (issue 13.14a): compra, pago, retención, transferencia y reembolso.

Cada prueba recorre varios módulos de punta a punta con UNA sola base falsa y UN solo Stripe falso, para comprobar que las piezas
(compras, el aviso de Stripe, la liberación a la vendedora y los reembolsos) funcionan juntas. Las piezas por separado ya tienen
sus propias pruebas (test_compras, test_liberacion, test_reembolsos, test_retos_pagados).

NO llama a Stripe real: una guardia (`sin_stripe_real`) hace fallar cualquier intento de crear el cliente verdadero, y el reloj es
simulado. Lo que SOLO puede comprobar una base real (consultas SQL, triggers) se describe en sql/README.md.
"""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import compras
import dependencias
import liberacion
import pagos
import reembolsos
from test_compras import (COMPRADORA, CLAVE, PUBLICABLE, PUBLICACION, SECRETA, VENDEDORA, WEBHOOK, BaseFalsa, ConexionFalsa,  # noqa: F401
                          CursorFalso, ObjetoStripe, StripeFalso, aviso, entorno, unico)
from test_liberacion import CUENTA, StripeLiberacion
from test_reembolsos import EQUIPO, LLAVE, TARIFA, StripeReembolsos

DIA = timedelta(days=1)
PAGO = datetime(2026, 11, 2, 15, 0, tzinfo=timezone.utc)      # cuando Stripe confirma el pago
PRECIO, COMISION, TOTAL = 25000, 2000, 27000                   # publicación de $250: comisión del 8 %


# ---------------------------------------------------------------- un solo Stripe falso con todo lo que se usa

class _Cargos:
    def __init__(self, stripe):
        self.stripe = stripe

    def retrieve(self, cargo, params=None):
        self.stripe.consultas_de_cargo.append(cargo)
        return ObjetoStripe({"id": cargo, "balance_transaction": ObjetoStripe({"fee": TARIFA, "available_on": 1_700_000_000})})


class _Transferencias:
    """Las transferencias que crea la liberación son las mismas que luego puede revertir un reembolso."""

    def __init__(self, stripe):
        self.stripe = stripe
        self.reversals = stripe.reembolsos.transfers.reversals

    def create(self, params, options=None):
        t = self.stripe.liberacion.create(params, options)
        datos = t.to_dict()
        self.stripe.reembolsos.transferencias.setdefault(datos["id"], {"id": datos["id"], "amount": datos["amount"], "amount_reversed": 0})
        return t

    def list(self, params):
        return self.stripe.liberacion.list(params)

    def retrieve(self, id_):
        return self.stripe.reembolsos.transfers.retrieve(id_)


class StripeCompleto:
    """Cobros, cargos, transferencias, reversas y reembolsos en un solo objeto, como el cliente de Stripe."""

    def __init__(self):
        self.cobros = StripeFalso()
        self.liberacion = StripeLiberacion()
        self.reembolsos = StripeReembolsos()
        self.consultas_de_cargo = []
        self.payment_intents = self.cobros
        self.customers = self.cobros.customers
        self.charges = _Cargos(self)
        self.transfers = _Transferencias(self)
        self.refunds = self.reembolsos.refunds

    @property
    def transferencias(self):
        return self.liberacion.creadas

    @property
    def reembolsados(self):
        return self.reembolsos.creados

    @property
    def reversas(self):
        return self.reembolsos.reversas


# ---------------------------------------------------------------- entorno

def _no_se_llama_al_stripe_real(*args, **kwargs):
    raise AssertionError("Una prueba intentó crear el cliente de Stripe REAL: debe usar el Stripe falso")


@pytest.fixture(autouse=True)
def sin_stripe_real(monkeypatch):
    """Si algo llegara a pedir el cliente verdadero de Stripe, la prueba falla en vez de salir a internet."""
    monkeypatch.setattr(pagos, "cliente_stripe", _no_se_llama_al_stripe_real)
    try:
        import stripe
    except ImportError:          # sin la librería tampoco hay forma de llamarla
        return
    monkeypatch.setattr(stripe, "StripeClient", _no_se_llama_al_stripe_real, raising=False)


@pytest.fixture
def mundo(monkeypatch):
    base, stripe = BaseFalsa(), StripeCompleto()
    reloj = {"t": PAGO - timedelta(minutes=5)}
    avisos = []
    monkeypatch.setenv("ADMIN_API_KEY", LLAVE)
    for modulo in (compras, reembolsos, liberacion):
        monkeypatch.setattr(modulo, "obtener_conexion", base.conexion)
    for modulo in (compras, reembolsos):
        monkeypatch.setattr(modulo, "cliente_stripe", lambda: stripe)
        monkeypatch.setattr(modulo, "_ahora", lambda: reloj["t"])
    for modulo in (reembolsos, liberacion):
        monkeypatch.setattr(modulo, "avisar_publicadora", lambda *a: avisos.append(a))
    base.estado["cuentas"][VENDEDORA] = {"stripe_account_id": CUENTA, "estado": "verificada"}
    app = FastAPI()
    for r in (compras.router, reembolsos.router, reembolsos.router_admin):
        app.include_router(r)
    sesion = {"id": COMPRADORA, "modo": "normal", "rol": "compradora"}
    app.dependency_overrides[dependencias.usuaria_actual] = lambda: sesion
    app.dependency_overrides[dependencias.usuaria_compradora] = lambda: sesion

    def en(cuando):
        reloj["t"] = cuando
    return type("M", (), {"c": TestClient(app), "base": base, "stripe": stripe, "avisos": avisos, "en": staticmethod(en)})


# ---------------------------------------------------------------- pasos del recorrido

def comprar(m, metodo="tarjeta", **extra):
    return m.c.post("/pagos/compras", json={"publicacion_id": PUBLICACION, "metodo": metodo, **extra}, headers={"Idempotency-Key": CLAVE})


def stripe_confirma_el_pago(m, intento="pi_test_1", cargo="ch_test_1"):
    """El aviso `payment_intent.succeeded` de Stripe, a la hora simulada del pago."""
    m.en(PAGO)
    conexion = ConexionFalsa(m.base)
    compras.pago_confirmado(CursorFalso(conexion), aviso("payment_intent.succeeded", intento, amount_received=TOTAL, currency="mxn",
                                                         latest_charge=cargo))
    conexion.commit()


def liberar(m, cuando):
    return liberacion.liberar_pagos(m.stripe, cuando)


def pedir_reembolso(m, pedido_id, motivo):
    return m.c.post(f"/pagos/compras/{pedido_id}/reembolso", json={"motivo": motivo})


def aprobar(m, reembolso_id, causa):
    return m.c.post(f"/admin/reembolsos/{reembolso_id}/aprobar", json={"causa": causa}, headers=EQUIPO)


# ================================================================ la guardia

def test_la_guardia_impide_usar_el_stripe_real():
    with pytest.raises(AssertionError, match="Stripe REAL"):
        pagos.cliente_stripe()


# ================================================================ compra → pago → retención → transferencia

def test_recorrido_feliz_con_tarjeta_hasta_transferir_a_la_vendedora(mundo):
    # 1. compra: se crea el pedido, el pago y el cobro por el TOTAL (precio + comisión)
    r = comprar(mundo)
    assert r.status_code == 200, r.text
    assert (r.json()["precio_centavos"], r.json()["comision_centavos"], r.json()["total_centavos"]) == (PRECIO, COMISION, TOTAL)
    assert unico(mundo.base.pedidos)["estado"] == "pendiente" and unico(mundo.base.pagos)["estado"] == "pendiente"
    assert mundo.stripe.transferencias == []                                    # todavía no se mueve dinero a nadie

    # 2. pago: solo el aviso de Stripe lo confirma
    stripe_confirma_el_pago(mundo)
    pedido, pago = unico(mundo.base.pedidos), unico(mundo.base.pagos)
    assert pedido["estado"] == "entregado" and pago["estado"] == "pagado"

    # 3. retención: una vendedora nueva espera 2 días desde la confirmación
    assert pago["retenido_hasta"] - pago["pagado_en"] == 2 * DIA
    antes = liberar(mundo, PAGO + DIA)
    assert antes["liberados"] == 0 and mundo.stripe.transferencias == []
    assert unico(mundo.base.pagos)["estado"] == "pagado"

    # 4. transferencia: pasado el plazo se le paga el PRECIO completo (no la comisión) a su cuenta
    despues = liberar(mundo, PAGO + 2 * DIA + timedelta(minutes=1))
    assert despues["liberados"] == 1
    (params, opciones), = mundo.stripe.transferencias
    assert params["amount"] == PRECIO and params["destination"] == CUENTA and params["source_transaction"] == "ch_test_1"
    assert params["transfer_group"] == f"pedido_{unico(mundo.base.pedidos)['id']}"
    assert unico(mundo.base.pagos)["estado"] == "liberado" and unico(mundo.base.pedidos)["estado"] == "completado"

    # 5. repetir la tarea no paga dos veces
    assert liberar(mundo, PAGO + 5 * DIA)["liberados"] == 0
    assert len(mundo.stripe.transferencias) == 1


def test_la_vendedora_con_historial_cobra_en_cuanto_el_pago_esta_disponible(mundo):
    from test_liberacion import con_historial
    con_historial(mundo.base, 3)
    comprar(mundo)
    stripe_confirma_el_pago(mundo)
    pago = next(p for p in mundo.base.pagos.values() if p["stripe_payment_intent_id"] == "pi_test_1")
    assert pago["retenido_hasta"] == pago["pagado_en"]                           # sin espera extra
    assert liberar(mundo, PAGO)["liberados"] == 1


def test_sin_cuenta_verificada_el_dinero_espera_y_sale_cuando_ya_la_tiene(mundo):
    mundo.base.estado["cuentas"][VENDEDORA]["estado"] = "pendiente"
    comprar(mundo)
    stripe_confirma_el_pago(mundo)
    plazo = PAGO + 3 * DIA
    resultado = liberar(mundo, plazo)
    assert resultado["en_espera_de_cuenta"] == 1 and mundo.stripe.transferencias == []
    mundo.base.estado["cuentas"][VENDEDORA]["estado"] = "verificada"
    assert liberar(mundo, plazo + DIA)["liberados"] == 1
    assert mundo.stripe.transferencias[0][0]["amount"] == PRECIO


def test_un_pago_rechazado_no_mueve_dinero_y_se_puede_reintentar(mundo):
    comprar(mundo)
    conexion = ConexionFalsa(mundo.base)
    compras.pago_fallido(CursorFalso(conexion), aviso("payment_intent.payment_failed", "pi_test_1"))
    conexion.commit()
    assert unico(mundo.base.pagos)["estado"] == "fallido" and unico(mundo.base.pedidos)["estado"] == "fallido"
    assert liberar(mundo, PAGO + 10 * DIA)["revisados"] == 0 and mundo.stripe.transferencias == []
    # reintento con otra clave: nuevo pedido y se paga
    r = mundo.c.post("/pagos/compras", json={"publicacion_id": PUBLICACION, "metodo": "tarjeta"},
                     headers={"Idempotency-Key": "55555555-5555-5555-5555-555555555555"})
    assert r.status_code == 200, r.text
    stripe_confirma_el_pago(mundo, intento="pi_test_2")
    assert liberar(mundo, PAGO + 3 * DIA)["liberados"] == 1


# ================================================================ reembolsos

def test_arrepentimiento_antes_de_transferir_devuelve_el_precio_y_crisalida_conserva_la_comision(mundo):
    comprar(mundo)
    stripe_confirma_el_pago(mundo)
    pedido_id = unico(mundo.base.pedidos)["id"]

    mundo.en(PAGO + DIA)
    r = pedir_reembolso(mundo, pedido_id, "arrepentimiento")
    assert r.status_code == 200, r.text
    reembolso_id = r.json()["reembolso_id"]

    # mientras se revisa, el dinero NO sale hacia la vendedora aunque ya pasó la retención
    assert liberar(mundo, PAGO + 3 * DIA)["revisados"] == 0 and mundo.stripe.transferencias == []

    a = aprobar(mundo, reembolso_id, "arrepentimiento")
    assert a.status_code == 200, a.text
    (params, _), = mundo.stripe.reembolsados
    assert params["amount"] == PRECIO and params["amount"] != TOTAL                # se devuelve el precio; la comisión se queda
    assert mundo.stripe.reversas == []                                               # no había nada transferido que revertir
    assert unico(mundo.base.pagos)["estado"] == "reembolsado" and unico(mundo.base.pedidos)["estado"] == "reembolsado"
    assert liberar(mundo, PAGO + 10 * DIA)["revisados"] == 0 and mundo.stripe.transferencias == []     # y ya nunca se transfiere


def test_falla_de_la_vendedora_despues_de_transferir_devuelve_todo_y_revierte_la_transferencia(mundo):
    comprar(mundo)
    stripe_confirma_el_pago(mundo)
    pedido_id = unico(mundo.base.pedidos)["id"]
    assert liberar(mundo, PAGO + 2 * DIA + timedelta(minutes=1))["liberados"] == 1

    mundo.en(PAGO + 4 * DIA)
    r = pedir_reembolso(mundo, pedido_id, "falta_de_entrega")
    assert r.status_code == 200, r.text
    a = aprobar(mundo, r.json()["reembolso_id"], "falla_vendedora")
    assert a.status_code == 200, a.text
    assert a.json()["reembolsado_centavos"] == TOTAL                                # a la compradora se le devuelve TODO
    assert a.json()["descuento_a_la_vendedora_centavos"] == TARIFA                  # y a la vendedora se le descuenta la tarifa
    (id_transferencia, params, _), = mundo.stripe.reversas
    assert id_transferencia == "tr_test_1" and params["amount"] == PRECIO           # se le quita lo que se le había pagado
    assert unico(mundo.base.pagos)["estado"] == "reembolsado" and unico(mundo.base.pedidos)["estado"] == "reembolsado"
    (deuda,) = mundo.base.estado["descuentos"].values()
    assert deuda["vendedora_id"] == VENDEDORA and deuda["saldo_centavos"] == TARIFA


def test_aprobar_dos_veces_no_devuelve_dos_veces(mundo):
    comprar(mundo)
    stripe_confirma_el_pago(mundo)
    mundo.en(PAGO + DIA)
    reembolso_id = pedir_reembolso(mundo, unico(mundo.base.pedidos)["id"], "arrepentimiento").json()["reembolso_id"]
    assert aprobar(mundo, reembolso_id, "arrepentimiento").status_code == 200
    aprobar(mundo, reembolso_id, "arrepentimiento")
    assert len(mundo.stripe.reembolsados) == 1


def test_fuera_de_plazo_no_hay_reembolso_y_el_dinero_sigue_su_camino(mundo):
    comprar(mundo)
    stripe_confirma_el_pago(mundo)
    mundo.en(PAGO + 3 * DIA)
    r = pedir_reembolso(mundo, unico(mundo.base.pedidos)["id"], "arrepentimiento")           # el arrepentimiento vale hasta 2 días
    assert r.status_code == 409 and "2 días" in r.json()["detail"]
    assert liberar(mundo, PAGO + 3 * DIA)["liberados"] == 1 and mundo.stripe.reembolsados == []


# ================================================================ OXXO y transferencia bancaria

def test_oxxo_pagado_se_transfiere_pero_no_se_puede_reembolsar(mundo):
    r = comprar(mundo, "oxxo", nombre="Ana Pérez", correo="ana@ejemplo.com")
    assert r.status_code == 200, r.text
    assert r.json()["instrucciones"]["tipo"] == "oxxo" and not r.json().get("client_secret")
    assert unico(mundo.base.pagos)["estado"] == "pendiente"
    assert "ana@ejemplo.com" not in str(mundo.base.estado) and "Ana Pérez" not in str(mundo.base.estado)   # no se guardan

    stripe_confirma_el_pago(mundo)
    mundo.en(PAGO + DIA)
    assert pedir_reembolso(mundo, unico(mundo.base.pedidos)["id"], "arrepentimiento").status_code == 409     # regla del equipo
    assert liberar(mundo, PAGO + 3 * DIA)["liberados"] == 1


def test_transferencia_bancaria_recorre_el_mismo_camino_y_si_admite_reembolso(mundo):
    r = comprar(mundo, "transferencia")
    assert r.status_code == 200, r.text
    assert r.json()["instrucciones"]["tipo"] == "transferencia"
    stripe_confirma_el_pago(mundo)
    mundo.en(PAGO + DIA)
    assert pedir_reembolso(mundo, unico(mundo.base.pedidos)["id"], "arrepentimiento").status_code == 200


# ================================================================ nada de esto sale a internet

def test_todo_el_recorrido_uso_solo_el_stripe_falso(mundo):
    comprar(mundo)
    stripe_confirma_el_pago(mundo)
    liberar(mundo, PAGO + 3 * DIA)
    assert len(mundo.stripe.cobros.creados) == 1 and len(mundo.stripe.transferencias) == 1