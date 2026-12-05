"""Moderación de publicaciones en /admin (issue 12.12).

No usa la base de datos real ni manda correos: la conexión y el aviso se reemplazan por falsos.
"""
import sys
import types
from contextlib import contextmanager

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

# `db.py` se conecta a Neon al importarse; en las pruebas se importa `admin` con un `db` falso y luego se restaura.
_db_original = sys.modules.get("db")
sys.modules["db"] = types.SimpleNamespace(obtener_conexion=None)
try:
    import admin
finally:
    if _db_original is None:
        sys.modules.pop("db", None)
    else:
        sys.modules["db"] = _db_original

LLAVE = "k" * 32
ID = "11111111-1111-1111-1111-111111111111"
ENCABEZADO = {"x-admin-key": LLAVE}


class CursorFalso:
    """Devuelve, en orden, lo que cada fetchone()/fetchall() debe responder, y guarda las consultas hechas."""

    def __init__(self, respuestas):
        self.respuestas = list(respuestas)
        self.consultas = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        self.consultas.append((" ".join(sql.split()), params))

    def fetchone(self):
        return self.respuestas.pop(0)

    def fetchall(self):
        return self.respuestas.pop(0)


class ConexionFalsa:
    def __init__(self, cursor):
        self._cursor = cursor
        self.confirmada = False
        self.deshecha = False

    def cursor(self):
        return self._cursor

    def commit(self):
        self.confirmada = True

    def rollback(self):
        self.deshecha = True


@pytest.fixture
def entorno(monkeypatch):
    """Cliente de pruebas con la llave configurada; `preparar(respuestas)` fija lo que responde la base."""
    monkeypatch.setenv("ADMIN_API_KEY", LLAVE)
    avisos = []
    monkeypatch.setattr(admin, "avisar_publicadora", lambda *args: avisos.append(args))
    app = FastAPI()
    app.include_router(admin.router)
    estado = types.SimpleNamespace(cursor=None, conexion=None, avisos=avisos, cliente=TestClient(app))

    def preparar(respuestas):
        estado.cursor = CursorFalso(respuestas)
        estado.conexion = ConexionFalsa(estado.cursor)

        @contextmanager
        def falsa():
            yield estado.conexion

        monkeypatch.setattr(admin, "obtener_conexion", falsa)

    estado.preparar = preparar
    return estado


# ---------------------------------------------------------------- la llave del equipo

RUTAS = [
    ("get", "/admin/publicaciones/pendientes", None),
    ("post", f"/admin/publicaciones/{ID}/aprobar", None),
    ("post", f"/admin/publicaciones/{ID}/rechazar", {"motivo": "Las fotos no se ven bien"}),
]


@pytest.mark.parametrize("metodo,ruta,cuerpo", RUTAS)
def test_sin_llave_no_pasa(entorno, metodo, ruta, cuerpo):
    entorno.preparar([])
    r = getattr(entorno.cliente, metodo)(ruta, **({"json": cuerpo} if cuerpo else {}))
    assert r.status_code == 401
    assert entorno.cursor.consultas == []   # ni siquiera se tocó la base


@pytest.mark.parametrize("metodo,ruta,cuerpo", RUTAS)
def test_llave_incorrecta_no_pasa(entorno, metodo, ruta, cuerpo):
    entorno.preparar([])
    r = getattr(entorno.cliente, metodo)(ruta, headers={"x-admin-key": "x" * 32}, **({"json": cuerpo} if cuerpo else {}))
    assert r.status_code == 401
    assert entorno.cursor.consultas == []


def test_sin_llave_configurada_la_administracion_esta_apagada(entorno, monkeypatch):
    monkeypatch.delenv("ADMIN_API_KEY")
    entorno.preparar([])
    r = entorno.cliente.get("/admin/publicaciones/pendientes", headers=ENCABEZADO)
    assert r.status_code == 503


# ---------------------------------------------------------------- lista de pendientes

def test_pendientes_muestra_lo_necesario_y_nunca_datos_privados(entorno):
    fila = {
        "id": ID, "titulo": "Bolsa tejida", "tipo": "producto", "categoria": "Tejido", "precio": 250,
        "creada_en": "2026-12-01T10:00:00Z", "vendedora": "Lunaria", "descripcion": "Hecha a mano",
        "zona_publica": "Pénjamo", "imagenes": ["aaa", "bbb"],
    }
    entorno.preparar([[fila]])
    r = entorno.cliente.get("/admin/publicaciones/pendientes", headers=ENCABEZADO)
    assert r.status_code == 200
    p = r.json()["publicaciones"][0]
    assert p["titulo"] == "Bolsa tejida" and p["tipo"] == "producto" and p["categoria"] == "Tejido"
    assert p["precio"] == 250 and p["vendedora"] == "Lunaria" and p["creada_en"]
    assert p["imagenes"] == ["/imagenes/aaa", "/imagenes/bbb"]
    # la consulta nunca lee la dirección privada ni datos reales de la vendedora
    sql = entorno.cursor.consultas[0][0].lower()
    assert "en_revision" in sql
    for prohibido in ("punto_entrega", "correo", "municipio", "localidad", "pin_hash", "codigo_recuperacion"):
        assert prohibido not in sql
    for prohibido in ("punto_entrega", "correo", "usuaria_id"):
        assert prohibido not in p


def test_pendientes_sin_nada_devuelve_lista_vacia(entorno):
    entorno.preparar([[]])
    r = entorno.cliente.get("/admin/publicaciones/pendientes", headers=ENCABEZADO)
    assert r.json() == {"publicaciones": []}


# ---------------------------------------------------------------- aprobar

def _publicacion(estado="en_revision"):
    return {"id": ID, "titulo": "Bolsa tejida", "estado": estado, "usuaria_id": "u-1"}


def test_aprobar_pasa_a_activo_y_avisa(entorno):
    entorno.preparar([_publicacion()])
    r = entorno.cliente.post(f"/admin/publicaciones/{ID}/aprobar", headers=ENCABEZADO)
    assert r.status_code == 200
    assert r.json() == {"publicacion_id": ID, "estado": "activo"}
    actualizacion = entorno.cursor.consultas[-1]
    assert "UPDATE publicaciones" in actualizacion[0]
    assert actualizacion[1][0] == "activo" and actualizacion[1][1] is None   # sin motivo
    assert entorno.conexion.confirmada
    assert len(entorno.avisos) == 1 and entorno.avisos[0][0] == "u-1" and "aprobada" in entorno.avisos[0][1]


# ---------------------------------------------------------------- rechazar

def test_rechazar_guarda_el_motivo(entorno):
    entorno.preparar([_publicacion()])
    r = entorno.cliente.post(f"/admin/publicaciones/{ID}/rechazar", headers=ENCABEZADO,
                             json={"motivo": "  Las fotos   no se ven bien  "})
    assert r.status_code == 200
    assert r.json() == {"publicacion_id": ID, "estado": "rechazado"}
    actualizacion = entorno.cursor.consultas[-1]
    assert actualizacion[1][0] == "rechazado"
    assert actualizacion[1][1] == "Las fotos no se ven bien"   # espacios normalizados
    assert entorno.conexion.confirmada
    assert "Las fotos no se ven bien" in entorno.avisos[0][2]


@pytest.mark.parametrize("cuerpo", [{}, {"motivo": ""}, {"motivo": "no"}, {"motivo": "x" * 301}])
def test_rechazar_exige_un_motivo_valido(entorno, cuerpo):
    entorno.preparar([_publicacion()])
    r = entorno.cliente.post(f"/admin/publicaciones/{ID}/rechazar", headers=ENCABEZADO, json=cuerpo)
    assert r.status_code == 422
    assert entorno.cursor.consultas == []


# ---------------------------------------------------------------- casos de error

@pytest.mark.parametrize("accion,cuerpo", [("aprobar", None), ("rechazar", {"motivo": "No cumple las reglas"})])
def test_publicacion_inexistente_da_404(entorno, accion, cuerpo):
    entorno.preparar([None])
    r = entorno.cliente.post(f"/admin/publicaciones/{ID}/{accion}", headers=ENCABEZADO, **({"json": cuerpo} if cuerpo else {}))
    assert r.status_code == 404
    assert entorno.conexion.deshecha and not entorno.conexion.confirmada
    assert entorno.avisos == []


@pytest.mark.parametrize("estado", ["activo", "pausado", "rechazado"])
def test_solo_se_revisa_lo_que_esta_en_revision(entorno, estado):
    entorno.preparar([_publicacion(estado)])
    r = entorno.cliente.post(f"/admin/publicaciones/{ID}/aprobar", headers=ENCABEZADO)
    assert r.status_code == 409
    assert not any("UPDATE publicaciones" in c[0] for c in entorno.cursor.consultas)
    assert entorno.avisos == []