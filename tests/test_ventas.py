"""Ruta de ventas de la vendedora (issue 15.1a): GET /pagos/ventas.

Usa la base falsa de test_compras.py. Los permisos se prueban con la dependencia REAL (token y rol), no con un
reemplazo: la base falsa de `dependencias` devuelve el rol que se le indique.
"""
from contextlib import contextmanager
from datetime import timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import dependencias
import seguridad
import ventas
from test_compras import COMPRADORA, VENDEDORA, BaseFalsa
from test_liberacion import T0, nuevo_pago

OTRA = "55555555-5555-5555-5555-555555555555"
DIA = timedelta(days=1)
GRUPOS = ("por_pagar", "en_curso", "concluidas", "reembolsadas", "sin_efecto")


def reembolso(base, pedido_id, estado="solicitado", causa=None, dias=1):
    pago = next(p for p in base.estado["pagos"].values() if p["pedido_id"] == pedido_id)
    rid = f"re-{len(base.estado['reembolsos']) + 1}"
    base.estado["reembolsos"][rid] = {
        "id": rid, "pago_id": pago["id"], "pedido_id": pedido_id, "estado": estado, "causa": causa,
        "solicitado_en": T0 + dias * DIA, "resuelto_en": T0 + (dias + 1) * DIA if estado == "reembolsado" else None,
        "motivo": "arrepentimiento", "detalle": "Texto PRIVADO de la compradora", "solicitante_id": COMPRADORA}
    return rid


@pytest.fixture
def mundo(monkeypatch):
    base = BaseFalsa()
    rol = {"valor": "vendedora"}
    monkeypatch.setattr(ventas, "obtener_conexion", base.conexion)

    @contextmanager
    def _conexion_de_sesion():
        yield type("C", (), {"cursor": lambda self: _Cursor(rol)})()
    monkeypatch.setattr(dependencias, "obtener_conexion", _conexion_de_sesion)
    app = FastAPI()
    app.include_router(ventas.router)
    token = seguridad.crear_token(VENDEDORA, "normal", "vendedora")
    return type("M", (), {"cliente": TestClient(app), "base": base, "rol": rol,
                          "h": {"Authorization": f"Bearer {token}"}})


class _Cursor:
    def __init__(self, rol):
        self.rol = rol

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        pass

    def fetchone(self):
        return {"version_sesion": 0, "rol": self.rol["valor"]}


def ver(mundo, **params):
    r = mundo.cliente.get("/pagos/ventas", headers=mundo.h, params=params)
    assert r.status_code == 200, r.text
    return r.json()


# ---------------------------------------------------------------- permisos

def test_sin_sesion_responde_401(mundo):
    assert mundo.cliente.get("/pagos/ventas").status_code == 401


def test_una_compradora_recibe_403(mundo):
    mundo.rol["valor"] = "compradora"
    assert mundo.cliente.get("/pagos/ventas", headers=mundo.h).status_code == 403


def test_con_la_sesion_en_camuflaje_recibe_403(mundo):
    token = seguridad.crear_token(VENDEDORA, "camuflaje", "vendedora")
    assert mundo.cliente.get("/pagos/ventas", headers={"Authorization": f"Bearer {token}"}).status_code == 403


def test_sin_ventas_todo_en_cero(mundo):
    assert ver(mundo) == {"resumen": {**{g: 0 for g in GRUPOS}, "total": 0}, "ventas": [], "hay_mas": False}


# ---------------------------------------------------------------- grupos

ESTADOS = [("pendiente", "por_pagar"), ("entregado", "en_curso"), ("en_custodia", "en_curso"), ("completado", "concluidas"),
           ("reembolsado", "reembolsadas"), ("cancelado", "sin_efecto"), ("vencido", "sin_efecto"), ("fallido", "sin_efecto")]


def test_cada_estado_del_pedido_cae_en_su_grupo(mundo):
    ids = {e: nuevo_pago(mundo.base, pedido_estado=e)[0] for e, _ in ESTADOS}
    datos = ver(mundo)
    por_pedido = {v["pedido_id"]: v for v in datos["ventas"]}
    for estado, grupo in ESTADOS:
        assert por_pedido[ids[estado]]["estado"] == estado and por_pedido[ids[estado]]["grupo"] == grupo
    assert datos["resumen"] == {"por_pagar": 1, "en_curso": 2, "concluidas": 1, "reembolsadas": 1, "sin_efecto": 3, "total": 8}


def test_todo_estado_que_acepta_la_base_tiene_grupo():
    import re
    sql = open("sql/migraciones/020_pagos.sql", encoding="utf-8").read()
    bloque = re.search(r"pedidos_estado_ck\s+CHECK \(estado IN \(([^)]*)\)", sql).group(1)
    estados = set(re.findall(r"'(\w+)'", bloque))
    assert estados == set(ventas.GRUPO_DE_ESTADO)


def test_filtrar_por_grupo_trae_solo_ese_pero_el_resumen_cuenta_todo(mundo):
    for e, _ in ESTADOS:
        nuevo_pago(mundo.base, pedido_estado=e)
    datos = ver(mundo, grupo="en_curso")
    assert {v["estado"] for v in datos["ventas"]} == {"entregado", "en_custodia"}
    assert datos["resumen"]["total"] == 8
    assert mundo.cliente.get("/pagos/ventas", headers=mundo.h, params={"grupo": "otra"}).status_code == 422


# ---------------------------------------------------------------- contenido de cada venta

def test_cada_venta_trae_titulo_montos_fechas_y_nada_de_la_compradora(mundo):
    pedido_id, _ = nuevo_pago(mundo.base, pedido_estado="entregado")
    (v,) = ver(mundo)["ventas"]
    assert v["pedido_id"] == pedido_id and v["tipo"] == "publicacion" and v["publicacion"] == "Pulsera de chaquira"
    assert v["precio_centavos"] == 25000 and v["comision_centavos"] == 2000
    assert v["fecha"] == v["pagado_en"] == T0.isoformat() and v["reembolso"] is None
    assert v["retenido_hasta"] is not None and v["liberado_en"] is None
    texto = mundo.cliente.get("/pagos/ventas", headers=mundo.h).text
    assert COMPRADORA not in texto and "compradora" not in {k for k in v}
    for dato in ("compradora_id", "comprador", "correo", "seudonimo", "total_centavos", "stripe_transfer_id"):
        assert dato not in v


def test_un_reto_se_marca_como_reto(mundo):
    nuevo_pago(mundo.base, publicacion=False, pedido_estado="entregado")
    mundo.base.estado["pedidos"][next(iter(mundo.base.estado["pedidos"]))]["reto_id"] = "reto-1"
    assert ver(mundo)["ventas"][0]["tipo"] == "reto"


def test_una_venta_completada_ya_no_muestra_retencion_y_si_cuando_se_libero(mundo):
    nuevo_pago(mundo.base, estado="liberado", pedido_estado="completado", liberado_en=T0 + 3 * DIA)
    (v,) = ver(mundo)["ventas"]
    assert v["retenido_hasta"] is None and v["liberado_en"] == (T0 + 3 * DIA).isoformat()


def test_un_pedido_sin_pagar_usa_la_fecha_de_creacion(mundo):
    pedido_id, pago_id = nuevo_pago(mundo.base, estado="pendiente", pedido_estado="pendiente", retenido_hasta=None, pagado_en=None)
    mundo.base.estado["pedidos"][pedido_id]["creado_en"] = T0 - DIA
    (v,) = ver(mundo)["ventas"]
    assert v["pagado_en"] is None and v["fecha"] == (T0 - DIA).isoformat()


# ---------------------------------------------------------------- reembolsos

def test_la_venta_con_reembolso_en_curso_dice_estado_y_no_la_causa(mundo):
    pedido_id, _ = nuevo_pago(mundo.base, pedido_estado="entregado")
    reembolso(mundo.base, pedido_id)
    (v,) = ver(mundo)["ventas"]
    assert v["reembolso"] == {"estado": "solicitado", "en_curso": True, "causa": None,
                              "solicitado_en": (T0 + DIA).isoformat(), "resuelto_en": None}
    assert "PRIVADO" not in mundo.cliente.get("/pagos/ventas", headers=mundo.h).text


def test_la_venta_reembolsada_trae_causa_y_fechas(mundo):
    pedido_id, _ = nuevo_pago(mundo.base, estado="reembolsado", pedido_estado="reembolsado")
    reembolso(mundo.base, pedido_id, "reembolsado", "falla_vendedora")
    (v,) = ver(mundo)["ventas"]
    assert v["grupo"] == "reembolsadas"
    assert v["reembolso"] == {"estado": "reembolsado", "en_curso": False, "causa": "falla_vendedora",
                              "solicitado_en": (T0 + DIA).isoformat(), "resuelto_en": (T0 + 2 * DIA).isoformat()}


def test_un_reembolso_rechazado_se_ve_como_rechazado_y_la_venta_sigue_en_curso(mundo):
    pedido_id, _ = nuevo_pago(mundo.base, pedido_estado="entregado")
    reembolso(mundo.base, pedido_id, "rechazado")
    (v,) = ver(mundo)["ventas"]
    assert v["grupo"] == "en_curso" and v["reembolso"]["estado"] == "rechazado" and v["reembolso"]["en_curso"] is False


# ---------------------------------------------------------------- solo las suyas

def test_no_salen_las_ventas_de_otra_vendedora_ni_se_cuentan(mundo):
    mia, _ = nuevo_pago(mundo.base, pedido_estado="entregado")
    ajena, _ = nuevo_pago(mundo.base, pedido_estado="completado", vendedora=OTRA)
    reembolso(mundo.base, ajena)
    datos = ver(mundo)
    assert [v["pedido_id"] for v in datos["ventas"]] == [mia]
    assert datos["resumen"]["total"] == 1 and datos["resumen"]["concluidas"] == 0
    assert ajena not in mundo.cliente.get("/pagos/ventas", headers=mundo.h).text


# ---------------------------------------------------------------- orden y paginación

def tres_ventas(mundo):
    return [nuevo_pago(mundo.base, pedido_estado="entregado", pagado_en=T0 + n * DIA)[0] for n in (0, 2, 1)]


def test_la_mas_reciente_va_primero(mundo):
    a, b, c = tres_ventas(mundo)
    assert [v["pedido_id"] for v in ver(mundo)["ventas"]] == [b, c, a]


def test_limite_y_desde_permiten_pedir_mas(mundo):
    a, b, c = tres_ventas(mundo)
    p1 = ver(mundo, limite=2)
    assert [v["pedido_id"] for v in p1["ventas"]] == [b, c] and p1["hay_mas"] is True
    p2 = ver(mundo, limite=2, desde=2)
    assert [v["pedido_id"] for v in p2["ventas"]] == [a] and p2["hay_mas"] is False
    assert p1["resumen"] == p2["resumen"] and p1["resumen"]["total"] == 3


def test_el_limite_exacto_no_dice_que_hay_mas(mundo):
    tres_ventas(mundo)
    assert ver(mundo, limite=3)["hay_mas"] is False


@pytest.mark.parametrize("params", [{"limite": 0}, {"limite": 101}, {"desde": -1}])
def test_limites_invalidos_responden_422(mundo, params):
    assert mundo.cliente.get("/pagos/ventas", headers=mundo.h, params=params).status_code == 422


def test_la_ruta_no_pide_stripe_ni_escribe(mundo):
    nuevo_pago(mundo.base, pedido_estado="entregado")
    ver(mundo)
    assert mundo.base.consultas and all(c.split()[0] == "SELECT" for c in mundo.base.consultas)