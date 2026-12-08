"""Inicio de sesión del equipo para el panel de administración (issue 14.1a).

Por qué existe: las rutas /admin se abrían solo con la llave compartida ADMIN_API_KEY, que no se puede guardar en una
página web (cualquiera podría leerla). Ahora cada integrante entra con su correo y su contraseña y recibe un token que
caduca solo.

Qué hace
- POST /admin/sesion  {correo, contrasena}  ->  {token, tipo, expira_en, nombre, correo}
  El token (modo "equipo") dura 8 horas y se manda como  Authorization: Bearer <token>  a las rutas /admin.
- Un token del equipo NO abre ninguna ruta de la app (esas piden modo "normal", "camuflaje" o "registro") y un token
  de la app NO abre las rutas /admin.
- Correo inexistente, contraseña incorrecta y persona desactivada responden exactamente lo mismo (401). Los intentos
  fallidos se cuentan POR CORREO (exista o no): al 5.º fallo seguido ese correo queda bloqueado 15 minutos y todos sus
  intentos, incluso con la contraseña correcta, responden 429 con el encabezado Retry-After. Un inicio correcto o un
  día sin intentos reinicia la cuenta.
- La persona se vuelve a buscar en la base en CADA petición: si se desactiva o cambia su contraseña, sus sesiones dejan
  de servir al instante (no hay que esperar a que el token caduque).
- No hay registro público: las integrantes se crean con `python crear_integrante.py`.
"""
import logging
import math
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field, field_validator

from db import obtener_conexion
from dependencias import _datos_token, esquema_bearer
from seguridad import (
    HASH_FALSO_EQUIPO,
    HORAS_SESION_EQUIPO,
    MAX_INTENTOS,
    MINUTOS_BLOQUEO,
    crear_token_equipo,
    verificar_contrasena_equipo,
)

log = logging.getLogger("crisalida.admin")
router = APIRouter(prefix="/admin", tags=["Administración (equipo)"])

MENSAJE_CREDENCIALES = "Correo o contraseña incorrectos"
MENSAJE_BLOQUEO = "Demasiados intentos. Intenta de nuevo en unos minutos"
OLVIDAR_INTENTOS_DESPUES_DE = timedelta(days=1)


def _ahora() -> datetime:
    """Aparte para que las pruebas puedan adelantar el reloj."""
    return datetime.now(timezone.utc)


class SesionEquipoIn(BaseModel):
    correo: str = Field(min_length=3, max_length=254)
    # Tope generoso: evita mandar textos enormes; la contraseña se guarda siempre como hash de 44 bytes.
    contrasena: str = Field(min_length=1, max_length=200)

    @field_validator("correo")
    @classmethod
    def _correo(cls, v: str) -> str:
        return v.strip().lower()


class SesionEquipoOut(BaseModel):
    token: str
    tipo: str = "bearer"
    expira_en: int      # segundos de vida del token
    nombre: str
    correo: str


@router.post("/sesion", response_model=SesionEquipoOut)
def iniciar_sesion(datos: SesionEquipoIn):
    """Correo y contraseña del equipo -> token de 8 horas."""
    correo = datos.correo
    ahora = _ahora()
    with obtener_conexion() as conn:
        with conn.cursor() as cur:
            # Lo viejo se olvida: un fallo de hace más de un día ya no cuenta para el bloqueo.
            cur.execute("DELETE FROM equipo_intentos WHERE actualizado_en < %s", (ahora - OLVIDAR_INTENTOS_DESPUES_DE,))
            cur.execute("SELECT bloqueado_hasta FROM equipo_intentos WHERE correo = %s", (correo,))
            intento = cur.fetchone()
            if intento and intento["bloqueado_hasta"] and intento["bloqueado_hasta"] > ahora:
                # Bloqueado: ni siquiera se mira la contraseña, para que adivinar no siga mientras dura el bloqueo.
                faltan = math.ceil((intento["bloqueado_hasta"] - ahora).total_seconds())
                raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, MENSAJE_BLOQUEO,
                                    headers={"Retry-After": str(max(faltan, 1))})

            cur.execute(
                "SELECT id, nombre, correo, contrasena_hash, activo, version_sesion FROM equipo WHERE correo = %s",
                (correo,),
            )
            persona = cur.fetchone()
            # Con correo inexistente se verifica contra un hash de relleno: tarda lo mismo que un fallo real.
            correcta = verificar_contrasena_equipo(
                datos.contrasena, persona["contrasena_hash"] if persona else HASH_FALSO_EQUIPO
            )

            if not (persona and persona["activo"] and correcta):
                # Un solo INSERT ... ON CONFLICT suma el intento y, al llegar al máximo, bloquea (sin carreras).
                cur.execute(
                    """
                    INSERT INTO equipo_intentos (correo, intentos, actualizado_en)
                    VALUES (%(correo)s, 1, %(ahora)s)
                    ON CONFLICT (correo) DO UPDATE SET
                        intentos        = CASE WHEN equipo_intentos.intentos + 1 >= %(maximo)s THEN 0
                                               ELSE equipo_intentos.intentos + 1 END,
                        bloqueado_hasta = CASE WHEN equipo_intentos.intentos + 1 >= %(maximo)s THEN %(hasta)s
                                               ELSE equipo_intentos.bloqueado_hasta END,
                        actualizado_en  = %(ahora)s
                    """,
                    {"correo": correo, "ahora": ahora, "maximo": MAX_INTENTOS,
                     "hasta": ahora + timedelta(minutes=MINUTOS_BLOQUEO)},
                )
                conn.commit()
                log.warning("Intento fallido de inicio de sesión del equipo")
                raise HTTPException(status.HTTP_401_UNAUTHORIZED, MENSAJE_CREDENCIALES)

            cur.execute("DELETE FROM equipo_intentos WHERE correo = %s", (correo,))
            cur.execute("UPDATE equipo SET ultimo_acceso = %s WHERE id = %s", (ahora, persona["id"]))
        conn.commit()

    return SesionEquipoOut(
        token=crear_token_equipo(str(persona["id"]), persona["version_sesion"]),
        expira_en=HORAS_SESION_EQUIPO * 3600,
        nombre=persona["nombre"],
        correo=persona["correo"],
    )


def persona_del_equipo(cred: HTTPAuthorizationCredentials | None = Depends(esquema_bearer)) -> dict:
    """Valida el token del equipo (Authorization: Bearer ...) y devuelve a la persona. Responde 401 si el token no es
    del equipo, caducó, la persona está desactivada o cambió su contraseña después de iniciar esa sesión."""
    datos = _datos_token(cred)
    if datos.get("modo") != "equipo":
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Sesión inválida o expirada")
    with obtener_conexion() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT id, correo, nombre, activo, version_sesion FROM equipo WHERE id = %s", (datos["sub"],)
            )
            persona = cur.fetchone()
    if persona is None or not persona["activo"] or persona["version_sesion"] != datos.get("sv", 0):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Sesión inválida o expirada")
    return {"id": str(persona["id"]), "correo": persona["correo"], "nombre": persona["nombre"]}
