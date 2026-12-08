"""Cuántas cosas esperan en cada sección del panel de administración (issue 14.3a).

GET /admin/resumen  ->  {"retos": n, "publicaciones": n, "reembolsos": n, "reportes": n}

- retos:          retos en revisión (nuevos o ocultos por reportes), los mismos de GET /admin/retos/pendientes.
- publicaciones:  publicaciones en revisión, las de GET /admin/publicaciones/pendientes.
- reembolsos:     solicitudes abiertas: «solicitado» (esperan decisión) y «aprobado» (falta terminar con Stripe), las
                  mismas de GET /admin/reembolsos sin parámetros.
- reportes:       reportes SIN ATENDER: los que siguen en estado «nuevo». Cuando alguien del equipo los marque «en revisión»,
                  «resuelto» o «descartado» dejan de contar.
Son solo números: ningún dato de las usuarias, ni siquiera sus seudónimos. Un reto reportado cuenta en «retos» (por estar
en revisión) y su reporte en «reportes»: son dos pendientes distintos del equipo. Se hace con UNA consulta, así que los
cuatro números salen del mismo instante.
Solo el equipo: token del panel (Authorization: Bearer) o llave X-Admin-Key, igual que el resto de /admin.
"""
from fastapi import APIRouter, Depends

from admin import equipo
from db import obtener_conexion
from reembolsos import ESTADOS_DE_LISTA

router = APIRouter(prefix="/admin", tags=["Administración (equipo)"])

SQL_RESUMEN = """SELECT (SELECT count(*) FROM retos WHERE estado = 'en_revision')          AS retos,
                        (SELECT count(*) FROM publicaciones WHERE estado = 'en_revision') AS publicaciones,
                        (SELECT count(*) FROM reembolsos WHERE estado = ANY(%s))          AS reembolsos,
                        (SELECT count(*) FROM reportes WHERE estado = 'nuevo')            AS reportes"""


@router.get("/resumen", dependencies=[Depends(equipo)])
def resumen():
    with obtener_conexion() as conn:
        with conn.cursor() as cur:
            cur.execute(SQL_RESUMEN, (ESTADOS_DE_LISTA["abiertas"],))
            fila = cur.fetchone()
    return {clave: int(fila[clave]) for clave in ("retos", "publicaciones", "reembolsos", "reportes")}
