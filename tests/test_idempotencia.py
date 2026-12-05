"""Idempotencia de envíos (issue 12.13): la misma clave no duplica, una clave distinta sí crea.

La app manda un `Idempotency-Key` (UUID) por cada cosa que crea. Si el teléfono reenvía (por ejemplo, porque se
cortó la señal justo al responder), el servidor devuelve la misma respuesta sin crear nada otra vez.
"""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException

import dependencias
import idempotencia
import publicaciones
import retos_publicados
from bd_falsa import BDFalsa, cabecera, cliente, nuevo_uuid

UID = "u-vendedora"
OTRA = "u-otra-vendedora"
COMPRADORA = "u-compradora"


# ================================================================ la dependencia que lee el encabezado

def test_sin_encabezado_no_hay_clave():
    assert idempotencia.clave_idempotencia(None) is None


@pytest.mark.parametrize("vacio", ["", "   "])
def test_encabezado_vacio_se_ignora(vacio):
    assert idempotencia.clave_idempotencia(vacio) is None


def test_la_clave_se_normaliza():
    u = nuevo_uuid()
    assert idempotencia.clave_idempotencia(f"  {u.upper()}  ") == u


@pytest.mark.parametrize("mala", ["123", "no-es-un-uuid", "zzzzzzzz-zzzz-zzzz-zzzz-zzzzzzzzzzzz"])
def test_una_clave_que_no_es_uuid_da_422(mala):
    with pytest.raises(HTTPException) as e:
        idempotencia.clave_idempotencia(mala)
    assert e.value.status_code == 422


# ================================================================ reservar / guardar_respuesta

def test_una_clave_nueva_se_reserva_y_el_endpoint_sigue():
    cur = BDFalsa().cursor()
    assert idempotencia.reservar(cur, UID, nuevo_uuid(), "publicar") is None


def test_la_misma_clave_devuelve_la_respuesta_guardada():
    cur, clave = BDFalsa().cursor(), nuevo_uuid()
    assert idempotencia.reservar(cur, UID, clave, "publicar") is None
    idempotencia.guardar_respuesta(cur, UID, clave, {"id": "pub-1", "estado": "en_revision"})
    assert idempotencia.reservar(cur, UID, clave, "publicar") == {"id": "pub-1", "estado": "en_revision"}


def test_una_clave_distinta_es_otra_operacion_nueva():
    cur = BDFalsa().cursor()
    a, b = nuevo_uuid(), nuevo_uuid()
    idempotencia.reservar(cur, UID, a, "publicar")
    idempotencia.guardar_respuesta(cur, UID, a, {"id": "pub-1"})
    assert idempotencia.reservar(cur, UID, b, "publicar") is None


def test_la_clave_usada_en_otra_operacion_da_409():
    cur, clave = BDFalsa().cursor(), nuevo_uuid()
    idempotencia.reservar(cur, UID, clave, "publicar")
    idempotencia.guardar_respuesta(cur, UID, clave, {"id": "pub-1"})
    with pytest.raises(HTTPException) as e:
        idempotencia.reservar(cur, UID, clave, "publicar_reto")
    assert e.value.status_code == 409


def test_una_clave_reservada_sin_respuesta_todavia_da_409():
    """La primera petición aún no termina (o quedó a medias): no se contesta algo inventado."""
    cur, clave = BDFalsa().cursor(), nuevo_uuid()
    idempotencia.reservar(cur, UID, clave, "publicar")
    with pytest.raises(HTTPException) as e:
        idempotencia.reservar(cur, UID, clave, "publicar")
    assert e.value.status_code == 409


def test_la_clave_es_por_usuaria():
    """La clave de otra persona no choca ni deja leer su respuesta."""
    cur, clave = BDFalsa().cursor(), nuevo_uuid()
    idempotencia.reservar(cur, UID, clave, "publicar")
    idempotencia.guardar_respuesta(cur, UID, clave, {"id": "pub-de-ella"})
    assert idempotencia.reservar(cur, OTRA, clave, "publicar") is None


# ================================================================ de punta a punta: POST /publicaciones

@pytest.fixture
def entorno(monkeypatch):
    bd = BDFalsa()
    bd.agregar_usuaria(UID, "vendedora")
    bd.agregar_usuaria(OTRA, "vendedora", seudonimo="Otra")
    bd.agregar_usuaria(COMPRADORA, "compradora", seudonimo="Compra")
    bd.instalar(monkeypatch, publicaciones, retos_publicados, dependencias)
    monkeypatch.setattr(publicaciones, "AUTOAPROBAR", False)
    monkeypatch.setattr(retos_publicados, "_avisar_al_equipo", lambda *a: None)
    monkeypatch.setattr(retos_publicados, "avisar_publicadora", lambda *a: None)
    return bd, cliente(publicaciones.router, retos_publicados.router)


PUBLICACION = {"tipo": "producto", "categoria": "Tejido", "titulo": "Bolsa tejida", "precio": "250", "opcion_entrega": 1}


def publicar(c, clave=None, uid=UID, cuerpo=None):
    extra = {"Idempotency-Key": clave} if clave else {}
    return c.post("/publicaciones", json=cuerpo or PUBLICACION, headers=cabecera(uid, "vendedora", **extra))


def test_reenviar_con_la_misma_clave_no_duplica(entorno):
    bd, c = entorno
    clave = nuevo_uuid()
    primera = publicar(c, clave)
    segunda = publicar(c, clave)
    assert primera.status_code == 201 and segunda.status_code == 201
    assert segunda.json() == primera.json()
    assert len(bd.datos["publicaciones"]) == 1
    assert "idempotent-replay" not in primera.headers
    assert segunda.headers["idempotent-replay"] == "true"


def test_con_otra_clave_si_crea_otra_publicacion(entorno):
    bd, c = entorno
    a, b = publicar(c, nuevo_uuid()), publicar(c, nuevo_uuid())
    assert a.json()["id"] != b.json()["id"]
    assert len(bd.datos["publicaciones"]) == 2


def test_sin_clave_el_endpoint_funciona_como_antes(entorno):
    bd, c = entorno
    publicar(c)
    publicar(c)
    assert len(bd.datos["publicaciones"]) == 2
    assert bd.datos["operaciones"] == {}


def test_la_misma_clave_de_otra_usuaria_no_choca(entorno):
    bd, c = entorno
    clave = nuevo_uuid()
    a, b = publicar(c, clave, uid=UID), publicar(c, clave, uid=OTRA)
    assert a.json()["id"] != b.json()["id"]
    assert {f["usuaria_id"] for f in bd.datos["publicaciones"]} == {UID, OTRA}


def test_una_clave_que_no_es_uuid_da_422_y_no_crea(entorno):
    bd, c = entorno
    assert publicar(c, "esto-no-es-uuid").status_code == 422
    assert bd.datos["publicaciones"] == []


def test_si_la_publicacion_falla_la_clave_no_queda_reservada(entorno):
    """Todo ocurre en una transacción: si falla, se deshace también la reserva y el reintento sí funciona."""
    bd, c = entorno
    clave = nuevo_uuid()
    mala = {**PUBLICACION, "categoria": "Todavía no existe"}
    assert publicar(c, clave, cuerpo=mala).status_code == 422
    assert bd.datos["operaciones"] == {}
    bd.categorias[("producto", "Todavía no existe")] = 9
    ok = publicar(c, clave, cuerpo=mala)
    assert ok.status_code == 201
    assert len(bd.datos["publicaciones"]) == 1


# ================================================================ de punta a punta: retos y validar entregas

def reto(**cambios):
    cuerpo = {"titulo": "Necesito un cartel", "categoria_id": 7, "compensacion": "150",
              "descripcion": "Un cartel pintado a mano para mi tienda de la esquina.",
              "fecha_limite": (datetime.now(timezone.utc) + timedelta(days=5)).isoformat()}
    cuerpo.update(cambios)
    return cuerpo


def publicar_reto(c, clave=None, **cambios):
    extra = {"Idempotency-Key": clave} if clave else {}
    return c.post("/retos", json=reto(**cambios), headers=cabecera(COMPRADORA, "compradora", **extra))


def test_publicar_un_reto_dos_veces_con_la_misma_clave_crea_uno(entorno):
    bd, c = entorno
    clave = nuevo_uuid()
    a, b = publicar_reto(c, clave), publicar_reto(c, clave)
    assert a.status_code == b.status_code == 201
    assert a.json() == b.json()
    assert len(bd.datos["retos"]) == 1


def test_el_reenvio_de_un_reto_no_cuenta_para_el_limite_diario(entorno):
    bd, c = entorno
    clave = nuevo_uuid()
    for _ in range(retos_publicados.MAX_RETOS_DIA + 2):
        assert publicar_reto(c, clave).status_code == 201
    assert len(bd.datos["retos"]) == 1


def test_validar_una_entrega_dos_veces_con_la_misma_clave_da_las_flores_una_vez(entorno):
    bd, c = entorno
    bd.sembrar_aceptacion("acep-1", COMPRADORA, "entregado")
    clave = nuevo_uuid()
    cabeza = cabecera(COMPRADORA, "compradora", **{"Idempotency-Key": clave})
    a = c.post("/retos/aceptaciones/acep-1/validar", headers=cabeza)
    b = c.post("/retos/aceptaciones/acep-1/validar", headers=cabeza)
    assert a.status_code == b.status_code == 200
    assert a.json() == b.json() == {"aceptacion_id": "acep-1", "estado": "validado", "flores_otorgadas": 5}
    assert b.headers["idempotent-replay"] == "true"
    assert len(bd.consultas_de("UPDATE reto_aceptaciones SET estado = 'validado'")) == 1


def test_la_clave_usada_en_otra_operacion_da_409(entorno):
    bd, c = entorno
    bd.sembrar_aceptacion("acep-1", COMPRADORA, "entregado")
    clave = nuevo_uuid()
    assert publicar_reto(c, clave).status_code == 201
    r = c.post("/retos/aceptaciones/acep-1/validar",
               headers=cabecera(COMPRADORA, "compradora", **{"Idempotency-Key": clave}))
    assert r.status_code == 409
    assert bd.datos["aceptaciones"]["acep-1"]["estado"] == "entregado"     # no se validó nada