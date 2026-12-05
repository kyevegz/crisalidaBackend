"""Configuración común de las pruebas.

Las pruebas NO usan la base de datos ni los secretos reales: aquí se fijan valores falsos ANTES de importar
`seguridad.py`, que exige estas variables al cargarse, y se reemplaza el módulo `db` (que se conecta a Neon al
importarse) por uno vacío. Cada prueba que necesita "base de datos" usa la falsa de `bd_falsa.py`.
"""
import base64
import os
import sys
import types
from pathlib import Path

os.environ.setdefault("PIN_PEPPER", "pepper-solo-para-pruebas")
os.environ.setdefault("JWT_SECRET", "secreto-jwt-solo-para-pruebas-0123456789")
os.environ.setdefault("CLAVE_AES", base64.b64encode(bytes(range(32))).decode())

# Para poder hacer `import seguridad` desde la carpeta tests/
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# `db.py` abre el pool de Neon al importarse. Se pone uno vacío ANTES de que las pruebas importen los routers
# (publicaciones, retos_publicados, admin...), que hacen `from db import obtener_conexion`.
sys.modules.setdefault("db", types.SimpleNamespace(obtener_conexion=None))