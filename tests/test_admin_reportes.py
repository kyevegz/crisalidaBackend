"""Panel de administración, issue 14.4a: el equipo ve y cierra los reportes.

Sin base de datos real: la falsa de bd_falsa.py responde lo que cada prueba le indica. (El orden, los conteos y los
cierres simultáneos se comprobaron además contra PostgreSQL real; aquí se vigila que las consultas y las respuestas
sigan siendo las acordadas.)
"""
from datetime import datetime, timezone
from decimal import Decimal

import pytest

import admin
import admin_reportes
import dependencias
import seguridad
import sesion_equipo
from bd_falsa import BDFalsa, cabecera, cliente

LLAVE = "k" * 32
CON_LLAVE = {"x-admin-key": LLAVE}
FECHA = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
PUB = "11111111-1111-1111-1111-111111111111"
RETO = "22222222-2222-2222-2222-222222222222"
USUARIA = "33333333-3333-3333-3333-333333333333"
F1, F2 = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
RUTAS = [("get", "/admin/reportes"), ("get", "/admin/reportes/7"), ("post", "/admin/reportes/7/en-revision"),
         ("post", "/admin/reportes/7/resolver"), ("post", "/admin/reportes/7/descartar")]


def fila(**kw):
    base = {"id": 7, "tipo": "publicacion", "motivo": "otro", "prioridad": "normal", "estado": "nuevo",
            "bloqueo_solicitado": False, "objetivo_titulo": "Bolsa de tela", "creado_en": FECHA, "cerrado_en": None,
            "nota_equipo": None, "detalle": "las fotos no coinciden", "publicacion_id": PUB, "reto_id": None,
            "usuaria_reportada_id": USUARIA, "reportante": "Reportera", "reportada": "Flor"}
    base.update(kw)
    return base


def publicacion(**kw):
    base = {"id": PUB, "tipo": "producto", "titulo": "Bolsa de tela", "descripcion": "Bolsa bonita",
            "precio": Decimal("120.50"), "estado": "activo", "rol": "vendedora", "imagenes": [F1, F2]}
    base.update(kw)
    return base


def reto(**kw):
    base = {"id": RETO, "titulo": "Cartel", "descripcion": "Necesito un cartel", "compensacion": Decimal("150"),
            "estado": "en_revision", "tiene_imagen": True}
    base.update(kw)
    return base


@pytest.fixture
def bd(monkeypatch):
    monkeypatch.setenv("ADMIN_API_KEY", LLAVE)
    bd = BDFalsa()
    bd.instalar(monkeypatch, admin, admin_reportes, sesion_equipo, dependencias)
    bd.cliente = cliente(admin.router, admin_reportes.router)
    return bd


def detalle(bd, f, pub=None, rt=None, otros=0):
    """Prepara las respuestas del detalle y lo pide."""
    bd.responder("WHERE x.id = %s", [f])
    bd.responder("FROM publicaciones p", [pub] if pub else [])
    bd.responder("FROM retos r WHERE r.id", [rt] if rt else [])
    bd.responder("AND tipo = %s AND", [{"n": otros}])
    return bd.cliente.get(f"/admin/reportes/{f['id']}", headers=CON_LLAVE)


# ---------------------------------------------------------------- quién puede entrar

@pytest.mark.parametrize("metodo,ruta", RUTAS)
def test_sin_credenciales_es_401_y_no_toca_la_base(bd, metodo, ruta):
    assert getattr(bd.cliente, metodo)(ruta).status_code == 401
    assert bd.consultas == []


@pytest.mark.parametrize("metodo,ruta", RUTAS)
def test_con_llave_incorrecta_es_401(bd, metodo, ruta):
    assert getattr(bd.cliente, metodo)(ruta, headers={"x-admin-key": "x" * 32}).status_code == 401
    assert bd.consultas == []


@pytest.mark.parametrize("metodo,ruta", RUTAS)
def test_un_token_de_usuaria_no_sirve(bd, metodo, ruta):
    bd.agregar_usuaria("u-1", rol="compradora")
    assert getattr(bd.cliente, metodo)(ruta, headers=cabecera("u-1", "compradora")).status_code == 401
    assert [c for c in bd.consultas if "reportes" in c[0]] == []


@pytest.mark.parametrize("metodo,ruta", RUTAS)
def test_el_token_del_equipo_abre_las_cinco_rutas(bd, metodo, ruta):
    bd.agregar_equipo("majo@crisalida.app", "hash-que-no-se-usa")
    h = {"Authorization": f"Bearer {seguridad.crear_token_equipo('eq-1', 0)}"}
    bd.responder("SELECT count(*)", [{"n": 0}])
    bd.responder("ORDER BY", [])
    bd.responder("WHERE x.id = %s", [fila()])
    bd.responder("FROM publicaciones p", [publicacion()])
    bd.responder("AND tipo = %s AND", [{"n": 0}])
    bd.responder("UPDATE reportes SET estado", [{"id": 7, "estado": "en_revision", "nota_equipo": None, "cerrado_en": None}])
    assert getattr(bd.cliente, metodo)(ruta, headers=h).status_code == 200


# ---------------------------------------------------------------- GET /admin/reportes

def test_lista_por_omision_los_abiertos_con_alta_primero_y_luego_los_mas_viejos(bd):
    bd.responder("SELECT count(*)", [{"n": 2}])
    bd.responder("ORDER BY", [fila(id=1, prioridad="alta", motivo="acoso"), fila(id=2)])
    r = bd.cliente.get("/admin/reportes", headers=CON_LLAVE)
    assert r.status_code == 200
    cuerpo = r.json()
    assert [x["id"] for x in cuerpo["reportes"]] == [1, 2]
    assert cuerpo["total"] == 2 and cuerpo["limite"] == 50 and cuerpo["desde"] == 0
    sql, params = bd.consultas[-1]
    assert "ORDER BY (x.prioridad = 'alta') DESC, x.creado_en ASC, x.id ASC" in sql
    assert params == (["nuevo", "en_revision"], 50, 0)
    assert bd.consultas[0][1] == (["nuevo", "en_revision"],)


def test_cada_reporte_de_la_lista_trae_lo_necesario_para_la_bandeja(bd):
    bd.responder("SELECT count(*)", [{"n": 1}])
    bd.responder("ORDER BY", [fila(prioridad="alta", motivo="contacto_externo", bloqueo_solicitado=True)])
    x = bd.cliente.get("/admin/reportes", headers=CON_LLAVE).json()["reportes"][0]
    assert x == {"id": 7, "tipo": "publicacion", "motivo": "contacto_externo",
                 "motivo_titulo": "Pide teléfono personal o contacto externo", "prioridad": "alta", "estado": "nuevo",
                 "bloqueo_solicitado": True, "objetivo_titulo": "Bolsa de tela", "reportante": "Reportera",
                 "reportada": "Flor", "creado_en": "2026-12-01T10:00:00+00:00", "cerrado_en": None}


def test_la_lista_no_trae_el_detalle_ni_ids_de_usuarias(bd):
    bd.responder("SELECT count(*)", [{"n": 1}])
    bd.responder("ORDER BY", [fila()])
    x = bd.cliente.get("/admin/reportes", headers=CON_LLAVE).json()["reportes"][0]
    assert "detalle" not in x and "usuaria_reportada_id" not in x and "publicacion_id" not in x


def test_lista_un_reporte_de_un_reto_de_demostracion_o_de_una_cuenta_borrada(bd):
    bd.responder("SELECT count(*)", [{"n": 1}])
    bd.responder("ORDER BY", [fila(reportada=None, reportante=None)])
    x = bd.cliente.get("/admin/reportes", headers=CON_LLAVE).json()["reportes"][0]
    assert x["reportada"] is None and x["reportante"] is None


@pytest.mark.parametrize("filtro,estados", [
    ("abiertos", ["nuevo", "en_revision"]), ("nuevo", ["nuevo"]), ("en_revision", ["en_revision"]),
    ("resuelto", ["resuelto"]), ("descartado", ["descartado"]),
    ("todos", ["nuevo", "en_revision", "resuelto", "descartado"]),
])
def test_filtra_por_estado(bd, filtro, estados):
    bd.responder("SELECT count(*)", [{"n": 0}])
    bd.responder("ORDER BY", [])
    assert bd.cliente.get(f"/admin/reportes?estado={filtro}", headers=CON_LLAVE).status_code == 200
    assert bd.consultas[-1][1][0] == estados and bd.consultas[0][1] == (estados,)


@pytest.mark.parametrize("filtro", ["resuelto", "descartado"])
def test_los_cerrados_se_ordenan_por_lo_ultimo_que_se_cerro(bd, filtro):
    bd.responder("SELECT count(*)", [{"n": 0}])
    bd.responder("ORDER BY", [])
    bd.cliente.get(f"/admin/reportes?estado={filtro}", headers=CON_LLAVE)
    assert "ORDER BY x.cerrado_en DESC NULLS LAST, x.id DESC" in bd.consultas[-1][0]


def test_pagina_con_limite_y_desde(bd):
    bd.responder("SELECT count(*)", [{"n": 120}])
    bd.responder("ORDER BY", [])
    r = bd.cliente.get("/admin/reportes?limite=10&desde=20", headers=CON_LLAVE).json()
    assert r["total"] == 120 and r["limite"] == 10 and r["desde"] == 20
    assert bd.consultas[-1][1] == (["nuevo", "en_revision"], 10, 20)


@pytest.mark.parametrize("consulta", ["estado=raro", "limite=0", "limite=201", "desde=-1", "limite=x"])
def test_parametros_invalidos_son_422(bd, consulta):
    assert bd.cliente.get(f"/admin/reportes?{consulta}", headers=CON_LLAVE).status_code == 422
    assert bd.consultas == []


def test_la_consulta_de_la_lista_solo_pide_seudonimos(bd):
    bd.responder("SELECT count(*)", [{"n": 0}])
    bd.responder("ORDER BY", [])
    bd.cliente.get("/admin/reportes", headers=CON_LLAVE)
    sql = bd.consultas[-1][0].lower()
    assert "rp.seudonimo" in sql and "rd.seudonimo" in sql
    assert not any(p in sql for p in ("correo", "pin_hash", "telefono", "municipio", "localidad", "avatar"))


# ---------------------------------------------------------------- GET /admin/reportes/{id}: publicación

def test_el_detalle_de_una_publicacion_trae_lo_reportado_como_esta_ahora(bd):
    r = detalle(bd, fila(nota_equipo="Revisando"), pub=publicacion(), otros=2)
    assert r.status_code == 200
    d = r.json()
    assert (d["id"], d["motivo"], d["detalle"], d["prioridad"], d["estado"], d["bloqueo_solicitado"]) == (
        7, "otro", "las fotos no coinciden", "normal", "nuevo", False)
    assert (d["reportante"], d["reportada"], d["nota_equipo"]) == ("Reportera", "Flor", "Revisando")
    assert d["objetivo_titulo"] == "Bolsa de tela"
    assert d["otros_reportes_de_lo_mismo"] == 2
    assert d["reportado"] == {
        "tipo": "publicacion", "existe": True, "id": PUB, "clase": "producto", "titulo": "Bolsa de tela",
        "descripcion": "Bolsa bonita", "precio": 120.5, "estado": "activo",
        "imagenes": [f"/imagenes/{F1}", f"/imagenes/{F2}"], "fotos_disponibles": True}


def test_se_ve_el_cambio_de_titulo_despues_del_reporte(bd):
    d = detalle(bd, fila(objetivo_titulo="Bolsa de tela"), pub=publicacion(titulo="Otra cosa distinta")).json()
    assert d["objetivo_titulo"] == "Bolsa de tela" and d["reportado"]["titulo"] == "Otra cosa distinta"


def test_una_publicacion_sin_fotos_da_lista_vacia(bd):
    assert detalle(bd, fila(), pub=publicacion(imagenes=None)).json()["reportado"]["imagenes"] == []


@pytest.mark.parametrize("estado", ["en_revision", "activo", "pausado", "rechazado"])
def test_la_publicacion_se_muestra_en_cualquier_estado(bd, estado):
    assert detalle(bd, fila(), pub=publicacion(estado=estado)).json()["reportado"]["estado"] == estado
    assert "estado" not in bd.consultas_de("SELECT p.id")[0][0].split("WHERE")[1]


def test_si_la_dueña_ya_no_vende_el_panel_lo_sabe(bd):
    d = detalle(bd, fila(), pub=publicacion(rol="compradora")).json()["reportado"]
    assert d["fotos_disponibles"] is False and len(d["imagenes"]) == 2


def test_una_publicacion_borrada_lo_dice(bd):
    d = detalle(bd, fila(publicacion_id=None, usuaria_reportada_id=None, reportada=None)).json()
    assert d["reportado"]["existe"] is False and "ya no existe" in d["reportado"]["mensaje"]
    assert d["objetivo_titulo"] == "Bolsa de tela"
    assert d["otros_reportes_de_lo_mismo"] == 0
    assert bd.consultas_de("SELECT p.id") == [] and bd.consultas_de("SELECT count(*) AS n FROM reportes WHERE id") == []


def test_una_publicacion_que_el_reporte_recuerda_pero_ya_no_esta(bd):
    assert detalle(bd, fila(), pub=None).json()["reportado"]["existe"] is False


# ---------------------------------------------------------------- GET /admin/reportes/{id}: reto

def test_el_detalle_de_un_reto_en_revision_trae_su_foto_de_administracion(bd):
    d = detalle(bd, fila(tipo="reto", publicacion_id=None, reto_id=RETO, objetivo_titulo="Cartel"), rt=reto()).json()
    assert d["reportado"] == {
        "tipo": "reto", "existe": True, "id": RETO, "titulo": "Cartel", "descripcion": "Necesito un cartel",
        "compensacion": 150.0, "estado": "en_revision", "imagenes": [f"/admin/retos/{RETO}/imagen"],
        "fotos_disponibles": True}


def test_un_reto_ya_publicado_tambien_se_ve(bd):
    d = detalle(bd, fila(tipo="reto", publicacion_id=None, reto_id=RETO), rt=reto(estado="abierto")).json()
    assert d["reportado"]["estado"] == "abierto"
    assert "estado" not in bd.consultas_de("SELECT r.id")[0][0].split("WHERE")[1]


def test_un_reto_sin_foto_da_lista_vacia(bd):
    d = detalle(bd, fila(tipo="reto", publicacion_id=None, reto_id=RETO), rt=reto(tiene_imagen=False)).json()
    assert d["reportado"]["imagenes"] == []


def test_un_reto_borrado_lo_dice(bd):
    d = detalle(bd, fila(tipo="reto", publicacion_id=None, reto_id=None)).json()
    assert d["reportado"]["existe"] is False and "reto ya no existe" in d["reportado"]["mensaje"]


def test_la_consulta_del_reto_no_trae_los_bytes_de_la_foto(bd):
    detalle(bd, fila(tipo="reto", publicacion_id=None, reto_id=RETO), rt=reto())
    assert "i.datos" not in bd.consultas_de("SELECT r.id")[0][0] and "EXISTS" in bd.consultas_de("SELECT r.id")[0][0]


# ---------------------------------------------------------------- GET /admin/reportes/{id}: usuaria

def test_el_reporte_de_una_usuaria_muestra_la_publicacion_con_la_que_se_la_identifico(bd):
    d = detalle(bd, fila(tipo="usuaria"), pub=publicacion()).json()["reportado"]
    assert d["tipo"] == "usuaria" and d["existe"] is True and d["seudonimo"] == "Flor"
    assert d["publicacion_de_referencia"]["titulo"] == "Bolsa de tela"
    assert d["publicacion_de_referencia"]["imagenes"] == [f"/imagenes/{F1}", f"/imagenes/{F2}"]


def test_usuaria_con_la_publicacion_de_referencia_borrada(bd):
    d = detalle(bd, fila(tipo="usuaria", publicacion_id=None)).json()["reportado"]
    assert d["existe"] is True and d["publicacion_de_referencia"]["existe"] is False
    assert "ya no existe" in d["publicacion_de_referencia"]["mensaje"]


def test_usuaria_con_la_cuenta_borrada(bd):
    d = detalle(bd, fila(tipo="usuaria", publicacion_id=None, usuaria_reportada_id=None, reportada=None)).json()
    assert d["reportado"]["existe"] is False and "cuenta ya no existe" in d["reportado"]["mensaje"]
    assert d["otros_reportes_de_lo_mismo"] == 0


# ---------------------------------------------------------------- GET /admin/reportes/{id}: otros y privacidad

@pytest.mark.parametrize("tipo,columna,valor", [
    ("publicacion", "publicacion_id", PUB), ("reto", "reto_id", RETO), ("usuaria", "usuaria_reportada_id", USUARIA)])
def test_cuenta_los_otros_reportes_de_lo_mismo_segun_el_tipo(bd, tipo, columna, valor):
    f = fila(tipo=tipo, publicacion_id=PUB if tipo != "reto" else None, reto_id=RETO if tipo == "reto" else None)
    d = detalle(bd, f, pub=publicacion(), rt=reto(), otros=3).json()
    assert d["otros_reportes_de_lo_mismo"] == 3
    sql, params = bd.consultas[-1]
    assert f"AND {columna} = %s" in sql and params == (7, tipo, valor)


def test_el_detalle_no_trae_ningun_dato_real(bd):
    d = detalle(bd, fila(), pub=publicacion())
    texto = " ".join(c[0].lower() for c in bd.consultas)
    assert not any(p in texto for p in ("correo", "pin_hash", "telefono", "punto_entrega", "zona_publica", "avatar"))
    assert USUARIA not in d.text                                    # tampoco el id de la usuaria reportada


def test_un_reporte_que_no_existe_es_404(bd):
    bd.responder("WHERE x.id = %s", [])
    r = bd.cliente.get("/admin/reportes/999", headers=CON_LLAVE)
    assert r.status_code == 404 and r.json()["detail"] == "No encontramos ese reporte"


def test_un_id_que_no_es_numero_es_422(bd):
    assert bd.cliente.get("/admin/reportes/abc", headers=CON_LLAVE).status_code == 422


# ---------------------------------------------------------------- POST: en-revision / resolver / descartar

CAMBIOS = [("en-revision", "en_revision", False), ("resolver", "resuelto", True), ("descartar", "descartado", True)]


@pytest.mark.parametrize("ruta,estado,cierra", CAMBIOS)
def test_cambia_el_estado_con_nota(bd, ruta, estado, cierra):
    cerrado = FECHA if cierra else None
    bd.responder("UPDATE reportes SET estado", [{"id": 7, "estado": estado, "nota_equipo": "Todo en orden", "cerrado_en": cerrado}])
    r = bd.cliente.post(f"/admin/reportes/7/{ruta}", json={"nota": "  Todo en orden  "}, headers=CON_LLAVE)
    assert r.status_code == 200
    assert r.json() == {"id": 7, "estado": estado, "nota_equipo": "Todo en orden",
                        "cerrado_en": "2026-12-01T10:00:00+00:00" if cierra else None}
    sql, params = bd.consultas[0]
    assert params == (estado, "Todo en orden", 7, ["nuevo", "en_revision"])
    assert "WHERE id = %s AND estado = ANY(%s)" in sql                 # solo cambia un reporte abierto
    assert ("cerrado_en = now()" in sql) is cierra                      # la fecha de cierre solo al resolver o descartar
    assert bd.confirmaciones == 1


@pytest.mark.parametrize("ruta,estado,cierra", CAMBIOS)
def test_la_nota_es_opcional_y_conserva_la_que_ya_habia(bd, ruta, estado, cierra):
    bd.responder("UPDATE reportes SET estado", [{"id": 7, "estado": estado, "nota_equipo": "Anterior", "cerrado_en": None}])
    assert bd.cliente.post(f"/admin/reportes/7/{ruta}", headers=CON_LLAVE).status_code == 200            # sin cuerpo
    assert bd.cliente.post(f"/admin/reportes/7/{ruta}", json={}, headers=CON_LLAVE).status_code == 200    # cuerpo vacío
    assert bd.cliente.post(f"/admin/reportes/7/{ruta}", json={"nota": "   "}, headers=CON_LLAVE).status_code == 200
    assert [p[1] for _, p in bd.consultas_de("UPDATE")] == [None, None, None]
    assert "COALESCE(%s, nota_equipo)" in bd.consultas[0][0]


@pytest.mark.parametrize("ruta,estado,cierra", CAMBIOS)
def test_un_reporte_ya_cerrado_responde_409(bd, ruta, estado, cierra):
    bd.responder("UPDATE reportes SET estado", [])
    bd.responder("SELECT estado FROM reportes WHERE id", [{"estado": "resuelto"}])
    r = bd.cliente.post(f"/admin/reportes/7/{ruta}", headers=CON_LLAVE)
    assert r.status_code == 409 and r.json()["detail"] == "Este reporte ya está cerrado (resuelto)"
    assert bd.confirmaciones == 0 and bd.deshacer == 1


@pytest.mark.parametrize("ruta,estado,cierra", CAMBIOS)
def test_cerrar_un_reporte_que_no_existe_es_404(bd, ruta, estado, cierra):
    bd.responder("UPDATE reportes SET estado", [])
    bd.responder("SELECT estado FROM reportes WHERE id", [])
    assert bd.cliente.post(f"/admin/reportes/999/{ruta}", headers=CON_LLAVE).status_code == 404


@pytest.mark.parametrize("ruta", ["en-revision", "resolver", "descartar"])
@pytest.mark.parametrize("nota", ["x" * 501, 5, ["a"]])
def test_una_nota_demasiado_larga_o_de_otro_tipo_es_422(bd, ruta, nota):
    assert bd.cliente.post(f"/admin/reportes/7/{ruta}", json={"nota": nota}, headers=CON_LLAVE).status_code == 422
    assert bd.consultas == []


def test_una_nota_de_500_caracteres_cabe(bd):
    bd.responder("UPDATE reportes SET estado", [{"id": 7, "estado": "resuelto", "nota_equipo": "x" * 500, "cerrado_en": FECHA}])
    assert bd.cliente.post("/admin/reportes/7/resolver", json={"nota": "x" * 500}, headers=CON_LLAVE).status_code == 200


def test_cerrar_no_toca_lo_reportado_ni_la_cuenta(bd):
    """Suspender o bloquear cuentas queda para una fase posterior: solo se escribe en `reportes`."""
    bd.responder("UPDATE reportes SET estado", [{"id": 7, "estado": "resuelto", "nota_equipo": None, "cerrado_en": FECHA}])
    bd.cliente.post("/admin/reportes/7/resolver", headers=CON_LLAVE)
    escrituras = [s for s, _ in bd.consultas if s.startswith(("UPDATE", "INSERT", "DELETE"))]
    assert len(escrituras) == 1 and escrituras[0].startswith("UPDATE reportes SET")


def test_un_id_que_no_es_numero_es_422_al_cerrar(bd):
    assert bd.cliente.post("/admin/reportes/abc/resolver", headers=CON_LLAVE).status_code == 422
