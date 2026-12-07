"""Reembolsos (issue 13.10a): la solicitud de la compradora, la revisión del equipo y el dinero.

No llama a Stripe ni usa la base real: usa la base en memoria de test_compras.py y un Stripe falso que recuerda lo que se le
pidió (reembolsos y reversas de transferencias). Las fechas son SIMULADAS.
"""
import copy
import uuid
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import dependencias
import liberacion
import reembolsos
from test_compras import (COMPRADORA, PUBLICABLE, SECRETA, VENDEDORA, WEBHOOK, BaseFalsa, ObjetoStripe)
from test_liberacion import CUENTA, T0, StripeLiberacion, nuevo_pago

LLAVE = "k" * 32
EQUIPO = {"x-admin-key": LLAVE}
DIA = timedelta(days=1)
OTRA_VENDEDORA = "55555555-5555-5555-5555-555555555555"
TARIFA = 1272                      # lo que cobró Stripe por un pago de $270 con tarjeta nacional (3.6 % + $3.00 + IVA)


class ErrorDeStripe(Exception):
    def __init__(self, code):
        super().__init__(f"error de Stripe: {code}")
        self.code = code


# ---------------------------------------------------------------- Stripe falso (cargos, transferencias, reembolsos)

class _Servicio:
    pass


class StripeReembolsos:
    def __init__(self):
        self.tarifa = TARIFA
        self.transferencias = {}        # id -> {"id", "amount", "amount_reversed"}
        self.reversas = []              # (id de transferencia, params, options) de cada reversa hecha DE VERDAD
        self.reembolsos = []            # dicts de Stripe
        self.creados = []               # (params, options) de cada reembolso creado DE VERDAD
        self.consultas_de_cargo = []
        self.sin_saldo = False
        self.falla_reversa = False
        self.falla_reembolso = False
        self.charges, self.transfers, self.refunds = _Servicio(), _Servicio(), _Servicio()
        self.transfers.reversals = _Servicio()
        self.charges.retrieve = self._cargo
        self.transfers.retrieve = self._transferencia
        self.transfers.reversals.create = self._reversa
        self.refunds.list = self._lista
        self.refunds.create = self._reembolso

    def _cargo(self, cargo, params=None):
        self.consultas_de_cargo.append(cargo)
        return ObjetoStripe({"id": cargo, "balance_transaction": ObjetoStripe({"fee": self.tarifa, "available_on": 0})})

    def _transferencia(self, id_):
        return ObjetoStripe(copy.deepcopy(self.transferencias[id_]))

    def _reversa(self, id_, params, options=None):
        if self.falla_reversa:
            raise RuntimeError("Stripe caído: sk_test_secreto")
        if self.sin_saldo:
            raise ErrorDeStripe("balance_insufficient")
        t = self.transferencias[id_]
        assert params["amount"] <= t["amount"] - t["amount_reversed"], "no se puede revertir más de lo transferido"
        t["amount_reversed"] += params["amount"]
        self.reversas.append((id_, params, options))
        return ObjetoStripe({"id": f"trr_{len(self.reversas)}"})

    def _lista(self, params):
        assert set(params) == {"payment_intent", "limit"}
        return ObjetoStripe({"data": [ObjetoStripe(r) for r in self.reembolsos if r["payment_intent"] == params["payment_intent"]]})

    def _reembolso(self, params, options=None):
        if self.falla_reembolso:
            raise RuntimeError("Stripe caído: sk_test_secreto")
        r = {"id": f"re_test_{len(self.creados) + 1}", "status": "succeeded", **params}
        self.creados.append((params, options))
        self.reembolsos.append(r)
        return ObjetoStripe(r)


# ---------------------------------------------------------------- entorno

@pytest.fixture
def mundo(monkeypatch):
    base, stripe = BaseFalsa(), StripeReembolsos()
    ahora = {"t": T0 + DIA}                                     # un día después del pago
    avisos = []
    monkeypatch.setenv("ADMIN_API_KEY", LLAVE)
    monkeypatch.setenv("STRIPE_SECRET_KEY", SECRETA)
    monkeypatch.setenv("STRIPE_PUBLISHABLE_KEY", PUBLICABLE)
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", WEBHOOK)
    for modulo in (reembolsos, liberacion):
        monkeypatch.setattr(modulo, "obtener_conexion", base.conexion)
        monkeypatch.setattr(modulo, "avisar_publicadora", lambda *a: avisos.append(a))
    monkeypatch.setattr(reembolsos, "cliente_stripe", lambda: stripe)
    monkeypatch.setattr(reembolsos, "_ahora", lambda: ahora["t"])
    base.estado["cuentas"][VENDEDORA] = {"stripe_account_id": CUENTA, "estado": "verificada"}
    app = FastAPI()
    app.include_router(reembolsos.router)
    app.include_router(reembolsos.router_admin)
    sesion = {"id": COMPRADORA, "modo": "normal", "rol": "compradora"}
    app.dependency_overrides[dependencias.usuaria_compradora] = lambda: sesion
    vendedora = {"id": VENDEDORA, "modo": "normal", "rol": "vendedora"}
    app.dependency_overrides[dependencias.usuaria_vendedora] = lambda: vendedora

    def en(cuando):
        ahora["t"] = cuando
    return type("M", (), {"cliente": TestClient(app), "base": base, "stripe": stripe, "avisos": avisos, "en": staticmethod(en)})


def pago_pagado(mundo, **extra):
    """Un pedido pagado el día T0 y todavía NO transferido a la vendedora."""
    return nuevo_pago(mundo.base, **extra)


def pago_transferido(mundo, **extra):
    """Un pedido pagado el día T0 cuyo precio ya se transfirió a la vendedora."""
    pedido_id, pago_id = nuevo_pago(mundo.base, estado="liberado", pedido_estado="completado", stripe_transfer_id="tr_1",
                                    stripe_charge_id="ch_1", **extra)
    mundo.stripe.transferencias["tr_1"] = {"id": "tr_1", "amount": 25000, "amount_reversed": 0}
    return pedido_id, pago_id


def pedir(mundo, pedido_id, motivo="arrepentimiento", **extra):
    return mundo.cliente.post(f"/pagos/compras/{pedido_id}/reembolso", json={"motivo": motivo, **extra})


def aprobar(mundo, reembolso_id, causa="arrepentimiento", headers=EQUIPO):
    return mundo.cliente.post(f"/admin/reembolsos/{reembolso_id}/aprobar", json={"causa": causa}, headers=headers)


def solicitada(mundo, pedido_id, motivo="arrepentimiento"):
    r = pedir(mundo, pedido_id, motivo)
    assert r.status_code == 200, r.text
    return r.json()["reembolso_id"]


# ---------------------------------------------------------------- la compradora pide el reembolso

def test_solicitud_de_arrepentimiento_dentro_del_plazo(mundo):
    pedido_id, pago_id = pago_pagado(mundo)
    r = pedir(mundo, pedido_id, detalle="  Ya no lo necesito  ")
    assert r.status_code == 200, r.text
    assert r.json()["estado"] == "solicitado" and r.json()["motivo"] == "arrepentimiento"
    solicitud = mundo.base.estado["reembolsos"][r.json()["reembolso_id"]]
    assert solicitud["pago_id"] == pago_id and solicitud["solicitante_id"] == COMPRADORA
    assert solicitud["detalle"] == "Ya no lo necesito" and solicitud["solicitado_en"] == T0 + DIA
    assert mundo.base.pagos[pago_id]["reembolso_en_curso"] is True          # mientras se revisa, no se transfiere
    assert mundo.stripe.creados == []                                        # pedir no devuelve dinero


def test_el_arrepentimiento_vale_hasta_2_dias_despues_del_pago_confirmado(mundo):
    pedido_id, _ = pago_pagado(mundo)
    mundo.en(T0 + 2 * DIA)
    assert pedir(mundo, pedido_id).status_code == 200


def test_arrepentimiento_fuera_de_plazo_da_mensaje_claro_y_no_guarda_nada(mundo):
    pedido_id, pago_id = pago_pagado(mundo)
    mundo.en(T0 + 2 * DIA + timedelta(seconds=1))
    r = pedir(mundo, pedido_id)
    assert r.status_code == 409
    assert "2 días" in r.json()["detail"] and "falta de entrega" in r.json()["detail"]      # sugiere la otra opción
    assert mundo.base.estado["reembolsos"] == {} and mundo.base.pagos[pago_id]["reembolso_en_curso"] is False


def test_falta_de_entrega_vale_hasta_7_dias(mundo):
    pedido_id, _ = pago_pagado(mundo)
    mundo.en(T0 + 7 * DIA)
    assert pedir(mundo, pedido_id, "falta_de_entrega").status_code == 200


def test_falta_de_entrega_fuera_de_plazo(mundo):
    pedido_id, _ = pago_pagado(mundo)
    mundo.en(T0 + 7 * DIA + timedelta(seconds=1))
    r = pedir(mundo, pedido_id, "falta_de_entrega")
    assert r.status_code == 409 and "7 días" in r.json()["detail"]
    assert pedir(mundo, pedido_id, "arrepentimiento").status_code == 409
    assert mundo.base.estado["reembolsos"] == {}


def test_un_pago_de_oxxo_no_admite_solicitud(mundo):
    pedido_id, _ = pago_pagado(mundo, metodo="oxxo")
    r = pedir(mundo, pedido_id)
    assert r.status_code == 409 and "OXXO" in r.json()["detail"]
    assert mundo.base.estado["reembolsos"] == {}


def test_con_transferencia_bancaria_si_se_puede_pedir(mundo):
    pedido_id, _ = pago_pagado(mundo, metodo="transferencia")
    assert pedir(mundo, pedido_id).status_code == 200


@pytest.mark.parametrize("estado", ["pendiente", "vencido", "fallido"])
def test_un_pedido_sin_pagar_no_admite_solicitud(mundo, estado):
    pedido_id, _ = pago_pagado(mundo, estado=estado, pedido_estado="pendiente", pagado_en=None)
    r = pedir(mundo, pedido_id)
    assert r.status_code == 409 and "todavía no está pagado" in r.json()["detail"]


def test_un_pedido_ya_reembolsado_no_admite_otra_solicitud(mundo):
    pedido_id, _ = pago_pagado(mundo, estado="reembolsado", pedido_estado="reembolsado")
    assert pedir(mundo, pedido_id).status_code == 409


def test_el_pedido_de_otra_compradora_da_404(mundo):
    pedido_id, _ = pago_pagado(mundo)
    mundo.base.estado["pedidos"][pedido_id]["compradora_id"] = "99999999-9999-9999-9999-999999999999"
    assert pedir(mundo, pedido_id).status_code == 404
    assert pedir(mundo, str(uuid.uuid4())).status_code == 404


def test_se_puede_pedir_aunque_ya_se_haya_transferido_a_la_vendedora(mundo):
    pedido_id, _ = pago_transferido(mundo)
    assert pedir(mundo, pedido_id).status_code == 200


def test_repetir_la_misma_solicitud_no_la_duplica(mundo):
    pedido_id, _ = pago_pagado(mundo)
    primera, segunda = pedir(mundo, pedido_id).json(), pedir(mundo, pedido_id).json()
    assert primera["reembolso_id"] == segunda["reembolso_id"]
    assert len(mundo.base.estado["reembolsos"]) == 1


def test_con_una_solicitud_abierta_no_se_puede_pedir_otro_motivo(mundo):
    pedido_id, _ = pago_pagado(mundo)
    pedir(mundo, pedido_id)
    r = pedir(mundo, pedido_id, "falta_de_entrega")
    assert r.status_code == 409 and "en revisión" in r.json()["detail"]


def test_solicitud_con_motivo_o_detalle_no_validos_da_422(mundo):
    pedido_id, _ = pago_pagado(mundo)
    assert pedir(mundo, pedido_id, "porque_si").status_code == 422
    assert pedir(mundo, pedido_id, detalle="x" * 501).status_code == 422
    assert mundo.base.estado["reembolsos"] == {}


def test_el_estado_dice_si_puede_pedir_y_hasta_cuando(mundo):
    pedido_id, _ = pago_pagado(mundo)
    r = mundo.cliente.get(f"/pagos/compras/{pedido_id}/reembolso").json()
    assert r["puede_solicitar"] is True and r["motivo_no"] is None and r["solicitud"] is None
    assert r["motivos_vigentes"] == ["arrepentimiento", "falta_de_entrega"]
    assert r["arrepentimiento_hasta"] == (T0 + 2 * DIA).isoformat() and r["falta_de_entrega_hasta"] == (T0 + 7 * DIA).isoformat()
    mundo.en(T0 + 3 * DIA)
    r = mundo.cliente.get(f"/pagos/compras/{pedido_id}/reembolso").json()
    assert r["puede_solicitar"] is True and r["motivos_vigentes"] == ["falta_de_entrega"]
    mundo.en(T0 + 8 * DIA)
    r = mundo.cliente.get(f"/pagos/compras/{pedido_id}/reembolso").json()
    assert r["puede_solicitar"] is False and "plazo" in r["motivo_no"] and r["motivos_vigentes"] == []


def test_el_estado_de_un_pago_de_oxxo_dice_que_no(mundo):
    pedido_id, _ = pago_pagado(mundo, metodo="oxxo")
    r = mundo.cliente.get(f"/pagos/compras/{pedido_id}/reembolso").json()
    assert r["puede_solicitar"] is False and "OXXO" in r["motivo_no"]


def test_el_estado_muestra_la_solicitud_y_su_resultado(mundo):
    pedido_id, _ = pago_pagado(mundo)
    rid = solicitada(mundo, pedido_id)
    r = mundo.cliente.get(f"/pagos/compras/{pedido_id}/reembolso").json()
    assert r["puede_solicitar"] is False and r["solicitud"]["estado"] == "solicitado"
    aprobar(mundo, rid)
    r = mundo.cliente.get(f"/pagos/compras/{pedido_id}/reembolso").json()
    assert r["solicitud"]["estado"] == "reembolsado" and r["solicitud"]["reembolsado_centavos"] == 25000


# ---------------------------------------------------------------- las rutas del equipo piden la llave

RUTAS = [("get", "/admin/reembolsos", None),
         ("post", "/admin/reembolsos/x/aprobar", {"causa": "arrepentimiento"}),
         ("post", "/admin/reembolsos/x/rechazar", {"motivo": "No procede"})]


@pytest.mark.parametrize("metodo,ruta,cuerpo", RUTAS)
def test_sin_la_llave_del_equipo_responde_401(mundo, metodo, ruta, cuerpo):
    pedido_id, _ = pago_pagado(mundo)
    solicitada(mundo, pedido_id)
    llamar = getattr(mundo.cliente, metodo)
    kw = {"json": cuerpo} if cuerpo else {}
    assert llamar(ruta, **kw).status_code == 401
    assert llamar(ruta, headers={"x-admin-key": "x" * 32}, **kw).status_code == 401
    assert mundo.stripe.creados == []


def test_sin_llave_configurada_las_rutas_estan_apagadas(mundo, monkeypatch):
    monkeypatch.delenv("ADMIN_API_KEY")
    assert mundo.cliente.get("/admin/reembolsos", headers=EQUIPO).status_code == 503


# ---------------------------------------------------------------- la lista del equipo

def test_la_lista_trae_lo_necesario_para_decidir_y_nada_personal(mundo):
    pedido_id, pago_id = pago_pagado(mundo)
    solicitada(mundo, pedido_id)
    (fila,) = mundo.cliente.get("/admin/reembolsos", headers=EQUIPO).json()
    assert fila["estado"] == "solicitado" and fila["motivo"] == "arrepentimiento" and fila["metodo"] == "tarjeta"
    assert (fila["precio_centavos"], fila["comision_centavos"], fila["total_centavos"]) == (25000, 2000, 27000)
    assert fila["ya_transferido_a_la_vendedora"] is False and fila["puede_ser_arrepentimiento"] is True
    assert fila["compradora"] == "comprador" and fila["vendedora"] == "vendedor"
    for dato in ("correo", "nombre", "stripe_payment_intent_id", "stripe_charge_id", "stripe_transfer_id"):
        assert dato not in fila


def test_la_lista_por_omision_solo_trae_las_abiertas(mundo):
    p1, _ = pago_pagado(mundo)
    p2, _ = pago_pagado(mundo)
    r1, r2 = solicitada(mundo, p1), solicitada(mundo, p2)
    aprobar(mundo, r1)
    assert [f["id"] for f in mundo.cliente.get("/admin/reembolsos", headers=EQUIPO).json()] == [r2]
    todas = reembolsos.listar(estado="todas", limite=50, desde=0)
    assert {f["id"] for f in todas} == {r1, r2}
    assert [f["id"] for f in reembolsos.listar(estado="reembolsado", limite=50, desde=0)] == [r1]


def test_un_estado_que_no_existe_da_422(mundo):
    with pytest.raises(Exception) as e:
        reembolsos.listar(estado="otro", limite=50, desde=0)
    assert e.value.status_code == 422


# ---------------------------------------------------------------- aprobar: arrepentimiento

def test_arrepentimiento_sin_transferir_devuelve_el_precio_y_crisalida_conserva_la_comision(mundo):
    pedido_id, pago_id = pago_pagado(mundo)
    rid = solicitada(mundo, pedido_id)
    r = aprobar(mundo, rid)
    assert r.status_code == 200, r.text
    assert r.json() == {"reembolso_id": rid, "estado": "reembolsado", "causa": "arrepentimiento",
                        "reembolsado_centavos": 25000, "descuento_a_la_vendedora_centavos": 0}
    (params, opciones), = mundo.stripe.creados
    assert params["amount"] == 25000 and params["amount"] != mundo.base.pagos[pago_id]["total_centavos"]
    assert params["payment_intent"] == mundo.base.pagos[pago_id]["stripe_payment_intent_id"]
    assert params["metadata"] == {"reembolso_id": rid, "pedido_id": pedido_id, "pago_id": pago_id}
    assert opciones == {"idempotency_key": f"reembolso-{rid}"}
    assert mundo.stripe.reversas == [] and mundo.stripe.consultas_de_cargo == []       # nada que revertir ni tarifa que buscar
    pago, solicitud = mundo.base.pagos[pago_id], mundo.base.estado["reembolsos"][rid]
    assert pago["estado"] == "reembolsado" and pago["stripe_refund_id"] == "re_test_1" and pago["reembolso_en_curso"] is False
    assert mundo.base.pedidos[pedido_id]["estado"] == "reembolsado"
    assert solicitud["estado"] == "reembolsado" and solicitud["causa"] == "arrepentimiento" and solicitud["descuento_centavos"] == 0
    assert mundo.base.estado["descuentos"] == {}


def test_arrepentimiento_con_dinero_ya_transferido_revierte_la_transferencia(mundo):
    pedido_id, pago_id = pago_transferido(mundo)
    rid = solicitada(mundo, pedido_id)
    assert aprobar(mundo, rid).status_code == 200
    (id_t, params, opciones), = mundo.stripe.reversas
    assert id_t == "tr_1" and params["amount"] == 25000 and opciones == {"idempotency_key": f"reversa-{rid}"}
    assert mundo.stripe.creados[0][0]["amount"] == 25000
    assert mundo.base.estado["descuentos"] == {}                                      # la vendedora devolvió todo con la reversa
    assert mundo.base.pagos[pago_id]["estado"] == "reembolsado" and mundo.base.pedidos[pedido_id]["estado"] == "reembolsado"


def test_sin_saldo_para_revertir_la_deuda_se_descuenta_de_sus_pagos_siguientes(mundo):
    pedido_id, _ = pago_transferido(mundo)
    rid = solicitada(mundo, pedido_id)
    mundo.stripe.sin_saldo = True
    r = aprobar(mundo, rid)
    assert r.status_code == 200 and r.json()["descuento_a_la_vendedora_centavos"] == 25000
    assert mundo.stripe.reversas == [] and mundo.stripe.creados[0][0]["amount"] == 25000     # a la compradora SÍ se le devuelve
    (deuda,) = mundo.base.estado["descuentos"].values()
    assert deuda["vendedora_id"] == VENDEDORA and deuda["monto_centavos"] == deuda["saldo_centavos"] == 25000
    # y se descuenta del siguiente pago que reciba
    nuevo_pago(mundo.base, retenido_hasta=T0, cargo="ch_2")
    stripe_pagos = StripeLiberacion()
    liberacion.liberar_pagos(stripe_pagos, T0 + 10 * DIA)
    assert stripe_pagos.creadas == []                                                  # el precio completo cubrió la deuda
    assert [d["saldo_centavos"] for d in mundo.base.estado["descuentos"].values()] == [0]


def test_con_el_dinero_sin_transferir_simplemente_no_se_transfiere(mundo):
    pedido_id, pago_id = pago_pagado(mundo, retenido_hasta=T0 + 2 * DIA)
    solicitada(mundo, pedido_id)
    stripe_pagos = StripeLiberacion()
    # mientras la solicitud está abierta, el pago no sale aunque ya pasó el plazo de retención
    assert liberacion.liberar_pagos(stripe_pagos, T0 + 5 * DIA)["revisados"] == 0
    aprobar(mundo, next(iter(mundo.base.estado["reembolsos"])))
    assert liberacion.liberar_pagos(stripe_pagos, T0 + 5 * DIA)["revisados"] == 0 and stripe_pagos.creadas == []
    assert mundo.base.pagos[pago_id]["estado"] == "reembolsado"


def test_si_se_rechaza_el_pago_vuelve_a_poder_transferirse(mundo):
    pedido_id, pago_id = pago_pagado(mundo, retenido_hasta=T0 + 2 * DIA)
    rid = solicitada(mundo, pedido_id)
    stripe_pagos = StripeLiberacion()
    assert liberacion.liberar_pagos(stripe_pagos, T0 + 5 * DIA)["revisados"] == 0
    assert mundo.cliente.post(f"/admin/reembolsos/{rid}/rechazar", json={"motivo": "Sí se entregó"}, headers=EQUIPO).status_code == 200
    assert liberacion.liberar_pagos(stripe_pagos, T0 + 5 * DIA)["liberados"] == 1


# ---------------------------------------------------------------- aprobar: falla de la vendedora

def test_falla_de_la_vendedora_devuelve_el_total_y_se_le_descuenta_la_tarifa(mundo):
    pedido_id, pago_id = pago_pagado(mundo, stripe_charge_id="ch_1")
    rid = solicitada(mundo, pedido_id, "falta_de_entrega")
    mundo.en(T0 + 5 * DIA)
    r = aprobar(mundo, rid, "falla_vendedora")
    assert r.status_code == 200, r.text
    assert r.json()["reembolsado_centavos"] == 27000 and r.json()["descuento_a_la_vendedora_centavos"] == TARIFA
    assert mundo.stripe.creados[0][0]["amount"] == 27000
    assert mundo.stripe.consultas_de_cargo == ["ch_1"]
    assert mundo.base.pagos[pago_id]["tarifa_pasarela_centavos"] == TARIFA
    (deuda,) = mundo.base.estado["descuentos"].values()
    assert deuda["vendedora_id"] == VENDEDORA and deuda["saldo_centavos"] == TARIFA
    assert mundo.base.estado["reembolsos"][rid]["causa"] == "falla_vendedora"


def test_falla_con_dinero_ya_transferido_revierte_el_precio_y_descuenta_la_tarifa(mundo):
    pedido_id, _ = pago_transferido(mundo)
    rid = solicitada(mundo, pedido_id, "falta_de_entrega")
    r = aprobar(mundo, rid, "falla_vendedora")
    assert r.status_code == 200 and r.json()["descuento_a_la_vendedora_centavos"] == TARIFA
    assert mundo.stripe.reversas[0][1]["amount"] == 25000 and mundo.stripe.creados[0][0]["amount"] == 27000


def test_falla_sin_saldo_debe_el_precio_mas_la_tarifa(mundo):
    pedido_id, _ = pago_transferido(mundo)
    rid = solicitada(mundo, pedido_id, "falta_de_entrega")
    mundo.stripe.sin_saldo = True
    assert aprobar(mundo, rid, "falla_vendedora").json()["descuento_a_la_vendedora_centavos"] == 25000 + TARIFA
    (deuda,) = mundo.base.estado["descuentos"].values()
    assert deuda["saldo_centavos"] == 25000 + TARIFA


def test_si_ya_estaba_guardada_la_tarifa_no_se_le_pregunta_a_stripe(mundo):
    pedido_id, _ = pago_pagado(mundo, tarifa_pasarela_centavos=1000)
    rid = solicitada(mundo, pedido_id, "falta_de_entrega")
    assert aprobar(mundo, rid, "falla_vendedora").json()["descuento_a_la_vendedora_centavos"] == 1000
    assert mundo.stripe.consultas_de_cargo == []


def test_la_tarifa_que_se_cobra_a_la_vendedora_sale_de_la_deuda_en_su_siguiente_pago(mundo):
    pedido_id, _ = pago_pagado(mundo)
    rid = solicitada(mundo, pedido_id, "falta_de_entrega")
    aprobar(mundo, rid, "falla_vendedora")
    nuevo_pago(mundo.base, retenido_hasta=T0, cargo="ch_2")
    stripe_pagos = StripeLiberacion()
    liberacion.liberar_pagos(stripe_pagos, T0 + 10 * DIA)
    assert stripe_pagos.creadas[0][0]["amount"] == 25000 - TARIFA


# ---------------------------------------------------------------- la causa la decide el equipo

def test_una_solicitud_de_falta_de_entrega_puede_aprobarse_como_arrepentimiento_si_llego_a_tiempo(mundo):
    pedido_id, _ = pago_pagado(mundo)
    rid = solicitada(mundo, pedido_id, "falta_de_entrega")                     # un día después del pago
    assert aprobar(mundo, rid, "arrepentimiento").json()["reembolsado_centavos"] == 25000


def test_no_se_aprueba_como_arrepentimiento_una_solicitud_que_llego_tarde(mundo):
    pedido_id, _ = pago_pagado(mundo)
    mundo.en(T0 + 5 * DIA)
    rid = solicitada(mundo, pedido_id, "falta_de_entrega")
    r = aprobar(mundo, rid, "arrepentimiento")
    assert r.status_code == 409 and "2 días" in r.json()["detail"]
    assert mundo.stripe.creados == [] and mundo.base.estado["reembolsos"][rid]["estado"] == "solicitado"
    assert aprobar(mundo, rid, "falla_vendedora").status_code == 200


def test_una_solicitud_inexistente_da_404(mundo):
    assert aprobar(mundo, str(uuid.uuid4())).status_code == 404
    assert mundo.cliente.post(f"/admin/reembolsos/{uuid.uuid4()}/rechazar", json={"motivo": "No procede"}, headers=EQUIPO).status_code == 404


def test_un_pago_de_oxxo_nunca_se_reembolsa_ni_por_el_equipo(mundo):
    pedido_id, pago_id = pago_pagado(mundo, metodo="oxxo")
    rid = str(uuid.uuid4())                                          # una solicitud que no debió existir
    mundo.base.estado["reembolsos"][rid] = {
        "id": rid, "pago_id": pago_id, "pedido_id": pedido_id, "solicitante_id": COMPRADORA, "motivo": "arrepentimiento",
        "detalle": None, "estado": "solicitado", "causa": None, "monto_reembolso_centavos": None,
        "tarifa_descontada_centavos": None, "descuento_centavos": None, "motivo_rechazo": None, "stripe_refund_id": None,
        "solicitado_en": T0 + DIA, "aprobado_en": None, "resuelto_en": None}
    r = aprobar(mundo, rid)
    assert r.status_code == 409 and "OXXO" in r.json()["detail"] and mundo.stripe.creados == []


# ---------------------------------------------------------------- repetir y fallas

def test_aprobar_dos_veces_no_devuelve_dos_veces(mundo):
    pedido_id, _ = pago_pagado(mundo)
    rid = solicitada(mundo, pedido_id)
    assert aprobar(mundo, rid).status_code == 200
    r = aprobar(mundo, rid)
    assert r.status_code == 409 and "resuelta" in r.json()["detail"]
    assert len(mundo.stripe.creados) == 1


def test_si_stripe_falla_queda_aprobada_el_pago_no_sale_y_se_puede_reintentar(mundo, caplog):
    pedido_id, pago_id = pago_pagado(mundo, retenido_hasta=T0 + 2 * DIA)
    rid = solicitada(mundo, pedido_id)
    mundo.stripe.falla_reembolso = True
    r = aprobar(mundo, rid)
    assert r.status_code == 502 and "sk_test_secreto" not in r.text and "sk_test_secreto" not in caplog.text
    assert mundo.base.estado["reembolsos"][rid]["estado"] == "aprobado"
    pago = mundo.base.pagos[pago_id]
    assert pago["estado"] == "pagado" and pago["reembolso_en_curso"] is True
    assert liberacion.liberar_pagos(StripeLiberacion(), T0 + 10 * DIA)["revisados"] == 0     # sigue bloqueado
    mundo.stripe.falla_reembolso = False
    assert aprobar(mundo, rid).status_code == 200
    assert len(mundo.stripe.creados) == 1 and mundo.base.pagos[pago_id]["estado"] == "reembolsado"


def test_el_reintento_no_revierte_dos_veces_la_transferencia(mundo):
    pedido_id, _ = pago_transferido(mundo)
    rid = solicitada(mundo, pedido_id)
    mundo.stripe.falla_reembolso = True
    assert aprobar(mundo, rid).status_code == 502                  # la reversa sí se hizo en Stripe; el registro se deshizo
    assert len(mundo.stripe.reversas) == 1
    mundo.stripe.falla_reembolso = False
    assert aprobar(mundo, rid).status_code == 200
    assert len(mundo.stripe.reversas) == 1 and mundo.stripe.transferencias["tr_1"]["amount_reversed"] == 25000
    assert len(mundo.stripe.creados) == 1


def test_si_falla_la_reversa_no_se_reembolsa_y_se_puede_reintentar(mundo):
    pedido_id, pago_id = pago_transferido(mundo)
    rid = solicitada(mundo, pedido_id)
    mundo.stripe.falla_reversa = True
    assert aprobar(mundo, rid).status_code == 502
    assert mundo.stripe.creados == [] and mundo.base.pagos[pago_id]["estado"] == "liberado"
    mundo.stripe.falla_reversa = False
    assert aprobar(mundo, rid).status_code == 200


def test_si_stripe_ya_hizo_el_reembolso_se_adopta_en_lugar_de_repetirlo(mundo):
    pedido_id, pago_id = pago_pagado(mundo)
    rid = solicitada(mundo, pedido_id)
    mundo.stripe.reembolsos.append({"id": "re_ya_hecho", "status": "succeeded", "amount": 25000,
                                    "payment_intent": mundo.base.pagos[pago_id]["stripe_payment_intent_id"],
                                    "metadata": {"reembolso_id": rid}})
    assert aprobar(mundo, rid).status_code == 200
    assert mundo.stripe.creados == [] and mundo.base.pagos[pago_id]["stripe_refund_id"] == "re_ya_hecho"


def test_el_reintento_debe_usar_la_misma_causa(mundo):
    pedido_id, _ = pago_pagado(mundo)
    rid = solicitada(mundo, pedido_id)
    mundo.stripe.falla_reembolso = True
    aprobar(mundo, rid, "arrepentimiento")
    mundo.stripe.falla_reembolso = False
    r = aprobar(mundo, rid, "falla_vendedora")
    assert r.status_code == 409 and "arrepentimiento" in r.json()["detail"]
    assert mundo.stripe.creados == []


# ---------------------------------------------------------------- rechazar

def test_rechazar_guarda_el_motivo_libera_el_pago_y_avisa_a_la_compradora(mundo):
    pedido_id, pago_id = pago_pagado(mundo)
    rid = solicitada(mundo, pedido_id)
    r = mundo.cliente.post(f"/admin/reembolsos/{rid}/rechazar", json={"motivo": "  Sí se entregó el pedido  "}, headers=EQUIPO)
    assert r.status_code == 200 and r.json()["estado"] == "rechazado"
    solicitud = mundo.base.estado["reembolsos"][rid]
    assert solicitud["estado"] == "rechazado" and solicitud["motivo_rechazo"] == "Sí se entregó el pedido"
    assert mundo.base.pagos[pago_id]["reembolso_en_curso"] is False and mundo.base.pagos[pago_id]["estado"] == "pagado"
    assert mundo.stripe.creados == []
    (aviso,) = mundo.avisos
    assert aviso[0] == COMPRADORA and "Sí se entregó el pedido" in aviso[2]
    estado = mundo.cliente.get(f"/pagos/compras/{pedido_id}/reembolso").json()
    assert estado["solicitud"]["motivo_rechazo"] == "Sí se entregó el pedido" and estado["puede_solicitar"] is True


def test_despues_de_un_rechazo_puede_pedir_otra_vez(mundo):
    pedido_id, _ = pago_pagado(mundo)
    rid = solicitada(mundo, pedido_id)
    mundo.cliente.post(f"/admin/reembolsos/{rid}/rechazar", json={"motivo": "No procede"}, headers=EQUIPO)
    otra = pedir(mundo, pedido_id, "falta_de_entrega")
    assert otra.status_code == 200 and otra.json()["reembolso_id"] != rid


def test_rechazar_pide_un_motivo_de_5_a_300_letras(mundo):
    pedido_id, _ = pago_pagado(mundo)
    rid = solicitada(mundo, pedido_id)
    for motivo in ("no", "x" * 301):
        assert mundo.cliente.post(f"/admin/reembolsos/{rid}/rechazar", json={"motivo": motivo}, headers=EQUIPO).status_code == 422
    assert mundo.base.estado["reembolsos"][rid]["estado"] == "solicitado"


def test_no_se_rechaza_una_solicitud_ya_aprobada_o_resuelta(mundo):
    pedido_id, _ = pago_pagado(mundo)
    rid = solicitada(mundo, pedido_id)
    aprobar(mundo, rid)
    r = mundo.cliente.post(f"/admin/reembolsos/{rid}/rechazar", json={"motivo": "No procede"}, headers=EQUIPO)
    assert r.status_code == 409


# ---------------------------------------------------------------- avisos e historial

def test_al_aprobar_se_avisa_a_las_dos_sin_datos_de_la_otra(mundo):
    pedido_id, _ = pago_pagado(mundo)
    rid = solicitada(mundo, pedido_id, "falta_de_entrega")
    aprobar(mundo, rid, "falla_vendedora")
    para = {a[0]: a for a in mundo.avisos}
    assert set(para) == {COMPRADORA, VENDEDORA}
    assert "$270.00" in para[COMPRADORA][2]
    assert "tarifa" in para[VENDEDORA][2] and COMPRADORA not in para[VENDEDORA][2] and "comprador" not in para[VENDEDORA][2].lower().replace("compradora", "")


def test_una_venta_reembolsada_deja_de_contar_para_el_historial_de_la_vendedora(mundo):
    for _ in range(2):
        nuevo_pago(mundo.base, estado="liberado", pedido_estado="completado", stripe_transfer_id="tr_vieja")
    pedido_id, _ = pago_transferido(mundo)                                     # la tercera venta completada
    with mundo.base.conexion() as c:
        assert liberacion.fecha_de_liberacion(c.cursor(), VENDEDORA, T0) == T0           # con 3 ya tiene historial
    aprobar(mundo, solicitada(mundo, pedido_id))
    with mundo.base.conexion() as c:
        assert liberacion.fecha_de_liberacion(c.cursor(), VENDEDORA, T0) == T0 + 2 * DIA   # con 2 vuelve a ser «nueva»


# ---------------------------------------------------------------- «Mis compras» y lo que ve la vendedora (13.10b)

def test_mis_compras_trae_los_pedidos_pagados_con_su_estado_de_reembolso(mundo):
    pedido_id, _ = pago_pagado(mundo)
    (compra,) = mundo.cliente.get("/pagos/compras").json()["compras"]
    assert compra["pedido_id"] == pedido_id and compra["publicacion"] == "Pulsera de chaquira" and compra["vendedora"] == "vendedor"
    assert (compra["precio_centavos"], compra["comision_centavos"], compra["total_centavos"]) == (25000, 2000, 27000)
    assert compra["puede_solicitar"] is True and compra["motivos_vigentes"] == ["arrepentimiento", "falta_de_entrega"]
    assert compra["arrepentimiento_hasta"] == (T0 + 2 * DIA).isoformat() and compra["solicitud"] is None
    assert compra["pagado_en"] == T0.isoformat()


def test_mis_compras_no_trae_pedidos_sin_pagar_ni_de_otras_compradoras(mundo):
    pago_pagado(mundo, estado="pendiente", pedido_estado="pendiente", pagado_en=None)
    pago_pagado(mundo, estado="vencido", pedido_estado="vencido", pagado_en=None)
    ajeno, _ = pago_pagado(mundo)
    mundo.base.estado["pedidos"][ajeno]["compradora_id"] = "99999999-9999-9999-9999-999999999999"
    assert mundo.cliente.get("/pagos/compras").json() == {"compras": []}


def test_mis_compras_explica_por_que_no_se_puede_pedir(mundo):
    oxxo, _ = pago_pagado(mundo, metodo="oxxo")
    viejo, _ = pago_pagado(mundo, pagado_en=T0 - 20 * DIA)
    por_id = {c["pedido_id"]: c for c in mundo.cliente.get("/pagos/compras").json()["compras"]}
    assert por_id[oxxo]["puede_solicitar"] is False and "OXXO" in por_id[oxxo]["motivo_no"]
    assert por_id[viejo]["puede_solicitar"] is False and "plazo" in por_id[viejo]["motivo_no"]


def test_mis_compras_muestra_la_solicitud_y_el_motivo_del_rechazo(mundo):
    pedido_id, _ = pago_pagado(mundo)
    rid = solicitada(mundo, pedido_id)
    (c,) = mundo.cliente.get("/pagos/compras").json()["compras"]
    assert c["puede_solicitar"] is False and c["solicitud"]["estado"] == "solicitado"
    mundo.cliente.post(f"/admin/reembolsos/{rid}/rechazar", json={"motivo": "Sí se entregó"}, headers=EQUIPO)
    (c,) = mundo.cliente.get("/pagos/compras").json()["compras"]
    assert c["solicitud"]["estado"] == "rechazado" and c["solicitud"]["motivo_rechazo"] == "Sí se entregó"
    assert c["puede_solicitar"] is True


def test_mis_compras_marca_las_reembolsadas(mundo):
    pedido_id, _ = pago_pagado(mundo)
    aprobar(mundo, solicitada(mundo, pedido_id))
    (c,) = mundo.cliente.get("/pagos/compras").json()["compras"]
    assert c["pedido_estado"] == "reembolsado" and c["pago_estado"] == "reembolsado" and c["puede_solicitar"] is False
    assert c["solicitud"]["estado"] == "reembolsado" and c["solicitud"]["reembolsado_centavos"] == 25000


def test_mis_compras_va_de_la_mas_reciente_a_la_mas_vieja(mundo):
    viejo, _ = pago_pagado(mundo, pagado_en=T0 - 5 * DIA)
    nuevo, _ = pago_pagado(mundo)
    assert [c["pedido_id"] for c in mundo.cliente.get("/pagos/compras").json()["compras"]] == [nuevo, viejo]


def test_la_vendedora_ve_el_reembolso_en_curso_sin_datos_de_la_compradora(mundo):
    pedido_id, _ = pago_pagado(mundo)
    solicitada(mundo, pedido_id)
    (venta,) = mundo.cliente.get("/pagos/ventas/reembolsos").json()["ventas"]
    assert venta["pedido_id"] == pedido_id and venta["estado"] == "solicitado" and venta["en_curso"] is True
    assert venta["publicacion"] == "Pulsera de chaquira" and venta["precio_centavos"] == 25000
    assert venta["causa"] is None and venta["descuento_centavos"] == 0
    for dato in ("compradora", "detalle", "motivo", "total_centavos", "comision_centavos"):
        assert dato not in venta


def test_la_vendedora_ve_el_reembolso_hecho_y_lo_que_se_le_descontara(mundo):
    pedido_id, _ = pago_pagado(mundo)
    aprobar(mundo, solicitada(mundo, pedido_id, "falta_de_entrega"), "falla_vendedora")
    (venta,) = mundo.cliente.get("/pagos/ventas/reembolsos").json()["ventas"]
    assert venta["estado"] == "reembolsado" and venta["en_curso"] is False
    assert venta["causa"] == "falla_vendedora" and venta["descuento_centavos"] == TARIFA


def test_a_la_vendedora_no_le_salen_los_rechazados_ni_los_reembolsos_viejos_ni_los_de_otra(mundo):
    p1, _ = pago_pagado(mundo)
    mundo.cliente.post(f"/admin/reembolsos/{solicitada(mundo, p1)}/rechazar", json={"motivo": "No procede"}, headers=EQUIPO)
    p2, _ = pago_pagado(mundo)
    aprobar(mundo, solicitada(mundo, p2))
    p3, _ = pago_pagado(mundo)
    solicitada(mundo, p3)
    mundo.base.estado["pedidos"][p3]["vendedora_id"] = OTRA_VENDEDORA
    assert [v["pedido_id"] for v in mundo.cliente.get("/pagos/ventas/reembolsos").json()["ventas"]] == [p2]
    mundo.en(T0 + 40 * DIA)
    assert mundo.cliente.get("/pagos/ventas/reembolsos").json() == {"ventas": []}