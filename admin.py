"""Moderación de retos (issue 7.2) y de publicaciones (issue 12.12). Rutas protegidas para el equipo; después las usará la web de administración.

Protección (dos formas de entrar; las usuarias de la app no tienen ninguna)
- El panel web usa el token del equipo:  Authorization: Bearer <token>  que entrega POST /admin/sesion con el correo y la
  contraseña de cada integrante (issue 14.1a, ver sesion_equipo.py). Dura 8 horas y deja de servir si la persona se
  desactiva o cambia su contraseña.
- Los programas (curl, tareas programadas) usan el encabezado  X-Admin-Key  con la llave de la variable ADMIN_API_KEY
  (mínimo 32 caracteres; se compara en tiempo constante). Si la variable no existe o es corta, esa forma de entrar
  queda APAGADA (503): así nunca queda abierta por olvido. La llave es del equipo: no va en la app, en el panel ni en
  el repositorio, solo en Render, en los secretos de GitHub y en el gestor de contraseñas.
- Si llega un Bearer se revisa SOLO el token (un token inválido es 401 aunque venga también la llave).
- POST /pagos/liberar (el pago a las vendedoras) sigue aceptando únicamente la llave: usa `llave_del_equipo`.

Qué se puede hacer
- GET  /admin/retos/pendientes        retos en revisión (nuevos o ocultos por reportes), con sus reportes.
- POST /admin/retos/{id}/aprobar      pasa a 'abierto' y aparece en el tablero.
- POST /admin/retos/{id}/rechazar     pasa a 'rechazado' con un motivo (se le muestra a la publicadora).
- GET  /admin/retos/{id}/imagen       la foto de referencia de CUALQUIER reto, en el estado que esté (14.3a). Como el
                                      panel manda su token en un encabezado, la carga con fetch y la muestra como blob.
  (El número de cosas pendientes en cada sección: GET /admin/resumen, en resumen.py. Los reportes: admin_reportes.py.)

Solo se puede revisar un reto que esté 'en_revision' (si no, 409). Los reportes del reto se marcan como
descartados (si se aprobó) o resueltos (si se rechazó). La publicadora recibe el resultado por correo y lo ve en
el detalle de su reto (GET /retos/{id}: reto_estado y motivo_rechazo).

Moderación de publicaciones (productos y servicios), con el mismo flujo
- GET  /admin/publicaciones/pendientes       publicaciones en revisión: título, tipo, categoría, precio, fecha, seudónimo
                                             de la vendedora, descripción, zona pública y rutas de las fotos. NUNCA el
                                             punto de entrega (dirección privada) ni datos reales de la vendedora.
- POST /admin/publicaciones/{id}/aprobar     pasa a 'activo' y aparece en el marketplace.
- POST /admin/publicaciones/{id}/rechazar    pasa a 'rechazado' con un motivo; la vendedora lo ve en GET /publicaciones/mias
                                             (campo motivo_rechazo) y por correo si lo tiene verificado.
Solo se puede revisar una publicación que esté 'en_revision' (si no, 409; si no existe, 404).
"""
import hmac
import logging
import os

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Query, Response, status
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, field_validator

from avisos import avisar_publicadora
from db import obtener_conexion
from dependencias import esquema_bearer
from sesion_equipo import persona_del_equipo

log = logging.getLogger("crisalida.admin")
router = APIRouter(prefix="/admin", tags=["Administración (equipo)"])

LARGO_MIN_LLAVE = 32


def llave_del_equipo(x_admin_key: str | None = Header(default=None)) -> None:
    """Deja pasar solo con la llave del equipo (X-Admin-Key). La usa también POST /pagos/liberar."""
    llave = os.getenv("ADMIN_API_KEY", "")
    if len(llave) < LARGO_MIN_LLAVE:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "La administración no está habilitada")
    if not x_admin_key or not hmac.compare_digest(x_admin_key.encode(), llave.encode()):
        log.warning("Intento de acceso a administración con llave incorrecta")
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "No autorizado")


def equipo(
    x_admin_key: str | None = Header(default=None),
    cred: HTTPAuthorizationCredentials | None = Depends(esquema_bearer),
) -> None:
    """Deja pasar con el token de una integrante del equipo (Authorization: Bearer) o con la llave X-Admin-Key."""
    if cred is not None:
        persona_del_equipo(cred)
        return
    llave_del_equipo(x_admin_key)


class RechazoIn(BaseModel):
    motivo: str

    @field_validator("motivo")
    @classmethod
    def _motivo(cls, v: str) -> str:
        v = " ".join(v.split())
        if not 5 <= len(v) <= 300:
            raise ValueError("El motivo debe tener entre 5 y 300 caracteres")
        return v


@router.get("/retos/pendientes", dependencies=[Depends(equipo)])
def pendientes(limite: int = Query(50, ge=1, le=200), desde: int = Query(0, ge=0)):
    """Retos esperando revisión, los que traen reportes primero y luego los más viejos."""
    with obtener_conexion() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT r.id, r.titulo, r.descripcion, r.compensacion, r.fecha_limite, r.creado_en, r.revisado_en,
                          c.nombre AS categoria, u.seudonimo AS publicado_por,
                          EXISTS (SELECT 1 FROM reto_imagenes ri WHERE ri.reto_id = r.id) AS tiene_imagen,
                          count(x.id) AS reportes,
                          COALESCE(array_agg(DISTINCT x.motivo) FILTER (WHERE x.id IS NOT NULL), '{}') AS motivos
                     FROM retos r
                     JOIN categorias c ON c.id = r.categoria_id
                     LEFT JOIN usuarias u ON u.id = r.publicado_por
                     LEFT JOIN reportes x ON x.reto_id = r.id AND x.tipo = 'reto'
                                         AND x.creado_en > COALESCE(r.revisado_en, '-infinity')
                    WHERE r.estado = 'en_revision'
                    GROUP BY r.id, c.nombre, u.seudonimo
                    ORDER BY (count(x.id) > 0) DESC, r.creado_en
                    LIMIT %s OFFSET %s""", (limite, desde))
            filas = cur.fetchall()
    retos = []
    for f in filas:
        d = dict(f)
        d["id"] = str(d["id"])
        d["compensacion"] = float(d["compensacion"])
        d["por_reportes"] = d["reportes"] > 0   # True = llegó aquí (o se mantiene) por reportes
        # La foto se pide con GET /admin/retos/{id}/imagen (con token); None = este reto no tiene foto.
        d["imagen_ruta"] = f"/admin/retos/{d['id']}/imagen" if d.pop("tiene_imagen", False) else None
        retos.append(d)
    return {"retos": retos}


@router.get("/retos/{reto_id}/imagen", dependencies=[Depends(equipo)])
def imagen_del_reto(reto_id: str):
    """La foto de referencia de un reto, sin importar su estado (en revisión, abierto, rechazado...). Solo el equipo.
    404 si el reto no existe o si no tiene foto (los mensajes son distintos para que el panel lo explique)."""
    with obtener_conexion() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT r.id, i.mime, i.datos
                     FROM retos r LEFT JOIN reto_imagenes i ON i.reto_id = r.id
                    WHERE r.id::text = %s""", (reto_id,))
            fila = cur.fetchone()
    if fila is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No encontramos ese reto")
    if fila["datos"] is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Este reto no tiene foto")
    return Response(content=bytes(fila["datos"]), media_type=fila["mime"],
                    # private: solo el navegador de quien la pidió la guarda (nunca un caché compartido)
                    headers={"Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff"})


def _revisar(reto_id: str, aprobar: bool, motivo: str | None, segundo_plano: BackgroundTasks) -> dict:
    nuevo = "abierto" if aprobar else "rechazado"
    with obtener_conexion() as conn:
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT id, titulo, estado, publicado_por FROM retos WHERE id::text = %s FOR UPDATE", (reto_id,))
                r = cur.fetchone()
                if r is None:
                    raise HTTPException(status.HTTP_404_NOT_FOUND, "No encontramos ese reto")
                if r["estado"] != "en_revision":
                    raise HTTPException(status.HTTP_409_CONFLICT, f"Ese reto no está en revisión (estado: {r['estado']})")
                cur.execute("""UPDATE retos SET estado = %s, revisado_en = now(), motivo_rechazo = %s WHERE id = %s""",
                            (nuevo, None if aprobar else motivo, r["id"]))
                cur.execute("""UPDATE reportes SET estado = %s
                                WHERE reto_id = %s AND tipo = 'reto' AND estado IN ('nuevo', 'en_revision')""",
                            ("descartado" if aprobar else "resuelto", r["id"]))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    if aprobar:
        asunto = "Crisálida: tu reto fue aprobado"
        texto = (f"¡Buenas noticias! Tu reto «{r['titulo']}» fue aprobado y ya aparece en el tablero de retos "
                 "para que otras usuarias lo tomen.")
    else:
        asunto = "Crisálida: tu reto no fue aprobado"
        texto = (f"Revisamos tu reto «{r['titulo']}» y por ahora no pudimos aprobarlo.\n\nMotivo: {motivo}\n\n"
                 "Puedes publicar uno nuevo corrigiendo lo anterior.")
    segundo_plano.add_task(avisar_publicadora, r["publicado_por"], asunto, texto)
    return {"reto_id": str(r["id"]), "estado": nuevo}


@router.post("/retos/{reto_id}/aprobar", dependencies=[Depends(equipo)])
def aprobar(reto_id: str, segundo_plano: BackgroundTasks):
    return _revisar(reto_id, True, None, segundo_plano)


@router.post("/retos/{reto_id}/rechazar", dependencies=[Depends(equipo)])
def rechazar(reto_id: str, datos: RechazoIn, segundo_plano: BackgroundTasks):
    return _revisar(reto_id, False, datos.motivo, segundo_plano)


# ------------------------------------------------------------ publicaciones (issue 12.12)

@router.get("/publicaciones/pendientes", dependencies=[Depends(equipo)])
def publicaciones_pendientes(limite: int = Query(50, ge=1, le=200), desde: int = Query(0, ge=0)):
    """Publicaciones esperando revisión, las más viejas primero. Solo datos que el marketplace ya muestra al público
    más el seudónimo: no se lee el punto de entrega (cifrado) ni ningún dato real de la vendedora."""
    with obtener_conexion() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """SELECT p.id, p.titulo, p.tipo, c.nombre AS categoria, p.precio, p.creada_en,
                          u.seudonimo AS vendedora, p.descripcion, p.zona_publica,
                          (SELECT json_agg(i.id ORDER BY i.orden) FROM publicacion_imagenes i
                            WHERE i.publicacion_id = p.id) AS imagenes
                     FROM publicaciones p
                     JOIN categorias c ON c.id = p.categoria_id
                     JOIN usuarias u ON u.id = p.usuaria_id
                    WHERE p.estado = 'en_revision'
                    ORDER BY p.creada_en
                    LIMIT %s OFFSET %s""", (limite, desde))
            filas = cur.fetchall()
    publicaciones = []
    for f in filas:
        d = dict(f)
        d["id"] = str(d["id"])
        d["precio"] = float(d["precio"])
        d["imagenes"] = [f"/imagenes/{i}" for i in (d["imagenes"] or [])]
        publicaciones.append(d)
    return {"publicaciones": publicaciones}


def _revisar_publicacion(publicacion_id: str, aprobar: bool, motivo: str | None, segundo_plano: BackgroundTasks) -> dict:
    nuevo = "activo" if aprobar else "rechazado"
    with obtener_conexion() as conn:
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT id, titulo, estado, usuaria_id FROM publicaciones WHERE id::text = %s FOR UPDATE",
                            (publicacion_id,))
                p = cur.fetchone()
                if p is None:
                    raise HTTPException(status.HTTP_404_NOT_FOUND, "No encontramos esa publicación")
                if p["estado"] != "en_revision":
                    raise HTTPException(status.HTTP_409_CONFLICT,
                                        f"Esa publicación no está en revisión (estado: {p['estado']})")
                cur.execute("""UPDATE publicaciones SET estado = %s, revisado_en = now(), motivo_rechazo = %s
                                WHERE id = %s""", (nuevo, None if aprobar else motivo, p["id"]))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    if aprobar:
        asunto = "Crisálida: tu publicación fue aprobada"
        texto = (f"¡Buenas noticias! Tu publicación «{p['titulo']}» fue aprobada y ya aparece en el marketplace.")
    else:
        asunto = "Crisálida: tu publicación no fue aprobada"
        texto = (f"Revisamos tu publicación «{p['titulo']}» y por ahora no pudimos aprobarla.\n\nMotivo: {motivo}\n\n"
                 "Puedes editarla corrigiendo lo anterior y se enviará de nuevo a revisión.")
    segundo_plano.add_task(avisar_publicadora, p["usuaria_id"], asunto, texto)
    return {"publicacion_id": str(p["id"]), "estado": nuevo}


@router.post("/publicaciones/{publicacion_id}/aprobar", dependencies=[Depends(equipo)])
def aprobar_publicacion(publicacion_id: str, segundo_plano: BackgroundTasks):
    return _revisar_publicacion(publicacion_id, True, None, segundo_plano)


@router.post("/publicaciones/{publicacion_id}/rechazar", dependencies=[Depends(equipo)])
def rechazar_publicacion(publicacion_id: str, datos: RechazoIn, segundo_plano: BackgroundTasks):
    return _revisar_publicacion(publicacion_id, False, datos.motivo, segundo_plano)