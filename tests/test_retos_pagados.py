"""Retos con recompensa: se cobran al validar la entrega (issue 13.13a).

No llama a Stripe ni usa la base real: la base y Stripe son los de test_compras.py / test_liberacion.py, con las consultas de
los retos agregadas. Lo que SOLO puede comprobar una base real (las consultas nuevas, el índice de «un cobro vivo por reto» y los
triggers de flores) se probó contra PostgreSQL al escribir el cambio y se describe en sql/README.md.
"""
import copy
import logging
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import cobro_retos
import compras
import dependencias
import despues_del_commit
import liberacion
import reembolsos
import retos_publicados as rp
import webhook_stripe
from test_compras import (BaseFalsa, ConexionFalsa, CursorFalso, StripeFalso, aviso, entorno, norm, unico)  # noqa: F401
from test_liberacion import StripeLiberacion

PUBLICADORA = "22222222-2222-2222-2222-222222222222"
HACE_EL_RETO = "11111111-1111-1111-1111-111111111111"
OTRA = "99999999-9999-9999-9999-999999999999"
RETO = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
ACEPT = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
CLAVE = "44444444-4444-4444-4444-444444444444"
CLAVE2 = "55555555-5555-5555-5555-555555555555"
RUTA_VALIDAR = f"/retos/aceptaciones/{ACEPT}/validar"
RUTA_RECHAZAR = f"/retos/aceptaciones/{ACEPT}/rechazar"
TOTAL = 16200            # reto de $150: precio 15000 + comisión del 8 % (1200)
CUENTA = "acct_test_hace_el_reto"


# ---------------------------------------------------------------- base falsa: la de compras + retos

class ConexionR(ConexionFalsa):
    def cursor(self):
        return CursorR(self)


class BaseR(BaseFalsa):
    def __init__(self):
        super().__init__()
        self.estado.update(aceptaciones={}, retos={}, flores={}, eventos=[])

    def conexion(self):
        from contextlib import contextmanager

        @contextmanager
        def abrir():
            yield ConexionR(self)
        return abrir()


class CursorR(CursorFalso):
    def execute(self, sql, params=None):
        t, n = self.c.trabajo, norm(sql)
        propia = self._reto(t, n, params)
        if propia:
            self.c.base.consultas.append(n)
            return
        super().execute(sql, params)
        if n == norm(compras.SQL_PAGO_POR_INTENTO) and self.fila is not None:
            pe = t["pedidos"][self.fila["pedido_id"]]
            self.fila.update(compradora_id=pe["compradora_id"], reto_id=pe.get("reto_id"))

    def _reto(self, t, n, p) -> bool:
        self.fila, self.filas = None, []
        if n == norm(rp._SQL_ENTREGA_DE_MI_RETO):
            a = t["aceptaciones"].get(p[0])
            if a and t["retos"][a["reto_id"]]["publicado_por"] == p[1]:
                r = t["retos"][a["reto_id"]]
                self.fila = {"id": a["id"], "estado": a["estado"], "usuaria_id": a["usuaria_id"], "titulo": r["titulo"],
                             "reto_id": a["reto_id"], "compensacion": r["compensacion"]}
        elif n == norm(rp._SQL_COMPENSACION_DE_MI_ENTREGA):
            a = t["aceptaciones"].get(p[0])
            if a and t["retos"][a["reto_id"]]["publicado_por"] == p[1]:
                self.fila = {"compensacion": t["retos"][a["reto_id"]]["compensacion"]}
        elif n.startswith("UPDATE reto_aceptaciones SET estado = 'validado' WHERE id"):
            self._validar(t, t["aceptaciones"][p[0]])
        elif n == norm(cobro_retos.SQL_VALIDAR_POR_PAGO):
            a = next((a for a in t["aceptaciones"].values()
                      if a["reto_id"] == p[0] and a["usuaria_id"] == p[1] and a["estado"] == "entregado"), None)
            if a:
                self._validar(t, a)
                self.fila = {"id": a["id"]}
        elif n == norm(cobro_retos.SQL_FLORES_DE_ENTREGA):
            self.fila = {"n": t["flores"].get(p[0], 0)}
        elif n == norm(cobro_retos.SQL_TITULO_DE_RETO):
            self.fila = {"titulo": t["retos"][p[0]]["titulo"]}
        elif n.startswith("UPDATE reto_aceptaciones SET estado = 'aceptado'"):
            t["aceptaciones"][p[1]].update(estado="aceptado", motivo_rechazo=p[0])
        elif n == norm(cobro_retos.SQL_NUEVO_PEDIDO_DE_RETO):
            assert not any(pe.get("reto_id") == p[0] and pe["estado"] in ("pendiente", "entregado", "completado")
                           for pe in t["pedidos"].values()), "el índice pedidos_reto_vivo_uq no deja dos cobros vivos"
            pid = str(uuid.uuid4())
            t["pedidos"][pid] = {"id": pid, "reto_id": p[0], "compradora_id": p[1], "vendedora_id": p[2], "monto": p[3],
                                 "publicacion_id": None, "estado": "pendiente"}
            self.fila = {"id": pid}
        elif n == norm(cobro_retos.SQL_COBRO_PENDIENTE_DEL_RETO):
            for pa in t["pagos"].values():
                pe = t["pedidos"][pa["pedido_id"]]
                if pe.get("reto_id") == p[0] and pe["estado"] == "pendiente" and pa["estado"] == "pendiente":
                    self.fila = {"pedido_id": pe["id"], "pago_id": pa["id"], "metodo": pa["metodo"],
                                 "stripe_payment_intent_id": pa["stripe_payment_intent_id"], "vence_en": pa["vence_en"],
                                 "precio_centavos": pa["precio_centavos"], "comision_centavos": pa["comision_centavos"],
                                 "total_centavos": pa["total_centavos"]}
        elif n == norm(cobro_retos.SQL_COBROS_FALLIDOS_DEL_RETO):
            self.filas = [{"stripe_payment_intent_id": pa["stripe_payment_intent_id"]} for pa in t["pagos"].values()
                          if t["pedidos"][pa["pedido_id"]].get("reto_id") == p[0] and pa["estado"] == "fallido"
                          and pa["metodo"] == "tarjeta" and pa["stripe_payment_intent_id"]]
        elif n.startswith("INSERT INTO eventos_stripe"):
            if p[0] not in t["eventos"]:
                t["eventos"].append(p[0])
                self.fila = {"id": p[0]}
        else:
            return False
        return True

    @staticmethod
    def _validar(t, a):
        a["estado"] = "validado"
        t["flores"].setdefault(a["id"], 5)                  # el trigger real da las flores UNA sola vez
        t["retos"][a["reto_id"]]["estado"] = "completado"

    @staticmethod
    def _liberable(t, pa, ahora):
        return CursorFalso._liberable(t, pa, ahora)


# ---------------------------------------------------------------- entorno

@pytest.fixture
def mundo(monkeypatch):
    base, stripe = BaseR(), StripeFalso()
    for m in (compras, rp, reembolsos, webhook_stripe, liberacion):
        monkeypatch.setattr(m, "obtener_conexion", base.conexion)
    for m in (compras, cobro_retos):
        monkeypatch.setattr(m, "cliente_stripe", lambda: stripe)
    avisos = []
    monkeypatch.setattr(cobro_retos, "avisar_publicadora", lambda *a: avisos.append(a))
    monkeypatch.setattr(rp, "avisar_publicadora", lambda *a: avisos.append(a))
    base.estado["retos"][RETO] = {"titulo": "Pasar tickets a Excel", "publicado_por": PUBLICADORA, "compensacion": Decimal("150.00"),
                                  "estado": "asignado"}
    base.estado["aceptaciones"][ACEPT] = {"id": ACEPT, "reto_id": RETO, "usuaria_id": HACE_EL_RETO, "estado": "entregado"}
    base.estado["cuentas"][HACE_EL_RETO] = {"stripe_account_id": CUENTA, "estado": "verificada"}
    app = FastAPI()
    for r in (rp.router, compras.router, reembolsos.router):
        app.include_router(r)
    sesion = {"id": PUBLICADORA, "modo": "normal", "rol": "compradora"}
    app.dependency_overrides[dependencias.usuaria_compradora] = lambda: sesion
    app.dependency_overrides[dependencias.usuaria_actual] = lambda: sesion
    return type("M", (), {"c": TestClient(app), "base": base, "stripe": stripe, "avisos": avisos, "sesion": sesion})


def validar(m, clave=CLAVE, cuerpo=None, ruta=RUTA_VALIDAR):
    encabezados = {"Idempotency-Key": clave} if clave else {}
    return m.c.post(ruta, json=cuerpo, headers=encabezados) if cuerpo is not None else m.c.post(ruta, headers=encabezados)


def rechazar(m, clave=None):
    return m.c.post(RUTA_RECHAZAR, json={"motivo": "Faltan tickets del lunes"},
                    headers={"Idempotency-Key": clave} if clave else {})


def procesar(m, manejador, evento):
    """Corre un manejador de webhook en su propia transacción y la confirma (los avisos salen de inmediato)."""
    conexion = ConexionR(m.base)
    manejador(CursorR(conexion), evento)
    conexion.commit()


def pagado(m, id_intento="pi_test_1", total=TOTAL):
    procesar(m, compras.pago_confirmado, aviso("payment_intent.succeeded", id_intento, amount_received=total, currency="mxn",
                                               latest_charge="ch_test_1"))


def aceptacion(m):
    return m.base.estado["aceptaciones"][ACEPT]


# ================================================================ validar un reto con recompensa

def test_validar_crea_el_pedido_y_el_cobro_con_la_comision_a_cargo_de_quien_publico(mundo):
    r = validar(mundo)
    assert r.status_code == 200, r.text
    cuerpo = r.json()
    assert cuerpo["estado"] == "pendiente_de_pago" and cuerpo["flores_otorgadas"] == 0
    assert cuerpo["client_secret"] == "pi_test_1_secret_xyz" and cuerpo["metodo"] == "tarjeta"
    assert (cuerpo["precio_centavos"], cuerpo["comision_centavos"], cuerpo["total_centavos"]) == (15000, 1200, TOTAL)
    pedido, pago = unico(mundo.base.pedidos), unico(mundo.base.pagos)
    assert pedido["reto_id"] == RETO and pedido["publicacion_id"] is None
    assert pedido["compradora_id"] == PUBLICADORA and pedido["vendedora_id"] == HACE_EL_RETO
    assert pedido["monto"] == Decimal("150.00") and pedido["estado"] == "pendiente" and pago["estado"] == "pendiente"
    params, opciones = mundo.stripe.creados[0]
    assert params["amount"] == TOTAL and params["allowed_payment_method_types"] == ["card"]
    assert params["transfer_group"] == f"pedido_{pedido['id']}"
    assert opciones == {"idempotency_key": f"compra-{PUBLICADORA}-{CLAVE}"}


def test_al_validar_la_entrega_sigue_entregada_sin_flores_hasta_que_se_pague(mundo):
    validar(mundo)
    assert aceptacion(mundo)["estado"] == "entregado" and mundo.base.estado["flores"] == {}
    assert mundo.base.estado["retos"][RETO]["estado"] == "asignado" and mundo.avisos == []


def test_el_client_secret_no_se_guarda(mundo):
    validar(mundo)
    guardado = unico(mundo.base.ops)["respuesta"]
    assert "secret" not in str(guardado) and guardado["payment_intent_id"] == "pi_test_1"


def test_cuando_stripe_confirma_el_pago_la_entrega_se_valida_y_dan_las_flores(mundo):
    validar(mundo)
    pagado(mundo)
    assert aceptacion(mundo)["estado"] == "validado" and mundo.base.estado["flores"] == {ACEPT: 5}
    assert mundo.base.estado["retos"][RETO]["estado"] == "completado"
    assert unico(mundo.base.pedidos)["estado"] == "entregado" and unico(mundo.base.pagos)["estado"] == "pagado"
    (destino, asunto, texto), = mundo.avisos
    assert destino == HACE_EL_RETO and "validaron tu entrega" in asunto and "5 flores" in texto and "Pasar tickets a Excel" in texto


def test_un_aviso_repetido_del_pago_no_da_flores_ni_avisa_dos_veces(mundo):
    validar(mundo)
    pagado(mundo)
    antes = copy.deepcopy(mundo.base.estado)
    pagado(mundo)
    assert mundo.base.estado == antes and len(mundo.avisos) == 1


def test_un_pago_por_un_monto_distinto_no_valida_la_entrega(mundo, caplog):
    validar(mundo)
    with caplog.at_level(logging.ERROR):
        pagado(mundo, total=100)
    assert aceptacion(mundo)["estado"] == "entregado" and unico(mundo.base.pagos)["estado"] == "pendiente"


def test_si_la_entrega_ya_no_esta_pendiente_el_pago_queda_cobrado_y_se_deja_constancia(mundo, caplog):
    validar(mundo)
    aceptacion(mundo)["estado"] = "aceptado"                      # algo la movió mientras tanto
    with caplog.at_level(logging.ERROR):
        pagado(mundo)
    assert aceptacion(mundo)["estado"] == "aceptado" and mundo.base.estado["flores"] == {}
    assert unico(mundo.base.pagos)["estado"] == "pagado" and "se revisa a mano" in caplog.text and mundo.avisos == []


def test_al_publicar_un_reto_no_se_cobra_nada():
    """Publicar (POST /retos) no toca pedidos, pagos ni Stripe: el cobro vive solo en validar."""
    import inspect
    codigo = inspect.getsource(rp.publicar_reto) if hasattr(rp, "publicar_reto") else inspect.getsource(rp)[:inspect.getsource(rp).index("MIS RETOS PUBLICADOS")]
    for palabra in ("pedidos", "pagos", "stripe", "cobro_retos"):
        assert palabra not in codigo.lower().replace("pagos_", ""), palabra


# ================================================================ si el cobro falla

def test_si_stripe_no_responde_no_queda_nada_y_la_entrega_sigue_entregada(mundo):
    mundo.stripe.falla = True
    r = validar(mundo)
    assert r.status_code == 502 and "secreto" not in r.text
    assert mundo.base.pedidos == {} and mundo.base.pagos == {} and aceptacion(mundo)["estado"] == "entregado"
    mundo.stripe.falla = False
    assert validar(mundo, clave=CLAVE2).status_code == 200            # se puede intentar de nuevo


def test_pago_rechazado_deja_la_entrega_pendiente_de_pago_y_avisa_a_quien_publico(mundo):
    validar(mundo)
    procesar(mundo, compras.pago_fallido, aviso("payment_intent.payment_failed"))
    assert aceptacion(mundo)["estado"] == "entregado" and mundo.base.estado["flores"] == {}
    assert unico(mundo.base.pedidos)["estado"] == "fallido" and unico(mundo.base.pagos)["estado"] == "fallido"
    (destino, asunto, texto), = mundo.avisos
    assert destino == PUBLICADORA and "falta el pago" in asunto and "Pasar tickets a Excel" in texto
    assert "pendiente de pago" in texto


def test_un_aviso_repetido_de_pago_fallido_no_avisa_otra_vez(mundo):
    validar(mundo)
    procesar(mundo, compras.pago_fallido, aviso("payment_intent.payment_failed"))
    procesar(mundo, compras.pago_fallido, aviso("payment_intent.payment_failed"))
    assert len(mundo.avisos) == 1


def test_despues_de_un_pago_fallido_se_puede_validar_otra_vez_con_un_cobro_nuevo(mundo):
    validar(mundo)
    procesar(mundo, compras.pago_fallido, aviso("payment_intent.payment_failed"))
    r = validar(mundo, clave=CLAVE2)
    assert r.status_code == 200 and r.json()["payment_intent_id"] == "pi_test_2"
    assert len(mundo.base.pedidos) == 2 and mundo.stripe.cancelados == ["pi_test_1"]    # el viejo ya no se puede pagar después
    pagado(mundo, "pi_test_2")
    assert aceptacion(mundo)["estado"] == "validado"


def test_un_pago_tardio_de_un_cobro_que_ya_fallo_tambien_valida(mundo):
    validar(mundo)
    procesar(mundo, compras.pago_fallido, aviso("payment_intent.payment_failed"))
    pagado(mundo)                         # la tarjeta se reintentó en la misma hoja y sí pasó
    assert aceptacion(mundo)["estado"] == "validado" and unico(mundo.base.pedidos)["estado"] == "entregado"


def test_cobro_cancelado_avisa_solo_si_nadie_lo_cancelo_a_proposito(mundo):
    validar(mundo)
    pedido = unico(mundo.base.pedidos)["id"]
    assert mundo.c.post(f"/pagos/compras/{pedido}/cancelar").status_code == 200       # la que publicó cerró la hoja de pago
    procesar(mundo, compras.pago_cancelado, aviso("payment_intent.canceled"))          # y Stripe avisa después
    assert mundo.avisos == [] and aceptacion(mundo)["estado"] == "entregado"


def test_un_aviso_que_falla_despues_del_commit_no_deshace_el_pago(mundo, monkeypatch):
    validar(mundo)

    def roto(*a):
        raise RuntimeError("correo caído")
    monkeypatch.setattr(cobro_retos, "avisar_publicadora", roto)
    despues_del_commit.iniciar()
    procesar(mundo, compras.pago_confirmado, aviso("payment_intent.succeeded", amount_received=TOTAL, currency="mxn"))
    despues_del_commit.ejecutar()
    assert aceptacion(mundo)["estado"] == "validado"


# ================================================================ rechazar: no se cobra nada

def test_rechazar_sin_cobro_pendiente_no_toca_stripe(mundo):
    r = rechazar(mundo)
    assert r.status_code == 200 and aceptacion(mundo)["estado"] == "aceptado"
    assert mundo.stripe.creados == [] and mundo.stripe.cancelados == [] and mundo.base.pedidos == {}


def test_rechazar_cancela_el_cobro_con_tarjeta_que_estaba_esperando(mundo):
    validar(mundo)
    assert rechazar(mundo).status_code == 200
    assert mundo.stripe.cancelados == ["pi_test_1"] and aceptacion(mundo)["estado"] == "aceptado"
    assert unico(mundo.base.pedidos)["estado"] == "cancelado" and unico(mundo.base.pagos)["estado"] == "vencido"
    assert mundo.base.estado["flores"] == {}


def test_si_stripe_no_puede_cancelar_el_cobro_no_se_rechaza(mundo):
    validar(mundo)
    mundo.stripe.falla = True
    r = rechazar(mundo)
    assert r.status_code == 409 and aceptacion(mundo)["estado"] == "entregado"
    assert unico(mundo.base.pedidos)["estado"] == "pendiente"


def test_una_ficha_de_oxxo_pendiente_no_deja_rechazar(mundo):
    validar(mundo, cuerpo={"metodo": "oxxo", "nombre": "Ana Pérez", "correo": "ana@ejemplo.com"})
    r = rechazar(mundo)
    assert r.status_code == 409 and aceptacion(mundo)["estado"] == "entregado" and mundo.stripe.cancelados == []


def test_un_reto_ya_validado_no_se_rechaza(mundo):
    validar(mundo)
    pagado(mundo)
    assert rechazar(mundo).status_code == 409 and aceptacion(mundo)["estado"] == "validado"


def test_tras_rechazar_y_volver_a_entregar_se_cobra_una_sola_vez(mundo):
    validar(mundo)
    rechazar(mundo)
    aceptacion(mundo)["estado"] = "entregado"                       # la usuaria corrigió y volvió a entregar
    r = validar(mundo, clave=CLAVE2)
    assert r.status_code == 200 and r.json()["payment_intent_id"] == "pi_test_2"
    assert sum(1 for pe in mundo.base.pedidos.values() if pe["estado"] in ("pendiente", "entregado", "completado")) == 1


# ================================================================ reintentos y otras formas de pago

def test_volver_a_validar_con_un_cobro_pendiente_devuelve_el_mismo_sin_cobrar_otra_vez(mundo):
    primero = validar(mundo).json()
    segundo = validar(mundo, clave=CLAVE2).json()
    assert segundo["pedido_id"] == primero["pedido_id"] and segundo["payment_intent_id"] == "pi_test_1"
    assert segundo["client_secret"] == primero["client_secret"] and segundo["estado"] == "pendiente_de_pago"
    assert len(mundo.stripe.creados) == 1 and len(mundo.base.pedidos) == 1


def test_el_mismo_reintento_con_la_misma_clave_es_idempotente(mundo):
    primero = validar(mundo)
    repetido = validar(mundo)
    assert repetido.status_code == 200
    assert repetido.json()["pedido_id"] == primero.json()["pedido_id"] and repetido.json()["client_secret"]
    assert len(mundo.stripe.creados) == 1


def test_un_reto_con_recompensa_pide_idempotency_key(mundo):
    r = validar(mundo, clave=None)
    assert r.status_code == 422 and mundo.base.pedidos == {} and mundo.stripe.creados == []


def test_con_los_pagos_apagados_no_se_valida_un_reto_pagado(mundo, monkeypatch):
    monkeypatch.delenv("STRIPE_SECRET_KEY")
    r = validar(mundo)
    assert r.status_code == 503 and aceptacion(mundo)["estado"] == "entregado" and mundo.base.pedidos == {}


def test_oxxo_pide_nombre_y_correo_y_devuelve_la_ficha(mundo):
    assert validar(mundo, cuerpo={"metodo": "oxxo"}).status_code == 422
    r = validar(mundo, cuerpo={"metodo": "oxxo", "nombre": "Ana Pérez", "correo": "ana@ejemplo.com"}, clave=CLAVE2)
    assert r.status_code == 200, r.text
    ficha = r.json()["instrucciones"]
    assert ficha["tipo"] == "oxxo" and ficha["referencia"] and r.json()["estado"] == "pendiente_de_pago"
    guardado = str(unico(mundo.base.ops)) + str(mundo.base.pagos)
    assert "ana@ejemplo.com" not in guardado and "Ana Pérez" not in guardado


def test_la_ficha_de_oxxo_vencida_deja_la_entrega_pendiente_y_avisa(mundo):
    validar(mundo, cuerpo={"metodo": "oxxo", "nombre": "Ana Pérez", "correo": "ana@ejemplo.com"})
    procesar(mundo, compras.pago_fallido, aviso("payment_intent.payment_failed"))
    assert unico(mundo.base.pedidos)["estado"] == "vencido" and aceptacion(mundo)["estado"] == "entregado"
    (destino, _asunto, texto), = mundo.avisos
    assert destino == PUBLICADORA and "venció" in texto


def test_oxxo_pagado_valida_la_entrega(mundo):
    validar(mundo, cuerpo={"metodo": "oxxo", "nombre": "Ana Pérez", "correo": "ana@ejemplo.com"})
    pagado(mundo)
    assert aceptacion(mundo)["estado"] == "validado"


@pytest.mark.parametrize("cuerpo", [{"metodo": "bitcoin"}, {"metodo": ""}])
def test_un_metodo_de_pago_que_no_existe_da_422(mundo, cuerpo):
    assert validar(mundo, cuerpo=cuerpo).status_code == 422 and mundo.stripe.creados == []


# ================================================================ reto sin recompensa y quién puede validar

@pytest.mark.parametrize("compensacion", [Decimal("0.00"), Decimal("0")])
def test_un_reto_sin_recompensa_se_valida_al_instante_como_siempre(mundo, compensacion):
    mundo.base.estado["retos"][RETO]["compensacion"] = compensacion
    r = validar(mundo, clave=None)
    assert r.status_code == 200 and r.json() == {"aceptacion_id": ACEPT, "estado": "validado", "flores_otorgadas": 5}
    assert aceptacion(mundo)["estado"] == "validado" and mundo.stripe.creados == [] and mundo.base.pedidos == {}
    assert mundo.avisos and mundo.avisos[0][0] == HACE_EL_RETO


def test_validar_un_reto_ya_pagado_y_validado_responde_igual_sin_cobrar(mundo):
    validar(mundo)
    pagado(mundo)
    r = validar(mundo, clave=CLAVE2)
    assert r.status_code == 200 and r.json()["estado"] == "validado" and len(mundo.stripe.creados) == 1


def test_solo_quien_publico_el_reto_lo_valida_y_lo_paga(mundo):
    mundo.sesion["id"] = OTRA
    assert validar(mundo).status_code == 404 and mundo.stripe.creados == [] and mundo.base.pedidos == {}


def test_una_entrega_que_no_se_ha_enviado_no_se_cobra(mundo):
    aceptacion(mundo)["estado"] = "aceptado"
    assert validar(mundo).status_code == 409 and mundo.stripe.creados == []


# ================================================================ la webhook de verdad: avisos hasta después del commit

def _evento(tipo, id_evento, **objeto):
    return {"id": id_evento, "type": tipo, "livemode": False, "data": {"object": {"id": "pi_test_1", **objeto}}}


def test_el_correo_sale_hasta_que_el_commit_del_webhook_quedo(mundo):
    validar(mundo)
    visto = {}

    def al_avisar(*a):
        visto["estado_guardado"] = copy.deepcopy(mundo.base.estado["aceptaciones"][ACEPT]["estado"])
        mundo.avisos.append(a)
    cobro_retos.avisar_publicadora = al_avisar
    r = webhook_stripe._procesar(_evento("payment_intent.succeeded", "evt_1", amount_received=TOTAL, currency="mxn"))
    assert r == {"recibido": True} and visto["estado_guardado"] == "validado"      # al salir el correo, ya estaba guardado


def test_si_el_manejador_falla_no_sale_ningun_correo_y_stripe_reintenta(mundo, monkeypatch):
    validar(mundo)

    def malo(cur, evento):
        compras.pago_confirmado(cur, evento)
        raise RuntimeError("se cayó la base")
    monkeypatch.setitem(webhook_stripe.MANEJADORES, "payment_intent.succeeded", malo)
    with pytest.raises(HTTPException) as e:
        webhook_stripe._procesar(_evento("payment_intent.succeeded", "evt_2", amount_received=TOTAL, currency="mxn"))
    assert e.value.status_code == 500 and mundo.avisos == [] and aceptacion(mundo)["estado"] == "entregado"
    assert "evt_2" not in mundo.base.estado["eventos"]                                # nada quedó a medias
    assert getattr(despues_del_commit._hilo, "cola", None) is None


def test_un_evento_duplicado_no_manda_otro_correo(mundo):
    validar(mundo)
    ev = _evento("payment_intent.succeeded", "evt_3", amount_received=TOTAL, currency="mxn")
    webhook_stripe._procesar(ev)
    assert webhook_stripe._procesar(ev) == {"recibido": True, "duplicado": True} and len(mundo.avisos) == 1


# ================================================================ después del cobro: pago a quien hizo el reto y reembolsos

def test_el_pago_de_un_reto_se_transfiere_a_quien_lo_hizo_solo_el_precio(mundo):
    validar(mundo)
    pagado(mundo)
    pago = unico(mundo.base.pagos)
    assert pago["retenido_hasta"] - pago["pagado_en"] == timedelta(days=2)              # quien hace su primer reto espera 2 días
    stripe_lib = StripeLiberacion()
    resultado = liberacion.liberar_pagos(stripe_lib, pago["retenido_hasta"] + timedelta(minutes=1))
    assert resultado["liberados"] == 1
    params, _ = stripe_lib.creadas[0]
    assert params["amount"] == 15000 and params["destination"] == CUENTA and params["source_transaction"] == "ch_test_1"
    assert params["transfer_group"] == f"pedido_{unico(mundo.base.pedidos)['id']}"
    assert unico(mundo.base.pedidos)["estado"] == "completado" and unico(mundo.base.pagos)["estado"] == "liberado"


def test_sin_cuenta_verificada_el_pago_del_reto_espera_como_cualquier_venta(mundo):
    mundo.base.estado["cuentas"][HACE_EL_RETO]["estado"] = "pendiente"
    validar(mundo)
    pagado(mundo)
    pago = unico(mundo.base.pagos)
    stripe_lib = StripeLiberacion()
    resultado = liberacion.liberar_pagos(stripe_lib, pago["retenido_hasta"] + timedelta(minutes=1))
    assert resultado["en_espera_de_cuenta"] == 1 and stripe_lib.creadas == [] and unico(mundo.base.pagos)["estado"] == "pagado"


def test_quien_publico_puede_pedir_reembolso_de_un_reto_pagado_con_las_reglas_de_13_10a(mundo):
    validar(mundo)
    pagado(mundo)
    pedido = unico(mundo.base.pedidos)["id"]
    r = mundo.c.post(f"/pagos/compras/{pedido}/reembolso", json={"motivo": "arrepentimiento"})
    assert r.status_code == 200 and r.json()["estado"] == "solicitado", r.text
    assert unico(mundo.base.pagos)["reembolso_en_curso"] is True                   # mientras se revisa, no se transfiere
    stripe_lib = StripeLiberacion()
    pago = unico(mundo.base.pagos)
    assert liberacion.liberar_pagos(stripe_lib, pago["retenido_hasta"] + timedelta(days=1))["revisados"] == 0


def test_quien_hizo_el_reto_no_puede_pedir_reembolso_del_pago(mundo):
    validar(mundo)
    pagado(mundo)
    pedido = unico(mundo.base.pedidos)["id"]
    mundo.sesion["id"] = HACE_EL_RETO
    assert mundo.c.post(f"/pagos/compras/{pedido}/reembolso", json={"motivo": "arrepentimiento"}).status_code == 404


def test_un_pago_de_reto_en_oxxo_no_se_puede_reembolsar(mundo):
    validar(mundo, cuerpo={"metodo": "oxxo", "nombre": "Ana Pérez", "correo": "ana@ejemplo.com"})
    pagado(mundo)
    pedido = unico(mundo.base.pedidos)["id"]
    assert mundo.c.post(f"/pagos/compras/{pedido}/reembolso", json={"motivo": "arrepentimiento"}).status_code == 409


# ---------------------------------------------------------------- desglose y estado del pago (13.13b)

RUTA_DESGLOSE = f"/retos/aceptaciones/{ACEPT}/desglose"


def test_el_desglose_de_la_entrega_trae_recompensa_comision_y_total(mundo):
    r = mundo.c.get(RUTA_DESGLOSE)
    assert r.status_code == 200, r.text
    d = r.json()
    assert (d["precio_centavos"], d["comision_centavos"], d["total_centavos"]) == (15000, 1200, TOTAL)
    assert d["comision_porcentaje"] == 8.0 and d["moneda"] == "MXN"
    assert "tarjeta" in d["metodos"] and "oxxo" in d["metodos"]


def test_el_desglose_de_un_reto_sin_recompensa_es_cero_y_sin_metodos(mundo):
    mundo.base.estado["retos"][RETO]["compensacion"] = Decimal("0")
    d = mundo.c.get(RUTA_DESGLOSE).json()
    assert (d["precio_centavos"], d["comision_centavos"], d["total_centavos"], d["metodos"]) == (0, 0, 0, [])


def test_solo_quien_publico_el_reto_ve_el_desglose(mundo):
    mundo.sesion["id"] = OTRA
    assert mundo.c.get(RUTA_DESGLOSE).status_code == 404


def test_el_desglose_no_crea_ningun_cobro(mundo):
    mundo.c.get(RUTA_DESGLOSE)
    assert mundo.base.estado["pedidos"] == {} and mundo.base.estado["pagos"] == {}