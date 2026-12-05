"""Retos publicados (issue 12.13): validaciones de `RetoIn`, reglas de POST /retos, "mis retos" y validar/rechazar
entregas. Las pruebas no usan Neon: la base es `bd_falsa.BDFalsa`.
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from pydantic import ValidationError

import dependencias
import retos_publicados as rp
from bd_falsa import BDFalsa, cabecera, cliente

DUENA = "u-compradora"          # quien publica los retos
OTRA = "u-otra-compradora"
VENDEDORA = "u-vendedora"


def en(**tiempo):
    return (datetime.now(timezone.utc) + timedelta(**tiempo)).isoformat()


def reto(**cambios):
    base = {"titulo": "Necesito un cartel", "categoria_id": 7, "compensacion": "150",
            "descripcion": "Un cartel pintado a mano para mi tienda de la esquina.", "fecha_limite": en(days=5)}
    base.update(cambios)
    return base


# ================================================================ validaciones de RetoIn

def modelo(**cambios):
    return rp.RetoIn(**reto(**cambios))


def invalido(**cambios):
    with pytest.raises(ValidationError):
        modelo(**cambios)


def test_un_reto_normal_es_valido():
    r = modelo()
    assert r.titulo == "Necesito un cartel" and r.compensacion == Decimal("150.00")
    assert r.duracion_min == 60 and r.dificultad == "media"


@pytest.mark.parametrize("largo,bien", [(4, False), (5, True), (120, True), (121, False)])
def test_titulo_de_5_a_120(largo, bien):
    invalido(titulo="t" * largo) if not bien else modelo(titulo="t" * largo)


def test_el_titulo_se_mide_sin_espacios_de_mas():
    invalido(titulo="  a  b  ")
    assert modelo(titulo="  Cartel    grande  ").titulo == "Cartel grande"


@pytest.mark.parametrize("largo,bien", [(19, False), (20, True), (1500, True), (1501, False)])
def test_descripcion_de_20_a_1500(largo, bien):
    invalido(descripcion="d" * largo) if not bien else modelo(descripcion="d" * largo)


@pytest.mark.parametrize("monto,bien", [("9.99", False), ("10", True), ("5000", True), ("5000.01", False), ("-10", False)])
def test_recompensa_de_10_a_5000(monto, bien):
    invalido(compensacion=monto) if not bien else modelo(compensacion=monto)


@pytest.mark.parametrize("minutos,bien", [(4, False), (5, True), (1440, True), (1441, False)])
def test_duracion_de_5_minutos_a_24_horas(minutos, bien):
    invalido(duracion_min=minutos) if not bien else modelo(duracion_min=minutos)


def test_dificultad_solo_facil_media_o_dificil():
    modelo(dificultad="facil")
    invalido(dificultad="imposible")


def test_habilidad_hasta_80():
    assert modelo(habilidad_requerida="h" * 80).habilidad_requerida == "h" * 80
    invalido(habilidad_requerida="h" * 81)
    assert modelo(habilidad_requerida="   ").habilidad_requerida is None


def test_la_fecha_limite_debe_traer_zona_horaria():
    invalido(fecha_limite=(datetime.now() + timedelta(days=2)).replace(tzinfo=None).isoformat())


@pytest.mark.parametrize("cuando,bien", [
    (dict(minutes=30), False), (dict(days=-1), False), (dict(hours=2), True), (dict(days=59), True), (dict(days=61), False),
])
def test_la_fecha_limite_va_de_1_hora_a_60_dias(cuando, bien):
    invalido(fecha_limite=en(**cuando)) if not bien else modelo(fecha_limite=en(**cuando))


# ================================================================ POST /retos

@pytest.fixture
def entorno(monkeypatch):
    bd = BDFalsa()
    bd.agregar_usuaria(DUENA, "compradora", seudonimo="Dueña")
    bd.agregar_usuaria(OTRA, "compradora", seudonimo="Otra")
    bd.agregar_usuaria(VENDEDORA, "vendedora")
    bd.instalar(monkeypatch, rp, dependencias)
    avisos = {"equipo": [], "publicadora": []}
    monkeypatch.setattr(rp, "_avisar_al_equipo", lambda *a: avisos["equipo"].append(a))
    monkeypatch.setattr(rp, "avisar_publicadora", lambda *a: avisos["publicadora"].append(a))
    bd.avisos = avisos
    return bd, cliente(rp.router)


def publicar(c, uid=DUENA, rol="compradora", **cambios):
    return c.post("/retos", json=reto(**cambios), headers=cabecera(uid, rol))


def test_publicar_un_reto_lo_deja_en_revision_y_avisa_al_equipo(entorno):
    bd, c = entorno
    r = publicar(c)
    assert r.status_code == 201
    assert r.json()["estado"] == "en_revision"
    [fila] = bd.datos["retos"]
    assert fila["publicado_por"] == DUENA and fila["estado"] == "en_revision"
    assert len(bd.avisos["equipo"]) == 1


def test_sin_sesion_responde_401(entorno):
    bd, c = entorno
    assert c.post("/retos", json=reto()).status_code == 401


def test_una_vendedora_no_publica_retos(entorno):
    bd, c = entorno
    assert publicar(c, VENDEDORA, "vendedora").status_code == 403
    assert bd.datos["retos"] == []


def test_sin_correo_verificado_responde_403_con_el_mensaje_de_la_app(entorno):
    bd, c = entorno
    bd.usuarias[DUENA]["correo_verificado"] = False
    r = publicar(c)
    assert r.status_code == 403
    assert r.json()["detail"] == "Verifica tu correo para publicar un reto"
    assert bd.datos["retos"] == []


def test_una_cuenta_en_reposo_no_publica(entorno):
    bd, c = entorno
    bd.usuarias[DUENA]["estado"] = "en_reposo"
    assert publicar(c).status_code == 403


@pytest.mark.parametrize("campo,valor", [
    ("titulo", "Escríbeme al 55 1234 5678"),
    ("descripcion", "Mándame un mensaje a mi correo ana@correo.com para ponernos de acuerdo en todo"),
    ("habilidad_requerida", "pintura, mi whatsapp es el de siempre"),
])
def test_los_filtros_de_seguridad_rechazan_contacto_con_422(entorno, campo, valor):
    bd, c = entorno
    r = publicar(c, **{campo: valor})
    assert r.status_code == 422
    assert bd.datos["retos"] == []
    assert bd.consultas_de("INSERT INTO retos") == []


def test_una_categoria_de_reto_que_no_existe_da_422(entorno):
    bd, c = entorno
    assert publicar(c, categoria_id=999).status_code == 422
    assert bd.datos["retos"] == []


def test_limite_de_retos_por_dia(entorno):
    bd, c = entorno
    for i in range(rp.MAX_RETOS_DIA):
        bd.sembrar_reto(DUENA, f"Reto viejo {i}", estado="completado", horas=2)
    r = publicar(c)
    assert r.status_code == 429
    assert len(bd.datos["retos"]) == rp.MAX_RETOS_DIA


def test_los_retos_de_hace_mas_de_un_dia_no_cuentan_para_el_limite_diario(entorno):
    bd, c = entorno
    for i in range(rp.MAX_RETOS_DIA):
        bd.sembrar_reto(DUENA, f"Reto viejo {i}", estado="completado", horas=30)
    assert publicar(c).status_code == 201


def test_limite_de_retos_abiertos_o_en_revision(entorno):
    bd, c = entorno
    for i in range(rp.MAX_RETOS_PENDIENTES):
        bd.sembrar_reto(DUENA, f"Reto abierto {i}", estado="abierto", horas=48)
    assert publicar(c).status_code == 409


def test_no_se_repite_el_mismo_titulo_mientras_siga_abierto(entorno):
    bd, c = entorno
    bd.sembrar_reto(DUENA, "NECESITO UN CARTEL", estado="en_revision", horas=48)
    r = publicar(c, titulo="Necesito un cartel")
    assert r.status_code == 409
    assert "mismo título" in r.json()["detail"]


def test_un_titulo_igual_se_puede_volver_a_usar_si_el_primero_ya_se_cerro(entorno):
    bd, c = entorno
    bd.sembrar_reto(DUENA, "Necesito un cartel", estado="completado", horas=48)
    assert publicar(c).status_code == 201


def test_los_limites_son_por_usuaria(entorno):
    bd, c = entorno
    for i in range(rp.MAX_RETOS_DIA):
        bd.sembrar_reto(OTRA, f"Reto de otra {i}", estado="completado", horas=1)
    assert publicar(c).status_code == 201


# ================================================================ mis retos publicados (7.3)

def fila_reto(**cambios):
    base = {"reto_id": "reto-1", "titulo": "Necesito un cartel", "descripcion": "x" * 20, "compensacion": Decimal("150"),
            "fecha_limite": "2026-12-20T18:00:00Z", "estado": "abierto", "motivo_rechazo": None, "revisado_en": None,
            "creado_en": "2026-12-01T10:00:00Z", "categoria_id": 7, "categoria": "Diseño", "aceptaciones": []}
    base.update(cambios)
    return base


def test_mis_retos_solo_pide_los_de_la_usuaria(entorno):
    bd, c = entorno
    bd.responder("FROM retos r JOIN categorias", [fila_reto()])
    r = c.get("/retos/publicados", headers=cabecera(DUENA, "compradora"))
    assert r.status_code == 200
    assert r.json()["retos"][0]["compensacion"] == 150.0
    sql, params = bd.consultas_de("SELECT r.id AS reto_id")[0]
    assert "r.publicado_por = %s" in sql
    assert params[0] == DUENA


def test_mis_retos_se_puede_filtrar_por_estado(entorno):
    bd, c = entorno
    bd.responder("FROM retos r JOIN categorias", [])
    assert c.get("/retos/publicados?estado=abierto", headers=cabecera(DUENA, "compradora")).status_code == 200
    sql, params = bd.consultas_de("SELECT r.id AS reto_id")[0]
    assert "AND r.estado = %s" in sql and "abierto" in params
    assert c.get("/retos/publicados?estado=inventado", headers=cabecera(DUENA, "compradora")).status_code == 422


def test_un_reto_ajeno_responde_404_y_no_confirma_que_existe(entorno):
    bd, c = entorno
    bd.responder("FROM retos r JOIN categorias", [])        # la consulta filtra por dueña y no regresa nada
    r = c.get("/retos/publicados/reto-de-otra", headers=cabecera(DUENA, "compradora"))
    assert r.status_code == 404
    sql, params = bd.consultas_de("SELECT r.id AS reto_id")[0]
    assert "r.publicado_por = %s" in sql and params == (DUENA, "reto-de-otra")


def test_mi_reto_trae_la_aceptacion_vigente(entorno):
    bd, c = entorno
    acep = {"aceptacion_id": "a1", "estado": "entregado", "seudonimo": "Lunaria"}
    bd.responder("FROM retos r JOIN categorias", [fila_reto(aceptaciones=[{"aceptacion_id": "a0", "estado": "abandonado"}, acep])])
    r = c.get("/retos/publicados/reto-1", headers=cabecera(DUENA, "compradora"))
    assert r.status_code == 200
    assert r.json()["aceptacion_actual"]["aceptacion_id"] == "a1"


def test_una_vendedora_no_ve_mis_retos(entorno):
    bd, c = entorno
    assert c.get("/retos/publicados", headers=cabecera(VENDEDORA, "vendedora")).status_code == 403


# ================================================================ validar y rechazar entregas (7.4)

def validar(c, aid="acep-1", uid=DUENA, rol="compradora"):
    return c.post(f"/retos/aceptaciones/{aid}/validar", headers=cabecera(uid, rol))


def rechazar(c, motivo="Falta la foto del cartel terminado", aid="acep-1", uid=DUENA):
    return c.post(f"/retos/aceptaciones/{aid}/rechazar", json={"motivo": motivo}, headers=cabecera(uid, "compradora"))


def test_validar_da_las_flores_y_avisa_a_quien_hizo_el_reto(entorno):
    bd, c = entorno
    bd.sembrar_aceptacion("acep-1", DUENA, "entregado", usuaria_id="hacedora")
    r = validar(c)
    assert r.status_code == 200
    assert r.json() == {"aceptacion_id": "acep-1", "estado": "validado", "flores_otorgadas": 5}
    assert bd.datos["aceptaciones"]["acep-1"]["estado"] == "validado"
    assert bd.avisos["publicadora"][0][0] == "hacedora"


def test_validar_dos_veces_no_da_flores_otra_vez_ni_falla(entorno):
    bd, c = entorno
    bd.sembrar_aceptacion("acep-1", DUENA, "entregado")
    primera, segunda = validar(c), validar(c)
    assert primera.status_code == segunda.status_code == 200
    assert segunda.json()["flores_otorgadas"] == primera.json()["flores_otorgadas"] == 5
    assert len(bd.consultas_de("UPDATE reto_aceptaciones SET estado = 'validado'")) == 1
    assert len(bd.avisos["publicadora"]) == 1          # tampoco se le avisa dos veces


def test_solo_quien_publico_el_reto_valida(entorno):
    bd, c = entorno
    bd.sembrar_aceptacion("acep-1", DUENA, "entregado")
    r = validar(c, uid=OTRA)
    assert r.status_code == 404
    assert bd.datos["aceptaciones"]["acep-1"]["estado"] == "entregado"


def test_una_entrega_que_todavia_no_se_envia_no_se_valida(entorno):
    bd, c = entorno
    bd.sembrar_aceptacion("acep-1", DUENA, "aceptado")
    assert validar(c).status_code == 409


def test_una_vendedora_no_valida_entregas(entorno):
    bd, c = entorno
    bd.sembrar_aceptacion("acep-1", DUENA, "entregado")
    assert validar(c, uid=VENDEDORA, rol="vendedora").status_code == 403


def test_rechazar_guarda_el_motivo_y_la_entrega_vuelve_a_aceptado(entorno):
    bd, c = entorno
    bd.sembrar_aceptacion("acep-1", DUENA, "entregado")
    r = rechazar(c)
    assert r.status_code == 200
    assert r.json() == {"aceptacion_id": "acep-1", "estado": "aceptado", "motivo_rechazo": "Falta la foto del cartel terminado"}
    assert bd.datos["aceptaciones"]["acep-1"]["motivo_rechazo"] == "Falta la foto del cartel terminado"
    assert "Falta la foto" in bd.avisos["publicadora"][0][2]


@pytest.mark.parametrize("motivo", ["malo", "x" * 301, "    ", "Llámame al 55 1234 5678 y lo vemos"])
def test_el_motivo_debe_tener_de_5_a_300_y_sin_contacto(entorno, motivo):
    bd, c = entorno
    bd.sembrar_aceptacion("acep-1", DUENA, "entregado")
    assert rechazar(c, motivo).status_code == 422
    assert bd.datos["aceptaciones"]["acep-1"]["estado"] == "entregado"


def test_solo_se_rechaza_una_entrega_ya_enviada(entorno):
    bd, c = entorno
    bd.sembrar_aceptacion("acep-1", DUENA, "validado")
    assert rechazar(c).status_code == 409


def test_solo_quien_publico_el_reto_rechaza(entorno):
    bd, c = entorno
    bd.sembrar_aceptacion("acep-1", DUENA, "entregado")
    assert rechazar(c, uid=OTRA).status_code == 404