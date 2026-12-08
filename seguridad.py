"""
PIN, sesiones (JWT) y cifrado AES-256-GCM.

- El PIN nunca se guarda: se guarda bcrypt( HMAC(PIN_PEPPER, pin) ).
  Un PIN de 6 dígitos tiene solo 1,000,000 de combinaciones; con el "pepper"
  (que vive en el .env y NO en la base) una filtración de la base por sí sola
  no permite adivinar los PIN.
- AES-256-GCM es para datos sensibles (notas privadas, ubicaciones).
"""
import base64
import hashlib
import hmac
import os
import re
import secrets
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt  # PyJWT
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from dotenv import load_dotenv

load_dotenv()


def _requerida(nombre: str) -> str:
    valor = os.getenv(nombre)
    if not valor:
        raise RuntimeError(f"Falta la variable {nombre} en el archivo .env")
    return valor


PIN_PEPPER = _requerida("PIN_PEPPER").encode()
JWT_SECRET = _requerida("JWT_SECRET")
JWT_HORAS = int(os.getenv("JWT_HORAS", "24"))

_CLAVE_AES = base64.b64decode(_requerida("CLAVE_AES"))
if len(_CLAVE_AES) != 32:
    raise RuntimeError("CLAVE_AES debe ser de 32 bytes (AES-256) en base64")


# ---------------------------------------------------------------- REGLAS DEL PIN

PIN_RE = re.compile(r"^\d{6}$")
PINS_DEBILES = {"123456", "654321", "123123", "121212", "112233", "012345"}
MAX_INTENTOS = 5          # fallos seguidos antes de bloquear (login y recuperación del PIN)
MINUTOS_BLOQUEO = 15


def validar_pin(pin: str) -> str:
    if not PIN_RE.match(pin):
        raise ValueError("El PIN debe tener exactamente 6 dígitos")
    if len(set(pin)) == 1 or pin in PINS_DEBILES:
        raise ValueError("Ese PIN es muy fácil de adivinar, elige otro")
    return pin


# ---------------------------------------------------------------- PIN

def _preparar_pin(pin: str) -> bytes:
    digest = hmac.new(PIN_PEPPER, pin.encode(), hashlib.sha256).digest()
    return base64.b64encode(digest)  # 44 bytes, cabe en el límite de 72 de bcrypt


def hashear_pin(pin: str) -> str:
    return bcrypt.hashpw(_preparar_pin(pin), bcrypt.gensalt(rounds=12)).decode()


def verificar_pin(pin: str, hash_guardado: str) -> bool:
    try:
        return bcrypt.checkpw(_preparar_pin(pin), hash_guardado.encode())
    except ValueError:
        return False


# ---------------------------------------------------------------- CÓDIGO DE RECUPERACIÓN
# Sirve para recuperar el PIN si se olvida. Se genera una sola vez (al registrarse), se le muestra
# a la usuaria y en la base solo queda su hash, igual que el PIN.
# Alfabeto de 32 caracteres sin los que se confunden al copiarlos a mano (0/O, 1/I): con 6
# caracteres hay 32^6 = más de mil millones de combinaciones, mucho más que un PIN de 6 dígitos.

ALFABETO_CODIGO = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
LONGITUD_CODIGO = 6


def generar_codigo_recuperacion() -> str:
    # secrets usa el generador criptográfico del sistema (random NO sirve para esto)
    return "".join(secrets.choice(ALFABETO_CODIGO) for _ in range(LONGITUD_CODIGO))


def normalizar_codigo(codigo: str) -> str:
    """Tolera mayúsculas/minúsculas, espacios y guiones al escribirlo ('k7m-3qx' = 'K7M3QX')."""
    return codigo.upper().replace(" ", "").replace("-", "")


def _preparar_codigo(codigo: str) -> bytes:
    # El prefijo hace que el hash de un código nunca coincida con el de un PIN
    return _preparar_pin("recuperacion:" + normalizar_codigo(codigo))


def hashear_codigo(codigo: str) -> str:
    return bcrypt.hashpw(_preparar_codigo(codigo), bcrypt.gensalt(rounds=12)).decode()


def verificar_codigo(codigo: str, hash_guardado: str) -> bool:
    try:
        return bcrypt.checkpw(_preparar_codigo(codigo), hash_guardado.encode())
    except ValueError:
        return False


# Hash de relleno: se verifica cuando el seudónimo no existe, para que el login
# tarde lo mismo y no revele qué seudónimos están registrados.
HASH_FALSO = hashear_pin("000000")


# ---------------------------------------------------------------- JWT

def crear_token(usuaria_id: str, modo: str, rol: str = "vendedora", version_sesion: int = 0) -> str:
    ahora = datetime.now(timezone.utc)
    payload = {
        "sub": usuaria_id,
        "modo": modo,  # "normal" o "camuflaje"
        "rol": rol,    # "vendedora" o "compradora"
        "sv": version_sesion,   # versión de sesión: si la usuaria cambia su PIN por recuperación, sube y este token deja de valer
        "iat": ahora,
        "exp": ahora + timedelta(hours=JWT_HORAS),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm="HS256")


def decodificar_token(token: str) -> dict:
    return jwt.decode(token, JWT_SECRET, algorithms=["HS256"])


# ---------------------------------------------------------------- AES-256-GCM

def cifrar_texto(texto: str) -> str:
    """Devuelve base64( nonce(12) + texto_cifrado + etiqueta ). Cada llamada usa un nonce nuevo."""
    nonce = os.urandom(12)
    cifrado = AESGCM(_CLAVE_AES).encrypt(nonce, texto.encode("utf-8"), None)
    return base64.b64encode(nonce + cifrado).decode()


def descifrar_texto(valor: str) -> str:
    datos = base64.b64decode(valor)
    nonce, cifrado = datos[:12], datos[12:]
    return AESGCM(_CLAVE_AES).decrypt(nonce, cifrado, None).decode("utf-8")

# ---------------------------------------------------------------- PASE TEMPORAL DE REGISTRO
# La cuenta se crea hasta terminar el radar, así que durante el radar todavía no hay "usuaria".
# /auth/validar-registro entrega este pase (modo "registro", sub = seudónimo): sirve SOLO para
# usar el radar y para el registro final; no abre ningún otro endpoint.

REGISTRO_MINUTOS = int(os.getenv("REGISTRO_MINUTOS", "120"))


def crear_token_registro(seudonimo: str) -> str:
    ahora = datetime.now(timezone.utc)
    payload = {
        "sub": seudonimo,
        "modo": "registro",
        "iat": ahora,
        "exp": ahora + timedelta(minutes=REGISTRO_MINUTOS),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm="HS256")


# ---------------------------------------------------------------- EQUIPO (panel de administración, issue 14.1a)
# Las personas del equipo entran al panel con correo y contraseña (no con PIN). Su token lleva modo "equipo": ninguna
# ruta de la app lo acepta (todas piden "normal", "camuflaje" o "registro") y las rutas /admin no aceptan los de la app.

HORAS_SESION_EQUIPO = 8
LARGO_MIN_CONTRASENA_EQUIPO = 12
LARGO_MAX_CONTRASENA_EQUIPO = 128


def validar_contrasena_equipo(contrasena: str) -> str:
    if not LARGO_MIN_CONTRASENA_EQUIPO <= len(contrasena) <= LARGO_MAX_CONTRASENA_EQUIPO:
        raise ValueError(
            f"La contraseña debe tener entre {LARGO_MIN_CONTRASENA_EQUIPO} y {LARGO_MAX_CONTRASENA_EQUIPO} caracteres"
        )
    return contrasena


def _preparar_contrasena_equipo(contrasena: str) -> bytes:
    # bcrypt solo lee los primeros 72 bytes: se reduce a 44 con HMAC (con el pepper, como el PIN) para que cuente toda
    # la contraseña. El prefijo evita que el hash de una contraseña coincida con el de un PIN.
    digest = hmac.new(PIN_PEPPER, b"equipo:" + contrasena.encode(), hashlib.sha256).digest()
    return base64.b64encode(digest)


def hashear_contrasena_equipo(contrasena: str) -> str:
    return bcrypt.hashpw(_preparar_contrasena_equipo(contrasena), bcrypt.gensalt(rounds=12)).decode()


def verificar_contrasena_equipo(contrasena: str, hash_guardado: str) -> bool:
    try:
        return bcrypt.checkpw(_preparar_contrasena_equipo(contrasena), hash_guardado.encode())
    except ValueError:
        return False


# Se verifica cuando el correo no existe, para que la respuesta tarde lo mismo y no revele qué correos son del equipo.
HASH_FALSO_EQUIPO = hashear_contrasena_equipo("relleno-que-no-es-de-nadie")


def crear_token_equipo(equipo_id: str, version_sesion: int = 0) -> str:
    ahora = datetime.now(timezone.utc)
    payload = {
        "sub": equipo_id,
        "modo": "equipo",
        "sv": version_sesion,   # sube al cambiar la contraseña: las sesiones anteriores dejan de valer
        "iat": ahora,
        "exp": ahora + timedelta(hours=HORAS_SESION_EQUIPO),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm="HS256")
