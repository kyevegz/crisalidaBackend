"""CORS para el panel de administración (issue 14.2a): qué orígenes se permiten y qué no. Sin base de datos."""
import importlib

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import cors

PAGES = "https://kyevegz.github.io"
LOCAL = "http://127.0.0.1:5500"


# ---------------------------------------------------------------- leer PANEL_ORIGENES

def test_sin_variable_no_se_permite_ningun_origen():
    assert cors.origenes_permitidos(None) == []
    assert cors.origenes_permitidos("") == []
    assert cors.origenes_permitidos(" , ,") == []


def test_acepta_varios_separados_por_comas_y_espacios():
    assert cors.origenes_permitidos(f" {PAGES} , {LOCAL} ") == [PAGES, LOCAL]


def test_quita_la_diagonal_final_pasa_a_minusculas_y_no_repite():
    assert cors.origenes_permitidos("https://KyeVegz.github.io/,https://kyevegz.github.io") == [PAGES]


def test_acepta_puerto_y_localhost():
    assert cors.origenes_permitidos("http://localhost:3000,https://panel.ejemplo.com:8443") == [
        "http://localhost:3000", "https://panel.ejemplo.com:8443"]


@pytest.mark.parametrize("malo", [
    "*",
    "https://*.github.io",
    "https://kyevegz.github.io/crisalidaPanel",       # con ruta: el origen no lleva ruta
    "https://kyevegz.github.io/crisalidaPanel/",
    "https://kyevegz.github.io/?x=1",
    "https://usuario:clave@kyevegz.github.io",
    "http://kyevegz.github.io",                       # http solo en local
    "http://192.168.1.10:5500",
    "kyevegz.github.io",                              # sin esquema
    "ftp://kyevegz.github.io",
    "https://",
    "https://ka yevegz.com",
    "https://kyevegz.github.io:99999",
])
def test_lo_que_no_es_un_origen_valido_se_ignora(malo):
    assert cors.origenes_permitidos(malo) == []


def test_un_origen_malo_no_tumba_a_los_buenos(caplog):
    with caplog.at_level("WARNING", logger="crisalida.cors"):
        assert cors.origenes_permitidos(f"{PAGES}/crisalidaPanel,{LOCAL}") == [LOCAL]
    assert "se ignora" in caplog.text and "sin ruta" in caplog.text


# ---------------------------------------------------------------- lo que el navegador ve

def app_con(valor):
    app = FastAPI()

    @app.get("/admin/prueba")
    def get():
        return {"ok": True}

    @app.post("/admin/sesion")
    def post():
        return {"ok": True}

    cors.instalar_cors(app, valor)
    return TestClient(app)


def preguntar(c, origen, metodo="POST", encabezados="authorization,content-type", ruta="/admin/sesion"):
    return c.options(ruta, headers={"Origin": origen, "Access-Control-Request-Method": metodo,
                                    "Access-Control-Request-Headers": encabezados})


def test_el_preflight_del_panel_se_aprueba():
    r = preguntar(app_con(PAGES), PAGES)
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] == PAGES
    permitidos = r.headers["access-control-allow-headers"].lower()
    assert "authorization" in permitidos and "content-type" in permitidos
    assert r.headers["access-control-max-age"] == "600"


def test_nunca_se_permiten_credenciales_de_navegador_ni_asterisco():
    r = preguntar(app_con(PAGES), PAGES)
    assert "access-control-allow-credentials" not in r.headers
    assert r.headers["access-control-allow-origin"] != "*"


def test_una_respuesta_normal_lleva_el_permiso_y_deja_leer_retry_after():
    r = app_con(PAGES).get("/admin/prueba", headers={"Origin": PAGES})
    assert r.headers["access-control-allow-origin"] == PAGES
    assert "retry-after" in r.headers.get("access-control-expose-headers", "").lower()


def test_el_servidor_local_de_pruebas_tambien_puede_si_se_escribio():
    c = app_con(f"{PAGES},{LOCAL}")
    assert preguntar(c, LOCAL).headers["access-control-allow-origin"] == LOCAL


@pytest.mark.parametrize("origen", [
    "https://otra-pagina.com",
    "https://kyevegz.github.io.malo.com",
    "http://kyevegz.github.io",                 # mismo dominio pero con http
    "https://kyevegz.github.io:8443",           # mismo dominio con otro puerto
    LOCAL,                                      # no está en la lista de este caso
])
def test_un_origen_no_escrito_no_recibe_permiso(origen):
    c = app_con(PAGES)
    r = preguntar(c, origen)
    assert r.status_code == 400
    assert "access-control-allow-origin" not in r.headers
    r = c.get("/admin/prueba", headers={"Origin": origen})
    assert "access-control-allow-origin" not in r.headers


def test_solo_get_post_y_options():
    c = app_con(PAGES)
    assert preguntar(c, PAGES, "GET").status_code == 200
    for metodo in ("DELETE", "PUT", "PATCH"):
        assert preguntar(c, PAGES, metodo).status_code == 400, metodo


def test_no_se_permite_el_encabezado_de_la_llave_del_equipo():
    """El panel nunca debe mandar X-Admin-Key: el navegador ni siquiera la intentará."""
    assert preguntar(app_con(PAGES), PAGES, encabezados="x-admin-key").status_code == 400


def test_sin_orígenes_no_se_instala_nada_y_nadie_recibe_permiso():
    c = app_con("")
    r = c.get("/admin/prueba", headers={"Origin": PAGES})
    assert r.status_code == 200 and "access-control-allow-origin" not in r.headers
    assert preguntar(c, PAGES).status_code == 405        # sin middleware, OPTIONS ni existe


def test_una_llamada_sin_origen_no_cambia(monkeypatch):
    # La app de Android y curl no mandan Origin: todo sigue igual que antes.
    r = app_con(PAGES).get("/admin/prueba")
    assert r.status_code == 200 and "access-control-allow-origin" not in r.headers


# ---------------------------------------------------------------- main.py la usa

def test_main_activa_cors_con_la_variable(monkeypatch):
    import main
    monkeypatch.setenv("PANEL_ORIGENES", f"{PAGES}/crisalidaPanel,{LOCAL}")
    try:
        main = importlib.reload(main)
        c = TestClient(main.app)
        assert preguntar(c, LOCAL, ruta="/admin/sesion").headers["access-control-allow-origin"] == LOCAL
        assert preguntar(c, PAGES, ruta="/admin/sesion").status_code == 400     # la escribieron con ruta: se ignoró
    finally:
        monkeypatch.delenv("PANEL_ORIGENES")
        importlib.reload(main)


def test_main_sin_variable_no_permite_ningun_origen(monkeypatch):
    import main
    monkeypatch.delenv("PANEL_ORIGENES", raising=False)
    main = importlib.reload(main)
    assert "access-control-allow-origin" not in preguntar(TestClient(main.app), PAGES, ruta="/admin/sesion").headers
