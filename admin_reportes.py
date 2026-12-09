"""Revisar reportes desde el equipo (issue 14.4a).

Los reportes los crea la app (reportes.py, sin cambios) y llegan por correo; aquí el equipo los ve y los cierra.
Solo el equipo: token del panel (Authorization: Bearer) o llave X-Admin-Key, igual que el resto de /admin.

- GET  /admin/reportes                     lista. ?estado=abiertos (por omisión: nuevos y en revisión) | nuevo | en_revision |
                                            resuelto | descartado | todos, &limite=50 &desde=0. Primero los de prioridad
                                            alta y luego los más viejos; los resueltos o descartados, los cerrados más
                                            recientemente primero.
- GET  /admin/reportes/{id}                el reporte completo y lo reportado COMO ESTÁ AHORA (publicación, reto o la
                                            publicación con la que se identificó a la usuaria), con las rutas de sus fotos.
- POST /admin/reportes/{id}/en-revision    «alguien lo está viendo». Se puede repetir para ir actualizando la nota.
- POST /admin/reportes/{id}/resolver       se atendió. Guarda cerrado_en.
- POST /admin/reportes/{id}/descartar      no procede. Guarda cerrado_en.
  Las tres aceptan {"nota": "..."} (opcional, hasta 500 caracteres). Un reporte ya cerrado responde 409.

Privacidad: solo seudónimos (nunca correo, nombre real, ubicación ni punto de entrega). Estas rutas no suspenden ni
bloquean cuentas (eso queda para una fase posterior) ni cambian lo reportado.
Fotos: las de publicaciones son rutas públicas /imagenes/{id} (sin token); las de retos son /admin/retos/{id}/imagen
(piden el token). Las fotos de una cuenta que pasó a compradora NO se sirven: `fotos_disponibles` lo dice.
"""
from typing import Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from pydantic import BaseModel, field_validator

from admin import equipo
from db import obtener_conexion
from reportes import MOTIVOS

router = APIRouter(prefix="/admin", tags=["Administración (equipo)"])

ABIERTOS = ["nuevo", "en_revision"]
CERRADOS = ["resuelto", "descartado"]
FILTROS = {"abiertos": ABIERTOS, "nuevo": ["nuevo"], "en_revision": ["en_revision"],
           "resuelto": ["resuelto"], "descartado": ["descartado"], "todos": ABIERTOS + CERRADOS}

# Se arma sin datos personales: solo el seudónimo de quien reportó y de quien fue reportada.
COLUMNAS = """x.id, x.tipo, x.motivo, x.prioridad, x.estado, x.bloqueo_solicitado, x.objetivo_titulo, x.creado_en,
              x.cerrado_en, x.nota_equipo, x.detalle, x.publicacion_id, x.reto_id, x.usuaria_reportada_id,
              rp.seudonimo AS reportante, rd.seudonimo AS reportada"""
UNIONES = """FROM reportes x
             LEFT JOIN usuarias rp ON rp.id = x.reportante_id
             LEFT JOIN usuarias rd ON rd.id = x.usuaria_reportada_id"""


class NotaIn(BaseModel):
    nota: str | None = None

    @field_validator("nota")
    @classmethod
    def _nota(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        if len(v) > 500:
            raise ValueError("La nota debe tener máximo 500 caracteres")
        return v or None


def _resumen_de(fila: dict) -> dict:
    """Los campos que comparten la lista y el detalle."""
    return {
        "id": fila["id"],
        "tipo": fila["tipo"],
        "motivo": fila["motivo"],
        "motivo_titulo": MOTIVOS[fila["motivo"]]["titulo"],
        "prioridad": fila["prioridad"],
        "estado": fila["estado"],
        "bloqueo_solicitado": fila["bloqueo_solicitado"],
        "objetivo_titulo": fila["objetivo_titulo"],      # el título que tenía al reportarlo
        "reportante": fila["reportante"],                # seudónimo; None si esa cuenta ya no existe
        "reportada": fila["reportada"],                  # seudónimo; None si ya no existe o es un reto de demostración
        "creado_en": fila["creado_en"],
        "cerrado_en": fila["cerrado_en"],
    }


@router.get("/reportes", dependencies=[Depends(equipo)])
def listar_reportes(
    estado: Literal["abiertos", "nuevo", "en_revision", "resuelto", "descartado", "todos"] = "abiertos",
    limite: int = Query(50, ge=1, le=200),
    desde: int = Query(0, ge=0),
):
    estados = FILTROS[estado]
    if estado in CERRADOS:
        orden = "x.cerrado_en DESC NULLS LAST, x.id DESC"          # lo último que se cerró, arriba
    else:
        orden = "(x.prioridad = 'alta') DESC, x.creado_en ASC, x.id ASC"
    with obtener_conexion() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) AS n FROM reportes WHERE estado = ANY(%s)", (estados,))
            total = int(cur.fetchone()["n"])
            cur.execute(f"SELECT {COLUMNAS} {UNIONES} WHERE x.estado = ANY(%s) ORDER BY {orden} LIMIT %s OFFSET %s",
                        (estados, limite, desde))
            filas = cur.fetchall()
    return {"reportes": [_resumen_de(f) for f in filas], "total": total, "limite": limite, "desde": desde}


def _fotos_de_publicacion(ids) -> list[str]:
    return [f"/imagenes/{i}" for i in (ids or [])]


def _publicacion_actual(cur, publicacion_id) -> dict | None:
    """La publicación como está ahora; None si ya no existe."""
    if publicacion_id is None:
        return None
    cur.execute(
        """SELECT p.id, p.tipo, p.titulo, p.descripcion, p.precio, p.estado, u.rol,
                  (SELECT json_agg(i.id ORDER BY i.orden) FROM publicacion_imagenes i
                    WHERE i.publicacion_id = p.id) AS imagenes
             FROM publicaciones p JOIN usuarias u ON u.id = p.usuaria_id
            WHERE p.id = %s""", (publicacion_id,))
    p = cur.fetchone()
    if p is None:
        return None
    return {
        "existe": True,
        "id": str(p["id"]),
        "clase": p["tipo"],                       # producto o servicio
        "titulo": p["titulo"],
        "descripcion": p["descripcion"],
        "precio": float(p["precio"]),
        "estado": p["estado"],                    # en_revision, activo, pausado o rechazado
        "imagenes": _fotos_de_publicacion(p["imagenes"]),
        # /imagenes/{id} no sirve las fotos de una cuenta que pasó a compradora: el panel debe explicarlo, no dar la foto por perdida
        "fotos_disponibles": p["rol"] == "vendedora",
    }


def _reto_actual(cur, reto_id) -> dict | None:
    """El reto como está ahora; None si ya no existe."""
    if reto_id is None:
        return None
    cur.execute(
        """SELECT r.id, r.titulo, r.descripcion, r.compensacion, r.estado,
                  EXISTS (SELECT 1 FROM reto_imagenes i WHERE i.reto_id = r.id) AS tiene_imagen
             FROM retos r WHERE r.id = %s""", (reto_id,))
    r = cur.fetchone()
    if r is None:
        return None
    return {
        "existe": True,
        "id": str(r["id"]),
        "titulo": r["titulo"],
        "descripcion": r["descripcion"],
        "compensacion": float(r["compensacion"]),
        "estado": r["estado"],                    # en_revision, abierto, rechazado...
        "imagenes": [f"/admin/retos/{r['id']}/imagen"] if r["tiene_imagen"] else [],   # estas piden el token
        "fotos_disponibles": True,
    }


@router.get("/reportes/{reporte_id}", dependencies=[Depends(equipo)])
def ver_reporte(reporte_id: int):
    with obtener_conexion() as conn:
        with conn.cursor() as cur:
            cur.execute(f"SELECT {COLUMNAS} {UNIONES} WHERE x.id = %s", (reporte_id,))
            f = cur.fetchone()
            if f is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "No encontramos ese reporte")

            if f["tipo"] == "reto":
                reportado = {"tipo": "reto", **(_reto_actual(cur, f["reto_id"]) or
                             {"existe": False, "mensaje": "El reto ya no existe (se eliminó después del reporte)"})}
            elif f["tipo"] == "publicacion":
                reportado = {"tipo": "publicacion", **(_publicacion_actual(cur, f["publicacion_id"]) or
                             {"existe": False, "mensaje": "La publicación ya no existe (se eliminó después del reporte)"})}
            else:
                # 'usuaria': lo reportado es la persona; la app la identifica por una publicación suya y esa es la que se muestra.
                cuenta_existe = f["usuaria_reportada_id"] is not None and f["reportada"] is not None
                reportado = {
                    "tipo": "usuaria",
                    "existe": cuenta_existe,
                    "seudonimo": f["reportada"],
                    "publicacion_de_referencia": _publicacion_actual(cur, f["publicacion_id"]) or
                        {"existe": False, "mensaje": "La publicación con la que se identificó a la persona ya no existe"},
                }
                if not cuenta_existe:
                    reportado["mensaje"] = "Esa cuenta ya no existe (se eliminó después del reporte)"

            # Cuántos reportes más tiene lo mismo: tres seguidos bastan para ocultar un reto, y ayuda a decidir.
            columna = {"reto": "reto_id", "publicacion": "publicacion_id", "usuaria": "usuaria_reportada_id"}[f["tipo"]]
            objetivo = f[columna]
            otros = 0
            if objetivo is not None:          # si lo reportado ya no existe, la columna quedó vacía: no hay con qué comparar
                cur.execute(f"SELECT count(*) AS n FROM reportes WHERE id <> %s AND tipo = %s AND {columna} = %s",
                            (f["id"], f["tipo"], objetivo))
                otros = int(cur.fetchone()["n"])

    return {**_resumen_de(f), "detalle": f["detalle"], "nota_equipo": f["nota_equipo"],
            "reportado": reportado, "otros_reportes_de_lo_mismo": otros}


def _cambiar_estado(reporte_id: int, nuevo: str, nota: str | None) -> dict:
    """Pasa un reporte ABIERTO a `nuevo`. Es un solo UPDATE condicionado al estado, así dos personas del equipo que
    lo cierren a la vez no se pisan: la segunda recibe 409."""
    cierra = nuevo in CERRADOS
    with obtener_conexion() as conn:
        try:
            with conn.cursor() as cur:
                cur.execute(
                    f"""UPDATE reportes
                           SET estado = %s,
                               nota_equipo = COALESCE(%s, nota_equipo),
                               cerrado_en = {"now()" if cierra else "cerrado_en"}
                         WHERE id = %s AND estado = ANY(%s)
                     RETURNING id, estado, nota_equipo, cerrado_en""",
                    (nuevo, nota, reporte_id, ABIERTOS))
                fila = cur.fetchone()
                if fila is None:
                    cur.execute("SELECT estado FROM reportes WHERE id = %s", (reporte_id,))
                    actual = cur.fetchone()
                    if actual is None:
                        raise HTTPException(status.HTTP_404_NOT_FOUND, "No encontramos ese reporte")
                    raise HTTPException(status.HTTP_409_CONFLICT,
                                        f"Este reporte ya está cerrado ({actual['estado']})")
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    return dict(fila)


@router.post("/reportes/{reporte_id}/en-revision", dependencies=[Depends(equipo)])
def reporte_en_revision(reporte_id: int, datos: NotaIn | None = Body(default=None)):
    return _cambiar_estado(reporte_id, "en_revision", datos.nota if datos else None)


@router.post("/reportes/{reporte_id}/resolver", dependencies=[Depends(equipo)])
def resolver_reporte(reporte_id: int, datos: NotaIn | None = Body(default=None)):
    return _cambiar_estado(reporte_id, "resuelto", datos.nota if datos else None)


@router.post("/reportes/{reporte_id}/descartar", dependencies=[Depends(equipo)])
def descartar_reporte(reporte_id: int, datos: NotaIn | None = Body(default=None)):
    return _cambiar_estado(reporte_id, "descartado", datos.nota if datos else None)
