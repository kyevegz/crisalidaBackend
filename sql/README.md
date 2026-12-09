# Carpeta `sql/`

Aquí viven todos los scripts de la base de datos (Neon, PostgreSQL). Antes solo existían en
la computadora de quien los escribió; ahora quedan versionados con el código.

## Estructura

| Carpeta | Para qué sirve | ¿Se corre en producción? |
|---|---|---|
| `migraciones/` | Crean y cambian la estructura de la BD. Van en orden numérico. | Sí, **una sola vez cada una** |
| `demo/` | Datos de mentira para probar y para la demostración. | Solo en pruebas / demo |
| `pruebas/` | Pruebas automáticas del progreso (flores, niveles). | **No** en la BD real; solo en una copia local |
| `consultas/` | Consultas de solo lectura para revisar cómo está la BD. | Sí, no cambian nada |

## Orden de las migraciones

Córrelas en este orden, completas, en el editor SQL de Neon (o con `psql`):

| # | Archivo | Qué hace |
|---|---|---|
| 001 | `001_base.sql` | Tablas base: usuarias, publicaciones, pedidos, retos, mascotas, bienestar, etc. |
| 002 | `002_niveles_logros_y_triggers.sql` | Niveles, logros, historial y los primeros triggers de progreso |
| 003 | `003_progreso_flores_y_etapas.sql` | Flores, etapas de Lilu, reglas de recompensa y triggers actualizados |
| 004 | `004_bienestar_entradas_e_imagenes_retos.sql` | Varios registros de bienestar al día e imágenes de retos |
| 005 | `005_categorias_nuevas.sql` | Categorías nuevas de productos y servicios (se puede repetir sin problema) |
| 006 | `006_frases_apoyo.sql` |	Tabla de frases de apoyo (Respira con Lilu) con las 25 frases iniciales (se puede repetir sin duplicar) |
| 007 | `007_rol_usuarias.sql` | Columna `rol` de usuarias (`vendedora` o `compradora`); las cuentas existentes quedan como `vendedora` (se puede repetir sin problema)
| 008 | `008_aceptaciones_aviso.sql` | Tabla `aceptaciones_aviso`: fecha y versión del aviso de privacidad que acepta cada usuaria (se puede repetir sin problema) |
| 009 | `009_correo_y_ubicacion.sql` | Columnas correo, correo verificado, municipio y localidad de usuarias, y la tabla `verificaciones_correo` (se puede repetir sin problema) |
| 010 | `010_codigo_recuperacion.sql` | Columnas `codigo_recuperacion_hash` y `codigo_recuperacion_creado_en` de usuarias: solo se guarda el hash del código de recuperación (se puede repetir sin problema) |
| 011 | `011_idempotencia.sql` | Tabla `operaciones_idempotentes`: guarda el identificador único que manda la app y la respuesta, para no duplicar si reenvía (se puede repetir sin problema) |
| 012 | `012_recuperar_pin.sql` | Recuperar el PIN: versión de sesión (un PIN nuevo cierra las sesiones anteriores), contador de intentos de la recuperación y tabla `recuperaciones_pin` con los códigos enviados por correo. **Correr antes de desplegar** (se puede repetir sin problema) |
| 013 | `013_reportes_y_bloqueos.sql` | Tablas `reportes` (publicación, reto o usuaria, con motivo, prioridad y si el correo al equipo salió) y `bloqueos` (una usuaria bloquea a otra) (se puede repetir sin problema) |
| 014 | `014_estado_de_cuenta.sql` | Estado de la cuenta (`activa` o `suspendida`) y desde cuándo; una cuenta suspendida no muestra sus publicaciones ni retos pero sigue usando mascota y bienestar (se puede repetir sin problema) |
| 015 | `015_retos_publicados.sql` | Los retos los pueden publicar usuarias (ya no solo contratistas de demo): `contratista_id` pasa a ser opcional, y se guardan el motivo de rechazo y cuándo se revisó (se puede repetir sin problema) |
| 016 | `016_moderacion_retos.sql` | Índice para contar los reportes de un reto (el reto con varios reportes se oculta solo hasta que se revise) (se puede repetir sin problema) |
| 017 | `017_no_aceptar_reto_propio.sql` | Regla en la BD (trigger): una usuaria no puede aceptar un reto que publicó ella (se puede repetir sin problema) |
| 018 | `018_rechazo_de_entregas.sql` | Motivo, fecha y número de rechazos de una entrega de reto (al rechazarla, la usuaria puede volver a entregar o abandonar) (se puede repetir sin problema) |
| 019 | `019_moderacion_publicaciones.sql` | Motivo de rechazo y fecha de revisión de las publicaciones, e índice de las que esperan revisión (se puede repetir sin problema) |
| 020 | `020_pagos.sql` | Pagos con Stripe: extiende `pedidos` (compradora real, vendedora, publicación **o** reto, estados nuevos) y crea la tabla `pagos` con los montos en centavos. **Correr antes de desplegar** (se puede repetir sin problema; no cambia los pedidos que ya existen) |
| 021 | `021_eventos_stripe.sql` | Tabla `eventos_stripe`: guarda el id de cada aviso (webhook) de Stripe ya procesado para no procesarlo dos veces; no guarda su contenido. **Correr antes de desplegar** (se puede repetir sin problema) |
| 022 | `022_cuentas_stripe.sql` | Tabla `cuentas_stripe`: el id de la cuenta de Stripe de cada vendedora y el estado de su verificación (`sin_verificar`, `pendiente`, `verificada`). No guarda datos de identidad. **Correr antes de desplegar** (se puede repetir sin problema) |
| 023 | `023_liberacion_de_pagos.sql` | Columnas de `pagos` para el pago a la vendedora: `reembolso_en_curso` (mientras sea verdadera no se transfiere), `aviso_cuenta_en` y `liberacion_revisada_en`. **Correr antes de desplegar** (se puede repetir sin problema) |
| 024 | `024_reembolsos.sql` | Tabla `reembolsos` (la solicitud de la compradora y su resolución) y tabla `descuentos_vendedora` (lo que una vendedora debe por un reembolso y se descuenta de sus siguientes pagos). **Correr antes de desplegar** (se puede repetir sin problema) |
| 025 | `025_entregas_de_retos.sql` | Tabla `reto_entregas` (el texto y/o archivo que la vendedora entrega en un reto; una fila por intento, el archivo guardado en la base, sin URL pública) y un disparador que impide pasar una aceptación a `entregado` sin una entrega. **Correr antes de desplegar** (se puede repetir sin problema; no cambia las entregas que ya existían) |
| 026 | `026_equipo_del_panel.sql` | Tablas `equipo` (las integrantes que entran al panel de administración: correo único en minúsculas, nombre, contraseña solo como hash bcrypt, activo y versión de sesión) y `equipo_intentos` (intentos fallidos de inicio de sesión por correo, para el bloqueo de 15 minutos). Las integrantes se crean con `python crear_integrante.py`. **Correr antes de desplegar** (se puede repetir sin problema; no toca ninguna tabla existente) |
| 027 | `027_reportes_del_equipo.sql` | Agrega a `reportes` la `nota_equipo` (lo que anota el equipo al revisar o cerrar) y `cerrado_en` (cuándo se resolvió o descartó; queda vacío en los reportes que se cerraron a mano antes). No toca datos existentes. **Correr antes de desplegar** (se puede repetir sin problema) |

### Estados de pedidos y pagos (020)

| Estado | En `pedidos` | En `pagos` |
|---|---|---|
| `pendiente` | Esperando el pago | Esperando el pago |
| `pagado` | (no existe: ver `entregado`) | Pago confirmado, todavía no liberado |
| `entregado` | Pago confirmado = entrega confirmada | (no existe) |
| `liberado` | (no existe: ver `completado`) | Transferido a la vendedora |
| `completado` | Dinero liberado: cuenta como venta y suma flores | (no existe) |
| `reembolsado` | Se devolvió el dinero a la compradora | Se devolvió el dinero |
| `vencido` | La ficha de OXXO o transferencia venció sin pago | Igual |
| `fallido` | El pago fue rechazado | Igual |
| `cancelado` | Se canceló antes de pagar | (no existe) |
| `en_custodia` | Ya no se usa; se conserva por los datos viejos | (no existe) |

Camino normal: `pedidos` pendiente → entregado → completado, y `pagos` pendiente → pagado → liberado. Los montos de `pagos` van en **centavos** y `total = precio + comisión` lo exige la base de datos. El porcentaje de comisión sale de la variable `COMISION_PORCENTAJE` (8 por defecto).

Notas:
- `002` **no** va dentro de una transacción (no tiene `BEGIN/COMMIT`). Si falla a la mitad, revisa qué alcanzó a crear antes de repetirla.
- Las demás migraciones sí usan transacción: si algo falla, no queda nada a medias.
- Las migraciones nuevas del mantenimiento (rol, correo, frases, etc.) se agregan aquí con el siguiente número: `006_...sql`, `007_...sql`.

## Datos de demo

Correr después de las migraciones 001 a 004, en este orden:

1. `demo/01_datos_demo.sql`: vendedoras ficticias, publicaciones, ventas y retos. Se puede repetir sin duplicar.
2. `demo/02_imagenes_demo.sql`: imágenes de ejemplo (pesa unos 70 KB porque lleva las fotos dentro). Se puede repetir.
3. `demo/comandos_manuales.sql`: comandos **comentados** para simular aprobaciones, ventas y entregas. Cambia `TU_SEUDONIMO` y quita los `--` de lo que quieras usar.

Las vendedoras demo no pueden iniciar sesión. Los datos demo **no se cargan** en una BD con usuarias reales.

## Pruebas

`pruebas/prueba_progreso.sql` crea usuarias de prueba y verifica el trigger de flores y niveles.
Córrelo solo en una base de datos local o de pruebas, **nunca en la de producción**.

## Cómo revisar la BD real

`consultas/estructura_bd.sql` muestra tablas, columnas, triggers y restricciones. Compáralo con
las migraciones para confirmar que lo documentado aquí es lo que realmente hay en Neon.

## Estado en Neon (revisado el 14 de noviembre de 2026)

Se comparó la BD real con las migraciones usando `consultas/estructura_bd.sql`:

- [x] 001 aplicada
- [x] 002 aplicada
- [x] 003 aplicada
- [x] 004 aplicada
- [x] 005 aplicada
- [x] Tablas, columnas, triggers (5) y funciones (5) coinciden con las migraciones. No hay cambios hechos a mano sin documentar.
- Catálogos: `niveles` 10, `reglas_recompensa` 8, `etapas_lilu` 3 y `categorias` 51 (producto 24, reto 10, servicio 17). Las 51 categorías de Neon coinciden con las de los archivos.

Notas:
- `registros_emocionales` es una tabla antigua: el backend ya solo usa `bienestar_entradas`. No se borra todavía; decidirlo en una migración futura.
- `mascotas.ultima_actividad` ya existe, pero solo se actualiza cuando se gana una recompensa (por el trigger), no al iniciar sesión.