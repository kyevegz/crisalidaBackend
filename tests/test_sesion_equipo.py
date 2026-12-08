"""Inicio de sesión del equipo para el panel (issue 14.1a): POST /admin/sesion, el token y su uso en /admin.

No se usa Neon: la base es la falsa de bd_falsa.py (que entiende las consultas de la migración 026).
"""
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt
import pytest

import admin
import dependencias
import liberacion
import seguridad
import sesion_equipo
from bd_falsa import BDFalsa, cabecera, cliente

LLAVE = "k" * 32
CORREO = "majo@crisalida.app"
CONTRASENA = "una contraseña larga y buena"
T0 = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
ID_RETO = "22222222-2222-2222-2222-222222222222"

# bcrypt con el costo real (12) tarda ~0.25 s por intento y estas pruebas hacen decenas: aquí se usa el costo mínimo (4).
# El costo no cambia la lógica; la prueba de más abajo verifica que `hashear_contrasena_equipo` sí usa el real.
HASH = bcrypt.hashpw(seguridad._preparar_contrasena_equipo(CONTRASENA), bcrypt.gensalt(rounds=4)).decode()
HASH_FALSO = bcrypt.hashpw(b"relleno", bcrypt.gensalt(rounds=4)).decode()


class Reloj:
    def __init__(self):
        self.ahora = T0

    def __call__(self):
        return self.ahora

    def pasar(self, **kw):
        self.ahora += timedelta(**kw)


@pytest.fixture
def mundo(monkeypatch):
    monkeypatch.setenv("ADMIN_API_KEY", LLAVE)
    bd = BDFalsa()
    bd.instalar(monkeypatch, sesion_equipo, admin, dependencias)
    bd.reloj = Reloj()
    monkeypatch.setattr(sesion_equipo, "_ahora", bd.reloj)
    monkeypatch.setattr(sesion_equipo, "HASH_FALSO_EQUIPO", HASH_FALSO)
    monkeypatch.setattr(admin, "avisar_publicadora", lambda *a: None)
    bd.equipo_id = bd.agregar_equipo(CORREO, HASH)
    bd.cliente = cliente(sesion_equipo.router, admin.router)
    return bd


def entrar(mundo, correo=CORREO, contrasena=CONTRASENA):
    return mundo.cliente.post("/admin/sesion", json={"correo": correo, "contrasena": contrasena})


def token(mundo):
    r = entrar(mundo)
    assert r.status_code == 200, r.text
    return r.json()["token"]


def bearer(t):
    return {"Authorization": f"Bearer {t}"}


# ---------------------------------------------------------------- iniciar sesión

def test_con_correo_y_contrasena_correctos_entrega_un_token_de_8_horas(mundo):
    r = entrar(mundo)
    assert r.status_code == 200
    cuerpo = r.json()
    assert cuerpo["tipo"] == "bearer"
    assert cuerpo["expira_en"] == 8 * 3600
    assert cuerpo["nombre"] == "Majo" and cuerpo["correo"] == CORREO
    datos = jwt.decode(cuerpo["token"], seguridad.JWT_SECRET, algorithms=["HS256"])
    assert datos["modo"] == "equipo" and datos["sub"] == mundo.equipo_id
    assert datos["exp"] - datos["iat"] == 8 * 3600


def test_no_importan_las_mayusculas_ni_los_espacios_del_correo(mundo):
    assert entrar(mundo, "  MAJO@Crisalida.App ").status_code == 200


def test_anota_el_ultimo_acceso(mundo):
    entrar(mundo)
    assert mundo.datos["equipo"][mundo.equipo_id]["ultimo_acceso"] == T0


def test_el_cuerpo_incompleto_es_422(mundo):
    assert mundo.cliente.post("/admin/sesion", json={"correo": CORREO}).status_code == 422
    assert mundo.cliente.post("/admin/sesion", json={"correo": CORREO, "contrasena": ""}).status_code == 422
    assert mundo.cliente.post("/admin/sesion", json={"correo": CORREO, "contrasena": "x" * 201}).status_code == 422


def test_la_ruta_de_sesion_no_pide_llave_ni_token(mundo):
    # Si pidiera credenciales, nadie podría iniciar sesión.
    assert entrar(mundo).status_code == 200


# ---------------------------------------------------------------- fallos: todos iguales

def test_correo_inexistente_y_contrasena_incorrecta_responden_lo_mismo(mundo):
    a = entrar(mundo, "nadie@crisalida.app", CONTRASENA)
    b = entrar(mundo, CORREO, "otra contraseña distinta")
    assert (a.status_code, a.json(), dict(a.headers).get("retry-after")) == \
           (b.status_code, b.json(), dict(b.headers).get("retry-after"))
    assert a.status_code == 401
    assert a.json()["detail"] == "Correo o contraseña incorrectos"


def test_una_persona_desactivada_responde_igual_que_un_fallo_y_aunque_la_contrasena_sea_buena(mundo):
    mundo.datos["equipo"][mundo.equipo_id]["activo"] = False
    r = entrar(mundo)
    assert r.status_code == 401 and r.json()["detail"] == "Correo o contraseña incorrectos"


def test_un_fallo_no_entrega_token(mundo):
    assert "token" not in entrar(mundo, CORREO, "incorrecta-incorrecta").text


# ---------------------------------------------------------------- bloqueo

def fallar(mundo, veces, correo=CORREO):
    return [entrar(mundo, correo, "incorrecta-incorrecta").status_code for _ in range(veces)]


@pytest.mark.parametrize("correo", [CORREO, "nadie@crisalida.app"], ids=["correo existente", "correo inexistente"])
def test_tras_5_fallos_seguidos_responde_429_durante_15_minutos(mundo, correo):
    assert fallar(mundo, 5, correo) == [401] * 5           # los 5 fallos responden 401
    r = entrar(mundo, correo, CONTRASENA)                  # el 6.º, aunque traiga la contraseña buena, ya es 429
    assert r.status_code == 429
    assert r.headers["retry-after"] == str(15 * 60)

    mundo.reloj.pasar(minutes=14)
    r = entrar(mundo, correo, CONTRASENA)
    assert r.status_code == 429
    assert r.headers["retry-after"] == str(60)

    mundo.reloj.pasar(minutes=1, seconds=1)                # ya pasaron los 15 minutos
    if correo == CORREO:
        assert entrar(mundo, correo, CONTRASENA).status_code == 200
    else:
        assert entrar(mundo, correo, CONTRASENA).status_code == 401


def test_el_bloqueo_es_igual_para_un_correo_que_existe_y_uno_que_no(mundo):
    a = (fallar(mundo, 5, CORREO), entrar(mundo, CORREO))
    b = (fallar(mundo, 5, "nadie@crisalida.app"), entrar(mundo, "nadie@crisalida.app"))
    assert a[0] == b[0] and a[1].status_code == b[1].status_code == 429
    assert a[1].json() == b[1].json() and a[1].headers["retry-after"] == b[1].headers["retry-after"]


def test_mientras_esta_bloqueada_no_se_revisa_la_contrasena(mundo, monkeypatch):
    fallar(mundo, 5)
    llamadas = []
    monkeypatch.setattr(sesion_equipo, "verificar_contrasena_equipo", lambda *a: llamadas.append(a) or True)
    assert entrar(mundo).status_code == 429
    assert llamadas == []


def test_4_fallos_no_bloquean(mundo):
    assert fallar(mundo, 4) == [401] * 4
    assert entrar(mundo).status_code == 200


def test_un_inicio_correcto_reinicia_la_cuenta(mundo):
    fallar(mundo, 4)
    assert entrar(mundo).status_code == 200
    assert fallar(mundo, 4) == [401] * 4                   # vuelve a tener 4 oportunidades, no 0
    assert entrar(mundo).status_code == 200


def test_despues_del_bloqueo_se_empieza_de_cero(mundo):
    fallar(mundo, 5)
    mundo.reloj.pasar(minutes=16)
    assert fallar(mundo, 4) == [401] * 4                   # no se bloquea al primer fallo nuevo
    assert fallar(mundo, 1) == [401]
    assert entrar(mundo).status_code == 429


def test_los_fallos_de_hace_mas_de_un_dia_se_olvidan(mundo):
    fallar(mundo, 4)
    mundo.reloj.pasar(days=1, minutes=1)
    assert fallar(mundo, 1) == [401]
    assert entrar(mundo).status_code == 200                # 4 viejos + 1 nuevo no suman 5


def test_el_bloqueo_de_un_correo_no_afecta_a_otro(mundo):
    mundo.agregar_equipo("jimena@crisalida.app", HASH, nombre="Jimena")
    fallar(mundo, 5)
    assert entrar(mundo, "jimena@crisalida.app").status_code == 200


def test_las_filas_de_intentos_viejas_se_borran(mundo):
    fallar(mundo, 1, "alguien@crisalida.app")
    mundo.reloj.pasar(days=2)
    entrar(mundo)
    assert "alguien@crisalida.app" not in mundo.datos["equipo_intentos"]


def test_no_se_confirma_nada_al_responder_429(mundo):
    fallar(mundo, 5)
    antes = mundo.confirmaciones
    entrar(mundo)
    assert mundo.confirmaciones == antes


# ---------------------------------------------------------------- el token sirve en /admin

RUTAS = [
    ("get", "/admin/retos/pendientes", None),
    ("get", "/admin/publicaciones/pendientes", None),
    ("post", f"/admin/retos/{ID_RETO}/aprobar", None),
    ("post", f"/admin/retos/{ID_RETO}/rechazar", {"motivo": "No cumple las reglas"}),
]


def llamar(c, metodo, ruta, cuerpo=None, headers=None):
    return getattr(c, metodo)(ruta, headers=headers, **({"json": cuerpo} if cuerpo else {}))


@pytest.mark.parametrize("metodo,ruta,cuerpo", RUTAS)
def test_el_token_del_equipo_abre_las_rutas_de_admin(mundo, metodo, ruta, cuerpo):
    mundo.responder("FROM retos", [])
    mundo.responder("FROM publicaciones", [])
    r = llamar(mundo.cliente, metodo, ruta, cuerpo, bearer(token(mundo)))
    assert r.status_code not in (401, 403, 503), r.text   # 404 si el reto no existe: ya pasó la puerta


@pytest.mark.parametrize("metodo,ruta,cuerpo", RUTAS)
def test_la_llave_compartida_sigue_funcionando(mundo, metodo, ruta, cuerpo):
    mundo.responder("FROM retos", [])
    mundo.responder("FROM publicaciones", [])
    r = llamar(mundo.cliente, metodo, ruta, cuerpo, {"x-admin-key": LLAVE})
    assert r.status_code not in (401, 403, 503), r.text


@pytest.mark.parametrize("metodo,ruta,cuerpo", RUTAS)
def test_sin_ninguna_credencial_es_401(mundo, metodo, ruta, cuerpo):
    assert llamar(mundo.cliente, metodo, ruta, cuerpo).status_code == 401


def test_el_token_funciona_aunque_la_llave_no_este_configurada(mundo, monkeypatch):
    t = token(mundo)
    monkeypatch.delenv("ADMIN_API_KEY")
    mundo.responder("FROM retos", [])
    assert mundo.cliente.get("/admin/retos/pendientes", headers=bearer(t)).status_code == 200


def test_un_token_invalido_es_401_aunque_venga_la_llave_correcta(mundo):
    r = mundo.cliente.get("/admin/retos/pendientes", headers={**bearer("basura"), "x-admin-key": LLAVE})
    assert r.status_code == 401


def test_un_token_caducado_es_401(mundo):
    t = token(mundo)
    vencido = jwt.encode({"sub": mundo.equipo_id, "modo": "equipo", "sv": 0,
                          "exp": datetime.now(timezone.utc) - timedelta(seconds=1)},
                         seguridad.JWT_SECRET, algorithm="HS256")
    assert mundo.cliente.get("/admin/retos/pendientes", headers=bearer(vencido)).status_code == 401
    mundo.responder("FROM retos", [])
    assert mundo.cliente.get("/admin/retos/pendientes", headers=bearer(t)).status_code == 200


def test_un_token_firmado_con_otro_secreto_es_401(mundo):
    falso = jwt.encode({"sub": mundo.equipo_id, "modo": "equipo", "sv": 0,
                        "exp": datetime.now(timezone.utc) + timedelta(hours=1)}, "otro-secreto-" * 4, algorithm="HS256")
    assert mundo.cliente.get("/admin/retos/pendientes", headers=bearer(falso)).status_code == 401


def test_desactivar_a_la_persona_cierra_su_sesion_al_instante(mundo):
    t = token(mundo)
    mundo.datos["equipo"][mundo.equipo_id]["activo"] = False
    assert mundo.cliente.get("/admin/retos/pendientes", headers=bearer(t)).status_code == 401


def test_cambiar_la_contrasena_cierra_las_sesiones_anteriores(mundo):
    t = token(mundo)
    mundo.datos["equipo"][mundo.equipo_id]["version_sesion"] += 1
    assert mundo.cliente.get("/admin/retos/pendientes", headers=bearer(t)).status_code == 401
    mundo.responder("FROM retos", [])
    assert mundo.cliente.get("/admin/retos/pendientes", headers=bearer(token(mundo))).status_code == 200


def test_si_la_persona_ya_no_existe_es_401(mundo):
    t = token(mundo)
    mundo.datos["equipo"].clear()
    assert mundo.cliente.get("/admin/retos/pendientes", headers=bearer(t)).status_code == 401


# ---------------------------------------------------------------- el token del equipo y el de la app no se mezclan

def test_un_token_de_usuaria_no_abre_admin(mundo):
    mundo.agregar_usuaria("u-1", rol="vendedora")
    for rol in ("vendedora", "compradora"):
        mundo.agregar_usuaria("u-1", rol=rol)
        r = mundo.cliente.get("/admin/retos/pendientes", headers=cabecera("u-1", rol))
        assert r.status_code == 401


def test_solo_el_modo_del_token_distingue_al_equipo_de_la_app(mundo):
    """Aunque el `sub` fuera el id de una integrante real (y la versión de sesión coincidiera), un token cuyo modo no
    es «equipo» no abre /admin: lo único que separa los dos mundos es ese modo."""
    for modo in ("normal", "camuflaje"):
        t = seguridad.crear_token(mundo.equipo_id, modo, "vendedora", 0)
        assert mundo.cliente.get("/admin/retos/pendientes", headers=bearer(t)).status_code == 401, modo
    t = seguridad.crear_token_registro(mundo.equipo_id)
    assert mundo.cliente.get("/admin/retos/pendientes", headers=bearer(t)).status_code == 401


def test_el_pase_de_registro_y_el_de_camuflaje_tampoco(mundo):
    registro = {"Authorization": f"Bearer {seguridad.crear_token_registro('mariposa')}"}
    camuflaje = {"Authorization": f"Bearer {seguridad.crear_token('u-1', 'camuflaje')}"}
    for h in (registro, camuflaje):
        assert mundo.cliente.get("/admin/retos/pendientes", headers=h).status_code == 401


def test_un_token_del_equipo_no_sirve_como_token_de_usuaria(mundo):
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient

    app = FastAPI()

    @app.get("/yo")
    def yo(u: dict = Depends(dependencias.usuaria_actual)):
        return u

    @app.get("/radar")
    def radar(u: dict = Depends(dependencias.sesion_radar)):
        return u

    @app.get("/registro")
    def registro(u: dict = Depends(dependencias.sesion_registro)):
        return u

    c = TestClient(app)
    mundo.agregar_usuaria(mundo.equipo_id)                 # aunque el id coincidiera con una usuaria real
    for ruta in ("/yo", "/radar", "/registro"):
        assert c.get(ruta, headers=bearer(token(mundo))).status_code in (401, 403), ruta


# ---------------------------------------------------------------- /pagos/liberar no cambia

def test_el_pago_a_vendedoras_sigue_pidiendo_solo_la_llave(mundo, monkeypatch):
    c = cliente(liberacion.router)
    assert c.post("/pagos/liberar", headers=bearer(token(mundo))).status_code == 401   # el token del equipo no basta
    assert c.post("/pagos/liberar").status_code == 401
    assert c.post("/pagos/liberar", headers={"x-admin-key": "x" * 32}).status_code == 401
    monkeypatch.delenv("ADMIN_API_KEY")
    assert c.post("/pagos/liberar", headers={"x-admin-key": LLAVE}).status_code == 503


# ---------------------------------------------------------------- contraseñas

def test_la_contrasena_solo_se_guarda_como_hash_y_toda_cuenta_para_bcrypt():
    larga = "a" * 80
    h = seguridad.hashear_contrasena_equipo(larga)
    assert larga not in h and h.startswith("$2")
    assert seguridad.verificar_contrasena_equipo(larga, h)
    assert not seguridad.verificar_contrasena_equipo("a" * 79 + "b", h)      # pasados los 72 bytes de bcrypt también cuenta


def test_el_hash_real_usa_costo_12():
    assert seguridad.hashear_contrasena_equipo(CONTRASENA).startswith("$2b$12$")
    assert seguridad.HASH_FALSO_EQUIPO.startswith("$2b$12$")


def test_el_hash_de_una_contrasena_no_vale_como_pin():
    assert not seguridad.verificar_pin("123456", HASH)


@pytest.mark.parametrize("c", ["", "corta", "x" * 11, "x" * 129])
def test_la_contrasena_debe_tener_de_12_a_128_caracteres(c):
    with pytest.raises(ValueError):
        seguridad.validar_contrasena_equipo(c)


@pytest.mark.parametrize("c", ["x" * 12, "x" * 128])
def test_los_limites_son_validos(c):
    assert seguridad.validar_contrasena_equipo(c) == c


def test_un_hash_dañado_no_rompe_la_verificacion():
    assert seguridad.verificar_contrasena_equipo("loquesea", "esto-no-es-un-hash") is False
