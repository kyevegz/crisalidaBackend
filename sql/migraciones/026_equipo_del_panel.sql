-- 14.1a: inicio de sesión del equipo para el panel de administración.
--   equipo           las personas que pueden entrar al panel (correo único, contraseña solo como hash bcrypt, activo).
--   equipo_intentos  los intentos fallidos de inicio de sesión POR CORREO (exista o no en `equipo`), para que un correo
--                    inexistente y una contraseña incorrecta se comporten igual, incluido el bloqueo de 15 minutos.
-- No hay registro público: las integrantes se crean con `python crear_integrante.py`.
-- Es seguro correrla más de una vez.
BEGIN;

CREATE TABLE IF NOT EXISTS equipo (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    correo          VARCHAR(254) NOT NULL UNIQUE,
    nombre          VARCHAR(80)  NOT NULL,
    contrasena_hash TEXT         NOT NULL,
    activo          BOOLEAN      NOT NULL DEFAULT TRUE,
    -- Sube cuando se cambia la contraseña: las sesiones anteriores dejan de servir (igual que en usuarias).
    version_sesion  INTEGER      NOT NULL DEFAULT 0,
    ultimo_acceso   TIMESTAMPTZ,
    creado_en       TIMESTAMPTZ  NOT NULL DEFAULT now(),
    CONSTRAINT equipo_correo_minusculas_ck CHECK (correo = lower(correo))
);

CREATE TABLE IF NOT EXISTS equipo_intentos (
    correo          VARCHAR(254) PRIMARY KEY,
    intentos        SMALLINT     NOT NULL DEFAULT 0,
    bloqueado_hasta TIMESTAMPTZ,
    actualizado_en  TIMESTAMPTZ  NOT NULL DEFAULT now()
);

-- Para borrar lo viejo (más de un día sin intentos) sin recorrer toda la tabla.
CREATE INDEX IF NOT EXISTS equipo_intentos_actualizado_idx ON equipo_intentos (actualizado_en);

COMMIT;
