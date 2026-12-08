"""Administra a las integrantes del equipo que entran al panel (issue 14.1a). No hay registro público: solo así se crean.

Se corre en tu computadora, con el .env que apunta a la base de datos (el mismo de Neon). La contraseña se pide por
consola (no se ve al escribirla y no queda en el historial ni en ningún archivo).

    python crear_integrante.py                          crea a una integrante (pide correo, nombre y contraseña)
    python crear_integrante.py --cambiar-contrasena CORREO   pone otra contraseña, cierra sus sesiones y la desbloquea
    python crear_integrante.py --desactivar CORREO      ya no puede entrar (sus sesiones dejan de servir al instante)
    python crear_integrante.py --activar CORREO         vuelve a dejarla entrar

La contraseña debe tener de 12 a 128 caracteres. Se guarda solo como hash bcrypt.
"""
import argparse
import getpass
import sys

from seguridad import hashear_contrasena_equipo, validar_contrasena_equipo


def normalizar_correo(correo: str) -> str:
    correo = correo.strip().lower()
    if not 3 <= len(correo) <= 254 or "@" not in correo:
        raise ValueError("Escribe un correo válido")
    return correo


def normalizar_nombre(nombre: str) -> str:
    nombre = " ".join(nombre.split())
    if not 1 <= len(nombre) <= 80:
        raise ValueError("El nombre debe tener entre 1 y 80 caracteres")
    return nombre


def crear(cur, correo: str, nombre: str, contrasena: str) -> bool:
    """False si ya existe una integrante con ese correo."""
    correo = normalizar_correo(correo)
    nombre = normalizar_nombre(nombre)
    validar_contrasena_equipo(contrasena)
    cur.execute(
        """INSERT INTO equipo (correo, nombre, contrasena_hash) VALUES (%s, %s, %s)
           ON CONFLICT (correo) DO NOTHING RETURNING id""",
        (correo, nombre, hashear_contrasena_equipo(contrasena)),
    )
    return cur.fetchone() is not None


def cambiar_contrasena(cur, correo: str, contrasena: str) -> bool:
    """False si no existe. Sube la versión de sesión (las sesiones abiertas dejan de servir) y quita el bloqueo."""
    correo = normalizar_correo(correo)
    validar_contrasena_equipo(contrasena)
    cur.execute(
        """UPDATE equipo SET contrasena_hash = %s, version_sesion = version_sesion + 1
           WHERE correo = %s RETURNING id""",
        (hashear_contrasena_equipo(contrasena), correo),
    )
    if cur.fetchone() is None:
        return False
    cur.execute("DELETE FROM equipo_intentos WHERE correo = %s", (correo,))
    return True


def cambiar_activo(cur, correo: str, activo: bool) -> bool:
    """False si no existe."""
    cur.execute("UPDATE equipo SET activo = %s WHERE correo = %s RETURNING id", (activo, normalizar_correo(correo)))
    return cur.fetchone() is not None


def pedir_contrasena(pedir=getpass.getpass) -> str:
    """Pide la contraseña dos veces por consola y la valida."""
    contrasena = pedir("Contraseña (12 a 128 caracteres, no se ve al escribir): ")
    validar_contrasena_equipo(contrasena)
    if pedir("Repítela: ") != contrasena:
        raise ValueError("Las dos contraseñas no son iguales")
    return contrasena


def main(argv=None, pedir=getpass.getpass, preguntar=input) -> int:
    ap = argparse.ArgumentParser(description="Integrantes del equipo del panel de administración")
    grupo = ap.add_mutually_exclusive_group()
    grupo.add_argument("--cambiar-contrasena", metavar="CORREO")
    grupo.add_argument("--desactivar", metavar="CORREO")
    grupo.add_argument("--activar", metavar="CORREO")
    args = ap.parse_args(argv)

    try:
        # Se pide todo ANTES de abrir la base: si algo está mal, no se toca nada.
        if args.cambiar_contrasena:
            correo, contrasena = args.cambiar_contrasena, pedir_contrasena(pedir)
        elif not (args.desactivar or args.activar):
            correo = preguntar("Correo: ")
            nombre = preguntar("Nombre (como se verá en el panel): ")
            contrasena = pedir_contrasena(pedir)
            normalizar_nombre(nombre)
        else:
            correo = args.desactivar or args.activar
        normalizar_correo(correo)
    except ValueError as e:
        print(f"✗ {e}", file=sys.stderr)
        return 1

    from db import obtener_conexion   # aquí y no arriba: abre la conexión a Neon solo cuando de verdad se necesita

    with obtener_conexion() as conn:
        with conn.cursor() as cur:
            if args.cambiar_contrasena:
                hecho, mensaje = cambiar_contrasena(cur, correo, contrasena), "Contraseña cambiada; sus sesiones se cerraron"
            elif args.desactivar:
                hecho, mensaje = cambiar_activo(cur, correo, False), "Desactivada: ya no puede entrar"
            elif args.activar:
                hecho, mensaje = cambiar_activo(cur, correo, True), "Activada: ya puede entrar"
            else:
                hecho = crear(cur, correo, nombre, contrasena)
                mensaje = "Integrante creada"
                if not hecho:
                    print("✗ Ya existe una integrante con ese correo (para cambiar su contraseña usa --cambiar-contrasena).",
                          file=sys.stderr)
                    return 1
            if not hecho:
                print("✗ No existe una integrante con ese correo.", file=sys.stderr)
                return 1
        conn.commit()
    print(f"✓ {mensaje}: {normalizar_correo(correo)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
