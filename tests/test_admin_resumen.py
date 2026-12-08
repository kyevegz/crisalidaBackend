"""Panel de administración, issue 14.3a: la foto de cualquier reto, el aviso de foto en los pendientes y /admin/resumen.

Sin base de datos real: la falsa de bd_falsa.py responde lo que cada prueba le indica.
"""
import pytest

import admin
import dependencias
import resumen
import seguridad
import sesion_equipo
from bd_falsa import BDFalsa, cabecera, cliente
from reembolsos import ESTADOS_DE_LISTA

LLAVE = "k" * 32
CON_LLAVE = {"x-admin-key": LLAVE}
ID = "22222222-2222-2222-2222-222222222222"
FOTO = b"\x89PNG\r\n\x1a\n" + bytes(range(200))
RUTAS = [f"/admin/retos/{ID}/imagen", "/admin/resumen"]
FRAGMENTO_IMAGEN = "FROM retos r LEFT JOIN reto_imagenes"


@pytest.fixture
def entorno(monkeypatch):
    monkeypatch.setenv("ADMIN_API_KEY", LLAVE)
    bd = BDFalsa()
    bd.instalar(monkeypatch, admin, resumen, sesion_equipo, dependencias)
    bd.cliente = cliente(admin.router, resumen.router)
    return bd


def con_token(bd):
    """Encabezados de una integrante del equipo que ya inició sesión."""
    bd.agregar_equipo("majo@crisalida.app", "hash-que-no-se-usa")
    return {"Authorization": f"Bearer {seguridad.crear_token_equipo('eq-1', 0)}"}


# ---------------------------------------------------------------- quién puede entrar

@pytest.mark.parametrize("ruta", RUTAS)
def test_sin_credenciales_es_401_y_no_toca_la_base(entorno, ruta):
    assert entorno.cliente.get(ruta).status_code == 401
    assert entorno.consultas == []


@pytest.mark.parametrize("ruta", RUTAS)
def test_con_llave_incorrecta_es_401(entorno, ruta):
    assert entorno.cliente.get(ruta, headers={"x-admin-key": "x" * 32}).status_code == 401
    assert entorno.consultas == []


@pytest.mark.parametrize("ruta", RUTAS)
def test_un_token_de_usuaria_no_sirve(entorno, ruta):
    entorno.agregar_usuaria("u-1", rol="compradora")
    assert entorno.cliente.get(ruta, headers=cabecera("u-1", "compradora")).status_code == 401
    assert [c for c in entorno.consultas if "reto_imagenes" in c[0] or "count(*)" in c[0]] == []


@pytest.mark.parametrize("ruta", RUTAS)
def test_sin_llave_configurada_la_llave_esta_apagada(entorno, monkeypatch, ruta):
    monkeypatch.delenv("ADMIN_API_KEY")
    assert entorno.cliente.get(ruta, headers=CON_LLAVE).status_code == 503


def test_el_token_del_equipo_abre_las_dos_rutas(entorno):
    h = con_token(entorno)
    entorno.responder(FRAGMENTO_IMAGEN, [{"id": ID, "mime": "image/png", "datos": FOTO}])
    entorno.responder("AS reportes", [{"retos": 0, "publicaciones": 0, "reembolsos": 0, "reportes": 0}])
    assert entorno.cliente.get(f"/admin/retos/{ID}/imagen", headers=h).status_code == 200
    assert entorno.cliente.get("/admin/resumen", headers=h).status_code == 200


# ---------------------------------------------------------------- GET /admin/retos/{id}/imagen

def test_devuelve_la_foto_con_su_tipo_y_sin_cache_compartido(entorno):
    entorno.responder(FRAGMENTO_IMAGEN, [{"id": ID, "mime": "image/png", "datos": memoryview(FOTO)}])   # BYTEA llega como memoryview
    r = entorno.cliente.get(f"/admin/retos/{ID}/imagen", headers=CON_LLAVE)
    assert r.status_code == 200
    assert r.content == FOTO
    assert r.headers["content-type"] == "image/png"
    assert r.headers["cache-control"] == "private, max-age=300"
    assert r.headers["x-content-type-options"] == "nosniff"


def test_no_filtra_por_estado_del_reto(entorno):
    """La consulta no menciona el estado: sirve para retos en revisión, abiertos, rechazados, reportados..."""
    entorno.responder(FRAGMENTO_IMAGEN, [{"id": ID, "mime": "image/jpeg", "datos": FOTO}])
    entorno.cliente.get(f"/admin/retos/{ID}/imagen", headers=CON_LLAVE)
    sql, params = entorno.consultas[-1]
    assert "estado" not in sql and params == (ID,)


def test_un_reto_sin_foto_da_404_que_lo_explica(entorno):
    entorno.responder(FRAGMENTO_IMAGEN, [{"id": ID, "mime": None, "datos": None}])
    r = entorno.cliente.get(f"/admin/retos/{ID}/imagen", headers=CON_LLAVE)
    assert r.status_code == 404 and r.json()["detail"] == "Este reto no tiene foto"


def test_un_reto_que_no_existe_da_otro_404(entorno):
    entorno.responder(FRAGMENTO_IMAGEN, [])
    r = entorno.cliente.get(f"/admin/retos/{ID}/imagen", headers=CON_LLAVE)
    assert r.status_code == 404 and r.json()["detail"] == "No encontramos ese reto"


def test_la_consulta_no_lee_datos_de_la_usuaria(entorno):
    entorno.responder(FRAGMENTO_IMAGEN, [{"id": ID, "mime": "image/png", "datos": FOTO}])
    entorno.cliente.get(f"/admin/retos/{ID}/imagen", headers=CON_LLAVE)
    sql = entorno.consultas[-1][0].lower()
    assert "usuarias" not in sql and "correo" not in sql


def test_la_ruta_de_la_foto_no_estorba_a_pendientes(entorno):
    entorno.responder("FROM retos r", [])
    assert entorno.cliente.get("/admin/retos/pendientes", headers=CON_LLAVE).status_code == 200


# ---------------------------------------------------------------- GET /admin/retos/pendientes: foto

def fila_reto(rid, tiene_imagen):
    return {"id": rid, "titulo": "Cartel", "descripcion": "x" * 20, "compensacion": 150, "fecha_limite": "2026-12-20",
            "creado_en": "2026-12-01", "revisado_en": None, "categoria": "Diseño", "publicado_por": "Dueña",
            "tiene_imagen": tiene_imagen, "reportes": 0, "motivos": []}


def test_pendientes_indica_si_cada_reto_tiene_foto_y_su_ruta_de_administracion(entorno):
    otro = "33333333-3333-3333-3333-333333333333"
    entorno.responder("FROM retos r", [fila_reto(ID, True), fila_reto(otro, False)])
    retos = entorno.cliente.get("/admin/retos/pendientes", headers=CON_LLAVE).json()["retos"]
    assert retos[0]["imagen_ruta"] == f"/admin/retos/{ID}/imagen"
    assert retos[1]["imagen_ruta"] is None
    assert all("tiene_imagen" not in r for r in retos)           # el campo interno no sale


def test_pendientes_pregunta_por_la_foto_sin_traerla(entorno):
    entorno.responder("FROM retos r", [])
    entorno.cliente.get("/admin/retos/pendientes", headers=CON_LLAVE)
    sql = entorno.consultas[-1][0]
    assert "EXISTS (SELECT 1 FROM reto_imagenes" in sql and "datos" not in sql      # solo si existe, nunca los bytes


def test_pendientes_solo_muestra_seudonimos(entorno):
    entorno.responder("FROM retos r", [fila_reto(ID, True)])
    sql_antes = len(entorno.consultas)
    entorno.cliente.get("/admin/retos/pendientes", headers=CON_LLAVE)
    sql = entorno.consultas[sql_antes][0]
    assert "u.seudonimo" in sql
    assert not any(c in sql for c in ("correo", "pin_hash", "municipio", "localidad", "telefono"))


# ---------------------------------------------------------------- GET /admin/resumen

def test_resumen_devuelve_los_cuatro_numeros(entorno):
    entorno.responder("AS reportes", [{"retos": 3, "publicaciones": 5, "reembolsos": 2, "reportes": 7}])
    r = entorno.cliente.get("/admin/resumen", headers=CON_LLAVE)
    assert r.status_code == 200
    assert r.json() == {"retos": 3, "publicaciones": 5, "reembolsos": 2, "reportes": 7}


def test_resumen_con_todo_en_cero(entorno):
    entorno.responder("AS reportes", [{"retos": 0, "publicaciones": 0, "reembolsos": 0, "reportes": 0}])
    assert entorno.cliente.get("/admin/resumen", headers=CON_LLAVE).json() == {
        "retos": 0, "publicaciones": 0, "reembolsos": 0, "reportes": 0}


def test_resumen_son_enteros_aunque_la_base_devuelva_otro_tipo(entorno):
    from decimal import Decimal
    entorno.responder("AS reportes", [{"retos": Decimal(3), "publicaciones": 5, "reembolsos": 2, "reportes": 1}])
    cuerpo = entorno.cliente.get("/admin/resumen", headers=CON_LLAVE).json()
    assert all(type(v) is int for v in cuerpo.values())


def test_resumen_se_pide_con_una_sola_consulta_y_cuenta_lo_correcto(entorno):
    entorno.responder("AS reportes", [{"retos": 1, "publicaciones": 1, "reembolsos": 1, "reportes": 1}])
    entorno.cliente.get("/admin/resumen", headers=CON_LLAVE)
    (sql, params), = entorno.consultas
    assert "FROM retos WHERE estado = 'en_revision'" in sql
    assert "FROM publicaciones WHERE estado = 'en_revision'" in sql
    assert "FROM reportes WHERE estado = 'nuevo'" in sql
    assert params == (["solicitado", "aprobado"],)
    assert params[0] == ESTADOS_DE_LISTA["abiertas"]      # los mismos reembolsos que lista GET /admin/reembolsos
    assert sql.count("count(*)") == 4


def test_resumen_no_trae_nada_de_las_usuarias(entorno):
    entorno.responder("AS reportes", [{"retos": 1, "publicaciones": 1, "reembolsos": 1, "reportes": 1}])
    entorno.cliente.get("/admin/resumen", headers=CON_LLAVE)
    sql = entorno.consultas[-1][0].lower()
    assert "usuarias" not in sql and "seudonimo" not in sql
