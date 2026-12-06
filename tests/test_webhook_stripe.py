"""Webhook de Stripe (issue 13.3).

No llama a Stripe ni usa la base real: los avisos se firman en la propia prueba con un secreto de mentira y la
base se reemplaza por una falsa que imita la transacción (lo que no se confirma con commit() se deshace).
Los secretos se arman con «+» para que ningún escáner de secretos los confunda con claves de verdad.
"""
import hashlib
import hmac
import json
import logging
import time
from contextlib import contextmanager

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import pagos
import webhook_stripe

SECRETA = "sk_" + "test_" + "a" * 24
PUBLICABLE = "pk_" + "test_" + "b" * 24
WEBHOOK = "whsec_" + "c" * 24
CONECTADAS = "whsec_" + "d" * 24


def firmar(cuerpo: bytes, secreto: str = WEBHOOK, marca: int | None = None) -> str:
    """Arma el encabezado Stripe-Signature como lo hace Stripe."""
    marca = int(time.time()) if marca is None else marca
    firma = hmac.new(secreto.encode(), f"{marca}.".encode() + cuerpo, hashlib.sha256).hexdigest()
    return f"t={marca},v1={firma}"


def evento(id_="evt_1", tipo="payment_intent.succeeded", **extra) -> bytes:
    return json.dumps({"id": id_, "type": tipo, "livemode": False, "data": {"object": {"id": "pi_1"}}, **extra}).encode()


# ---------------------------------------------------------------- base de datos falsa

class BaseFalsa:
    """Guarda los ids de eventos confirmados. Cada conexión tiene su transacción."""

    def __init__(self):
        self.confirmados = set()
        self.conexiones = []

    @contextmanager
    def conexion(self):
        c = ConexionFalsa(self)
        self.conexiones.append(c)
        yield c


class ConexionFalsa:
    def __init__(self, base):
        self.base = base
        self.pendientes = set()
        self.confirmada = False
        self.deshecha = False

    def cursor(self):
        return CursorFalso(self)

    def commit(self):
        self.base.confirmados |= self.pendientes
        self.pendientes = set()
        self.confirmada = True

    def rollback(self):
        self.pendientes = set()
        self.deshecha = True


class CursorFalso:
    def __init__(self, conexion):
        self.conexion = conexion
        self.fila = None

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        assert "eventos_stripe" in sql, f"consulta no prevista: {sql}"
        id_evento = params[0]
        if id_evento in self.conexion.base.confirmados or id_evento in self.conexion.pendientes:
            self.fila = None                       # ON CONFLICT DO NOTHING: no devuelve nada
        else:
            self.conexion.pendientes.add(id_evento)
            self.fila = {"id": id_evento}

    def fetchone(self):
        return self.fila


# ---------------------------------------------------------------- entorno

@pytest.fixture(autouse=True)
def entorno_limpio(monkeypatch):
    for nombre in ("PAGOS_MODO", "COMISION_PORCENTAJE", "STRIPE_WEBHOOK_SECRET_CONNECT", *pagos.VARIABLES):
        monkeypatch.delenv(nombre, raising=False)


@pytest.fixture
def configurado(monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", SECRETA)
    monkeypatch.setenv("STRIPE_PUBLISHABLE_KEY", PUBLICABLE)
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", WEBHOOK)


@pytest.fixture
def servidor(configurado, monkeypatch):
    """Cliente de pruebas + base falsa + un manejador que anota los eventos que recibe."""
    base = BaseFalsa()
    monkeypatch.setattr(webhook_stripe, "obtener_conexion", base.conexion)
    recibidos = []
    manejadores = {tipo: (lambda cur, ev: recibidos.append(ev["id"])) for tipo in webhook_stripe.MANEJADORES}
    monkeypatch.setattr(webhook_stripe, "MANEJADORES", manejadores)
    app = FastAPI()
    app.include_router(webhook_stripe.router)
    return type("S", (), {"cliente": TestClient(app), "base": base, "recibidos": recibidos, "manejadores": manejadores})


def enviar(servidor, cuerpo: bytes, firma: str | None):
    encabezados = {"Content-Type": "application/json"}
    if firma is not None:
        encabezados["Stripe-Signature"] = firma
    return servidor.cliente.post("/pagos/webhook", content=cuerpo, headers=encabezados)


# ---------------------------------------------------------------- firma

def test_firma_valida_se_procesa_y_se_guarda_el_evento(servidor):
    cuerpo = evento()
    r = enviar(servidor, cuerpo, firmar(cuerpo))
    assert r.status_code == 200
    assert r.json() == {"recibido": True}
    assert servidor.recibidos == ["evt_1"]
    assert servidor.base.confirmados == {"evt_1"}
    assert servidor.base.conexiones[0].confirmada


def test_firma_invalida_responde_400_y_no_toca_nada(servidor):
    cuerpo = evento()
    r = enviar(servidor, cuerpo, firmar(cuerpo, secreto="whsec_" + "x" * 24))
    assert r.status_code == 400
    assert servidor.recibidos == []
    assert servidor.base.conexiones == []


def test_sin_encabezado_de_firma_responde_400(servidor):
    r = enviar(servidor, evento(), None)
    assert r.status_code == 400
    assert servidor.base.conexiones == []


def test_cuerpo_alterado_despues_de_firmar_responde_400(servidor):
    cuerpo = evento()
    firma = firmar(cuerpo)
    r = enviar(servidor, evento(id_="evt_otro"), firma)
    assert r.status_code == 400
    assert servidor.recibidos == []


def test_aviso_viejo_responde_400(servidor):
    cuerpo = evento()
    r = enviar(servidor, cuerpo, firmar(cuerpo, marca=int(time.time()) - 10 * 60))
    assert r.status_code == 400


def test_encabezado_mal_formado_responde_400(servidor):
    for firma in ("basura", "t=abc,v1=ff", "t=1", "v1=ff"):
        assert enviar(servidor, evento(), firma).status_code == 400


def test_el_secreto_de_cuentas_conectadas_tambien_vale(servidor, monkeypatch):
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET_CONNECT", CONECTADAS)
    cuerpo = evento(id_="evt_conectada", tipo="account.updated")
    assert enviar(servidor, cuerpo, firmar(cuerpo, secreto=CONECTADAS)).status_code == 200
    assert servidor.recibidos == ["evt_conectada"]


def test_el_secreto_de_cuentas_conectadas_no_vale_si_no_esta_configurado(servidor):
    cuerpo = evento()
    assert enviar(servidor, cuerpo, firmar(cuerpo, secreto=CONECTADAS)).status_code == 400


def test_verificar_firma_acepta_varias_firmas_v1():
    cuerpo = b"{}"
    marca = int(time.time())
    buena = firmar(cuerpo, marca=marca).split("v1=")[1]
    webhook_stripe.verificar_firma(cuerpo, f"t={marca},v1={'0' * 64},v1={buena}", [WEBHOOK])
    with pytest.raises(webhook_stripe.FirmaInvalida):
        webhook_stripe.verificar_firma(cuerpo, f"t={marca},v1={'0' * 64}", [WEBHOOK])


# ---------------------------------------------------------------- evento inválido

def test_cuerpo_que_no_es_json_responde_400(servidor):
    cuerpo = b"esto no es json"
    assert enviar(servidor, cuerpo, firmar(cuerpo)).status_code == 400


@pytest.mark.parametrize("contenido", [[], {"type": "charge.refunded"}, {"id": "evt_1"}, {"id": 5, "type": "x"},
                                       {"id": "e" * 81, "type": "charge.refunded"}])
def test_evento_sin_id_o_tipo_validos_responde_400(servidor, contenido):
    cuerpo = json.dumps(contenido).encode()
    assert enviar(servidor, cuerpo, firmar(cuerpo)).status_code == 400
    assert servidor.base.conexiones == []


# ---------------------------------------------------------------- idempotencia

def test_evento_repetido_no_se_procesa_dos_veces(servidor):
    cuerpo = evento()
    primera = enviar(servidor, cuerpo, firmar(cuerpo))
    segunda = enviar(servidor, cuerpo, firmar(cuerpo))
    assert primera.json() == {"recibido": True}
    assert segunda.status_code == 200
    assert segunda.json() == {"recibido": True, "duplicado": True}
    assert servidor.recibidos == ["evt_1"]      # el manejador corrió una sola vez


def test_eventos_distintos_se_procesan_los_dos(servidor):
    for n in ("evt_a", "evt_b"):
        cuerpo = evento(id_=n)
        assert enviar(servidor, cuerpo, firmar(cuerpo)).status_code == 200
    assert servidor.recibidos == ["evt_a", "evt_b"]


# ---------------------------------------------------------------- errores y reintentos

def test_si_el_manejador_falla_responde_500_y_el_evento_no_queda_guardado(servidor):
    def roto(cur, ev):
        raise RuntimeError("falló algo")

    servidor.manejadores["payment_intent.succeeded"] = roto
    cuerpo = evento()
    r = enviar(servidor, cuerpo, firmar(cuerpo))
    assert r.status_code == 500
    assert servidor.base.confirmados == set()          # nada quedó a medias
    assert servidor.base.conexiones[0].deshecha


def test_stripe_reintenta_y_el_evento_se_procesa_cuando_ya_funciona(servidor):
    estado = {"falla": True}

    def a_veces(cur, ev):
        if estado["falla"]:
            raise RuntimeError("todavía no")
        servidor.recibidos.append(ev["id"])

    servidor.manejadores["payment_intent.succeeded"] = a_veces
    cuerpo = evento()
    assert enviar(servidor, cuerpo, firmar(cuerpo)).status_code == 500
    estado["falla"] = False
    assert enviar(servidor, cuerpo, firmar(cuerpo)).status_code == 200
    assert servidor.recibidos == ["evt_1"]


def test_el_log_de_un_error_no_incluye_el_contenido_ni_los_secretos(servidor, caplog):
    def roto(cur, ev):
        raise RuntimeError("falló")

    servidor.manejadores["payment_intent.succeeded"] = roto
    cuerpo = evento()
    with caplog.at_level(logging.DEBUG):
        enviar(servidor, cuerpo, firmar(cuerpo))
    assert "evt_1" in caplog.text
    assert "pi_1" not in caplog.text
    assert WEBHOOK not in caplog.text and SECRETA not in caplog.text


# ---------------------------------------------------------------- otros casos

def test_tipo_de_evento_sin_manejador_se_ignora_con_200(servidor):
    cuerpo = evento(tipo="customer.created")
    r = enviar(servidor, cuerpo, firmar(cuerpo))
    assert r.status_code == 200
    assert r.json()["ignorado"]
    assert servidor.base.conexiones == []


def test_evento_de_modo_real_se_ignora_mientras_los_pagos_son_de_prueba(servidor):
    cuerpo = evento(livemode=True)
    r = enviar(servidor, cuerpo, firmar(cuerpo))
    assert r.status_code == 200
    assert servidor.recibidos == []
    assert servidor.base.conexiones == []


def test_sin_configuracion_de_pagos_responde_503(monkeypatch):
    app = FastAPI()
    app.include_router(webhook_stripe.router)
    cuerpo = evento()
    r = TestClient(app).post("/pagos/webhook", content=cuerpo, headers={"Stripe-Signature": firmar(cuerpo)})
    assert r.status_code == 503


def test_los_seis_tipos_de_evento_tienen_su_lugar_en_el_registro():
    esperados = {"payment_intent.succeeded", "payment_intent.payment_failed", "payment_intent.requires_action",
                 "charge.refunded", "charge.dispute.created", "account.updated"}
    assert esperados <= set(webhook_stripe.MANEJADORES)