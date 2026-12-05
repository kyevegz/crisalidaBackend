"""Publicar productos y servicios (issue 12.13): validaciones de `PublicacionIn` y reglas de POST /publicaciones.

Las pruebas no usan Neon: la base es `bd_falsa.BDFalsa`, con transacciones simuladas.
"""
from decimal import Decimal

import pytest
from pydantic import ValidationError

import dependencias
import publicaciones
import seguridad
from bd_falsa import BDFalsa, cabecera, cliente

UID = "u-vendedora"


def datos(**cambios):
    """Una publicación válida de producto; cada prueba cambia solo lo que quiere probar."""
    base = {"tipo": "producto", "categoria": "Tejido", "titulo": "Bolsa tejida", "descripcion": "Hecha a mano",
            "precio": "250", "opcion_entrega": 1}
    base.update(cambios)
    return base


def invalido(**cambios):
    with pytest.raises(ValidationError):
        publicaciones.PublicacionIn(**datos(**cambios))


def valido(**cambios):
    return publicaciones.PublicacionIn(**datos(**cambios))


# ================================================================ validaciones del modelo

def test_una_publicacion_normal_es_valida():
    p = valido()
    assert p.titulo == "Bolsa tejida"
    assert p.precio == Decimal("250")


@pytest.mark.parametrize("titulo,bien", [("ab", False), ("abc", True), ("a" * 120, True), ("a" * 121, False)])
def test_titulo_de_3_a_120(titulo, bien):
    if bien:
        assert valido(titulo=titulo).titulo == titulo
    else:
        invalido(titulo=titulo)


def test_titulo_con_solo_espacios_no_cuenta():
    """Pasaba el largo mínimo (4 espacios) y llegaba vacío a la base de datos."""
    invalido(titulo="    ")


@pytest.mark.parametrize("largo,bien", [(0, True), (1000, True), (1001, False)])
def test_descripcion_hasta_1000(largo, bien):
    if bien:
        valido(descripcion="a" * largo)
    else:
        invalido(descripcion="a" * largo)


def test_descripcion_vacia_queda_como_none():
    assert valido(descripcion="").descripcion is None


@pytest.mark.parametrize("precio,bien", [
    ("0", False), ("-5", False), ("0.01", True), ("100000", True), ("100000.01", False), ("250.5", True),
    ("10.123", False),      # solo 2 decimales
])
def test_precio_mayor_a_cero_y_hasta_100000(precio, bien):
    if bien:
        valido(precio=precio)
    else:
        invalido(precio=precio)


@pytest.mark.parametrize("largo,bien", [(80, True), (81, False)])
def test_zona_publica_hasta_80(largo, bien):
    if bien:
        valido(zona_publica="z" * largo)
    else:
        invalido(zona_publica="z" * largo)


@pytest.mark.parametrize("largo,bien", [(200, True), (201, False)])
def test_direccion_hasta_200(largo, bien):
    if bien:
        valido(punto_entrega="d" * largo)
    else:
        invalido(punto_entrega="d" * largo)


def test_nota_de_precio_hasta_40():
    valido(nota_precio="n" * 40)
    invalido(nota_precio="n" * 41)


@pytest.mark.parametrize("campo", ["titulo", "descripcion", "zona_publica", "nota_precio"])
@pytest.mark.parametrize("contacto", [
    "escríbeme al 55 1234 5678",
    "mi correo es ana@correo.com",
    "mira https://wa.me/525512345678",
])
def test_texto_publico_no_acepta_telefonos_correos_ni_ligas(campo, contacto):
    invalido(**{campo: contacto})


def test_los_espacios_de_mas_se_limpian():
    assert valido(titulo="  Bolsa     tejida  ").titulo == "Bolsa tejida"


def test_tipo_y_categoria_validos():
    invalido(tipo="otra-cosa")
    invalido(categoria="x")            # mínimo 2 caracteres
    invalido(categoria="c" * 61)       # máximo 60


@pytest.mark.parametrize("opcion,bien", [(0, False), (1, True), (3, True), (4, False)])
def test_opcion_de_entrega_de_1_a_3(opcion, bien):
    if bien:
        valido(opcion_entrega=opcion)
    else:
        invalido(opcion_entrega=opcion)


def test_un_producto_necesita_opcion_de_entrega():
    with pytest.raises(ValidationError):
        publicaciones.PublicacionIn(tipo="producto", categoria="Tejido", titulo="Bolsa", precio="10")


def test_un_producto_ignora_lo_que_es_solo_de_servicios():
    p = valido(modalidad_servicio=1, esquema_cobro=2)
    assert p.modalidad_servicio is None and p.esquema_cobro is None


def test_un_servicio_necesita_modalidad_y_esquema_de_cobro():
    base = {"tipo": "servicio", "categoria": "Costura", "titulo": "Arreglos de ropa", "precio": "80"}
    with pytest.raises(ValidationError):
        publicaciones.PublicacionIn(**base)
    with pytest.raises(ValidationError):
        publicaciones.PublicacionIn(**base, modalidad_servicio=1)
    with pytest.raises(ValidationError):
        publicaciones.PublicacionIn(**base, esquema_cobro=1)
    s = publicaciones.PublicacionIn(**base, modalidad_servicio=1, esquema_cobro=2, opcion_entrega=2)
    assert s.opcion_entrega is None     # lo de productos se descarta


def test_costo_de_insumos_y_horas():
    valido(costo_insumos="0", horas_dedicacion="1.5")
    invalido(costo_insumos="-1")
    invalido(horas_dedicacion="0")
    invalido(tiempo_elaboracion_horas=721)


# ================================================================ POST /publicaciones

@pytest.fixture
def entorno(monkeypatch):
    bd = BDFalsa()
    bd.agregar_usuaria(UID, "vendedora")
    bd.agregar_usuaria("u-compradora", "compradora", seudonimo="Compra")
    bd.instalar(monkeypatch, publicaciones, dependencias)
    monkeypatch.setattr(publicaciones, "AUTOAPROBAR", False)
    return bd, cliente(publicaciones.router)


def publicar(c, cuerpo=None, uid=UID, rol="vendedora"):
    return c.post("/publicaciones", json=cuerpo or datos(), headers=cabecera(uid, rol))


def test_sin_sesion_no_publica(entorno):
    bd, c = entorno
    r = c.post("/publicaciones", json=datos())
    assert r.status_code == 401
    assert bd.consultas == []


def test_una_compradora_no_puede_publicar(entorno):
    bd, c = entorno
    r = publicar(c, uid="u-compradora", rol="compradora")
    assert r.status_code == 403
    assert bd.datos["publicaciones"] == []


def test_publicar_deja_la_publicacion_en_revision(entorno):
    bd, c = entorno
    r = publicar(c)
    assert r.status_code == 201
    assert r.json()["estado"] == "en_revision"
    [fila] = bd.datos["publicaciones"]
    assert fila["usuaria_id"] == UID and fila["titulo"] == "Bolsa tejida" and fila["estado"] == "en_revision"


def test_con_autoaprobar_queda_activa(entorno, monkeypatch):
    bd, c = entorno
    monkeypatch.setattr(publicaciones, "AUTOAPROBAR", True)
    assert publicar(c).json()["estado"] == "activo"


def test_la_direccion_privada_se_guarda_cifrada(entorno):
    bd, c = entorno
    publicar(c, datos(punto_entrega="Calle Hidalgo 12, Pénjamo", zona_publica="Centro"))
    [fila] = bd.datos["publicaciones"]
    assert fila["zona_publica"] == "Centro"
    assert "Hidalgo" not in fila["punto_entrega_cifrado"]
    assert seguridad.descifrar_texto(fila["punto_entrega_cifrado"]) == "Calle Hidalgo 12, Pénjamo"


def test_sin_direccion_no_se_guarda_nada_cifrado(entorno):
    bd, c = entorno
    publicar(c, datos(punto_entrega="   "))
    assert bd.datos["publicaciones"][0]["punto_entrega_cifrado"] is None


def test_datos_invalidos_responden_422_y_no_tocan_la_base(entorno):
    bd, c = entorno
    for malo in (datos(precio="0"), datos(titulo="ab"), datos(descripcion="a" * 1001),
                 datos(zona_publica="z" * 81), datos(punto_entrega="d" * 201), datos(precio="100000.01")):
        assert publicar(c, malo).status_code == 422
    assert bd.datos["publicaciones"] == []
    assert bd.consultas_de("INSERT INTO publicaciones") == []


def test_titulo_de_puros_espacios_da_422_y_no_guarda(entorno):
    bd, c = entorno
    assert publicar(c, datos(titulo="     ")).status_code == 422
    assert bd.datos["publicaciones"] == []


def test_una_categoria_que_no_existe_da_422_y_no_guarda(entorno):
    bd, c = entorno
    r = publicar(c, datos(categoria="No existe"))
    assert r.status_code == 422
    assert bd.datos["publicaciones"] == []


def test_el_estado_lo_decide_el_servidor_no_la_usuaria(entorno):
    """Aunque la app mande `estado: activo`, la publicación entra a revisión."""
    bd, c = entorno
    publicar(c, datos(estado="activo"))
    assert bd.datos["publicaciones"][0]["estado"] == "en_revision"