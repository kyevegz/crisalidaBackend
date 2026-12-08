"""Permiso (CORS) para que el panel de administración, que vive en otra dirección, pueda llamar a este servidor (issue 14.2a).

Por qué hace falta: el navegador bloquea que una página de https://kyevegz.github.io lea respuestas de
https://crisalidabackend.onrender.com salvo que el servidor diga que ese «origen» está permitido. La app de Android NO
usa esto (no es un navegador).

Cómo se configura: la variable PANEL_ORIGENES, con uno o varios orígenes separados por comas.
  PANEL_ORIGENES=https://kyevegz.github.io,http://127.0.0.1:5500
Un origen es solo  esquema://dominio[:puerto]  : SIN ruta (no «/crisalidaPanel») y sin diagonal final. El de GitHub Pages
es https://<usuario>.github.io aunque el sitio viva en https://<usuario>.github.io/crisalidaPanel/.

Reglas (lo que no cumple se ignora y queda un aviso en el registro; nunca se tumba el servidor por esto)
- Sin variable, o vacía: no se permite ningún origen (el comportamiento de siempre).
- Nunca «*»: solo las direcciones escritas.
- http:// solo para pruebas locales (localhost o 127.0.0.1); todo lo demás debe ser https://.
- Sin cookies: el panel manda su token en  Authorization: Bearer ..., así que no se permiten credenciales de navegador.
- Solo GET, POST y OPTIONS, y solo los encabezados Authorization y Content-Type. El panel puede leer Retry-After
  (los segundos que faltan cuando un inicio de sesión responde 429).
"""
import logging
import os
import re
from urllib.parse import urlsplit

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

log = logging.getLogger("crisalida.cors")

METODOS = ["GET", "POST", "OPTIONS"]
ENCABEZADOS_PERMITIDOS = ["Authorization", "Content-Type"]
ENCABEZADOS_VISIBLES = ["Retry-After"]
SEGUNDOS_EN_CACHE = 600          # el navegador recuerda el permiso 10 minutos (menos llamadas OPTIONS)
_LOCALES = {"localhost", "127.0.0.1"}
_DOMINIO = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*$")


def _normalizar(origen: str) -> str:
    """Devuelve el origen limpio (minúsculas, sin diagonal final) o lanza ValueError con el motivo."""
    origen = origen.strip().rstrip("/")
    if origen == "*" or "*" in origen:
        raise ValueError("no se permite «*»: escribe la dirección exacta")
    partes = urlsplit(origen)
    if partes.scheme not in ("http", "https") or not partes.hostname:
        raise ValueError("debe empezar con https:// (o http:// solo para localhost)")
    if partes.path or partes.query or partes.fragment or partes.username or partes.password:
        raise ValueError("debe ser solo esquema://dominio[:puerto], sin ruta (por ejemplo https://kyevegz.github.io)")
    try:
        puerto = partes.port
    except ValueError:
        raise ValueError("el puerto no es válido")
    host = partes.hostname.lower()
    if not _DOMINIO.match(host):
        raise ValueError("el dominio no es válido")
    if partes.scheme == "http" and host not in _LOCALES:
        raise ValueError("http:// solo se permite para localhost o 127.0.0.1; usa https://")
    return f"{partes.scheme}://{host}" + (f":{puerto}" if puerto else "")


def origenes_permitidos(valor: str | None) -> list[str]:
    """De «a,b,c» a la lista de orígenes válidos, sin repetidos y en el orden escrito."""
    lista: list[str] = []
    for crudo in (valor or "").split(","):
        if not crudo.strip():
            continue
        try:
            origen = _normalizar(crudo)
        except ValueError as e:
            log.warning("PANEL_ORIGENES: se ignora %r: %s", crudo.strip(), e)
            continue
        if origen not in lista:
            lista.append(origen)
    return lista


def instalar_cors(app: FastAPI, valor: str | None = None) -> list[str]:
    """Activa CORS con los orígenes de PANEL_ORIGENES (o de `valor`). Sin orígenes válidos no instala nada."""
    origenes = origenes_permitidos(os.getenv("PANEL_ORIGENES", "") if valor is None else valor)
    if origenes:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origenes,
            allow_methods=METODOS,
            allow_headers=ENCABEZADOS_PERMITIDOS,
            expose_headers=ENCABEZADOS_VISIBLES,
            allow_credentials=False,
            max_age=SEGUNDOS_EN_CACHE,
        )
    return origenes
