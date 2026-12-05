# Crisálida
Por Carrillo Castillo Jimena y Vázquez Canchola Maryjose

App móvil (Android) de acompañamiento y emprendimiento para mujeres en situación de vulnerabilidad en zonas rurales de Guanajuato. Combina un **radar de talentos**, **microrretos** remunerados, un **marketplace** de productos y servicios, **bienestar emocional** privado, y una mascota virtual (**Lilu**) que crece con las flores que la usuaria gana. Incluye una **galería de mariposas** como app de camuflaje para proteger su seguridad.

## Tecnología
| Parte | Tecnología |
|---|---|
| App | Kotlin, Jetpack Compose, Retrofit |
| Servidor | Python, FastAPI, Pydantic 2, JWT, bcrypt, AES-256-GCM |
| Base de datos | PostgreSQL en Neon |
| Hospedaje del servidor | Render |

## Cómo instalar y usar la app
1. Descarga el archivo **`crisalidaV1.2.0.apk`** desde la [última Release](https://github.com/kyevegz/crisalida/releases/latest) en un celular Android.
2. Ábrelo y acepta **"Instalar apps de origen desconocido"** si el teléfono lo pide.
3. Abre **Crisálida** e inicia sesión con las credenciales de prueba.
4. Necesitas **conexión a internet**: la app consulta un servidor en la nube.

> **Importante:** debido a que el servidor está en un plan gratuito de Render, este se "duerme" tras unos minutos sin uso. La primera vez puede tardar **de 30 a 60 segundos** en responder. Si una petición tarda más de 8 segundos, la app muestra arriba «Estamos despertando el servidor, puede tardar hasta 1 minuto» y reintenta sola si Render responde que aún está arrancando; el aviso se quita solo cuando el servidor contesta. Si el inicio de sesión falla, es recomendable que se abra en el navegador la url `https://crisalidabackend.onrender.com/docs`, esperar a que cargue y volver a intentarlo en la app.

## Credenciales de prueba
| Modo | Seudónimo | PIN |
|---|---|---|
| Normal (app completa) | `carmina6` | `231197` |
| Camuflaje (galería de mariposas) | `carmina6` | `980236` |

También puedes crear una cuenta nueva con **Crear cuenta**: eliges seudónimo, un PIN de 6 dígitos y un PIN de camuflaje, y respondes el radar de talentos (unos minutos).

## Novedades de la versión 1.2.0
- **Formularios por pasos.** Publicar un reto (3 pasos) y publicar un producto o servicio (4 pasos) ya no son una sola pantalla larga: cada paso avisa con palabras claras lo que falta.
- **Borradores.** Se pueden guardar varios borradores de retos y de productos (hasta 10 de cada uno); viven cifrados en el teléfono y se abren desde *Perfil → Mis borradores* o desde el apartado de retos.
- **Sugerencia de precio.** Al publicar, la app calcula un precio sugerido (insumos + horas × tarifa por hora). La tarifa la da el servidor y, sin conexión, se usan $75 por hora. La sugerencia nunca cambia sola lo que escribiste: la vendedora decide con «Usar sugerencia».
- **Líneas de ayuda** en Inicio y en *Respirar con Lilu*.
- **Aviso cuando el servidor está despertando** y reintento automático (ver la nota de arriba).
- **Aplicaciones recientes:** muestran el contenido de la app, salvo en las pantallas sensibles (incluidos el registro y los formularios de datos personales); en Configuración se puede ocultar siempre.
- **Accesibilidad:** pantallas revisadas para TalkBack, zonas táctiles de 48 dp, texto hasta 200 % y contraste WCAG en modo claro y oscuro (ver [`docs/accesibilidad.md`](docs/accesibilidad.md)).
- **Voz, vibración y sonidos opcionales:** dictado por voz en descripciones y bienestar, control por voz para moverse por la app, vibración y sonidos propios (se activan en *Configuración → Sonidos y vibración*) y respiración con Lilu con vibración al terminar de inhalar y exhalar.
- **APK más ligero** (optimización con R8).
- **Aviso de privacidad versión 2:** incluye el dictado por voz, así que a todas las usuarias se les pide aceptarlo otra vez al entrar.
- **Servidor:** el equipo puede aprobar o rechazar publicaciones y retos con las rutas `/admin` (rechazar guarda el motivo y se avisa por correo), y ya hay pruebas automáticas del servidor y de la app que corren en cada pull request.

## Seguridad y privacidad
- Las usuarias se identifican con un **seudónimo** y un **PIN**; no se pide nombre real, correo ni teléfono.
- **PIN de camuflaje:** abre una galería de mariposas inofensiva y bloquea el acceso a los datos reales.
- Las compradoras solo ven la **zona pública** del producto. La dirección real se guarda **cifrada** y solo la ve quien publicó.
- Los textos públicos rechazan teléfonos, correos y ligas.
- Las reflexiones y la bitácora se guardan **cifradas (AES-256-GCM) en el servidor**. La llave vive en el servidor.
- Los **borradores** de retos y productos se guardan **cifrados** (AES-256-GCM, llave del Keystore) solo en el teléfono, sin fotos ni la dirección privada, y se borran al cerrar sesión o con la salida de emergencia.
- En la vista de **aplicaciones recientes** se ve el contenido de la app, salvo en las pantallas sensibles (bienestar, bitácora, perfil, configuración, registro, formularios de correo y datos, y códigos de recuperación), donde la miniatura sale en blanco. En Configuración → Seguridad, «Ocultar la app en recientes» la deja en blanco en todas las pantallas. El bloqueo de capturas de pantalla en pantallas sensibles es aparte y se puede apagar. En modo camuflaje no se oculta nada.

## Limitaciones de la versión 1.2.0
- El **proceso formal de compra** (pago en custodia y confirmación de entrega) aún no está disponible: "Comprar" muestra un aviso.
- **Administradores:** aprobar o rechazar publicaciones y retos ya se puede con las rutas `/admin` del servidor (con la llave del equipo), pero todavía no hay una app ni un panel web para hacerlo. Los contratistas siguen sin app propia: validar retos se simula con el panel `/demo` o con comandos SQL.
- Si una publicación es **rechazada**, la app solo muestra el estado «Rechazado»; el motivo ya lo entrega el servidor, pero aún no se muestra en la pantalla.
- Los **borradores** viven solo en el teléfono: no se pasan a otro teléfono y no incluyen fotos ni la dirección privada.
- Las pruebas con **TalkBack**, texto al 200 % y modo oscuro en un teléfono real siguen pendientes (ver `docs/accesibilidad.md`).
- El servidor gratuito puede tardar en responder la primera vez (ver nota arriba).

## Correr el proyecto desde el código
**Backend**
```bash
pip install -r requirements.txt
cp env.example .env        # llena tus datos de Neon y las llaves secretas
uvicorn main:app --host 0.0.0.0 --port 8000
```
En Render: *Build* `pip install -r requirements.txt` · *Start* `uvicorn main:app --host 0.0.0.0 --port $PORT`.
El servidor tiene su propio repositorio: [crisalidaBackend](https://github.com/kyevegz/crisalidaBackend).

**App:** abre la carpeta en Android Studio, en `Apicrisalida.kt` pon `BASE_URL` con la dirección del servidor (terminada en `/`, por ejemplo `https://crisalidabackend.onrender.com/`) y ejecuta **Build → Build APK(s)**.

## Correr las pruebas
Las pruebas unitarias (reglas del dictado, PIN, líneas de ayuda, pasos de los formularios, recientes, sugerencia de precio, etc.) están en `app/src/test/`. No necesitan teléfono ni emulador.

**Desde la terminal**, en la carpeta del proyecto:
```bash
./gradlew testDebugUnitTest          # Linux y macOS
gradlew.bat testDebugUnitTest        # Windows
```
**Desde Android Studio:** clic derecho sobre la carpeta `app/src/test` → *Run Tests in 'test'*.

El reporte con el detalle de cada prueba queda en `app/build/reports/tests/testDebugUnitTest/index.html`.

**Automático:** en cada pull request, GitHub Actions (`.github/workflows/pruebas.yml`) corre `./gradlew testDebugUnitTest` y marca el PR en rojo si alguna prueba falla. Si falla, en la corrida se puede descargar el reporte.

**Backend:** las pruebas del servidor están en su propio repositorio (`pip install -r requirements-dev.txt` y luego `pytest`).

## Mediciones de rendimiento (versión 1.1.0)
| Medición |	Resultado |
|---|---|
| Fecha y teléfono |	23/11/2026, motorola moto g(20) |
| Versión	| 1.1.0 (código 2), release firmado |
| Tamaño del APK	| 18.4 MB (descarga de 17.8 MB); el APK que revisó el profesor pesaba unos 26 MB |
| Arranque en frío (5 pruebas)	| 1077, 626, 599, 673 y 603 ms; promedio 716 ms y mediana 626 ms |
| Memoria (PSS total)	| 77.5 MB al inicio y 115.3 MB después de recorrer la app |
| Respuesta del servidor (/docs, 5 pruebas)	| 0.51, 0.35, 0.31, 0.31 y 0.38 s; promedio 0.37 s |

Interpretación:
- Arranque: Android vitals considera excesivo un arranque en frío de 5 segundos o más.
- Memoria: La primera lectura fue en Inicio y la última después de abrir las pantallas (Inicio, retos, marketplace, bienestar, perfil y configuración). Subió unos 38 MB al navegar, y ahí se estabilizó cerca de 118 MB.
- Servidor: el servidor estaba despierto así que no tomó en cuenta el arranque en frío de Render.

## Sonidos
| Archivo | Uso | Duración | Tamaño |
|---|---|---|---|
| sfx_flor.ogg | Flor ganada | 0.55 s | ~6.5 KB |
| sfx_nivel.ogg | Nivel subido | 0.85 s | ~7.3 KB |
| sfx_envio.ogg | Envío exitoso | 0.35 s | ~4.8 KB |
| sfx_error.ogg | Error | 0.40 s | ~4.8 KB |
| sfx_calma_inhala.ogg | Respirar con Lilu: fin de inhalar | 1.6 s | ~8 KB |
| sfx_calma_exhala.ogg | Respirar con Lilu: fin de exhalar | 2.0 s | ~10 KB |

**Origen:** sonidos propios del proyecto, generados por síntesis (ondas senoidales) con el script `tools/gen_sounds.py` (Python + NumPy/SciPy) y codificados a OGG Vorbis mono 44.1 kHz con ffmpeg (`-q:a 3`). No usan muestras ni material de terceros, por lo que no tienen restricciones de licencia y se distribuyen bajo la misma licencia que el resto del proyecto.