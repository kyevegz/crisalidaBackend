# API Crisálida (servidor)

Servidor de la app **Crisálida**: acompañamiento y emprendimiento para mujeres en situación de
vulnerabilidad. Está hecho con **FastAPI** (Python) y guarda los datos en **PostgreSQL (Neon)**.
La app Android está en el repositorio [crisalida](https://github.com/kyevegz/crisalida).

## Qué necesitas

- Python 3.10 o superior (el proyecto se desarrolló con 3.14).
- Una base de datos PostgreSQL. Se usa [Neon](https://neon.tech) (plan gratuito).
- Una llave de [Google AI Studio](https://aistudio.google.com) para el radar de talentos con IA (opcional: sin ella se usa un banco de preguntas de respaldo).

## Cómo levantar el servidor en tu computadora

1. **Clona el repositorio** y entra a la carpeta:

   ```
   git clone https://github.com/kyevegz/crisalidaBackend.git
   cd crisalidaBackend
   ```

2. **Crea y activa un entorno virtual** (una carpeta aparte con las librerías del proyecto):

   ```
   python -m venv .venv
   ```

   Para activarlo:
   - Windows (PowerShell): `.venv\Scripts\Activate.ps1`
   - Windows (CMD): `.venv\Scripts\activate.bat`
   - macOS / Linux: `source .venv/bin/activate`

   Sabrás que está activo porque la terminal muestra `(.venv)` al inicio.

3. **Instala las dependencias:**

   ```
   pip install -r requirements.txt
   ```

4. **Prepara la base de datos.** Crea las tablas corriendo, en orden, los archivos de la carpeta
   [`sql/`](sql/README.md) (ahí se explica cuáles y en qué orden).

5. **Crea tu archivo `.env`.** Copia `env.example` como `.env` y llena los valores
   (explicados abajo):

   - Windows: `copy env.example .env`
   - macOS / Linux: `cp env.example .env`

   El archivo `.env` contiene secretos: **nunca se sube a GitHub** (ya está en `.gitignore`).

6. **Arranca el servidor:**

   ```
   uvicorn main:app --reload
   ```

   Queda en <http://127.0.0.1:8000>. La documentación interactiva de todos los endpoints está en
   <http://127.0.0.1:8000/docs>. El `--reload` reinicia el servidor solo cuando cambias el código.

Si falta una variable obligatoria, el servidor no arranca y dice cuál es
(por ejemplo: `Falta la variable JWT_SECRET en el archivo .env`).

## Correr las pruebas

Las pruebas automáticas (carpeta [`tests/`](tests/)) revisan las validaciones de las publicaciones y los retos, la
idempotencia de los envíos, la seguridad (PIN, tokens, cifrado) y las rutas de `/admin`. **No necesitan la base de
datos de Neon, un `.env` ni internet**: usan una base de datos falsa en memoria (`tests/bd_falsa.py`) y secretos de mentira
(`tests/conftest.py`). Por eso se pueden correr sin miedo en cualquier momento.

1. Con el entorno virtual activo, instala también las dependencias de pruebas (una sola vez):

   ```
   pip install -r requirements-dev.txt
   ```

2. Corre todas las pruebas desde la carpeta del proyecto:

   ```
   python -m pytest
   ```

   Al final debe decir algo como `259 passed` (el número crece cuando se agregan pruebas). Si alguna falla, te muestra cuál y en qué línea.

Algunas variantes útiles:

| Comando | Qué hace |
|---|---|
| `python -m pytest tests/test_idempotencia.py` | Corre solo un archivo. |
| `python -m pytest -k "precio"` | Corre solo las pruebas cuyo nombre contiene «precio». |
| `python -m pytest -x` | Se detiene en la primera que falle. |
| `python -m pytest -v` | Muestra una línea por cada prueba. |

| Archivo de pruebas | Qué revisa |
|---|---|
| `test_publicaciones.py` | Límites de `PublicacionIn` (título, descripción, precio, zona, dirección) y las reglas de `POST /publicaciones`. |
| `test_idempotencia.py` | La misma clave no duplica; una clave distinta sí crea; la clave es por usuaria; si algo falla la clave no queda reservada. |
| `test_retos_publicados.py` | Validaciones de `RetoIn`, límites y filtros de `POST /retos`, «mis retos» y validar o rechazar entregas. |
| `test_admin_publicaciones.py`, `test_admin_retos.py` | Rutas de `/admin`: con y sin `x-admin-key`, aprobar y rechazar. |
| `test_sesion_equipo.py`, `test_crear_integrante.py` | Inicio de sesión del equipo (14.1a): el token de 8 horas, correo inexistente igual a contraseña incorrecta, el bloqueo de 5 intentos y 15 minutos, el token y la llave en `/admin`, que el token del equipo y los de la app no se mezclan, que `/pagos/liberar` solo acepta la llave, y el script de integrantes. |
| `test_cors.py` | CORS del panel (14.2a): cómo se lee `PANEL_ORIGENES` (diagonal final, rutas, `*`, `http://`), que el origen escrito reciba permiso y cualquier otro no, sin credenciales, solo `GET`/`POST`/`OPTIONS`, y que `main.py` lo active. |
| `test_admin_resumen.py` | Panel (14.3a): `GET /admin/retos/{id}/imagen` (cualquier estado, sin foto, inexistente), el aviso de foto en los pendientes, `GET /admin/resumen` (los cuatro números y qué cuenta cada uno) y quién puede entrar (llave, token del equipo, no una usuaria). |
| `test_admin_reportes.py` | Reportes del equipo (14.4a): quién puede entrar, la lista (estados, orden, paginación), el detalle de publicación, reto y usuaria (como está ahora, fotos, lo borrado, solo seudónimos), y las tres acciones (nota opcional, 409 si ya está cerrado, 404, que solo se escriba en `reportes`). |
| `test_calculo_pagos.py` | La comisión del 8 %, la regla de redondeo y los límites de $10 y $10,000 de los métodos de pago. |
| `test_desglose_endpoint.py` | `GET /pagos/desglose/...`: el desglose, los métodos según el total, 404, 503 y 401. |
| `test_webhook_stripe.py` | El webhook de Stripe: firma válida, inválida o vieja, evento repetido, errores que se reintentan y que no se filtran secretos. Firma los avisos en la propia prueba. |
| `test_liberacion.py` | El pago a la vendedora (13.9) con fechas simuladas: antes y después del plazo, reembolso en curso, vendedora sin verificar, nueva y con historial, que no se pague dos veces y la ruta protegida. |
| `test_reembolsos.py` | Reembolsos (13.10a): la solicitud (plazos, OXXO, repetida), la aprobación de cada caso (arrepentimiento, falla de la vendedora, dinero ya transferido, sin saldo), reintentos y la ruta protegida del equipo. |
| `test_retos_pagados.py` | Retos con recompensa (13.13a): cobro al validar con la comisión a cargo de quien publicó, validación al confirmarse el pago, pago fallido, rechazo, OXXO, reintentos, avisos después del commit, pago a quien hizo el reto y reembolso. |
| `test_flujo_completo.py` | **El recorrido completo (13.14a):** compra, aviso de pago, retención, transferencia a la vendedora y reembolso (arrepentimiento y falla de la vendedora), con tarjeta, OXXO y transferencia, todo en una sola base falsa y un solo Stripe falso, y una guardia que hace fallar cualquier intento de llamar al Stripe real. |
| `test_cierre_pagos.py` | Que no haya claves de Stripe ni campos de datos de tarjeta en el código, que la versión del aviso sea la misma en `main.py`, `env.example` y el README, y que el README documente cada variable y cada evento del webhook. |
| `test_entregas.py` | La entrega del trabajo en retos (13.11a): con texto, con archivo, sin nada, tipos y tamaño, una persona ajena, el reenvío tras un rechazo y la descarga sin caché. Usa la base falsa. |
| `test_pagos.py` | Validación de las claves de Stripe (solo de prueba), el 503 cuando faltan y que las claves no salen en logs ni respuestas. Usa un Stripe falso. |
| `test_compras.py` | Compra con tarjeta, OXXO y transferencia: pago exitoso, tarjeta rechazada, pedido pendiente / pagado / vencido, OXXO fuera de rango, nombre y correo que no se guardan, reintento con la misma clave, compra propia, pago abandonado y webhook (monto distinto, avisos repetidos o tardíos). Usa un Stripe y una base falsos. |
| `test_cuentas_stripe.py` | Cuentas de vendedoras: sin cuenta, pendiente y verificada, el aviso `account.updated`, que a Stripe solo se mande lo mínimo y los permisos. Usa un Stripe falso. |
| `test_filtros_retos.py`, `test_seguridad.py`, `test_tarifa.py` | Filtros de seguridad de los retos, PIN/tokens/cifrado y tarifa del marketplace. |

**En GitHub**, el flujo [`.github/workflows/pruebas.yml`](.github/workflows/pruebas.yml) corre `pytest` solo en cada
pull request y en cada cambio a `main`. Si falla, el PR muestra una ✗ roja con el detalle. Para que no se pueda fusionar
con pruebas en rojo: *Settings → Branches → regla de `main` → Require status checks to pass → «Pruebas del servidor»*
(el nombre aparece en la lista después de la primera corrida).

**Si agregas una prueba nueva** que toque la base de datos, usa `BDFalsa` de `tests/bd_falsa.py` (imita las
transacciones: lo que no se confirma con `commit()` se deshace). Si el endpoint hace una consulta que la base falsa
no conoce, la prueba falla con «consulta no prevista» y el texto de esa consulta: agrégale un manejador en `Cursor._simular`.

## Variables del archivo `.env`

### Base de datos (obligatorias)

En Neon: **Connect** → copia los datos de conexión.

| Variable | Qué es |
|---|---|
| `DB_HOST` | Servidor de la base de datos (algo como `ep-xxxx.neon.tech`). |
| `DB_PORT` | Puerto. Normalmente `5432`. |
| `DB_USER` | Usuario de la base de datos. |
| `DB_PASSWORD` | Contraseña de ese usuario. |
| `DB_NAME` | Nombre de la base de datos. |

La conexión siempre va cifrada (TLS), que es lo que exige Neon.

### Secretos de la aplicación (obligatorios)

Cada uno se genera con el comando indicado y se pega en el `.env`. **Genera valores distintos para
cada entorno**.

| Variable | Para qué sirve | Cómo generarla |
|---|---|---|
| `CLAVE_AES` | Llave que cifra los textos privados de bienestar y los puntos de entrega (AES-256). Debe ser de 32 bytes en base64. **Si la pierdes o la cambias, no se podrán leer los textos ya guardados.** | `python -c "import secrets,base64;print(base64.b64encode(secrets.token_bytes(32)).decode())"` |
| `JWT_SECRET` | Llave con la que se firman los tokens de sesión. Si alguien la conoce, puede fabricar sesiones. | `python -c "import secrets;print(secrets.token_urlsafe(48))"` |
| `PIN_PEPPER` | Valor secreto extra que se mezcla con cada PIN (y con cada contraseña del equipo) antes de guardarlo. **Si la cambias, ninguna usuaria podrá iniciar sesión con su PIN ni nadie del equipo con su contraseña.** | `python -c "import secrets;print(secrets.token_urlsafe(32))"` |

### Opcionales

| Variable | Valor por defecto | Qué hace |
|---|---|---|
| `JWT_HORAS` | `24` | Cuántas horas dura una sesión antes de pedir el PIN de nuevo. |
| `REGISTRO_MINUTOS` | `120` | Cuántos minutos tiene una usuaria para terminar su registro una vez iniciado. |
| `REPOSO_DIAS` | `7` | Días sin usar la app para que Lilu pase a `reposo` (el campo reposo de `GET /progreso/yo`).
| `AVISO_VERSION` | `3` | Versión vigente del aviso de privacidad y términos. Al cambiarla, a todas las usuarias se les pide aceptar de nuevo en su siguiente login. **Debe ser igual a `VERSION_AVISO` de la app** (ver [Cierre de pagos](#cierre-de-pagos-issue-1314a)). Si en Render ya existe esta variable, ese valor manda sobre el del código. |
| `BREVO_API_KEY` | vacío | Llave de la API de Brevo para enviar correos. Sin ella no se envía ningún correo (la app sigue funcionando). |
| `CORREO_REMITENTE` | vacío | Correo desde el que se envía, verificado en Brevo. Sin él no se envían correos. |
| `CORREO_NOMBRE_REMITENTE` | `Crisálida` | Nombre que ven las usuarias como remitente. |
| `CORREO_CODIGO_MINUTOS` | `15` | Minutos que dura el código de verificación que se manda al correo de la usuaria. |
| `GEMINI_API_KEY` | vacío | Llave de Google AI Studio para el radar de talentos. Sin ella el radar usa un banco de preguntas de respaldo. |
| `GEMINI_MODEL` | `gemini-flash-latest` | Nombre exacto del modelo de Gemini (uno Flash o Flash-Lite marcado como gratuito en AI Studio). |
| `AUTOAPROBAR_PUBLICACIONES` | `false` | Con `true`, las publicaciones nuevas se aprueban solas (útil para demostraciones). Con `false` quedan "en revisión". |
| `ADMIN_API_KEY` | vacío | Llave del equipo (mínimo 32 caracteres) para `curl` y tareas programadas en las rutas `/admin/...` (el panel web usa mejor [el inicio de sesión del equipo](#inicio-de-sesión-del-equipo-issue-141a)) y para `POST /pagos/liberar` (el pago a las vendedoras, que solo acepta la llave). Sin ella, o si es más corta, la llave queda apagada (503) pero el token del panel sigue funcionando. Va solo en Render, en los secretos de GitHub (para la tarea programada) y en el gestor de contraseñas. |
| `PANEL_ORIGENES` | vacío | Direcciones (orígenes, sin ruta) desde las que el panel de administración puede llamar al servidor, separadas por comas; por ejemplo `https://kyevegz.github.io,http://127.0.0.1:5500`. Ver [Permitir al panel llamar al servidor](#permitir-al-panel-llamar-al-servidor-panel_origenes-issue-142a). |
| `MODO_DEMO` | `false` | Con `true` se activan los atajos `/demo/...` para simular ventas y validación de retos. **Apágalo en producción.** |
| `PAGOS_MODO` | `prueba` | Modo de los pagos con Stripe. Por ahora solo existe `prueba`; con cualquier otro valor los pagos quedan apagados. |
| `STRIPE_SECRET_KEY` | vacío | Clave **secreta** de prueba de Stripe (empieza con `sk_test_`). Va solo en `.env` y en Render. Con otra clave los pagos no arrancan. |
| `STRIPE_PUBLISHABLE_KEY` | vacío | Clave **publicable** de prueba (empieza con `pk_test_`). El servidor se la entrega a la app en `GET /pagos/config`. |
| `STRIPE_WEBHOOK_SECRET` | vacío | Secreto de firma de los webhooks de Stripe (empieza con `whsec_`). |
| `STRIPE_WEBHOOK_SECRET_CONNECT` | vacío | Opcional. Secreto (`whsec_...`) del webhook de **cuentas conectadas** (las vendedoras), que en Stripe es distinto al del webhook normal. Si existe, el servidor acepta avisos firmados con cualquiera de los dos. |
| `COMISION_PORCENTAJE` | `8` | Comisión de Crisálida sobre el precio, en %. Número de 0 a 100 con hasta 2 decimales; si no es válido los pagos quedan apagados. Cada pago guarda el porcentaje con el que se calculó. |
| `PAGOS_URL_BASE` | vacío | URL pública del servidor, con `https://` (p. ej. `https://crisalidabackend.onrender.com`). Stripe regresa a la vendedora a `<URL>/pagos/cuenta/regreso` al terminar su registro. Sin ella no se pueden crear enlaces de registro (503). |

### Pagos con Stripe (solo modo de prueba)

Las reglas de pagos están en el repositorio de la app: [reglas-de-pagos.md](https://github.com/kyevegz/crisalida/blob/master/docs/reglas-de-pagos.md). El servidor cobra con tarjeta (y Google Pay), OXXO y transferencia en modo de prueba; el dinero queda en la cuenta de Crisálida y, cuando corresponde, una tarea lo transfiere a la vendedora (13.9, abajo).

- Las claves se sacan de [dashboard.stripe.com/test/apikeys](https://dashboard.stripe.com/test/apikeys) con el interruptor de **modo de prueba** activo.
- Si falta una variable o una clave no es de prueba, los pagos quedan **apagados**: `GET /pagos/config` responde 503 y el resto del servidor sigue funcionando. El motivo (sin mostrar la clave) queda en el log al arrancar.
- Las claves nunca se escriben en los logs ni en las respuestas.

#### Total de una compra y métodos de pago (`GET /pagos/desglose/{publicacion_id}`)

La app **no calcula** lo que paga la compradora: se lo pide al servidor, que usa una sola función (`calculo_pagos.desglose`). La respuesta trae todo en **centavos**:

```json
{"publicacion_id": "...", "moneda": "MXN", "precio_centavos": 25000, "comision_centavos": 2000,
 "comision_porcentaje": 8.0, "total_centavos": 27000, "metodos": ["tarjeta", "oxxo", "transferencia"]}
```

- `total = precio + comisión`: la vendedora recibe el precio completo y la compradora paga la comisión encima (8 % por defecto, ajustable con `COMISION_PORCENTAJE`).
- **Redondeo:** la comisión se redondea al centavo más cercano y, si queda justo a la mitad, se sube (ejemplo al 8 %: $19.99 → $1.60).
- **Métodos según el total:** tarjeta y transferencia desde $10.00; OXXO de $10.00 a $10,000.00 (ambos incluidos). Con un total menor a $10.00 la lista `metodos` va vacía.
- Solo funciona para publicaciones que se ven en el catálogo (404 si no existe o está bloqueada) y con los pagos configurados (503 si no).

#### Webhook de Stripe (`POST /pagos/webhook`)

Stripe avisa por aquí cuando un pago se confirma, falla o vence; ese aviso es la fuente de verdad, no la pantalla de la app. La ruta no usa sesión de usuaria: la **firma** del aviso (encabezado `Stripe-Signature`, con `STRIPE_WEBHOOK_SECRET`) es la autenticación.

| Respuesta | Cuándo |
|---|---|
| `200` | Aviso recibido (también si ya se había procesado, o si es de un tipo que todavía no se usa). |
| `400` | La firma es inválida o tiene más de 5 minutos, o el evento no es válido. |
| `500` | Falló al procesarlo: no queda nada guardado y Stripe lo reintenta solo. |
| `503` | Los pagos están apagados (falta configuración). |

- Cada evento trae un id único; se guarda en la tabla `eventos_stripe` (migración `021`) para no procesar el mismo aviso dos veces. **No se guarda el contenido** del evento, solo su id, su tipo y cuándo llegó.
- Los eventos de modo real se ignoran mientras los pagos estén en modo de prueba.
- Cada tipo de evento (`payment_intent.succeeded`, `payment_intent.payment_failed`, `payment_intent.canceled`, `payment_intent.requires_action`, `charge.refunded`, `charge.dispute.created` y `account.updated`) se conecta a su manejador en el diccionario `MANEJADORES` de `webhook_stripe.py`. Funcionan `account.updated` (13.5a) y los tres `payment_intent.succeeded`, `.payment_failed` y `.canceled` (13.7a, y desde 13.13a también confirman o fallan el cobro de un reto); `payment_intent.requires_action`, `charge.refunded` y `charge.dispute.created` solo dejan constancia en el log (los reembolsos los hace el servidor al aprobarlos, no el aviso).
- **Para probarlo en tu computadora:** instala la [CLI de Stripe](https://docs.stripe.com/stripe-cli), inicia sesión con `stripe login` y corre `stripe listen --forward-to localhost:8000/pagos/webhook`. Imprime un secreto `whsec_...`: ponlo en tu `.env` como `STRIPE_WEBHOOK_SECRET`. Con `stripe trigger payment_intent.succeeded` mandas un aviso de prueba.
- **En Render:** en el panel de Stripe (modo de prueba) → *Developers → Webhooks* se agrega un endpoint con `https://<tu-servicio>.onrender.com/pagos/webhook` y los siete eventos de arriba (incluido `payment_intent.canceled`) y, para las vendedoras, el mismo endpoint también escuchando *eventos de cuentas conectadas*; su *Signing secret* va en Render como `STRIPE_WEBHOOK_SECRET`.
- Si una clave secreta se pegó en un chat, un correo o un commit, hay que cambiarla en Stripe (*Roll key*) y actualizarla en Render.

## Administración (solo el equipo)

Las rutas `/admin/...` sirven para revisar lo que publican las usuarias. Se entra de dos formas: con el **token de una integrante del equipo** (`Authorization: Bearer ...`, lo que usa el panel web; ver [Inicio de sesión del equipo](#inicio-de-sesión-del-equipo-issue-141a)) o con el encabezado `x-admin-key` y el valor de `ADMIN_API_KEY` (lo que usan `curl` y las tareas programadas). Sin ninguna de las dos responden 401 y, si se usa la llave y la variable no está configurada, 503. Solo se puede revisar lo que está "en revisión" (si ya fue revisado, 409; si no existe, 404). Quien publicó recibe el resultado por correo (si lo tiene verificado) y lo ve en la app.

| Ruta | Qué hace |
|---|---|
| `GET /admin/retos/pendientes` | Retos en revisión, con sus reportes. |
| `POST /admin/retos/{id}/aprobar` | El reto pasa a `abierto` y aparece en el tablero. |
| `POST /admin/retos/{id}/rechazar` | El reto pasa a `rechazado`. Cuerpo: `{"motivo": "..."}` (de 5 a 300 caracteres). |
| `GET /admin/publicaciones/pendientes` | Productos y servicios en revisión: título, tipo, categoría, precio, fecha, seudónimo de la vendedora, descripción, zona pública y fotos. Nunca la dirección privada ni datos reales de la vendedora. Admite `limite` y `desde`. |
| `GET /admin/retos/{id}/imagen` | La foto de referencia de **cualquier** reto, sin importar su estado (en revisión, abierto, rechazado...). Devuelve la imagen con su tipo (`image/png`, `image/jpeg`...), sin caché compartido. `404 No encontramos ese reto` si no existe y `404 Este reto no tiene foto` si no tiene. |
| `GET /admin/resumen` | Cuántas cosas esperan en cada sección: `{"retos": n, "publicaciones": n, "reembolsos": n, "reportes": n}` (ver abajo). |
| `POST /admin/publicaciones/{id}/aprobar` | La publicación pasa a `activo` y aparece en el marketplace. |
| `POST /admin/publicaciones/{id}/rechazar` | La publicación pasa a `rechazado` y se guarda el motivo. Cuerpo: `{"motivo": "..."}` (de 5 a 300 caracteres). La vendedora lo ve en `GET /publicaciones/mias` (campo `motivo_rechazo`). Si la edita, vuelve a revisión. |

**Fotos de los retos (14.3a).** `GET /admin/retos/pendientes` ahora trae en cada reto `imagen_ruta`: la ruta de administración de su foto (`/admin/retos/{id}/imagen`) o `null` si no tiene. Como la foto pide el token en un encabezado, el panel la descarga con `fetch` y la muestra desde un archivo temporal del navegador (no con un `<img src>` directo). Las fotos de **publicaciones** ya llegan en `imagenes` de `GET /admin/publicaciones/pendientes` y se sirven en `/imagenes/{id}`; **esa ruta no sirve las fotos de cuentas que pasaron a compradora** (su portafolio está oculto) y responde `404 Imagen no encontrada`: el panel debe explicar que la foto no está disponible por eso y no que se perdió.

**Resumen (14.3a).** `GET /admin/resumen` solo trae números, sin ningún dato de las usuarias (ni seudónimos), y los cuatro salen de la misma consulta:

| Campo | Qué cuenta |
|---|---|
| `retos` | Retos en revisión (nuevos o ocultos por reportes), los mismos de `GET /admin/retos/pendientes`. |
| `publicaciones` | Publicaciones en revisión, las mismas de `GET /admin/publicaciones/pendientes`. |
| `reembolsos` | Solicitudes abiertas: `solicitado` (esperan decisión) y `aprobado` (falta terminar con Stripe), las mismas de `GET /admin/reembolsos` sin parámetros. |
| `reportes` | Reportes **sin atender**: los que siguen en estado `nuevo`. Los que alguien marque `en_revision`, `resuelto` o `descartado` dejan de contar. |

Un reto reportado cuenta en `retos` (porque está en revisión) y su reporte cuenta en `reportes`: son dos pendientes distintos.

**Reportes (14.4a).** Los reportes los crea la app y llegan por correo (`reportes.py`, sin cambios); desde aquí el equipo los ve y los cierra. Solo muestran **seudónimos**: nunca correo, nombre real, ubicación ni punto de entrega.

| Ruta | Qué hace |
|---|---|
| `GET /admin/reportes` | Lista. Por omisión los **abiertos** (`nuevo` y `en_revision`), con los de prioridad `alta` primero y luego los más viejos. `?estado=` acepta `abiertos`, `nuevo`, `en_revision`, `resuelto`, `descartado` o `todos`; `&limite=` (1 a 200, por omisión 50) y `&desde=` paginan. Los `resuelto` y `descartado` salen con lo último que se cerró arriba. Responde `{"reportes": [...], "total", "limite", "desde"}`. |
| `GET /admin/reportes/{id}` | El reporte completo: motivo, `detalle`, prioridad, estado, `bloqueo_solicitado`, `nota_equipo`, seudónimos de quien reportó y de quien fue reportada, cuántos `otros_reportes_de_lo_mismo` hay, y `reportado` (abajo). |
| `POST /admin/reportes/{id}/en-revision` | «Alguien lo está viendo». Se puede repetir para ir actualizando la nota. |
| `POST /admin/reportes/{id}/resolver` | Se atendió. Guarda `cerrado_en`. |
| `POST /admin/reportes/{id}/descartar` | No procede. Guarda `cerrado_en`. |

Las tres acciones aceptan un cuerpo opcional `{"nota": "..."}` (hasta 500 caracteres; sin nota se conserva la que ya había) y responden `{"id", "estado", "nota_equipo", "cerrado_en"}`. Solo cambian un reporte **abierto**: uno ya resuelto o descartado responde `409`, y si dos personas lo cierran a la vez, una gana y la otra recibe `409`. Un id inexistente es `404`. Cerrar un reporte **no** cambia lo reportado ni suspende ni bloquea cuentas (eso queda para una fase posterior).

`reportado` muestra lo reportado **como está ahora**, no como estaba al reportarlo (el título de entonces sigue en `objetivo_titulo`, por si lo cambiaron):

| `tipo` | Qué trae |
|---|---|
| `publicacion` | `existe`, `id`, `clase` (producto o servicio), `titulo`, `descripcion`, `precio`, `estado` (`en_revision`, `activo`, `pausado` o `rechazado`), `imagenes` y `fotos_disponibles`. |
| `reto` | `existe`, `id`, `titulo`, `descripcion`, `compensacion`, `estado` (`en_revision`, `abierto`, `rechazado`...), `imagenes` y `fotos_disponibles`. |
| `usuaria` | `existe` (la cuenta), `seudonimo` y `publicacion_de_referencia`: la publicación suya con la que la app la identificó, con el mismo contenido que arriba. |

Si lo reportado ya se eliminó, trae `"existe": false` y un `mensaje` que lo explica; el panel debe mostrar ese mensaje y no un error.

**Fotos del reporte.** `imagenes` es una lista de rutas: las de **publicaciones** son `/imagenes/{id}` (públicas, se cargan directo con `<img>`) y la de un **reto** es `/admin/retos/{id}/imagen` (pide el token: el panel la descarga con `fetch`). Si `fotos_disponibles` es `false`, la dueña pasó a compradora y esas fotos **no se sirven** aunque la lista traiga rutas: el panel debe decir «la foto no está disponible porque su dueña ya no vende», no que se perdió.

Antes de usarlo, corre `sql/migraciones/027_reportes_del_equipo.sql` en Neon (agrega `nota_equipo` y `cerrado_en`; se puede repetir sin problema).

Ejemplo:

```bash
curl -H "x-admin-key: TU_LLAVE" https://crisalidabackend.onrender.com/admin/publicaciones/pendientes
curl -H "x-admin-key: TU_LLAVE" https://crisalidabackend.onrender.com/admin/resumen
curl -H "x-admin-key: TU_LLAVE" --output foto.png https://crisalidabackend.onrender.com/admin/retos/ID/imagen
curl -X POST -H "x-admin-key: TU_LLAVE" -H "Content-Type: application/json" \
     -d '{"motivo": "Las fotos no se ven bien"}' \
     https://crisalidabackend.onrender.com/admin/publicaciones/ID/rechazar
```

#### Inicio de sesión del equipo (issue 14.1a)

La llave `ADMIN_API_KEY` es una sola para todo el equipo y no se puede guardar en una página web (cualquiera que abra la página la podría leer). Por eso el panel de administración usa cuentas personales: cada integrante entra con su **correo y su contraseña** y recibe un token que caduca solo. No hay registro público; las cuentas las crea alguien del equipo con un script.

**Variables.** No hay variables nuevas. Se reutilizan las que ya existen:

| Variable | Qué hace aquí |
|---|---|
| `JWT_SECRET` | Firma el token del equipo (igual que el de las usuarias; el token del equipo lleva `modo: "equipo"` y ninguna ruta de la app lo acepta, ni las de `/admin` aceptan los tokens de la app). |
| `PIN_PEPPER` | Se mezcla con cada contraseña antes de guardarla como hash bcrypt. **Si la cambias, ninguna contraseña del equipo servirá**: habría que volver a ponerlas con `--cambiar-contrasena`. |
| `ADMIN_API_KEY` | Sigue sirviendo para `curl` y para `POST /pagos/liberar` (el pago a las vendedoras), que **solo** acepta la llave y no los tokens del panel. |

Los demás valores van fijos en el código: el token dura **8 horas**, el bloqueo ocurre tras **5 intentos fallidos seguidos** y dura **15 minutos**, y la contraseña debe tener de **12 a 128 caracteres**.

**Puesta en marcha (una vez).**

1. Corre `sql/migraciones/026_equipo_del_panel.sql` en Neon (SQL Editor). Se puede repetir sin problema. Crea las tablas `equipo` y `equipo_intentos`. **Córrela antes de desplegar**.
2. En tu computadora, con el `.env` que apunta a Neon y el entorno virtual activo, crea a cada integrante:

   ```
   python crear_integrante.py
   ```

   Pide el correo, el nombre (el que se verá en el panel) y la contraseña dos veces. La contraseña no se ve al escribirla y no se guarda en ningún archivo ni en el historial.

Otras acciones del mismo script:

| Comando | Qué hace |
|---|---|
| `python crear_integrante.py --cambiar-contrasena correo@ejemplo.com` | Pone otra contraseña, **cierra sus sesiones abiertas** y le quita el bloqueo si lo tenía. |
| `python crear_integrante.py --desactivar correo@ejemplo.com` | Ya no puede entrar; su sesión abierta deja de servir **al instante** (no espera a que caduque el token). |
| `python crear_integrante.py --activar correo@ejemplo.com` | Vuelve a dejarla entrar. |

**La ruta.**

| Ruta | Qué hace |
|---|---|
| `POST /admin/sesion` | Cuerpo: `{"correo": "...", "contrasena": "..."}`. Responde `{"token", "tipo": "bearer", "expira_en": 28800, "nombre", "correo"}`. No pide llave ni token. |

```bash
curl -X POST https://crisalidabackend.onrender.com/admin/sesion \
     -H "Content-Type: application/json" \
     -d '{"correo": "majo@ejemplo.com", "contrasena": "..."}'
# luego, con el token recibido:
curl -H "Authorization: Bearer EL_TOKEN" https://crisalidabackend.onrender.com/admin/retos/pendientes
```

| Situación | Respuesta |
|---|---|
| Correo inexistente, contraseña incorrecta o persona desactivada | `401 Correo o contraseña incorrectos` (**la misma** en los tres casos, para no revelar qué correos son del equipo). |
| 5.º intento fallido seguido de un correo | Ese correo queda bloqueado 15 minutos: todos sus intentos, **incluso con la contraseña correcta**, responden `429` con `Retry-After` (segundos que faltan). El bloqueo se cuenta por correo, exista o no. |
| Inicio correcto, o un día sin intentos | La cuenta de fallos vuelve a cero. |
| Token vencido, falso, de la app, o de alguien desactivado o que cambió su contraseña | `401` en las rutas `/admin`. |

Nota: como el bloqueo es por correo, alguien que conozca el correo de una integrante podría bloquearla 15 minutos a propósito; a cambio, nadie puede adivinar su contraseña a fuerza de intentos.

#### Permitir al panel llamar al servidor: `PANEL_ORIGENES` (issue 14.2a)

El panel es una página que vive en otra dirección (por ejemplo `https://kyevegz.github.io/crisalidaPanel/`). Los navegadores bloquean que una página lea respuestas de otro dominio, salvo que el servidor diga que ese «origen» está permitido (CORS). **La app de Android no necesita nada de esto.**

| Variable | Valor por defecto | Qué hace |
|---|---|---|
| `PANEL_ORIGENES` | vacío | Orígenes permitidos, separados por comas. Vacía: nadie, como siempre. |

Un origen es **solo** `esquema://dominio[:puerto]`, **sin ruta y sin diagonal final**. El de GitHub Pages es `https://kyevegz.github.io` aunque el sitio esté en `https://kyevegz.github.io/crisalidaPanel/`. Para probar el panel en tu computadora con Live Server agrega también `http://127.0.0.1:5500`:

```
PANEL_ORIGENES=https://kyevegz.github.io,http://127.0.0.1:5500
```

Reglas: nunca `*`; `http://` solo para `localhost` o `127.0.0.1` (lo demás debe ser `https://`); lo que esté mal escrito (por ejemplo con ruta) **se ignora y queda un aviso en el registro** del servidor, sin tumbarlo. Solo se permiten `GET`, `POST` y `OPTIONS`, los encabezados `Authorization` y `Content-Type`, y **no** cookies ni credenciales de navegador: el panel manda su token en `Authorization`, nunca la llave `X-Admin-Key`. El panel puede leer `Retry-After` (cuánto falta cuando el inicio de sesión responde 429).

**Dónde se configura:** en Render → tu servicio → *Environment* → *Add Environment Variable* → `PANEL_ORIGENES` (y en tu `.env` si lo corres en tu computadora). Render reinicia el servicio al guardar.

#### Cuentas de vendedoras (Stripe Connect)

Para recibir dinero, cada vendedora se verifica con Stripe. **Crisálida no ve ni guarda sus datos de identidad ni bancarios**: Stripe los pide en su propia página y aquí solo se guarda el id de su cuenta y el estado (tabla `cuentas_stripe`).

| Estado | Significa |
|---|---|
| `sin_verificar` | Tiene cuenta pero no ha terminado de dar sus datos. |
| `pendiente` | Ya los dio y Stripe los revisa (o pide algo más). |
| `verificada` | Stripe habilitó las transferencias: ya se le puede mandar dinero. |

| Ruta | Quién | Qué hace |
|---|---|---|
| `GET /pagos/cuenta` | Vendedora | Su estado. Si no está verificada, lo consulta a Stripe en el momento. |
| `POST /pagos/cuenta/enlace` | Vendedora | Crea su cuenta si no la tiene y devuelve un enlace **nuevo** al registro de Stripe (sirve una vez y caduca). Con la cuenta verificada devuelve `enlace: null`; sin correo verificado, 409. |
| `GET /pagos/cuenta/regreso`, `/pagos/cuenta/expirado` | Pública | Páginas a las que Stripe regresa a la vendedora. No llevan datos. |

- El estado se mantiene con el aviso `account.updated` del webhook. Un aviso más viejo que el último aplicado no lo pisa.
- Una vendedora **sin cuenta verificada sí puede publicar**; lo que no se puede es transferirle dinero. El issue 13.9 debe usar `cuentas_stripe.cuenta_verificada(cur, usuaria_id)`: devuelve el id de Stripe si está verificada y `None` si no.
- La cuenta se crea con la API v2 de Stripe (`/v2/core/accounts`; Stripe ya no deja crear cuentas conectadas nuevas con la v1). Stripe exige un correo de contacto: se usa el **correo verificado** de la vendedora. Si no lo tiene, `POST /pagos/cuenta/enlace` responde 409 y la app le pide agregarlo en Configuración. A Stripe solo se le manda ese correo, el país, la referencia interna y la capacidad de recibir transferencias.
- Necesita la variable `PAGOS_URL_BASE` (ver arriba). Para recibir `account.updated` de cuentas conectadas, el endpoint del webhook en Stripe debe escuchar también **eventos de cuentas conectadas** (ver `STRIPE_WEBHOOK_SECRET_CONNECT`).
- Para probar: con `stripe listen` corriendo, una vendedora de prueba pide su enlace, abre la página de Stripe y usa los datos de prueba que Stripe indica ahí (nunca datos reales).

#### Compra con tarjeta, OXXO o transferencia (`POST /pagos/compras`)

La compradora paga con tarjeta o Google Pay (13.7a), o con OXXO o transferencia (13.8a). Los datos de la tarjeta van de la app directo a Stripe: **este servidor nunca los ve**.

| Ruta | Quién | Qué hace |
|---|---|---|
| `POST /pagos/compras` | Compradora | Crea el pedido, el pago y el cobro de Stripe con el total de `GET /pagos/desglose` y devuelve el `client_secret` para mostrar la hoja de pago. Cuerpo: `{"publicacion_id": "...", "metodo": "tarjeta" \| "oxxo" \| "transferencia"}`; para OXXO también `nombre` y `correo`. Tarjeta devuelve el `client_secret`; OXXO y transferencia devuelven `instrucciones` (la ficha) y no hay `client_secret`. |
| `GET /pagos/compras/{pedido_id}` | Compradora | En qué va su compra (`estado`, `pago_estado`, `metodo`, `pagado`). La app lo consulta tras cerrar la hoja de pago: el resultado se muestra cuando el servidor confirma el pago, no cuando la hoja se cierra. En OXXO y transferencia, mientras espera el pago, trae también `instrucciones` y `vence_en`. |
| `POST /pagos/compras/{pedido_id}/cancelar` | Compradora | Cancela el cobro y el pedido si siguen pendientes (la app lo llama al cerrar la hoja de pago sin pagar). Solo tarjeta: una ficha de OXXO o de transferencia no se cancela (`409`), vence sola. |

- **`Idempotency-Key` es obligatorio** (un UUID por intento de compra). Reintentar con la misma clave devuelve el mismo pedido y **no cobra dos veces**; sin ella responde 422.
- Respuestas: `403` compra de su propia publicación, `404` la publicación no existe o no se ve, `422` el total no entra en las reglas del método ($10.00 mínimo; OXXO solo hasta $10,000.00) o faltan el nombre y el correo de OXXO, `502` Stripe no respondió, `503` pagos apagados.
- **El pedido solo pasa a pagado cuando llega el webhook** `payment_intent.succeeded` (y su monto coincide con el calculado). Un pago rechazado (`payment_intent.payment_failed`) deja pedido y pago en `fallido`; un cobro cancelado (`payment_intent.canceled`) los deja en `cancelado` y `vencido`.

**OXXO y transferencia (13.8a)** — se pagan después, así que el servidor maneja la espera:

- **Al elegirlos** el pedido y el pago quedan `pendiente`, y la respuesta trae `instrucciones`. OXXO: `{"tipo": "oxxo", "referencia": "...", "url": "<página de Stripe con el código de barras>", "vence_en": "..."}`. Transferencia: `{"tipo": "transferencia", "clabe": "...", "banco": "...", "referencia": "...", "url": "..."}`. La ficha no se guarda en la base: se pide a Stripe cuando hace falta (en un reintento o al consultar el pedido).
- **Vencimiento.** La ficha de OXXO vence a los **5 días** (el valor por defecto de Stripe; `DIAS_FICHA_OXXO` en `compras.py`, de 1 a 7). La transferencia, a los 3 (`DIAS_TRANSFERENCIA`, plazo de Crisálida). Al vencer, Stripe avisa (`payment_intent.payment_failed` en OXXO, `payment_intent.canceled`) y pago y pedido pasan a `vencido`. Si el aviso no llega, al consultar el pedido pasados 3 días de gracia (`DIAS_DE_GRACIA`) se cancela el cobro en Stripe y se marca `vencido`; la gracia es larga porque quien paga el último día en la tienda puede tardar días hábiles en confirmarse. Un pago que llega después de vencer se respeta.
- **Confirmación.** Igual que la tarjeta: solo el webhook `payment_intent.succeeded` marca el pedido como pagado. OXXO, al siguiente día hábil de pagar en la tienda; transferencia, hasta 1 día hábil.
- **Montos** (reglas de 13.6, sobre el total): OXXO de $10.00 a $10,000.00 ambos incluidos; transferencia desde $10.00.
- **Datos personales.** OXXO necesita nombre y correo; llegan en la petición, se mandan a Stripe y **no se guardan en la base, no se devuelven y no se escriben en el log**. La transferencia no pide ninguno: se crea un cliente de Stripe vacío (solo con el id del pedido) para tener su CLABE.
- **Dinero (para 13.9 y 13.10).** El dinero de OXXO tarda hasta 4 días hábiles en estar disponible y el de transferencia hasta 3: la transferencia a la vendedora debe usar `source_transaction` con el cargo (`pagos.stripe_charge_id`, que ya se guarda). OXXO **no se puede reembolsar ni disputar** en Stripe, y la transferencia bancaria no se revierte: los pagos de OXXO no admiten solicitud de reembolso (13.10a); la transferencia bancaria sí, y Stripe la devuelve por un proceso aparte.
- **Para activarlos** en Stripe (modo de prueba): *Configuración → Métodos de pago* → activar **OXXO** y **Transferencias bancarias (México)**. Para probarlos, con `stripe listen` o el webhook de Render: en OXXO, Stripe simula el pago de la ficha en modo de prueba (el apartado «Probar tu integración» de su documentación de OXXO indica cómo; el aviso `payment_intent.succeeded` llega a los pocos minutos); en transferencia, en el panel de Stripe abre el cliente de ese pedido → *Métodos de pago* → *Agregar* → *Fondear saldo en efectivo (solo pruebas)* con el monto exacto del pedido.
- Una publicación **no se bloquea** por un pago que falla o no se completa: comprar no aparta nada, y los pagos que nadie completa en 2 horas se cancelan solos la siguiente vez que alguien compra. Si después llega un pago exitoso de uno cancelado, se respeta (la compradora sí pagó).
- Estados: pedido `pendiente → entregado` (pago confirmado) o `fallido` / `cancelado`; pago `pendiente → pagado` o `fallido` / `vencido`. El paso a `completado`/`liberado` (transferir a la vendedora) lo hace la tarea de 13.9.
- A Stripe se le manda solo el monto, la moneda (MXN), la referencia del pedido y el pago, y un `transfer_group`. Los métodos permitidos se piden con `allowed_payment_method_types` (Stripe ya no acepta `payment_method_types`); el `client_secret` no se guarda en la base.
- **Para probarlo:** con una compradora y una publicación visible, llama al endpoint y confirma el pago en la app con una tarjeta de prueba de Stripe (p. ej. `4242 4242 4242 4242`; para un rechazo, `4000 0000 0000 0002`). Con `stripe listen` corriendo, o con el webhook de Render configurado, el pedido pasa a `entregado`.

#### Pago a la vendedora (`POST /pagos/liberar`, issue 13.9)

Cuando la compradora paga, el dinero queda en la cuenta de Crisálida. Una **tarea programada** lo transfiere a la cuenta de Stripe de la vendedora (13.5a) **solo el precio**, sin la comisión de Crisálida. Las reglas: [reglas-de-pagos.md](https://github.com/kyevegz/crisalida/blob/master/docs/reglas-de-pagos.md). El código está en `liberacion.py`.

| Cuándo se transfiere un pago (todo a la vez) | Cómo se revisa |
|---|---|
| Pasó `retenido_hasta` | Se guarda al confirmarse el pago (`payment_intent.succeeded`): **vendedora nueva** (menos de 3 ventas completadas sin reclamos) = confirmación + **2 días**; **con historial** = la misma confirmación, o sea que no espera. |
| No hay reembolso en curso | `pagos.reembolso_en_curso` es falso. Lo enciende el proceso de reembolsos (13.10). |
| El dinero ya está disponible en el saldo | Se le pregunta a Stripe (`available_on` del cargo): tarjeta ≈ 2 días, transferencia ≈ 3, OXXO hasta 4 días hábiles. Un cargo reembolsado o en disputa no se transfiere. |
| La vendedora tiene su cuenta verificada | Si no, el pago **espera** y se le avisa **una vez** por correo (si tiene correo verificado). Cuando se verifique, la siguiente corrida lo paga. |

- **Quién la corre.** No hay un servidor de tareas, así que `.github/workflows/liberar-pagos.yml` llama cada hora a `POST /pagos/liberar` con la llave del equipo (`X-Admin-Key`, igual que `/admin`). También se puede correr a mano con el botón *Run workflow* de GitHub Actions o con `curl -X POST -H "X-Admin-Key: …" https://<servidor>/pagos/liberar`. Responde solo cuentas: `{"revisados", "liberados", "en_espera_de_cuenta", "aun_no_disponibles", "con_error"}`. **Una corrida se puede repetir sin riesgo.**
- **Nunca se paga dos veces.** Cada pago se procesa en su propia transacción con la fila bloqueada (`FOR UPDATE SKIP LOCKED`); solo se toman pagos `pagado` sin `stripe_transfer_id`; al transferir, el pago pasa a `liberado` y el pedido a `completado` en la misma transacción; la transferencia lleva la clave de idempotencia `liberar-<pago>` y, como Stripe olvida las claves a las 24 h, antes de crear una se buscan las transferencias del `transfer_group` del pedido y, si ya hay una a esa cuenta por ese monto, **se adopta** en vez de crear otra.
- **Qué pasa al transferir.** El pedido pasa a `completado`: cuenta como venta de la vendedora y le da sus flores (trigger de la migración 003).
- **Si algo falla** (Stripe no responde, etc.) el pago sigue `pagado` y se reintenta en la siguiente corrida; un pago con problema no detiene a los demás. En el log solo queda el id del pago y el tipo de error, nunca claves ni cuentas. Cada corrida revisa hasta 25 pagos (`LIMITE_POR_CORRIDA`), empezando por los que llevan más tiempo sin revisarse, así que unos pocos atorados no frenan al resto.
- **Los pedidos de retos sí se pagan aquí (13.13a):** un reto con recompensa se cobra al validar la entrega y su pedido se transfiere a quien hizo el reto con las mismas reglas (retención de 2 días si es nueva, cuenta verificada, reembolso en curso, descuentos).
- **Reembolsos (13.10a, abajo):** mientras hay una solicitud abierta el pago no se transfiere, y si ya se había transferido se revierte. Lo que una vendedora debe por un reembolso (`descuentos_vendedora`) se descuenta del precio de su siguiente pago; si la deuda cubre todo el precio, el pago queda `liberado` sin transferencia.
- **Limitaciones.** El aviso a la vendedora sin cuenta verificada es por correo, así que solo le llega si tiene correo verificado (la app ya le muestra el estado de sus cobros en «Cobros»). GitHub puede tardar unos minutos en correr la tarea y la pausa si el repositorio pasa 60 días sin actividad.
- **Configuración (una vez).** 1) Correr `sql/migraciones/023_liberacion_de_pagos.sql` en Neon. 2) Que `ADMIN_API_KEY` esté en Render. 3) En GitHub → *Settings → Secrets and variables → Actions* crear `CRISALIDA_URL` (p. ej. `https://crisalidabackend.onrender.com`, con `https://` y sin diagonal final) y `ADMIN_API_KEY` (la misma llave de Render). Mientras falten, la tarea avisa en su registro y no hace nada.
- **Para probarlo en modo de prueba.** Con una tarjeta normal (`4242…`) el dinero tarda ~2 días en estar disponible en el saldo de prueba; usa la tarjeta `4000 0000 0000 0077` para que quede disponible al instante. Una vendedora **nueva** espera 2 días: para no esperar, en Neon pon `UPDATE pagos SET retenido_hasta = now() WHERE id = '<el pago>';` y corre la tarea. La vendedora debe tener su cuenta de prueba verificada (13.5).

#### Reembolsos (13.10a)

La compradora pide el reembolso desde su pedido y **una administradora lo aprueba o lo rechaza** (rutas `/admin`, con `x-admin-key` como las demás). Reglas: [reglas-de-pagos.md](https://github.com/kyevegz/crisalida/blob/master/docs/reglas-de-pagos.md). El código está en `reembolsos.py`.

| Ruta | Quién | Qué hace |
|---|---|---|
| `POST /pagos/compras/{pedido_id}/reembolso` | Compradora | Pide el reembolso. Cuerpo: `{"motivo": "arrepentimiento" \| "falta_de_entrega", "detalle": "opcional, hasta 500 letras"}`. Si repite la misma solicitud se le regresa la que ya tiene. |
| `GET /pagos/compras/{pedido_id}/reembolso` | Compradora | Si puede pedir (`puede_solicitar`, `motivo_no`), hasta cuándo (`arrepentimiento_hasta`, `falta_de_entrega_hasta`) y cómo va su solicitud (`solicitud`). Es lo que usa la app (13.10b). |
| `GET /pagos/compras` | Compradora | «Mis compras» (13.10b): sus pedidos ya pagados (no salen los pendientes, vencidos ni cancelados), el más reciente primero (`limite`, 50 por omisión), cada uno con `publicacion`, `vendedora`, montos, `metodo` y lo mismo que el detalle del reembolso (`puede_solicitar`, `motivo_no`, `motivos_vigentes`, plazos y `solicitud`). Va **antes** que la app para que «Mis compras» funcione. |
| `GET /pagos/ventas/reembolsos` | Vendedora | Sus ventas con un reembolso en curso (`solicitado` o `aprobado`) o hecho en los últimos 30 días, con `estado`, `en_curso`, el precio y, si ya se hizo, `causa` y `descuento_centavos`. Nada de la compradora ni de lo que escribió. La app lo muestra como la tarjeta «Reembolsos» del Perfil. |
| `GET /admin/reembolsos` | Equipo | Lista (`?estado=abiertas` por omisión; también `solicitado`, `aprobado`, `rechazado`, `reembolsado`, `todas`; `limite`, `desde`). Trae seudónimos, publicación, montos, método, si ya se transfirió y si todavía se puede aprobar como arrepentimiento. Nunca correos ni datos bancarios. |
| `POST /admin/reembolsos/{id}/aprobar` | Equipo | `{"causa": "arrepentimiento" \| "falla_vendedora"}`. Hace el reembolso. |
| `POST /admin/reembolsos/{id}/rechazar` | Equipo | `{"motivo": "5 a 300 letras"}`. Se le avisa a la compradora y el pago vuelve a poder transferirse. |

| Motivo | Plazo (desde el pago confirmado, inclusive) | Se devuelve a la compradora | La vendedora devuelve |
|---|---|---|---|
| `arrepentimiento` | 2 días | el **precio**; Crisálida conserva la comisión | el precio |
| `falta_de_entrega` | 7 días | el **total** | el precio **+ la tarifa de la pasarela** |

- **La causa la decide el equipo** al aprobar y se guarda en `reembolsos.causa`: una solicitud de «falta de entrega» puede aprobarse como arrepentimiento si llegó dentro de los 2 días; una de arrepentimiento que llegó a tiempo también puede aprobarse como falla de la vendedora. No se puede aprobar como arrepentimiento una solicitud que llegó después de 2 días (409).
- **Fuera de plazo**, la solicitud responde `409` con un mensaje claro (y, si el arrepentimiento venció pero aún está el plazo de 7 días, sugiere pedirlo por falta de entrega). **OXXO** responde `409`: Stripe no reembolsa OXXO. La transferencia bancaria sí se puede pedir; Stripe la devuelve por un proceso aparte que tarda **hasta 5 días hábiles**.
- **Dinero ya transferido:** se **revierte** la transferencia (`reversa-<id>`). Si la vendedora no tiene saldo en Stripe (`balance_insufficient`), lo que no se pudo revertir queda como deuda en `descuentos_vendedora` y se descuenta de sus pagos siguientes (ver 13.9); a la compradora **sí** se le devuelve de todos modos.
- **Dinero sin transferir:** simplemente no se transfiere. Y **desde que se pide**, el pago queda bloqueado (`pagos.reembolso_en_curso`) hasta que se resuelva: aprobado → `reembolsado`; rechazado → vuelve a poder transferirse.
- **La tarifa de la pasarela** de un cobro se lee de Stripe (movimiento de saldo del cargo) al aprobar una falla de la vendedora y se guarda en `pagos.tarifa_pasarela_centavos`. Stripe no devuelve la tarifa original de un pago reembolsado, así que la paga la vendedora como deuda.
- **Seguro de repetir:** primero se guarda la decisión (`aprobado`) y luego se hace lo de Stripe en una sola transacción con llamadas idempotentes (`reversa-<id>`, `reembolso-<id>` y búsqueda de lo ya hecho). Si Stripe falla, responde `502`, el pago sigue bloqueado y basta con volver a aprobar con la **misma causa**.
- **Al terminar:** pago y pedido pasan a `reembolsado` y esa venta deja de contar para el historial de la vendedora (vuelve a ser «nueva» si bajó de 3). Se avisa por correo (si lo tienen verificado) a la compradora y a la vendedora, sin datos de la otra.
- **Pendientes a propósito:** las flores que una venta ya dio (trigger de la 003) no se quitan; un reembolso hecho a mano desde el panel de Stripe no se refleja aquí (`charge.refunded` solo deja constancia en el log); las disputas con el banco (`charge.dispute.created`) siguen sin manejarse.
- **Configuración (una vez):** correr `sql/migraciones/024_reembolsos.sql` en Neon. No hay variables nuevas.
- **Para probarlo:** compra con la tarjeta `4000 0000 0000 0077`, pide el reembolso desde la app (o con `POST /pagos/compras/{pedido_id}/reembolso`), mira la solicitud con `GET /admin/reembolsos` y apruébala con `POST /admin/reembolsos/{id}/aprobar`. En Stripe (modo de prueba) aparece el reembolso y, si ya se había transferido, la reversa de la transferencia. Para probar el plazo, en Neon retrasa el pago: `UPDATE pagos SET pagado_en = now() - interval '3 days' WHERE id = '<pago>';`.

Antes de desplegar hay que correr `sql/migraciones/020_pagos.sql` (crea la tabla `pagos` y extiende `pedidos`), `sql/migraciones/021_eventos_stripe.sql` (tabla `eventos_stripe`) `sql/migraciones/022_cuentas_stripe.sql` (tabla `cuentas_stripe`) `sql/migraciones/023_liberacion_de_pagos.sql` (columnas para el pago a la vendedora) y `sql/migraciones/024_reembolsos.sql` (tablas de reembolsos y de descuentos a vendedoras) en Neon. Todas se pueden repetir sin problema.

## Entrega del trabajo en retos (issue 13.11a)

La vendedora que tomó un reto entrega **un texto y/o un archivo**; quien publicó el reto los ve y los acepta o los rechaza. Código: `entregas_retos.py` (y `entregar` en `retos.py`). Validar y rechazar siguen donde estaban (`retos_publicados.py`, 7.4).

| Ruta | Quién | Qué hace |
|---|---|---|
| `POST /retos/aceptaciones/{id}/entregar` | Vendedora que tomó el reto | Cuerpo: `{"texto": "opcional, hasta 2,000 letras", "archivo": {"nombre": "tickets.xlsx", "contenido": "<base64>"}}`. Debe traer al menos uno. Responde `{"estado": "entregado", "numero": 1}`. Acepta `Idempotency-Key` (UUID). `422` si no trae nada o el archivo no sirve; `413` si pesa más de 2 MB; `404` si el reto no es suyo o ya está entregado. |
| `GET /retos/aceptaciones/{id}/entrega` | La vendedora de esa entrega **o** quien publicó el reto | La última entrega: `texto`, `archivo` (nombre, tipo, peso y la `ruta` para bajarlo), `numero`, y cómo va (`estado`, `motivo_rechazo`, `rechazos`). El contenido del archivo **no** viene aquí. Para cualquier otra persona, `404`. |
| `GET /retos/aceptaciones/{id}/entrega/archivo` | Las mismas dos personas | Descarga el archivo. Siempre como descarga (`Content-Disposition: attachment`), con `X-Content-Type-Options: nosniff` y `Cache-Control: private, no-store`. |

- **Tipos permitidos:** PDF, JPG, PNG, WebP, Word (`.docx`), Excel (`.xlsx`), CSV y TXT. Se revisan los **bytes**, no el nombre ni lo que diga la petición: un `.exe` con nombre de PDF se rechaza, y un `.xlsx`/`.docx` debe ser un zip con su parte principal. El tipo que se guarda sale del contenido. Máximo **2 MB** por archivo (en base64 la petición pesa ≈2.7 MB).
- **Sin URL pública:** el archivo vive en la base de datos (`reto_entregas.archivo_datos`) y solo se baja con sesión por la ruta de arriba; no hay un enlace que se pueda compartir.
- **Rechazo y reenvío:** al rechazar, la aceptación vuelve a `aceptado` (con `rechazos + 1` y el motivo) y la vendedora vuelve a entregar: se guarda una entrega **nueva** (`numero` 2, 3...) y las anteriores se conservan. La app siempre muestra la última.
- **Sin entrega no hay «entregado»:** lo exige la ruta y también la base (un disparador de `025` impide pasar a `entregado` sin una entrega del intento actual, venga de donde venga el `UPDATE`).
- **Cambio para la app:** `entregar` antes no llevaba cuerpo; ahora sin texto ni archivo responde `422`. La app nueva (13.11b) ya lo manda; una versión vieja de la app no podrá entregar hasta actualizarse.
- **Pendiente a propósito:** no se avisa por correo a quien publicó que ya hay una entrega, y las entregas no se borran solas con el tiempo.

## Retos con recompensa: se cobran al validar (issue 13.13a)

Un reto con recompensa se cobra **cuando quien lo publicó valida la entrega**, con las mismas reglas que una compra. Código: `cobro_retos.py` (el cobro y sus avisos), `validar_entrega` / `rechazar_entrega` en `retos_publicados.py` y los manejadores del webhook de `compras.py`.

- **Quién paga:** quien publicó es la «compradora» y paga el precio (la recompensa) **más la comisión del 8 %**; quien hizo el reto es la «vendedora» y recibe el precio completo (13.9). Al **publicar** el reto no se cobra nada.
- **`GET /retos/aceptaciones/{id}/desglose`** (issue 13.13b): lo que pagaría quien publicó al validar esa entrega: `precio_centavos` (la recompensa), `comision_centavos`, `comision_porcentaje`, `total_centavos` y `metodos` permitidos para ese monto (las mismas reglas que `GET /pagos/desglose`). Un reto sin recompensa devuelve ceros y `metodos` vacío. `404` si la entrega no es de un reto suyo. No crea ningún cobro.
- **`POST /retos/aceptaciones/{id}/validar`**: si el reto tiene recompensa crea el pedido (con `reto_id`), el pago y el cobro de Stripe y responde `estado: "pendiente_de_pago"` con `pedido_id`, montos y lo que la app necesita para pagar (`client_secret` con tarjeta, `instrucciones` con OXXO o transferencia). Cuerpo **opcional** `{"metodo": "tarjeta" | "oxxo" | "transferencia", "nombre", "correo"}` (tarjeta por omisión; nombre y correo solo para OXXO y no se guardan). Con recompensa **exige `Idempotency-Key`** (`422`); `503` si los pagos están apagados; `502` si Stripe no responde (no queda nada guardado). Sin recompensa (0) valida al instante, como antes.
- **La entrega se valida cuando Stripe confirma el pago** (webhook `payment_intent.succeeded`): ahí pasa a `validado`, se dan las flores, el reto queda `completado` y se avisa por correo a quien lo hizo. Mientras tanto sigue `entregado`: el trabajo no se pierde. La app lo consulta con `GET /pagos/compras/{pedido_id}`.
- **Si el pago falla** (tarjeta rechazada, ficha de OXXO o transferencia vencida, cobro cancelado) la entrega queda **pendiente de pago**, se avisa por correo a quien publicó y puede volver a validar: se crea un cobro nuevo y el viejo con tarjeta se cancela en Stripe. `GET /retos/publicados` trae en cada aceptación `cobro` (estado del último pedido del reto mientras la entrega está `entregado` o `validado`: `pendiente`, `fallido`, `vencido`, `cancelado`; ya pagado, `entregado` = pagado y en custodia, `completado` = liberado a quien lo hizo, `reembolsado`), que es lo que la app usa para mostrar «pendiente de pago».
- **Si ya hay un cobro esperando pago**, volver a validar devuelve ese mismo cobro (no se crea otro).
- **Rechazar nunca cobra:** si había un cobro con tarjeta esperando pago, se cancela; si es una ficha de OXXO o transferencia, no se deja rechazar hasta que se pague o venza (`409`), porque cancelarla podría perder un pago hecho en la tienda. Un reembolso posterior sigue las reglas de 13.10a (el pedido es de quien publicó); las flores ya dadas no se quitan.
- **Avisos por correo después del commit:** `despues_del_commit.py` deja anotados los correos que un manejador del webhook quiere mandar y `webhook_stripe._procesar` los manda hasta que todo quedó guardado; si la transacción se deshace, no sale ninguno (y Stripe reintenta sin repetirlos).
- **Sin migración nueva:** `pedidos.reto_id` y el índice de «un cobro vivo por reto» ya existían (020).
- **Pendiente a propósito:** si un pago llega cuando la entrega ya no estaba `entregado` (no debería pasar), se deja constancia en el log y el dinero queda cobrado para resolverse a mano o con un reembolso. Las flores de un reto reembolsado no se revocan.
- **Configuración (una vez):** correr `sql/migraciones/025_entregas_de_retos.sql` en Neon. No hay variables nuevas.
- **Para probarlo:** con una vendedora que haya aceptado un reto, `POST .../entregar` con `{"texto": "listo"}` (o con un archivo en base64: `base64 -w0 tickets.xlsx`); luego `GET .../entrega` con la sesión de quien publicó el reto, y rechaza o valida desde la app o con `/validar` y `/rechazar`.

## Cierre de pagos (issue 13.14a)

Esta sección junta lo que hace falta para **probar todo el flujo de dinero**, saber **qué se comparte con Stripe** y confirmar que **no se guardan datos de tarjeta ni claves**. Todo es en modo de prueba.

### Cómo probar el recorrido completo en modo de prueba

Antes: el `.env` (o Render) con `PAGOS_MODO=prueba`, las tres claves de Stripe de prueba, `PAGOS_URL_BASE` y `ADMIN_API_KEY`; y el webhook funcionando (en tu computadora con `stripe listen --forward-to localhost:8000/pagos/webhook`; en Render con el endpoint registrado en Stripe). Si el webhook no llega, ningún pago se confirma: revisa en Stripe, *Developers → Webhooks*, que los avisos respondan `200`.

| Qué quieres probar | Cómo |
|---|---|
| Tarjeta que paga | Número `4242 4242 4242 4242`, cualquier fecha futura y cualquier CVC. |
| Tarjeta rechazada | `4000 0000 0000 0002`. |
| Tarjeta con 3D Secure | `4000 0025 0000 3155`. |
| OXXO que se paga | En el nombre y correo de la ficha, un correo cualquiera (por ejemplo `ana@ejemplo.com`): Stripe simula que se pagó a los pocos minutos. |
| OXXO que vence | Un correo con la forma `loquesea_fill_never@ejemplo.com`: la ficha se queda sin pagar. (Es el truco del ejemplo oficial de OXXO de Stripe; si Stripe lo cambia, revisa su documentación de OXXO.) |
| Transferencia (SPEI) | Después de generar la ficha, simula que llegó el dinero con el ayudante de pruebas de Stripe: `curl https://api.stripe.com/v1/test_helpers/customers/<cus_...>/fund_cash_balance -u sk_test_...: -d amount=27000 -d currency=mxn -d reference=<la referencia de la ficha>`. El `cus_...` se ve en el pago, en el panel de Stripe. No la probé con México: si Stripe la rechaza para SPEI, la transferencia se puede probar solo hasta la ficha. |
| Retención y transferencia a la vendedora | La vendedora necesita su cuenta verificada (con datos de prueba de Stripe). Una vendedora nueva espera 2 días: para no esperar, adelanta el plazo con `UPDATE pagos SET retenido_hasta = now() - interval '1 minute' WHERE id = '<pago_id>' AND estado = 'pagado';` y corre `POST /pagos/liberar` (ver «Pago a la vendedora»). Debe responder `"liberados": 1`. |
| Reembolso | Desde la app (*Mis compras → Pedir reembolso*) y se aprueba con `POST /admin/reembolsos/{id}/aprobar` y `{"causa": "arrepentimiento" \| "falla_vendedora"}` (ver «Reembolsos»). |
| Retos con recompensa | La que publica toca «Aceptar y pagar» en la entrega (ver «Retos con recompensa»). |

Para comprobar cada paso en la base (con el id del pedido):

```sql
SELECT pe.estado AS pedido, pa.estado AS pago, pa.metodo, pa.total_centavos, pa.retenido_hasta, pa.stripe_transfer_id, pa.stripe_refund_id
FROM pedidos pe JOIN pagos pa ON pa.pedido_id = pe.id WHERE pe.id = '<pedido_id>';
```

Lo normal es `pendiente / pendiente` al crear la compra, `entregado / pagado` cuando Stripe confirma, `completado / liberado` cuando se transfiere a la vendedora y `reembolsado / reembolsado` si se devuelve.

### Pruebas automáticas del recorrido

`tests/test_flujo_completo.py` recorre el mismo camino sin Stripe real ni base real (reloj simulado): compra → aviso de pago → retención de 2 días → transferencia del **precio** (sin la comisión) → que repetir la tarea no pague dos veces; el reembolso por arrepentimiento (se devuelve el precio y Crisálida conserva la comisión); la falla de la vendedora después de transferir (se devuelve todo, se revierte la transferencia y se descuenta la tarifa de la pasarela); OXXO sin reembolso y que nombre y correo no se guarden; y transferencia bancaria. Una guardia (`sin_stripe_real`) falla la prueba si algo intenta crear el cliente verdadero de Stripe.

**Límite:** las consultas SQL y los triggers solo los comprueba una base real (se probaron contra PostgreSQL al escribir cada issue; ver `sql/README.md`). Las pruebas automáticas usan una base falsa que imita esas consultas.

### Qué se comparte con Stripe

Stripe es quien procesa los pagos. Esto es lo que le llega y lo que guarda Crisálida:

| Persona | Qué datos van a Stripe | Para qué |
|---|---|---|
| Compradora que paga con **tarjeta o Google Pay** | El monto, la moneda y los ids internos del pedido y del pago (no su nombre ni su seudónimo). **Los datos de la tarjeta los escribe en la hoja de pago de Stripe: nunca pasan por Crisálida.** | Cobrar. |
| Compradora que paga en **OXXO** | El nombre y el correo que escribe para la ficha, además de lo anterior. Viajan por el servidor a Stripe y **Crisálida no los guarda**. | Que Stripe emita la ficha. |
| Compradora que paga por **transferencia** | Solo los ids internos del pedido y del pago (se crea un «cliente» de Stripe sin nombre ni correo). | Dar la CLABE y la referencia. |
| Vendedora que quiere **cobrar** | Su correo (el que ya verificó en Crisálida), el país (México) y su id interno como referencia. Lo demás (nombre, domicilio, identificación, datos bancarios) **se lo pide Stripe directamente a ella y lo guarda Stripe**. | Verificar su identidad y pagarle. |

**Lo que sí guarda Crisálida:** los ids que Stripe le da (del cobro, del cargo, de la cuenta, de la transferencia y del reembolso), los montos, los estados y las fechas. **Lo que no guarda:** datos de tarjeta, el `client_secret` del cobro, la ficha de OXXO o de transferencia (se piden a Stripe cuando hacen falta), ni el nombre y el correo de OXXO. El seudónimo no se manda a Stripe.

Stripe trata esos datos con su propio aviso de privacidad ([stripe.com/privacy](https://stripe.com/privacy)).

**Texto propuesto para el Aviso de privacidad** (se pega en la app en el issue 13.14b, junto con el cambio de versión; en el apartado «Con quién los compartimos»):

> Pagos. Si compras o cobras dentro de Crisálida, los pagos los procesa Stripe, una empresa de pagos. Si pagas con tarjeta, los datos de tu tarjeta los captura Stripe y Crisálida nunca los ve ni los guarda. Si pagas en OXXO, Stripe recibe el nombre y el correo que escribes para generar tu ficha; Crisálida no los guarda. Si quieres cobrar tus ventas, Stripe te pide verificar tu identidad (por ejemplo, tu nombre, domicilio, identificación y datos bancarios) y los guarda él, no Crisálida; a Stripe le compartimos también tu correo y tu país. Crisálida guarda solo los números de referencia de tus pagos, los montos, las fechas y su estado. Stripe usa estos datos según su propio aviso de privacidad (stripe.com/privacy).

Y en los **Términos de uso**, el apartado «Compras y pagos» (hoy dice que el proceso de compra «todavía no está activo») debe actualizarse a lo que ya hace la app: el pago pasa por Stripe, la comisión de Crisálida es del 8 % y la paga la compradora, el dinero queda en custodia y se libera a la vendedora (las nuevas esperan 2 días), el reembolso por arrepentimiento vale hasta 2 días y por falta de entrega hasta 7 y lo aprueba una administradora, y los pagos en OXXO no se reembolsan.

### Sin datos de tarjeta ni claves en el código

- Las claves de Stripe solo se leen de variables de entorno (`pagos.py`); `env.example` las trae vacías y `.env` está en `.gitignore`.
- `tests/test_cierre_pagos.py` revisa en cada corrida que ningún archivo del proyecto traiga una clave de Stripe (`sk_`, `pk_`, `rk_`, `whsec_`, `acct_`), que ninguna tabla ni módulo tenga campos de datos de tarjeta, y que el `client_secret` no se escriba en la base.
- Al hacer este cambio también se buscó en **todo el historial de git** (115 commits) y no apareció ninguna clave. Para repetirlo: `git log --all -p -G"(sk|rk)_(test|live)_[A-Za-z0-9]{20,}|whsec_[A-Za-z0-9]{20,}"`. Si alguna vez aparece una, hay que cambiarla en Stripe (*Roll key*), porque quitarla del código no la borra del historial.

### Cambiar la versión del aviso: `AVISO_VERSION` (servidor) y `VERSION_AVISO` (app)

El servidor guarda **solo el número** de versión; el **texto** del aviso vive en la app (`AvisoLegal.kt`). Los dos números deben ser iguales: la app manda el suyo al registrarse y al aceptar el aviso, y el servidor rechaza uno distinto («El aviso de privacidad cambió. Actualiza la app»).

- Este issue sube `AVISO_VERSION` de `2` a `3` (en `main.py`, `env.example` y esta tabla). El issue 13.14b sube `VERSION_AVISO` a `"3"` y agrega el texto de Stripe.
- **Orden para publicar:** primero la app 13.14b lista, y el servidor y la app salen juntos. Si el servidor sube antes, quienes tengan la app vieja no podrán crear cuenta ni aceptar el aviso hasta actualizarla.
- **Revisa Render:** si el servicio tiene una variable `AVISO_VERSION` guardada con `2`, ese valor manda sobre el del código. Cámbiala a `3` allá también.
- Al subir la versión, a todas las usuarias se les pide aceptar el aviso en su siguiente inicio de sesión.

## Estructura del proyecto

| Archivo | Qué contiene |
|---|---|
| `main.py` | La aplicación, el registro y el inicio de sesión. |
| `seguridad.py` | PIN, tokens y cifrado. |
| `datos_personales.py` | Correo (con verificación), municipio y localidad de la usuaria. |
| `correo.py` | Envío de correos con Brevo. Prueba: `python correo.py tu_correo@ejemplo.com`. |
| `dependencias.py` | Quién puede entrar a cada endpoint (modo normal, camuflaje, registro). |
| `db.py` | Conexión a la base de datos. |
| `radar.py`, `radar_logica.py` | Radar de talentos y su IA. |
| `progreso.py` | Flores, niveles y mascota. |
| `bienestar.py` | Registros de bienestar emocional (cifrados). |
| `marketplace.py`, `publicaciones.py` | Productos y servicios. |
| `pagos.py` | Configuración de Stripe (modo de prueba), `GET /pagos/config` y `GET /pagos/desglose/{publicacion_id}`. |
| `calculo_pagos.py` | El cálculo de la comisión, el total y los métodos de pago disponibles (una sola función que usan el servidor y la app). No usa base de datos ni Stripe. |
| `liberacion.py` | El pago a las vendedoras (13.9): la retención de 2 días para vendedoras nuevas, la tarea que transfiere el dinero y `POST /pagos/liberar`. |
| `reembolsos.py` | Reembolsos (13.10a): la solicitud de la compradora, la revisión del equipo en `/admin/reembolsos`, la reversa de la transferencia y el reembolso en Stripe. |
| `webhook_stripe.py` | `POST /pagos/webhook`: verifica la firma de Stripe, no procesa dos veces el mismo evento y reparte cada tipo a su manejador. |
| `compras.py` | Compra con tarjeta, OXXO o transferencia: crea el pedido, el pago y el cobro de Stripe (o la ficha); consultar y cancelar una compra; vencimiento de fichas; y los manejadores del webhook que confirman, rechazan, cancelan o vencen el pago. |
| `cuentas_stripe.py` | Cuentas de vendedoras en Stripe Connect: crea su cuenta, le da el enlace de registro y guarda si ya quedó verificada. |
| `retos.py` | Retos: tablero, aceptar, entregar y abandonar. |
| `cobro_retos.py` | Retos con recompensa (13.13a): el cobro al validar la entrega, la cancelación al rechazar y lo que hace el webhook cuando el pago se confirma o falla. |
| `despues_del_commit.py` | Tareas (como mandar un correo) que un manejador del webhook anota y que salen hasta que su transacción se guardó. |
| `entregas_retos.py` | La entrega del trabajo en un reto (13.11a): revisa el texto y el archivo, los guarda y deja verlos (y bajar el archivo) solo a las dos personas del reto. |
| `admin.py` | Revisión del equipo: aprobar o rechazar retos y publicaciones (ver «Administración»). |
| `sesion_equipo.py` | Inicio de sesión del equipo para el panel (14.1a): `POST /admin/sesion`, el bloqueo por intentos y la validación del token en `/admin`. |
| `crear_integrante.py` | Script para crear integrantes del equipo, cambiarles la contraseña o desactivarlas (ver «Inicio de sesión del equipo»). |
| `cors.py` | Lee `PANEL_ORIGENES` y activa el permiso CORS para el panel de administración (14.2a). |
| `resumen.py` | `GET /admin/resumen`: cuántos pendientes hay en cada sección del panel (14.3a). |
| `admin_reportes.py` | El equipo ve y cierra los reportes: lista, detalle con lo reportado y sus fotos, en revisión / resolver / descartar (14.4a). |
| `demo.py` | Atajos de demostración (solo con `MODO_DEMO=true`). |
| `tests/` | Pruebas automáticas (ver «Correr las pruebas»). |
| `sql/` | Scripts de la base de datos. |

## Publicarlo en Render

El servidor en producción corre en Render. Los comandos son:

- **Build:** `pip install -r requirements.txt`
- **Start:** `uvicorn main:app --host 0.0.0.0 --port $PORT`

Las variables del `.env` se capturan en **Environment** del servicio en Render (no se suben al repo).
En el plan gratuito el servidor se duerme tras unos minutos sin uso, y la primera petición puede
tardar de 30 a 60 segundos.