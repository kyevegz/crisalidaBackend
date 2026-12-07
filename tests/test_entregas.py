"""Entrega del trabajo en retos (issue 13.11a): texto y/o archivo, quién la ve, rechazo y reenvío.

No usa la base real: es la base en memoria de bd_falsa.py con las consultas de la entrega. Lo que SOLO puede comprobar una base real
(la restricción de la tabla y el disparador que impide pasar a «entregado» sin entrega) se probó contra PostgreSQL al escribir
la migración 025 y se describe en sql/README.md.
"""
import base64
import io
import zipfile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import dependencias
import entregas_retos as er
import retos
from bd_falsa import BDFalsa, Conexion, Cursor, _normal

VENDEDORA = "u-vendedora"
DUENA = "u-compradora"          # quien publicó el reto
AJENA = "u-compradora-ajena"
OTRA_VENDEDORA = "u-otra-vendedora"
ACEPT = "acep-1"
RUTA_ENTREGAR = f"/retos/aceptaciones/{ACEPT}/entregar"
RUTA_VER = f"/retos/aceptaciones/{ACEPT}/entrega"
RUTA_ARCHIVO = f"/retos/aceptaciones/{ACEPT}/entrega/archivo"

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 200
PDF = b"%PDF-1.4\n" + b"contenido de prueba\n" * 20
CSV = "fecha,total\n2026-12-01,150.00\n2026-12-02,89.50\n".encode()


def zip_de(nombres: list[str]) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for n in nombres:
            z.writestr(n, "<x/>")
    return b.getvalue()


XLSX = zip_de(["[Content_Types].xml", "xl/workbook.xml", "xl/worksheets/sheet1.xml"])
DOCX = zip_de(["[Content_Types].xml", "word/document.xml"])


def b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def archivo(nombre: str, datos: bytes) -> dict:
    return {"nombre": nombre, "contenido": b64(datos)}


# ---------------------------------------------------------------- base en memoria

class ConexionE(Conexion):
    def cursor(self):
        return CursorE(self)


class CursorE(Cursor):
    def _simular(self, sql, p):
        t = self.con.trabajo
        if sql == _normal(er.SQL_ACEPTACION_PROPIA):
            a = t["aceptaciones"].get(p[0])
            return [{"id": a["id"], "rechazos": a["rechazos"]}] if a and a["usuaria_id"] == p[1] and a["estado"] == "aceptado" else []
        if sql == _normal(er.SQL_GUARDAR_ENTREGA):
            aid, numero, texto, nombre, tipo, datos = p
            assert not any(e["aceptacion_id"] == aid and e["numero"] == numero for e in t["entregas"]), "numero repetido"
            t["entregas"].append({"aceptacion_id": aid, "numero": numero, "texto": texto, "archivo_nombre": nombre,
                                  "archivo_tipo": tipo, "archivo_datos": getattr(datos, "adapted", datos), "enviada_en": "2026-12-06T12:00:00+00:00"})
            return []
        if sql == _normal(er.SQL_MARCAR_ENTREGADO):
            a = t["aceptaciones"][p[0]]
            # lo mismo que el disparador de la base: sin una entrega nueva no se puede pasar a «entregado»
            assert any(e["aceptacion_id"] == p[0] and e["numero"] == a["rechazos"] + 1 for e in t["entregas"]), "sin entrega"
            a.update(estado="entregado", motivo_rechazo=None)
            return []
        if sql == _normal(er.SQL_ENTREGA_VISIBLE):
            a = self._visible(t, p)
            if a is None:
                return []
            e = self._ultima(t, a["id"])
            fila = {"id": a["id"], "estado": a["estado"], "usuaria_id": a["usuaria_id"], "motivo_rechazo": a["motivo_rechazo"],
                    "rechazos": a["rechazos"], "titulo": a["titulo"], "publicado_por": a["duena"],
                    "numero": None, "texto": None, "archivo_nombre": None, "archivo_tipo": None, "archivo_bytes": None, "enviada_en": None}
            if e:
                fila.update(numero=e["numero"], texto=e["texto"], archivo_nombre=e["archivo_nombre"], archivo_tipo=e["archivo_tipo"],
                            archivo_bytes=len(e["archivo_datos"]) if e["archivo_datos"] else None, enviada_en=e["enviada_en"])
            return [fila]
        if sql == _normal(er.SQL_ARCHIVO_VISIBLE):
            a = self._visible(t, p)
            con_archivo = [e for e in t["entregas"] if a and e["aceptacion_id"] == a["id"] and e["archivo_datos"]]
            if not con_archivo:
                return []
            e = max(con_archivo, key=lambda x: x["numero"])
            return [{"archivo_nombre": e["archivo_nombre"], "archivo_tipo": e["archivo_tipo"], "archivo_datos": e["archivo_datos"]}]
        return super()._simular(sql, p)

    @staticmethod
    def _visible(t, p):
        a = t["aceptaciones"].get(p[0])
        return a if a and p[1] == p[2] and p[1] in (a["usuaria_id"], a["duena"]) else None

    @staticmethod
    def _ultima(t, aid):
        propias = [e for e in t["entregas"] if e["aceptacion_id"] == aid]
        return max(propias, key=lambda e: e["numero"]) if propias else None


class BDEntregas(BDFalsa):
    def __init__(self):
        super().__init__()
        self.datos["entregas"] = []

    def instalar(self, monkeypatch, *modulos):
        from contextlib import contextmanager

        @contextmanager
        def prestar():
            yield ConexionE(self)

        for m in modulos:
            monkeypatch.setattr(m, "obtener_conexion", prestar)

    def sembrar(self, estado="aceptado", rechazos=0):
        self.datos["aceptaciones"][ACEPT] = {"id": ACEPT, "estado": estado, "usuaria_id": VENDEDORA, "titulo": "Pasar tickets a Excel",
                                             "duena": DUENA, "motivo_rechazo": None, "rechazos": rechazos}

    @property
    def aceptacion(self):
        return self.datos["aceptaciones"][ACEPT]

    @property
    def entregas(self):
        return self.datos["entregas"]


@pytest.fixture
def mundo(monkeypatch):
    bd = BDEntregas()
    bd.instalar(monkeypatch, retos, er)
    bd.sembrar()
    app = FastAPI()
    app.include_router(retos.router)
    app.include_router(er.router)
    quien = {"id": VENDEDORA, "modo": "normal", "rol": "vendedora"}
    app.dependency_overrides[dependencias.usuaria_vendedora] = lambda: quien
    app.dependency_overrides[dependencias.usuaria_modo_normal] = lambda: quien

    def como(uid, rol="vendedora"):
        quien.update(id=uid, rol=rol)

    class Mundo:
        c = TestClient(app)

        def __init__(self):
            self.bd = bd
            self.como = como

        @property
        def aceptacion(self):
            return bd.datos["aceptaciones"][ACEPT]

        @property
        def entregas(self):
            return bd.datos["entregas"]

    return Mundo()


# ================================================================ revisar lo que llega (sin base de datos)

def revisar(cuerpo: dict | bytes):
    import json
    return er.revisar_entrega(cuerpo if isinstance(cuerpo, bytes) else json.dumps(cuerpo).encode())


def rechaza(cuerpo, codigo=422):
    with pytest.raises(er.ErrorDeEntrega) as e:
        revisar(cuerpo)
    assert e.value.codigo == codigo
    return e.value.mensaje


def test_acepta_solo_texto():
    texto, arch = revisar({"texto": "  Ya quedó, el total fue $239.50.  "})
    assert texto == "Ya quedó, el total fue $239.50." and arch is None


def test_acepta_solo_archivo():
    texto, arch = revisar({"archivo": archivo("tickets.csv", CSV)})
    assert texto is None
    assert arch == {"nombre": "tickets.csv", "tipo": "text/csv", "datos": CSV}


def test_acepta_texto_y_archivo_a_la_vez():
    texto, arch = revisar({"texto": "Adjunto la hoja", "archivo": archivo("tickets.xlsx", XLSX)})
    assert texto == "Adjunto la hoja" and arch["tipo"].endswith("spreadsheetml.sheet")


@pytest.mark.parametrize("nombre,datos,tipo", [
    ("a.pdf", PDF, "application/pdf"),
    ("a.png", PNG, "image/png"),
    ("a.jpg", b"\xff\xd8\xff" + b"\x00" * 100, "image/jpeg"),
    ("a.JPEG", b"\xff\xd8\xff" + b"\x00" * 100, "image/jpeg"),
    ("a.webp", b"RIFF\x00\x00\x00\x00WEBP" + b"\x00" * 50, "image/webp"),
    ("a.docx", DOCX, "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    ("a.xlsx", XLSX, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    ("a.csv", CSV, "text/csv"),
    ("a.txt", "Notas con acentos: canción".encode("utf-8"), "text/plain"),
    ("a.csv", "nombre;total\nJosé;12,5\n".encode("cp1252"), "text/csv"),      # CSV como lo guarda Excel en México
])
def test_tipos_permitidos(nombre, datos, tipo):
    assert revisar({"archivo": archivo(nombre, datos)})[1]["tipo"] == tipo


def test_sin_nada_no_hay_entrega():
    for cuerpo in ({}, {"texto": None}, {"texto": "   \n  "}, {"texto": "", "archivo": None}, b""):
        assert "texto o un archivo" in rechaza(cuerpo)


@pytest.mark.parametrize("nombre,datos", [
    ("virus.exe", b"MZ\x90\x00" + b"\x00" * 100),
    ("script.sh", b"#!/bin/sh\nrm -rf /\n"),
    ("pagina.html", b"<script>alert(1)</script>"),
    ("sin_extension", PDF),
    ("trampa.pdf.exe", PDF),
])
def test_rechaza_tipos_no_permitidos(nombre, datos):
    assert "no se acepta" in rechaza({"archivo": archivo(nombre, datos)})


@pytest.mark.parametrize("nombre,datos", [
    ("falso.pdf", b"MZ\x90\x00" + b"\x00" * 100),                    # un ejecutable con nombre de PDF
    ("falso.png", PDF),
    ("falso.jpg", PNG),
    ("falso.xlsx", b"no soy un zip"),
    ("falso.xlsx", DOCX),                                            # zip válido, pero es un Word
    ("falso.docx", zip_de(["[Content_Types].xml"])),                 # zip sin la parte principal
    ("falso.xlsx", zip_de(["otra/cosa.txt"])),
    ("falso.csv", b"a,b\n\x00\x01\x02binario"),
    ("falso.txt", b"\xff\xfe\x81\x8d\x8f\x90\x9d"),                  # ni utf-8 ni cp1252
])
def test_rechaza_archivos_cuyo_contenido_no_es_lo_que_dice_el_nombre(nombre, datos):
    assert "no parece" in rechaza({"archivo": archivo(nombre, datos)})


def test_el_tipo_guardado_sale_del_contenido_no_de_la_peticion():
    cuerpo = {"archivo": {**archivo("a.png", PNG), "tipo": "text/html", "mime": "text/html"}}
    assert revisar(cuerpo)[1]["tipo"] == "image/png"


def test_zip_con_demasiadas_entradas_o_demasiado_grande_se_rechaza(monkeypatch):
    monkeypatch.setattr(er, "MAX_ENTRADAS_ZIP", 2)
    assert "no parece" in rechaza({"archivo": archivo("a.xlsx", XLSX)})          # tiene 3 entradas
    monkeypatch.setattr(er, "MAX_ENTRADAS_ZIP", 2000)
    monkeypatch.setattr(er, "MAX_DESCOMPRIMIDO_ZIP", 5)
    assert "no parece" in rechaza({"archivo": archivo("a.xlsx", XLSX)})


def test_tamano_maximo():
    justo = PDF + b"0" * (er.MAX_ARCHIVO_BYTES - len(PDF))
    assert len(revisar({"archivo": archivo("a.pdf", justo)})[1]["datos"]) == er.MAX_ARCHIVO_BYTES
    assert "2 MB" in rechaza({"archivo": archivo("a.pdf", justo + b"0")}, 413)
    assert "2 MB" in rechaza({"archivo": {"nombre": "a.pdf", "contenido": "A" * (4 * 1024 * 1024)}}, 413)   # ni se decodifica


def test_archivo_vacio_o_mal_codificado():
    assert "vacío" in rechaza({"archivo": {"nombre": "a.csv", "contenido": ""}})
    assert "leer" in rechaza({"archivo": {"nombre": "a.csv", "contenido": "esto no es base64 !!"}})


def test_texto_demasiado_largo():
    assert "largo" in rechaza({"texto": "a" * (er.MAX_TEXTO + 1)})
    assert revisar({"texto": "a" * er.MAX_TEXTO})[0] == "a" * er.MAX_TEXTO


def test_nombre_limpio():
    assert er.limpiar_nombre("../../etc/passwd.csv") == "passwd.csv"
    assert er.limpiar_nombre("C:\\Users\\ana\\tickets.xlsx") == "tickets.xlsx"
    assert er.limpiar_nombre("tick\x00ets\n.csv") == "tickets.csv"
    largo = er.limpiar_nombre("a" * 300 + ".xlsx")
    assert len(largo) <= er.MAX_NOMBRE and largo.endswith(".xlsx")


def test_cuerpos_que_no_son_una_entrega_y_sin_repetir_lo_que_mando():
    secreto = "contenido-privado-123"
    for cuerpo in (b"no es json", b"[1,2]", b'{"texto": 5}', ('{"archivo": "%s"}' % secreto).encode(), ('{"archivo": {"nombre": 1}}').encode()):
        mensaje = rechaza(cuerpo)
        assert secreto not in mensaje and "entendimos" in mensaje


# ================================================================ entregar (la ruta)

def entregar(m, cuerpo, **extra):
    return m.c.post(RUTA_ENTREGAR, json=cuerpo, **extra)


def test_entrega_con_texto(mundo):
    r = entregar(mundo, {"texto": "Listo, pasé los 40 tickets."})
    assert r.status_code == 200 and r.json() == {"estado": "entregado", "numero": 1}
    assert mundo.aceptacion["estado"] == "entregado"
    e = mundo.entregas[0]
    assert e["texto"] == "Listo, pasé los 40 tickets." and e["archivo_datos"] is None


def test_entrega_con_archivo(mundo):
    r = entregar(mundo, {"archivo": archivo("tickets.xlsx", XLSX)})
    assert r.status_code == 200
    e = mundo.entregas[0]
    assert e["archivo_nombre"] == "tickets.xlsx" and e["archivo_datos"] == XLSX and e["texto"] is None
    assert e["archivo_tipo"].endswith("spreadsheetml.sheet")


def test_entrega_con_texto_y_archivo(mundo):
    assert entregar(mundo, {"texto": "Aquí va", "archivo": archivo("a.pdf", PDF)}).status_code == 200
    assert mundo.entregas[0]["texto"] == "Aquí va" and mundo.entregas[0]["archivo_datos"] == PDF


def test_sin_nada_no_se_entrega_y_el_reto_sigue_en_curso(mundo):
    for cuerpo in ({}, {"texto": "  "}):
        r = entregar(mundo, cuerpo)
        assert r.status_code == 422
    assert mundo.aceptacion["estado"] == "aceptado" and mundo.entregas == []
    assert mundo.bd.consultas_de("UPDATE reto_aceptaciones") == [] and mundo.bd.confirmaciones == 0     # ni tocó la base


def test_un_archivo_invalido_no_cambia_nada(mundo):
    r = entregar(mundo, {"archivo": archivo("virus.exe", b"MZ" + b"\x00" * 50)})
    assert r.status_code == 422
    assert mundo.aceptacion["estado"] == "aceptado" and mundo.entregas == []


def test_una_persona_ajena_no_puede_entregar(mundo):
    mundo.como(OTRA_VENDEDORA)
    assert entregar(mundo, {"texto": "yo lo hice"}).status_code == 404
    assert mundo.aceptacion["estado"] == "aceptado" and mundo.entregas == []


def test_no_se_entrega_dos_veces_lo_ya_entregado(mundo):
    assert entregar(mundo, {"texto": "uno"}).status_code == 200
    assert entregar(mundo, {"texto": "dos"}).status_code == 404
    assert len(mundo.entregas) == 1 and mundo.entregas[0]["texto"] == "uno"


def test_entrega_que_no_existe(mundo):
    r = mundo.c.post("/retos/aceptaciones/no-existe/entregar", json={"texto": "hola"})
    assert r.status_code == 404


def test_reenvio_tras_rechazo_guarda_una_entrega_nueva_y_conserva_la_anterior(mundo):
    assert entregar(mundo, {"texto": "primera versión"}).json()["numero"] == 1
    # quien publicó la rechaza (retos_publicados.rechazar_entrega): vuelve a «aceptado» con rechazos + 1
    mundo.aceptacion.update(estado="aceptado", motivo_rechazo="Faltan los tickets de noviembre", rechazos=1)
    r = entregar(mundo, {"texto": "segunda versión", "archivo": archivo("tickets.csv", CSV)})
    assert r.status_code == 200 and r.json() == {"estado": "entregado", "numero": 2}
    assert [e["numero"] for e in mundo.entregas] == [1, 2]
    assert mundo.entregas[0]["texto"] == "primera versión"
    assert mundo.aceptacion["estado"] == "entregado" and mundo.aceptacion["motivo_rechazo"] is None


def test_reenvio_tras_rechazo_tambien_necesita_algo_nuevo(mundo):
    entregar(mundo, {"texto": "primera"})
    mundo.aceptacion.update(estado="aceptado", rechazos=1)
    assert entregar(mundo, {}).status_code == 422
    assert mundo.aceptacion["estado"] == "aceptado" and len(mundo.entregas) == 1


def test_entrega_demasiado_grande_se_rechaza_antes_de_leerla(mundo):
    r = mundo.c.post(RUTA_ENTREGAR, content=b"x" * (er.MAX_CUERPO_BYTES + 1), headers={"content-type": "application/json"})
    assert r.status_code == 413 and mundo.entregas == []


def test_repetir_la_misma_peticion_con_su_clave_no_duplica(mundo):
    cab = {"Idempotency-Key": "4f6a9c1e-1b2d-4c3e-8f40-5a6b7c8d9e01"}
    a = entregar(mundo, {"texto": "listo"}, headers=cab)
    b = entregar(mundo, {"texto": "listo"}, headers=cab)
    assert a.status_code == b.status_code == 200 and a.json() == b.json()
    assert len(mundo.entregas) == 1


def test_una_entrega_invalida_no_gasta_la_clave(mundo):
    cab = {"Idempotency-Key": "4f6a9c1e-1b2d-4c3e-8f40-5a6b7c8d9e01"}
    assert entregar(mundo, {}, headers=cab).status_code == 422
    assert entregar(mundo, {"texto": "ahora sí"}, headers=cab).status_code == 200
    assert len(mundo.entregas) == 1


# ================================================================ quién ve la entrega

def entregada(mundo, **cuerpo):
    cuerpo = cuerpo or {"texto": "Listo", "archivo": archivo("tickets.xlsx", XLSX)}
    assert entregar(mundo, cuerpo).status_code == 200


def test_la_vendedora_ve_su_entrega(mundo):
    entregada(mundo)
    r = mundo.c.get(RUTA_VER)
    assert r.status_code == 200
    d = r.json()
    assert d["estado"] == "entregado" and d["es_mi_entrega"] is True and d["reto"] == "Pasar tickets a Excel"
    assert d["entrega"]["numero"] == 1 and d["entrega"]["texto"] == "Listo"
    assert d["entrega"]["archivo"] == {"nombre": "tickets.xlsx", "tipo": mundo.entregas[0]["archivo_tipo"], "bytes": len(XLSX),
                                      "ruta": RUTA_ARCHIVO}


def test_quien_publico_el_reto_ve_la_entrega(mundo):
    entregada(mundo)
    mundo.como(DUENA, "compradora")
    d = mundo.c.get(RUTA_VER).json()
    assert d["es_mi_entrega"] is False and d["entrega"]["texto"] == "Listo"


def test_nadie_mas_ve_la_entrega_ni_su_archivo(mundo):
    entregada(mundo)
    for uid, rol in ((AJENA, "compradora"), (OTRA_VENDEDORA, "vendedora")):
        mundo.como(uid, rol)
        assert mundo.c.get(RUTA_VER).status_code == 404
        assert mundo.c.get(RUTA_ARCHIVO).status_code == 404


def test_sin_sesion_no_se_ve_nada(mundo):
    entregada(mundo)
    app = FastAPI()
    app.include_router(er.router)                       # sin quitar nada: la sesión real exige un token
    c = TestClient(app)
    assert c.get(RUTA_VER).status_code in (401, 403)
    assert c.get(RUTA_ARCHIVO).status_code in (401, 403)


def test_una_entrega_que_no_existe_da_404_igual_que_una_ajena(mundo):
    assert mundo.c.get("/retos/aceptaciones/no-existe/entrega").status_code == 404


def test_antes_de_entregar_no_hay_entrega_que_ver(mundo):
    d = mundo.c.get(RUTA_VER).json()
    assert d["estado"] == "aceptado" and d["entrega"] is None
    assert mundo.c.get(RUTA_ARCHIVO).status_code == 404


def test_se_ve_el_motivo_del_rechazo_y_la_entrega_anterior(mundo):
    entregada(mundo, texto="primera")
    mundo.aceptacion.update(estado="aceptado", motivo_rechazo="Faltan los tickets de noviembre", rechazos=1)
    for uid, rol in ((VENDEDORA, "vendedora"), (DUENA, "compradora")):
        mundo.como(uid, rol)
        d = mundo.c.get(RUTA_VER).json()
        assert d["estado"] == "aceptado" and d["motivo_rechazo"] == "Faltan los tickets de noviembre" and d["rechazos"] == 1
        assert d["entrega"]["numero"] == 1


def test_la_ultima_entrega_es_la_que_se_ve(mundo):
    entregada(mundo, texto="primera")
    mundo.aceptacion.update(estado="aceptado", rechazos=1)
    entregada(mundo, texto="segunda", archivo=archivo("a.pdf", PDF))
    d = mundo.c.get(RUTA_VER).json()
    assert d["entrega"]["numero"] == 2 and d["entrega"]["texto"] == "segunda"


def test_la_respuesta_nunca_trae_el_contenido_del_archivo(mundo):
    entregada(mundo)
    assert b64(XLSX) not in mundo.c.get(RUTA_VER).text


# ================================================================ bajar el archivo

def test_baja_el_archivo_como_descarga_sin_cache(mundo):
    entregada(mundo)
    for uid, rol in ((VENDEDORA, "vendedora"), (DUENA, "compradora")):
        mundo.como(uid, rol)
        r = mundo.c.get(RUTA_ARCHIVO)
        assert r.status_code == 200 and r.content == XLSX
        h = {k.lower(): v for k, v in r.headers.items()}
        assert h["content-disposition"].startswith("attachment;") and "tickets.xlsx" in h["content-disposition"]
        assert h["x-content-type-options"] == "nosniff"
        assert "no-store" in h["cache-control"] and "private" in h["cache-control"] and "public" not in h["cache-control"]


def test_el_nombre_con_acentos_y_comillas_no_rompe_el_encabezado(mundo):
    entregada(mundo, archivo=archivo('Reporte "mayo" ñandú.csv', CSV))
    h = {k.lower(): v for k, v in mundo.c.get(RUTA_ARCHIVO).headers.items()}
    assert '"' not in h["content-disposition"].split("filename=")[1].split(";")[0].strip('"')
    assert "filename*=UTF-8''" in h["content-disposition"] and "%C3%B1" in h["content-disposition"]
