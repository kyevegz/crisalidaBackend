"""Rutas /admin de retos (issue 12.13): con y sin `x-admin-key`, y la revisión de retos.

Las de publicaciones están en test_admin_publicaciones.py. Aquí tampoco se usa Neon ni se mandan correos.
"""
from decimal import Decimal

import pytest

import admin
from bd_falsa import BDFalsa, cliente

LLAVE = "k" * 32
ID = "22222222-2222-2222-2222-222222222222"
CON_LLAVE = {"x-admin-key": LLAVE}

RUTAS = [
    ("get", "/admin/retos/pendientes", None),
    ("post", f"/admin/retos/{ID}/aprobar", None),
    ("post", f"/admin/retos/{ID}/rechazar", {"motivo": "No cumple las reglas"}),
]
FRAGMENTO_RETO = "FROM retos WHERE id::text"


@pytest.fixture
def entorno(monkeypatch):
    monkeypatch.setenv("ADMIN_API_KEY", LLAVE)
    bd = BDFalsa()
    bd.instalar(monkeypatch, admin)
    avisos = []
    monkeypatch.setattr(admin, "avisar_publicadora", lambda *a: avisos.append(a))
    bd.avisos = avisos
    return bd, cliente(admin.router)


def llamar(c, metodo, ruta, cuerpo=None, headers=None):
    return getattr(c, metodo)(ruta, headers=headers, **({"json": cuerpo} if cuerpo else {}))


def reto_en(estado, titulo="Necesito un cartel"):
    return {"id": ID, "titulo": titulo, "estado": estado, "publicado_por": "u-dueña"}


# ---------------------------------------------------------------- la llave del equipo

@pytest.mark.parametrize("metodo,ruta,cuerpo", RUTAS)
def test_sin_llave_responde_401_y_no_toca_la_base(entorno, metodo, ruta, cuerpo):
    bd, c = entorno
    assert llamar(c, metodo, ruta, cuerpo).status_code == 401
    assert bd.consultas == []


@pytest.mark.parametrize("metodo,ruta,cuerpo", RUTAS)
def test_llave_incorrecta_responde_401(entorno, metodo, ruta, cuerpo):
    bd, c = entorno
    assert llamar(c, metodo, ruta, cuerpo, {"x-admin-key": "x" * 32}).status_code == 401
    assert bd.consultas == []


@pytest.mark.parametrize("metodo,ruta,cuerpo", RUTAS)
def test_la_llave_de_una_usuaria_no_sirve(entorno, metodo, ruta, cuerpo):
    """Un token de sesión de la app no es la llave del equipo."""
    bd, c = entorno
    assert llamar(c, metodo, ruta, cuerpo, {"Authorization": "Bearer lo-que-sea"}).status_code == 401


@pytest.mark.parametrize("metodo,ruta,cuerpo", RUTAS)
def test_sin_llave_configurada_la_administracion_esta_apagada(entorno, monkeypatch, metodo, ruta, cuerpo):
    bd, c = entorno
    monkeypatch.delenv("ADMIN_API_KEY")
    assert llamar(c, metodo, ruta, cuerpo, CON_LLAVE).status_code == 503


def test_una_llave_configurada_demasiado_corta_tambien_la_apaga(entorno, monkeypatch):
    bd, c = entorno
    monkeypatch.setenv("ADMIN_API_KEY", "corta")
    assert llamar(c, "get", "/admin/retos/pendientes", None, {"x-admin-key": "corta"}).status_code == 503


# ---------------------------------------------------------------- pendientes

def test_pendientes_lista_los_retos_con_sus_reportes(entorno):
    bd, c = entorno
    bd.responder("FROM retos r", [
        {"id": ID, "titulo": "Cartel", "descripcion": "x" * 20, "compensacion": Decimal("150"), "fecha_limite": "2026-12-20",
         "creado_en": "2026-12-01", "revisado_en": None, "categoria": "Diseño", "publicado_por": "Dueña",
         "reportes": 2, "motivos": ["spam", "contacto"]},
        {"id": "33333333-3333-3333-3333-333333333333", "titulo": "Otro", "descripcion": "y" * 20, "compensacion": Decimal("80"),
         "fecha_limite": "2026-12-21", "creado_en": "2026-12-02", "revisado_en": None, "categoria": "Diseño",
         "publicado_por": "Otra", "reportes": 0, "motivos": []},
    ])
    r = c.get("/admin/retos/pendientes", headers=CON_LLAVE)
    assert r.status_code == 200
    retos = r.json()["retos"]
    assert [x["por_reportes"] for x in retos] == [True, False]
    assert retos[0]["compensacion"] == 150.0


def test_pendientes_acepta_limite_y_desde_dentro_de_rango(entorno):
    bd, c = entorno
    bd.responder("FROM retos r", [])
    assert c.get("/admin/retos/pendientes?limite=10&desde=20", headers=CON_LLAVE).status_code == 200
    assert bd.consultas_de("SELECT r.id")[0][1] == (10, 20)
    assert c.get("/admin/retos/pendientes?limite=0", headers=CON_LLAVE).status_code == 422
    assert c.get("/admin/retos/pendientes?limite=201", headers=CON_LLAVE).status_code == 422


# ---------------------------------------------------------------- aprobar y rechazar

def test_aprobar_pasa_el_reto_a_abierto_y_avisa(entorno):
    bd, c = entorno
    bd.responder(FRAGMENTO_RETO, [reto_en("en_revision")])
    r = c.post(f"/admin/retos/{ID}/aprobar", headers=CON_LLAVE)
    assert r.status_code == 200
    assert r.json() == {"reto_id": ID, "estado": "abierto"}
    estado, motivo, _ = bd.consultas_de("UPDATE retos SET")[0][1]
    assert (estado, motivo) == ("abierto", None)
    assert bd.confirmaciones == 1
    usuaria, asunto, texto = bd.avisos[0]
    assert usuaria == "u-dueña" and "aprobado" in asunto and "Necesito un cartel" in texto


def test_rechazar_guarda_el_motivo_ya_sin_espacios_de_mas(entorno):
    bd, c = entorno
    bd.responder(FRAGMENTO_RETO, [reto_en("en_revision")])
    r = c.post(f"/admin/retos/{ID}/rechazar", json={"motivo": "  Pide   dinero por adelantado  "}, headers=CON_LLAVE)
    assert r.status_code == 200
    assert r.json()["estado"] == "rechazado"
    assert bd.consultas_de("UPDATE retos SET")[0][1][:2] == ("rechazado", "Pide dinero por adelantado")
    assert "Pide dinero por adelantado" in bd.avisos[0][2]


@pytest.mark.parametrize("motivo", ["", "    ", "no", "x" * 301])
def test_el_motivo_del_rechazo_debe_tener_de_5_a_300(entorno, motivo):
    bd, c = entorno
    bd.responder(FRAGMENTO_RETO, [reto_en("en_revision")])
    assert c.post(f"/admin/retos/{ID}/rechazar", json={"motivo": motivo}, headers=CON_LLAVE).status_code == 422
    assert bd.consultas_de("UPDATE") == []


def test_rechazar_sin_motivo_da_422(entorno):
    bd, c = entorno
    assert c.post(f"/admin/retos/{ID}/rechazar", json={}, headers=CON_LLAVE).status_code == 422


def test_un_reto_que_no_existe_da_404(entorno):
    bd, c = entorno
    bd.responder(FRAGMENTO_RETO, [])
    assert c.post(f"/admin/retos/{ID}/aprobar", headers=CON_LLAVE).status_code == 404
    assert bd.avisos == []


@pytest.mark.parametrize("estado", ["abierto", "rechazado", "completado", "asignado"])
def test_un_reto_que_ya_no_esta_en_revision_da_409(entorno, estado):
    bd, c = entorno
    bd.responder(FRAGMENTO_RETO, [reto_en(estado)])
    r = c.post(f"/admin/retos/{ID}/aprobar", headers=CON_LLAVE)
    assert r.status_code == 409
    assert bd.consultas_de("UPDATE") == []
    assert bd.avisos == []
    assert bd.deshacer == 1