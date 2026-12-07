"""Pago a la vendedora (issue 13.9): retención de 2 días a las vendedoras nuevas y la tarea que transfiere el dinero.

No llama a Stripe ni usa la base real: usa la base en memoria de test_compras.py y un Stripe falso. Las fechas son
SIMULADAS: la hora de la corrida (`ahora`) se pasa a `liberar_pagos`, así que no hace falta esperar días.
"""
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import compras
import liberacion
from test_compras import (COMPRADORA, PUBLICABLE, SECRETA, VENDEDORA, WEBHOOK, BaseFalsa, ConexionFalsa, ObjetoStripe,
                          aviso, procesar)

T0 = datetime(2026, 11, 2, 15, 0, tzinfo=timezone.utc)      # cuando se confirma el pago
DOS_DIAS = timedelta(days=2)
CUENTA = "acct_test_vendedora"
OTRA = "55555555-5555-5555-5555-555555555555"
LLAVE = "k" * 32


# ---------------------------------------------------------------- Stripe falso (cargos y transferencias)

class StripeLiberacion:
    def __init__(self):
        self.disponible_en = {}      # cargo -> cuándo está disponible el dinero (si no está, ya lo está)
        self.cargos_especiales = {}  # cargo -> campos extra (refunded, disputed)
        self.transferencias = []     # las que Stripe tiene (dicts)
        self.creadas = []            # (params, options) de cada creación DE VERDAD
        self.por_clave = {}
        self.falla = False
        self.charges = self
        self.transfers = self

    # charges
    def retrieve(self, cargo, params=None):
        assert params == {"expand": ["balance_transaction"]}
        if self.falla:
            raise RuntimeError("Stripe caído: sk_test_secreto")
        cuando = self.disponible_en.get(cargo, T0 - timedelta(days=30))
        return ObjetoStripe({"id": cargo, **self.cargos_especiales.get(cargo, {}),
                             "balance_transaction": ObjetoStripe({"available_on": int(cuando.timestamp())})})

    # transfers
    def list(self, params):
        if self.falla:
            raise RuntimeError("Stripe caído")
        assert set(params) == {"transfer_group", "limit"}
        return ObjetoStripe({"data": [ObjetoStripe(t) for t in self.transferencias
                                      if t["transfer_group"] == params["transfer_group"]]})

    def create(self, params, options=None):
        if self.falla:
            raise RuntimeError("Stripe caído")
        clave = (options or {}).get("idempotency_key")
        if clave in self.por_clave:
            return ObjetoStripe(self.por_clave[clave])
        t = {"id": f"tr_test_{len(self.creadas) + 1}", "amount": params["amount"], "destination": params["destination"],
             "transfer_group": params["transfer_group"], "reversed": False}
        self.creadas.append((params, options))
        self.transferencias.append(t)
        self.por_clave[clave] = t
        return ObjetoStripe(t)


# ---------------------------------------------------------------- entorno

@pytest.fixture
def mundo(monkeypatch):
    base, stripe = BaseFalsa(), StripeLiberacion()
    monkeypatch.setattr(liberacion, "obtener_conexion", base.conexion)
    avisos = []
    monkeypatch.setattr(liberacion, "avisar_publicadora", lambda *a: avisos.append(a))
    base.estado["cuentas"][VENDEDORA] = {"stripe_account_id": CUENTA, "estado": "verificada"}
    return type("M", (), {"base": base, "stripe": stripe, "avisos": avisos})


def nuevo_pago(base, estado="pagado", retenido_hasta=T0 + DOS_DIAS, vendedora=VENDEDORA, publicacion=True, cargo="ch_test_1",
               precio=25000, pedido_estado="entregado", **extra):
    """Un pedido con su pago ya en el estado dado, directo en la base falsa."""
    pedido_id, pago_id = str(uuid.uuid4()), str(uuid.uuid4())
    base.estado["pedidos"][pedido_id] = {"id": pedido_id, "compradora_id": COMPRADORA, "vendedora_id": vendedora,
                                         "publicacion_id": "pub" if publicacion else None, "estado": pedido_estado}
    base.estado["pagos"][pago_id] = {
        "id": pago_id, "pedido_id": pedido_id, "metodo": "tarjeta", "estado": estado, "precio_centavos": precio,
        "comision_centavos": precio * 8 // 100, "total_centavos": precio + precio * 8 // 100,
        "stripe_payment_intent_id": f"pi_{pago_id[:8]}", "stripe_charge_id": cargo, "horas": 0, "vence_en": None,
        "retenido_hasta": retenido_hasta, "reembolso_en_curso": False, "stripe_transfer_id": None,
        "aviso_cuenta_en": None, "liberacion_revisada_en": None, "pagado_en": T0, "liberado_en": None,
        "reembolsado_en": None, "stripe_refund_id": None, "tarifa_pasarela_centavos": None, **extra}
    return pedido_id, pago_id


def con_historial(base, ventas, vendedora=VENDEDORA, pago="liberado", pedido="completado"):
    for _ in range(ventas):
        nuevo_pago(base, estado=pago, pedido_estado=pedido, vendedora=vendedora, stripe_transfer_id="tr_vieja")


def correr(mundo, ahora, **kw):
    return liberacion.liberar_pagos(mundo.stripe, ahora, **kw)


# ---------------------------------------------------------------- retención al confirmarse el pago

@pytest.fixture
def confirmar(mundo, monkeypatch):
    """Confirma (como lo haría el webhook) un pago pendiente nuevo de VENDEDORA el día T0 y devuelve el pago ya guardado."""
    monkeypatch.setattr(compras, "_ahora", lambda: T0)

    def _confirmar(vendedora=VENDEDORA):
        pedido_id, pago_id = nuevo_pago(mundo.base, estado="pendiente", retenido_hasta=None, vendedora=vendedora,
                                        pedido_estado="pendiente", cargo=None)
        pago = mundo.base.pagos[pago_id]
        pago["total_centavos"] = 27000
        procesar(mundo, compras.pago_confirmado,
                 aviso("payment_intent.succeeded", pago["stripe_payment_intent_id"], amount_received=27000,
                       currency="mxn", latest_charge="ch_test_9"))
        return mundo.base.pagos[pago_id], mundo.base.pedidos[pedido_id]
    return _confirmar


def test_vendedora_nueva_espera_2_dias_desde_la_confirmacion(mundo, confirmar):
    pago, pedido = confirmar()
    assert pago["estado"] == "pagado" and pedido["estado"] == "entregado"
    assert pago["pagado_en"] == T0
    assert pago["retenido_hasta"] == T0 + DOS_DIAS


@pytest.mark.parametrize("ventas", [0, 1, 2])
def test_con_menos_de_3_ventas_completadas_sigue_siendo_nueva(mundo, confirmar, ventas):
    con_historial(mundo.base, ventas)
    pago, _ = confirmar()
    assert pago["retenido_hasta"] == T0 + DOS_DIAS


@pytest.mark.parametrize("ventas", [3, 7])
def test_con_3_o_mas_ventas_queda_disponible_de_inmediato(mundo, confirmar, ventas):
    con_historial(mundo.base, ventas)
    pago, _ = confirmar()
    assert pago["retenido_hasta"] == T0          # no espera: solo falta que el dinero esté en el saldo


def test_las_ventas_con_reclamo_no_cuentan_para_el_historial(mundo, confirmar):
    con_historial(mundo.base, 2)
    con_historial(mundo.base, 5, pago="reembolsado", pedido="reembolsado")       # reclamos: devueltas a la compradora
    con_historial(mundo.base, 5, pago="pagado", pedido="entregado")             # todavía sin completar
    pago, _ = confirmar()
    assert pago["retenido_hasta"] == T0 + DOS_DIAS


def test_el_historial_es_de_cada_vendedora(mundo, confirmar):
    con_historial(mundo.base, 5, vendedora=OTRA)
    pago, _ = confirmar()
    assert pago["retenido_hasta"] == T0 + DOS_DIAS


def test_un_aviso_repetido_no_cambia_la_fecha(mundo, confirmar, monkeypatch):
    pago, _ = confirmar()
    monkeypatch.setattr(compras, "_ahora", lambda: T0 + timedelta(days=5))
    procesar(mundo, compras.pago_confirmado,
             aviso("payment_intent.succeeded", pago["stripe_payment_intent_id"], amount_received=27000, currency="mxn"))
    assert mundo.base.pagos[pago["id"]]["retenido_hasta"] == T0 + DOS_DIAS


# ---------------------------------------------------------------- la tarea: antes y después del plazo

def test_antes_del_plazo_no_transfiere(mundo):
    _, pago_id = nuevo_pago(mundo.base)
    r = correr(mundo, T0 + DOS_DIAS - timedelta(seconds=1))
    assert r["revisados"] == 0 and mundo.stripe.creadas == []
    assert mundo.base.pagos[pago_id]["estado"] == "pagado"


def test_despues_del_plazo_transfiere_solo_el_precio_sin_la_comision(mundo):
    pedido_id, pago_id = nuevo_pago(mundo.base)
    r = correr(mundo, T0 + DOS_DIAS)
    assert r == {"revisados": 1, "liberados": 1, "en_espera_de_cuenta": 0, "aun_no_disponibles": 0, "con_error": 0}
    (params, opciones), = mundo.stripe.creadas
    assert params["amount"] == 25000 and params["amount"] != mundo.base.pagos[pago_id]["total_centavos"]
    assert params["currency"] == "mxn" and params["destination"] == CUENTA
    assert params["source_transaction"] == "ch_test_1"
    assert params["transfer_group"] == f"pedido_{pedido_id}"
    assert params["metadata"] == {"pedido_id": pedido_id, "pago_id": pago_id, "descuento_centavos": "0"}
    assert opciones == {"idempotency_key": f"liberar-{pago_id}"}
    pago, pedido = mundo.base.pagos[pago_id], mundo.base.pedidos[pedido_id]
    assert pago["estado"] == "liberado" and pago["stripe_transfer_id"] == "tr_test_1"
    assert pago["liberado_en"] == T0 + DOS_DIAS
    assert pedido["estado"] == "completado"


def test_la_vendedora_con_historial_cobra_en_cuanto_el_dinero_esta_disponible(mundo):
    nuevo_pago(mundo.base, retenido_hasta=T0)
    assert correr(mundo, T0)["liberados"] == 1


def test_una_liberada_cuenta_despues_para_el_historial(mundo, confirmar):
    for _ in range(3):
        nuevo_pago(mundo.base, retenido_hasta=T0, cargo="ch_test_x")
    correr(mundo, T0)
    pago, _ = confirmar()
    assert pago["retenido_hasta"] == T0           # ya tiene 3 ventas completadas por la tarea


# ---------------------------------------------------------------- reembolso en curso

def test_con_reembolso_en_curso_no_transfiere_ni_llama_a_stripe(mundo):
    _, pago_id = nuevo_pago(mundo.base, reembolso_en_curso=True)
    r = correr(mundo, T0 + 10 * DOS_DIAS)
    assert r["revisados"] == 0 and mundo.stripe.creadas == [] and mundo.stripe.transferencias == []
    assert mundo.base.pagos[pago_id]["estado"] == "pagado"


def test_al_terminar_el_reembolso_en_curso_vuelve_a_poder_transferirse(mundo):
    _, pago_id = nuevo_pago(mundo.base, reembolso_en_curso=True)
    correr(mundo, T0 + 10 * DOS_DIAS)
    mundo.base.estado["pagos"][pago_id]["reembolso_en_curso"] = False        # se canceló el reembolso
    assert correr(mundo, T0 + 10 * DOS_DIAS)["liberados"] == 1


@pytest.mark.parametrize("estado", ["reembolsado", "pendiente", "vencido", "fallido"])
def test_solo_se_transfieren_pagos_pagados(mundo, estado):
    nuevo_pago(mundo.base, estado=estado)
    assert correr(mundo, T0 + 10 * DOS_DIAS)["revisados"] == 0 and mundo.stripe.creadas == []


# ---------------------------------------------------------------- vendedora sin verificar

@pytest.mark.parametrize("cuenta", [None, "sin_verificar", "pendiente"])
def test_sin_cuenta_verificada_el_pago_espera_y_se_le_avisa(mundo, cuenta):
    mundo.base.estado["cuentas"].clear()
    if cuenta:
        mundo.base.estado["cuentas"][VENDEDORA] = {"stripe_account_id": CUENTA, "estado": cuenta}
    _, pago_id = nuevo_pago(mundo.base)
    r = correr(mundo, T0 + DOS_DIAS)
    assert r["en_espera_de_cuenta"] == 1 and r["liberados"] == 0
    assert mundo.stripe.creadas == [] and mundo.stripe.transferencias == []
    assert mundo.base.pagos[pago_id]["estado"] == "pagado"
    (aviso_enviado,) = mundo.avisos
    assert aviso_enviado[0] == VENDEDORA and aviso_enviado[1] == liberacion.ASUNTO_CUENTA
    assert "Cobros" in aviso_enviado[2] and "25000" not in aviso_enviado[2]       # sin montos en el correo


def test_el_aviso_se_manda_una_sola_vez_por_pago(mundo):
    mundo.base.estado["cuentas"].clear()
    nuevo_pago(mundo.base)
    for hora in range(5):
        correr(mundo, T0 + DOS_DIAS + timedelta(hours=hora))
    assert len(mundo.avisos) == 1


def test_varios_pagos_de_la_misma_vendedora_mandan_un_solo_correo(mundo):
    mundo.base.estado["cuentas"].clear()
    for _ in range(3):
        nuevo_pago(mundo.base)
    r = correr(mundo, T0 + DOS_DIAS)
    assert r["en_espera_de_cuenta"] == 3 and len(mundo.avisos) == 1


def test_al_verificarse_la_cuenta_el_pago_que_esperaba_se_transfiere(mundo):
    mundo.base.estado["cuentas"].clear()
    _, pago_id = nuevo_pago(mundo.base)
    correr(mundo, T0 + DOS_DIAS)
    mundo.base.estado["cuentas"][VENDEDORA] = {"stripe_account_id": CUENTA, "estado": "verificada"}
    r = correr(mundo, T0 + DOS_DIAS + timedelta(hours=1))
    assert r["liberados"] == 1 and mundo.base.pagos[pago_id]["estado"] == "liberado"
    assert len(mundo.avisos) == 1                         # no se le avisa otra vez


def test_la_cuenta_de_otra_vendedora_no_sirve(mundo):
    mundo.base.estado["cuentas"].clear()
    mundo.base.estado["cuentas"][OTRA] = {"stripe_account_id": "acct_otra", "estado": "verificada"}
    nuevo_pago(mundo.base)
    correr(mundo, T0 + DOS_DIAS)
    assert mundo.stripe.creadas == []


# ---------------------------------------------------------------- idempotencia

def test_nunca_se_paga_dos_veces_el_mismo_pedido(mundo):
    nuevo_pago(mundo.base)
    for hora in range(4):
        correr(mundo, T0 + DOS_DIAS + timedelta(hours=hora))
    assert len(mundo.stripe.creadas) == 1


def test_si_stripe_ya_transfirio_pero_la_base_no_lo_guardo_se_adopta_esa_transferencia(mundo):
    pedido_id, pago_id = nuevo_pago(mundo.base)
    mundo.stripe.transferencias.append({"id": "tr_ya_hecha", "amount": 25000, "destination": CUENTA,
                                        "transfer_group": f"pedido_{pedido_id}", "reversed": False})
    assert correr(mundo, T0 + DOS_DIAS)["liberados"] == 1
    assert mundo.stripe.creadas == []                      # no se creó otra: serían dos pagos por el mismo pedido
    pago = mundo.base.pagos[pago_id]
    assert pago["estado"] == "liberado" and pago["stripe_transfer_id"] == "tr_ya_hecha"


def test_una_transferencia_revertida_o_de_otro_monto_no_se_adopta(mundo):
    pedido_id, _ = nuevo_pago(mundo.base)
    grupo = f"pedido_{pedido_id}"
    mundo.stripe.transferencias += [
        {"id": "tr_revertida", "amount": 25000, "destination": CUENTA, "transfer_group": grupo, "reversed": True},
        {"id": "tr_otro_monto", "amount": 100, "destination": CUENTA, "transfer_group": grupo, "reversed": False},
        {"id": "tr_otra_cuenta", "amount": 25000, "destination": "acct_otra", "transfer_group": grupo, "reversed": False}]
    correr(mundo, T0 + DOS_DIAS)
    assert len(mundo.stripe.creadas) == 1


def test_un_pago_ya_liberado_no_se_vuelve_a_tocar(mundo):
    _, pago_id = nuevo_pago(mundo.base, estado="liberado", stripe_transfer_id="tr_vieja", pedido_estado="completado")
    r = correr(mundo, T0 + 10 * DOS_DIAS)
    assert r["revisados"] == 0 and mundo.stripe.creadas == []


def test_si_otra_corrida_ya_lo_pago_se_omite(mundo):
    """Dos corridas a la vez: la que llega segundo ya no encuentra el pago listo (en PostgreSQL, además, SKIP LOCKED
    salta el que la otra tiene bloqueado) y no hace nada."""
    _, pago_id = nuevo_pago(mundo.base)
    correr(mundo, T0 + DOS_DIAS)
    tarde = liberacion._liberar_uno(ConexionFalsa(mundo.base), mundo.stripe, pago_id, T0 + DOS_DIAS)
    assert tarde == ("omitido", None)
    assert len(mundo.stripe.creadas) == 1


# ---------------------------------------------------------------- lo que la vendedora debe por reembolsos (13.10a)

def con_deuda(base, centavos, vendedora=VENDEDORA, creado=0):
    did = str(uuid.uuid4())
    base.estado["descuentos"][did] = {"id": did, "vendedora_id": vendedora, "reembolso_id": str(uuid.uuid4()),
                                      "monto_centavos": centavos, "saldo_centavos": centavos, "creado_en": creado}
    return did


def test_la_deuda_por_reembolsos_se_descuenta_del_pago(mundo):
    deuda = con_deuda(mundo.base, 3000)
    nuevo_pago(mundo.base)
    correr(mundo, T0 + DOS_DIAS)
    (params, _), = mundo.stripe.creadas
    assert params["amount"] == 22000 and params["metadata"]["descuento_centavos"] == "3000"
    assert mundo.base.estado["descuentos"][deuda]["saldo_centavos"] == 0


def test_si_la_deuda_es_mayor_que_el_precio_no_se_transfiere_y_queda_el_resto(mundo):
    deuda = con_deuda(mundo.base, 30000)
    pedido_id, pago_id = nuevo_pago(mundo.base)
    r = correr(mundo, T0 + DOS_DIAS)
    assert r["liberados"] == 1 and mundo.stripe.creadas == []
    assert mundo.base.estado["descuentos"][deuda]["saldo_centavos"] == 5000
    pago = mundo.base.pagos[pago_id]
    assert pago["estado"] == "liberado" and pago["stripe_transfer_id"] is None
    assert mundo.base.pedidos[pedido_id]["estado"] == "completado"


def test_se_descuenta_primero_la_deuda_mas_vieja(mundo):
    vieja, nueva = con_deuda(mundo.base, 20000, creado=1), con_deuda(mundo.base, 20000, creado=2)
    nuevo_pago(mundo.base)
    correr(mundo, T0 + DOS_DIAS)
    assert mundo.stripe.creadas == []                                    # 25000 de precio: se come toda la deuda de 20000 y 5000 de la otra
    assert mundo.base.estado["descuentos"][vieja]["saldo_centavos"] == 0
    assert mundo.base.estado["descuentos"][nueva]["saldo_centavos"] == 15000


def test_la_deuda_de_otra_vendedora_no_se_descuenta(mundo):
    deuda = con_deuda(mundo.base, 3000, vendedora=OTRA)
    nuevo_pago(mundo.base)
    correr(mundo, T0 + DOS_DIAS)
    assert mundo.stripe.creadas[0][0]["amount"] == 25000
    assert mundo.base.estado["descuentos"][deuda]["saldo_centavos"] == 3000


def test_con_deuda_se_adopta_la_transferencia_ya_hecha_por_el_monto_descontado(mundo):
    con_deuda(mundo.base, 3000)
    pedido_id, pago_id = nuevo_pago(mundo.base)
    mundo.stripe.transferencias.append({"id": "tr_ya_hecha", "amount": 22000, "destination": CUENTA,
                                        "transfer_group": f"pedido_{pedido_id}", "reversed": False})
    correr(mundo, T0 + DOS_DIAS)
    assert mundo.stripe.creadas == [] and mundo.base.pagos[pago_id]["stripe_transfer_id"] == "tr_ya_hecha"


def test_si_stripe_falla_la_deuda_no_se_descuenta(mundo):
    deuda = con_deuda(mundo.base, 3000)
    nuevo_pago(mundo.base)
    mundo.stripe.falla = True
    correr(mundo, T0 + DOS_DIAS)
    assert mundo.base.estado["descuentos"][deuda]["saldo_centavos"] == 3000


# ---------------------------------------------------------------- dinero disponible en el saldo

def test_si_el_dinero_aun_no_esta_disponible_en_el_saldo_espera(mundo):
    _, pago_id = nuevo_pago(mundo.base, retenido_hasta=T0, cargo="ch_oxxo")
    mundo.stripe.disponible_en["ch_oxxo"] = T0 + timedelta(days=4)          # OXXO: hasta 4 días hábiles
    r = correr(mundo, T0 + DOS_DIAS)
    assert r["aun_no_disponibles"] == 1 and mundo.stripe.creadas == []
    assert mundo.base.pagos[pago_id]["estado"] == "pagado" and mundo.avisos == []
    assert correr(mundo, T0 + timedelta(days=4))["liberados"] == 1           # ya disponible: sale


@pytest.mark.parametrize("campo", ["refunded", "disputed"])
def test_un_cargo_reembolsado_o_en_disputa_no_se_transfiere(mundo, campo):
    nuevo_pago(mundo.base)
    mundo.stripe.cargos_especiales["ch_test_1"] = {campo: True}
    r = correr(mundo, T0 + DOS_DIAS)
    assert r["liberados"] == 0 and mundo.stripe.creadas == []


def test_sin_cargo_guardado_no_se_transfiere_y_queda_para_revisar(mundo):
    _, pago_id = nuevo_pago(mundo.base, cargo=None)
    r = correr(mundo, T0 + DOS_DIAS)
    assert r["con_error"] == 1 and mundo.stripe.creadas == []
    assert mundo.base.pagos[pago_id]["estado"] == "pagado"


# ---------------------------------------------------------------- fallas y lotes

def test_si_stripe_falla_el_pago_sigue_pagado_y_se_reintenta(mundo, caplog):
    _, pago_id = nuevo_pago(mundo.base)
    mundo.stripe.falla = True
    r = correr(mundo, T0 + DOS_DIAS)
    assert r["con_error"] == 1 and r["liberados"] == 0
    assert mundo.base.pagos[pago_id]["estado"] == "pagado" and mundo.base.pagos[pago_id]["stripe_transfer_id"] is None
    assert "sk_test_secreto" not in caplog.text and CUENTA not in caplog.text       # ni la clave ni la cuenta al log
    mundo.stripe.falla = False
    assert correr(mundo, T0 + DOS_DIAS + timedelta(hours=1))["liberados"] == 1


def test_un_pago_con_problema_no_detiene_a_los_demas(mundo):
    nuevo_pago(mundo.base, cargo=None)
    nuevo_pago(mundo.base, cargo="ch_test_2")
    r = correr(mundo, T0 + DOS_DIAS)
    assert r["con_error"] == 1 and r["liberados"] == 1


def test_los_pagos_atorados_no_impiden_pagar_a_los_demas(mundo):
    """Con límite de 1 por corrida, el pago atorado (sin cuenta) pasa al final de la fila y el siguiente sí se paga."""
    mundo.base.estado["cuentas"][OTRA] = {"stripe_account_id": "acct_otra", "estado": "pendiente"}
    nuevo_pago(mundo.base, vendedora=OTRA, retenido_hasta=T0)                       # el más viejo, atorado
    _, bueno = nuevo_pago(mundo.base, retenido_hasta=T0 + timedelta(hours=1))
    assert correr(mundo, T0 + DOS_DIAS, limite=1)["en_espera_de_cuenta"] == 1
    assert correr(mundo, T0 + DOS_DIAS, limite=1)["liberados"] == 1
    assert mundo.base.pagos[bueno]["estado"] == "liberado"


def test_un_pedido_de_reto_se_libera_igual_que_uno_de_publicacion(mundo):
    """13.13a: los retos con recompensa se cobran al validar la entrega y se pagan con las mismas reglas (solo el precio)."""
    _, pago = nuevo_pago(mundo.base, publicacion=False)
    assert correr(mundo, T0 + 10 * DOS_DIAS)["liberados"] == 1
    assert mundo.stripe.creadas[0][0]["amount"] == 25000            # el precio, sin la comisión
    assert mundo.base.pagos[pago]["estado"] == "liberado"


def test_un_pedido_que_no_esta_entregado_no_se_libera(mundo):
    nuevo_pago(mundo.base, pedido_estado="reembolsado")
    assert correr(mundo, T0 + 10 * DOS_DIAS)["revisados"] == 0


# ---------------------------------------------------------------- la ruta

@pytest.fixture
def ruta(monkeypatch, mundo):
    monkeypatch.setenv("ADMIN_API_KEY", LLAVE)
    monkeypatch.setenv("STRIPE_SECRET_KEY", SECRETA)
    monkeypatch.setenv("STRIPE_PUBLISHABLE_KEY", PUBLICABLE)
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", WEBHOOK)
    monkeypatch.setattr(liberacion, "cliente_stripe", lambda: mundo.stripe)
    app = FastAPI()
    app.include_router(liberacion.router)
    return TestClient(app)


def test_la_ruta_pide_la_llave_del_equipo(ruta, mundo):
    nuevo_pago(mundo.base)
    assert ruta.post("/pagos/liberar").status_code == 401
    assert ruta.post("/pagos/liberar", headers={"x-admin-key": "x" * 32}).status_code == 401
    assert mundo.stripe.creadas == []


def test_sin_llave_configurada_la_ruta_esta_apagada(ruta, monkeypatch):
    monkeypatch.delenv("ADMIN_API_KEY")
    assert ruta.post("/pagos/liberar", headers={"x-admin-key": LLAVE}).status_code == 503


def test_con_la_llave_hace_una_corrida_y_cuenta_lo_que_paso(ruta, mundo, monkeypatch):
    nuevo_pago(mundo.base, retenido_hasta=datetime(2000, 1, 1, tzinfo=timezone.utc))
    r = ruta.post("/pagos/liberar", headers={"x-admin-key": LLAVE})
    assert r.status_code == 200, r.text
    assert r.json() == {"revisados": 1, "liberados": 1, "en_espera_de_cuenta": 0, "aun_no_disponibles": 0, "con_error": 0}


def test_con_los_pagos_apagados_la_ruta_responde_503(ruta, monkeypatch):
    monkeypatch.delenv("STRIPE_SECRET_KEY")
    assert ruta.post("/pagos/liberar", headers={"x-admin-key": LLAVE}).status_code == 503