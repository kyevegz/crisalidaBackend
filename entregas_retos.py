"""Entrega del trabajo en un reto (issue 13.11a).

La vendedora que tomó el reto entrega un TEXTO y/o un ARCHIVO. Quien publicó el reto los ve y los acepta (`/validar`) o los
rechaza con un motivo (`/rechazar`), como ya hacía (7.4); si la rechaza, la vendedora vuelve a entregar y se guarda una entrega nueva.

- El archivo viaja dentro del JSON en base64 (`{"texto": "...", "archivo": {"nombre": "tickets.xlsx", "contenido": "<base64>"}}`),
  así la entrega entera es una sola petición y se puede repetir con Idempotency-Key.
- Tipos permitidos: PDF, JPG, PNG, WebP, Word (.docx), Excel (.xlsx), CSV y TXT. Se revisan los BYTES, no lo que diga el nombre
  o la petición: un .exe renombrado a .pdf se rechaza. Máximo 2 MB por archivo y 2,000 letras de texto.
- Solo ven la entrega la vendedora que la hizo y quien publicó el reto; para cualquier otra persona es un 404.
- El archivo se guarda en la base de datos y solo se baja con sesión (`GET .../entrega/archivo`, siempre como descarga y sin
  guardarlo en caché): no hay una URL pública que sirva después.
"""
import base64
import binascii
import io
import json
import re
import zipfile
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Response, status
from psycopg2 import Binary
from pydantic import BaseModel, ValidationError

from db import obtener_conexion
from dependencias import usuaria_modo_normal

router = APIRouter(prefix="/retos", tags=["Entrega de retos"])

MAX_TEXTO = 2000
MAX_ARCHIVO_BYTES = 2 * 1024 * 1024
MAX_CUERPO_BYTES = 3 * 1024 * 1024 + 4096        # 2 MB en base64 (≈2.7 MB) + el texto y el JSON
MAX_NOMBRE = 100
MAX_ENTRADAS_ZIP = 2000
MAX_DESCOMPRIMIDO_ZIP = 100 * 1024 * 1024

TIPOS_PERMITIDOS = "PDF, imagen (JPG, PNG o WebP), Word (.docx), Excel (.xlsx), CSV o TXT"

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")          # en el texto se dejan los saltos de línea y tabuladores
_CONTROL_NOMBRE = re.compile(r"[\x00-\x1f\x7f]")


class ErrorDeEntrega(Exception):
    """Algo de lo que mandó la vendedora no sirve. `codigo` es el HTTP que le toca (422 por omisión, 413 si pesa demasiado)."""

    def __init__(self, mensaje: str, codigo: int = status.HTTP_422_UNPROCESSABLE_ENTITY):
        super().__init__(mensaje)
        self.mensaje = mensaje
        self.codigo = codigo


class ArchivoIn(BaseModel):
    nombre: str
    contenido: str


class EntregaIn(BaseModel):
    texto: str | None = None
    archivo: ArchivoIn | None = None


# ---------------------------------------------------------------- revisar lo que llega

def _tipo_de_imagen(b: bytes) -> str | None:
    if b[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if b[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
        return "image/webp"
    return None


def _es_ooxml(b: bytes, parte: str) -> bool:
    """¿Es de verdad un .docx / .xlsx? Un zip con [Content_Types].xml y la parte principal. No se descomprime nada."""
    if b[:4] != b"PK\x03\x04":
        return False
    try:
        with zipfile.ZipFile(io.BytesIO(b)) as z:
            infos = z.infolist()
            if len(infos) > MAX_ENTRADAS_ZIP or sum(i.file_size for i in infos) > MAX_DESCOMPRIMIDO_ZIP:
                return False
            nombres = {i.filename for i in infos}
    except (zipfile.BadZipFile, NotImplementedError, ValueError, OSError):
        return False
    return "[Content_Types].xml" in nombres and parte in nombres


def _es_texto(b: bytes) -> bool:
    if b"\x00" in b:
        return False
    for codificacion in ("utf-8", "cp1252"):          # los CSV que guarda Excel en México suelen venir en cp1252
        try:
            b.decode(codificacion)
            return True
        except UnicodeDecodeError:
            continue
    return False


# extensión -> (tipo que se guarda, cómo se comprueba que el contenido corresponde)
_TIPOS = {
    "pdf": ("application/pdf", lambda b: b[:5] == b"%PDF-"),
    "jpg": ("image/jpeg", lambda b: _tipo_de_imagen(b) == "image/jpeg"),
    "jpeg": ("image/jpeg", lambda b: _tipo_de_imagen(b) == "image/jpeg"),
    "png": ("image/png", lambda b: _tipo_de_imagen(b) == "image/png"),
    "webp": ("image/webp", lambda b: _tipo_de_imagen(b) == "image/webp"),
    "docx": ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", lambda b: _es_ooxml(b, "word/document.xml")),
    "xlsx": ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", lambda b: _es_ooxml(b, "xl/workbook.xml")),
    "csv": ("text/csv", _es_texto),
    "txt": ("text/plain", _es_texto),
}


def limpiar_nombre(nombre: str) -> str:
    """Solo el nombre (sin carpetas), sin caracteres de control y de a lo más 100 letras; conserva la extensión."""
    nombre = _CONTROL_NOMBRE.sub("", nombre or "").replace("\\", "/").split("/")[-1].strip().strip(".")
    if len(nombre) > MAX_NOMBRE:
        raiz, punto, ext = nombre.rpartition(".")
        nombre = (raiz[: MAX_NOMBRE - len(ext) - 1] + "." + ext) if punto and len(ext) < 10 else nombre[:MAX_NOMBRE]
    return nombre


def limpiar_texto(texto: str | None) -> str | None:
    if texto is None:
        return None
    texto = _CONTROL.sub("", texto.replace("\r\n", "\n").replace("\r", "\n")).strip()
    if len(texto) > MAX_TEXTO:
        raise ErrorDeEntrega(f"El texto es demasiado largo (máximo {MAX_TEXTO} letras). Si es mucho, mándalo como archivo")
    return texto or None


def revisar_archivo(archivo: ArchivoIn) -> dict:
    nombre = limpiar_nombre(archivo.nombre)
    ext = nombre.rpartition(".")[2].lower() if "." in nombre else ""
    if ext not in _TIPOS:
        raise ErrorDeEntrega(f"Ese tipo de archivo no se acepta. Usa {TIPOS_PERMITIDOS}")
    contenido = (archivo.contenido or "").strip()
    if len(contenido) > MAX_ARCHIVO_BYTES * 4 // 3 + 8:
        raise ErrorDeEntrega("El archivo pesa demasiado (máximo 2 MB)", status.HTTP_413_REQUEST_ENTITY_TOO_LARGE)
    try:
        datos = base64.b64decode(contenido, validate=True)
    except (binascii.Error, ValueError):
        raise ErrorDeEntrega("No pudimos leer el archivo. Vuelve a adjuntarlo")
    if not datos:
        raise ErrorDeEntrega("El archivo está vacío")
    if len(datos) > MAX_ARCHIVO_BYTES:
        raise ErrorDeEntrega("El archivo pesa demasiado (máximo 2 MB)", status.HTTP_413_REQUEST_ENTITY_TOO_LARGE)
    tipo, corresponde = _TIPOS[ext]
    if not corresponde(datos):
        raise ErrorDeEntrega(f"El archivo no parece un .{ext} de verdad. Usa {TIPOS_PERMITIDOS}")
    return {"nombre": nombre, "tipo": tipo, "datos": datos}


def revisar_entrega(cuerpo: bytes) -> tuple[str | None, dict | None]:
    """Del cuerpo de la petición saca (texto, archivo) ya revisados. Sin ninguno de los dos no hay entrega (422).
    Los mensajes de error nunca repiten lo que mandó la vendedora."""
    if not cuerpo:
        raise ErrorDeEntrega("Agrega un texto o un archivo para entregar")
    try:
        datos = EntregaIn.model_validate(json.loads(cuerpo))
    except (ValueError, ValidationError):
        raise ErrorDeEntrega("No entendimos tu entrega. Manda un texto y/o un archivo")
    texto = limpiar_texto(datos.texto)
    archivo = revisar_archivo(datos.archivo) if datos.archivo is not None else None
    if texto is None and archivo is None:
        raise ErrorDeEntrega("Agrega un texto o un archivo para entregar")
    return texto, archivo


# ---------------------------------------------------------------- guardar (lo llama retos.entregar)

SQL_ACEPTACION_PROPIA = """
SELECT id, rechazos FROM reto_aceptaciones
 WHERE id::text = %s AND usuaria_id = %s AND estado = 'aceptado'
   FOR UPDATE"""

SQL_GUARDAR_ENTREGA = """
INSERT INTO reto_entregas (aceptacion_id, numero, texto, archivo_nombre, archivo_tipo, archivo_datos)
VALUES (%s, %s, %s, %s, %s, %s)"""

SQL_MARCAR_ENTREGADO = """
UPDATE reto_aceptaciones SET estado = 'entregado', entregado_en = now(), motivo_rechazo = NULL
 WHERE id = %s"""


def guardar_entrega(cur, aceptacion_id: str, uid, texto: str | None, archivo: dict | None) -> dict | None:
    """Guarda la entrega y pasa la aceptación a «entregado», todo en la transacción de quien llama.
    None si no hay un reto suyo en curso (no existe, no es suyo o ya estaba entregado)."""
    cur.execute(SQL_ACEPTACION_PROPIA, (aceptacion_id, uid))
    a = cur.fetchone()
    if a is None:
        return None
    numero = int(a["rechazos"]) + 1
    cur.execute(SQL_GUARDAR_ENTREGA, (
        a["id"], numero, texto,
        archivo["nombre"] if archivo else None,
        archivo["tipo"] if archivo else None,
        Binary(archivo["datos"]) if archivo else None))
    cur.execute(SQL_MARCAR_ENTREGADO, (a["id"],))
    return {"numero": numero}


# ---------------------------------------------------------------- ver la entrega (solo las dos personas del reto)

SQL_ENTREGA_VISIBLE = """
SELECT a.id, a.estado, a.usuaria_id, a.motivo_rechazo, a.rechazos, r.titulo, r.publicado_por,
       e.numero, e.texto, e.archivo_nombre, e.archivo_tipo, e.archivo_bytes, e.enviada_en
  FROM reto_aceptaciones a
  JOIN retos r ON r.id = a.reto_id
  LEFT JOIN LATERAL (SELECT numero, texto, archivo_nombre, archivo_tipo, octet_length(archivo_datos) AS archivo_bytes, enviada_en
                       FROM reto_entregas WHERE aceptacion_id = a.id ORDER BY numero DESC LIMIT 1) e ON true
 WHERE a.id::text = %s AND (a.usuaria_id = %s OR r.publicado_por = %s)"""

SQL_ARCHIVO_VISIBLE = """
SELECT e.archivo_nombre, e.archivo_tipo, e.archivo_datos
  FROM reto_entregas e
  JOIN reto_aceptaciones a ON a.id = e.aceptacion_id
  JOIN retos r ON r.id = a.reto_id
 WHERE a.id::text = %s AND (a.usuaria_id = %s OR r.publicado_por = %s) AND e.archivo_datos IS NOT NULL
 ORDER BY e.numero DESC LIMIT 1"""


def _iso(valor):
    return valor.isoformat() if hasattr(valor, "isoformat") else valor


@router.get("/aceptaciones/{aceptacion_id}/entrega")
def ver_entrega(aceptacion_id: str, usuaria: dict = Depends(usuaria_modo_normal)):
    """La última entrega de este reto: su texto, el nombre y peso del archivo y cómo va (entregado, validado, o rechazado con
    su motivo). Solo la vendedora que la hizo y quien publicó el reto; cualquier otra persona recibe 404."""
    uid = usuaria["id"]
    with obtener_conexion() as conn:
        with conn.cursor() as cur:
            cur.execute(SQL_ENTREGA_VISIBLE, (aceptacion_id, uid, uid))
            f = cur.fetchone()
    if f is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No encontramos esa entrega")
    entrega = None
    if f["numero"] is not None:
        archivo = None
        if f["archivo_nombre"]:
            archivo = {"nombre": f["archivo_nombre"], "tipo": f["archivo_tipo"], "bytes": int(f["archivo_bytes"]),
                       "ruta": f"/retos/aceptaciones/{f['id']}/entrega/archivo"}
        entrega = {"numero": int(f["numero"]), "texto": f["texto"], "archivo": archivo, "enviada_en": _iso(f["enviada_en"])}
    return {"aceptacion_id": str(f["id"]), "reto": f["titulo"], "estado": f["estado"],
            "rechazos": int(f["rechazos"] or 0), "motivo_rechazo": f["motivo_rechazo"],
            "es_mi_entrega": str(f["usuaria_id"]) == str(uid), "entrega": entrega}


@router.get("/aceptaciones/{aceptacion_id}/entrega/archivo")
def bajar_archivo(aceptacion_id: str, usuaria: dict = Depends(usuaria_modo_normal)):
    """Descarga el archivo de la última entrega. Pide sesión y solo la ven las dos personas del reto."""
    uid = usuaria["id"]
    with obtener_conexion() as conn:
        with conn.cursor() as cur:
            cur.execute(SQL_ARCHIVO_VISIBLE, (aceptacion_id, uid, uid))
            f = cur.fetchone()
    if f is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No encontramos ese archivo")
    nombre = f["archivo_nombre"]
    simple = re.sub(r"[^A-Za-z0-9._-]", "_", nombre) or "entrega"
    return Response(
        content=bytes(f["archivo_datos"]), media_type=f["archivo_tipo"],
        headers={
            "Content-Disposition": f"attachment; filename=\"{simple}\"; filename*=UTF-8''{quote(nombre)}",
            "X-Content-Type-Options": "nosniff",          # que el navegador no lo "adivine" como otra cosa
            "Cache-Control": "private, no-store",         # nada de cachés compartidas ni copias que se queden
        })
