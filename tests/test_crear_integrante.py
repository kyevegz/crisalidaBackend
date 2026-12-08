"""El script que crea y administra a las integrantes del equipo (issue 14.1a). Sin Neon: base falsa y consola simulada."""
import sys
import types
from contextlib import contextmanager

import pytest

import crear_integrante as ci
import seguridad
from bd_falsa import BDFalsa

CLAVE = "una contraseña larga y buena"


@pytest.fixture
def bd(monkeypatch):
    bd = BDFalsa()
    # `main` importa `db.obtener_conexion` al ejecutarse: se le da la conexión de la base falsa.
    @contextmanager
    def prestar():
        from bd_falsa import Conexion
        yield Conexion(bd)

    monkeypatch.setitem(sys.modules, "db", types.SimpleNamespace(obtener_conexion=prestar))
    return bd


def consola(*respuestas):
    """Respuestas que el script recibe en vez del teclado (cada llamada saca la siguiente)."""
    it = iter(respuestas)
    return lambda *_a, **_k: next(it)


def correr(argv=None, preguntas=(), claves=()):
    return ci.main(argv or [], pedir=consola(*claves), preguntar=consola(*preguntas))


# ---------------------------------------------------------------- crear

def test_crea_a_una_integrante_con_la_contrasena_pedida_por_consola(bd, capsys):
    codigo = correr(preguntas=["  Majo@Crisalida.App ", "  Majo   Vázquez "], claves=[CLAVE, CLAVE])
    assert codigo == 0
    (fila,) = bd.datos["equipo"].values()
    assert fila["correo"] == "majo@crisalida.app" and fila["nombre"] == "Majo Vázquez" and fila["activo"]
    assert fila["contrasena_hash"] != CLAVE and CLAVE not in fila["contrasena_hash"]
    assert seguridad.verificar_contrasena_equipo(CLAVE, fila["contrasena_hash"])
    assert "Integrante creada" in capsys.readouterr().out
    assert bd.confirmaciones == 1


def test_la_contrasena_no_se_imprime(bd, capsys):
    correr(preguntas=["majo@crisalida.app", "Majo"], claves=[CLAVE, CLAVE])
    salida = capsys.readouterr()
    assert CLAVE not in salida.out + salida.err


def test_una_contrasena_corta_no_crea_nada(bd, capsys):
    assert correr(preguntas=["majo@crisalida.app", "Majo"], claves=["corta", "corta"]) == 1
    assert bd.datos["equipo"] == {} and bd.consultas == []
    assert "12" in capsys.readouterr().err


def test_exactamente_12_caracteres_se_acepta(bd):
    assert correr(preguntas=["majo@crisalida.app", "Majo"], claves=["x" * 12, "x" * 12]) == 0


def test_si_las_dos_contrasenas_no_coinciden_no_crea_nada(bd, capsys):
    assert correr(preguntas=["majo@crisalida.app", "Majo"], claves=[CLAVE, CLAVE + "x"]) == 1
    assert bd.datos["equipo"] == {} and bd.consultas == []
    assert "no son iguales" in capsys.readouterr().err


@pytest.mark.parametrize("correo", ["", "sin-arroba", "ab"])
def test_un_correo_invalido_no_crea_nada(bd, correo):
    assert correr(preguntas=[correo, "Majo"], claves=[CLAVE, CLAVE]) == 1
    assert bd.datos["equipo"] == {}


def test_un_nombre_vacio_no_crea_nada(bd):
    assert correr(preguntas=["majo@crisalida.app", "   "], claves=[CLAVE, CLAVE]) == 1
    assert bd.datos["equipo"] == {}


def test_un_correo_repetido_no_se_duplica_ni_cambia_su_contrasena(bd, capsys):
    correr(preguntas=["majo@crisalida.app", "Majo"], claves=[CLAVE, CLAVE])
    antes = dict(next(iter(bd.datos["equipo"].values())))
    assert correr(preguntas=["MAJO@crisalida.app", "Otra"], claves=["otra contraseña larga", "otra contraseña larga"]) == 1
    assert len(bd.datos["equipo"]) == 1 and next(iter(bd.datos["equipo"].values())) == antes
    assert "Ya existe" in capsys.readouterr().err


# ---------------------------------------------------------------- cambiar contraseña / activar / desactivar

def sembrar(bd):
    correr(preguntas=["majo@crisalida.app", "Majo"], claves=[CLAVE, CLAVE])
    return next(iter(bd.datos["equipo"].values()))


def test_cambiar_la_contrasena_cierra_sesiones_y_quita_el_bloqueo(bd, capsys):
    fila = sembrar(bd)
    bd.datos["equipo_intentos"]["majo@crisalida.app"] = {"intentos": 3, "bloqueado_hasta": None, "actualizado_en": 0}
    nueva = "otra contraseña larga y nueva"
    assert correr(["--cambiar-contrasena", "Majo@crisalida.app"], claves=[nueva, nueva]) == 0
    guardada = bd.datos["equipo"][fila["id"]]
    assert seguridad.verificar_contrasena_equipo(nueva, guardada["contrasena_hash"])
    assert not seguridad.verificar_contrasena_equipo(CLAVE, guardada["contrasena_hash"])
    assert guardada["version_sesion"] == 1
    assert bd.datos["equipo_intentos"] == {}


def test_cambiar_la_contrasena_de_alguien_que_no_existe(bd, capsys):
    assert correr(["--cambiar-contrasena", "nadie@crisalida.app"], claves=[CLAVE, CLAVE]) == 1
    assert "No existe" in capsys.readouterr().err


def test_cambiar_la_contrasena_por_una_corta_no_toca_nada(bd):
    fila = sembrar(bd)
    antes = dict(bd.datos["equipo"][fila["id"]])
    assert correr(["--cambiar-contrasena", "majo@crisalida.app"], claves=["corta", "corta"]) == 1
    assert bd.datos["equipo"][fila["id"]] == antes


def test_desactivar_y_activar(bd, capsys):
    fila = sembrar(bd)
    assert correr(["--desactivar", "MAJO@crisalida.app"]) == 0
    assert bd.datos["equipo"][fila["id"]]["activo"] is False
    assert correr(["--activar", "majo@crisalida.app"]) == 0
    assert bd.datos["equipo"][fila["id"]]["activo"] is True


def test_desactivar_a_alguien_que_no_existe(bd, capsys):
    assert correr(["--desactivar", "nadie@crisalida.app"]) == 1
    assert "No existe" in capsys.readouterr().err


def test_las_acciones_no_se_pueden_mezclar(bd):
    with pytest.raises(SystemExit):
        correr(["--activar", "a@b.c", "--desactivar", "a@b.c"])
