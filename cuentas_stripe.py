"""Cuentas de vendedoras en Stripe Connect (issue 13.5a).

Para recibir dinero, cada vendedora se verifica con Stripe (identidad y cuenta bancaria). Crisálida NO ve ni guarda
esos datos: Stripe los pide en su propia página y aquí solo se guarda el id de la cuenta conectada (`acct_...`) y el
estado de la verificación (migración 022).

Estados:  sin_verificar → pendiente → verificada
  - sin_verificar: la cuenta existe pero la vendedora no ha terminado de dar sus datos.
  - pendiente:     ya los dio y Stripe los está revisando (o pide algo más).
  - verificada:    Stripe habilitó las transferencias hacia ella. Solo entonces se le puede mandar dinero (13.9).
Una vendedora sin cuenta verificada SÍ puede publicar; solo no se le puede transferir (`cuenta_verificada`).

Rutas (solo vendedoras, modo normal):
  GET  /pagos/cuenta         su estado (si no está verificada, lo consulta a Stripe para no esperar al webhook)
  POST /pagos/cuenta/enlace  crea su cuenta si no la tiene y devuelve un enlace NUEVO de registro de Stripe
  GET  /pagos/cuenta/regreso y /pagos/cuenta/expirado   páginas públicas a las que Stripe regresa a la vendedora

El estado lo mantiene el webhook `account.updated` (`manejar_account_updated`, conectado en webhook_stripe.py).
Se usa la API de cuentas «v1» de Stripe: es la que emite `account.updated`.
"""
import logging
import os
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import HTMLResponse

from db import obtener_conexion
from dependencias import usuaria_vendedora
from pagos import ConfiguracionPagos, cliente_stripe, configuracion_o_503

log = logging.getLogger("crisalida.pagos.cuentas")

router = APIRouter(tags=["pagos"])

SIN_VERIFICAR, PENDIENTE, VERIFICADA = "sin_verificar", "pendiente", "verificada"
PAIS = "MX"
MENSAJE_STRIPE = "No pudimos comunicarnos con Stripe. Inténtalo de nuevo en unos minutos"


# ---------------------------------------------------------------- lógica pura

def estado_de_cuenta(cuenta) -> str:
    """Traduce una cuenta de Stripe (la de un evento `account.updated` o la que devuelve la API) a nuestro estado.
    Solo mira las banderas de Stripe; nunca datos de identidad."""
    cuenta = cuenta or {}
    capacidades = cuenta.get("capabilities") or {}
    transferencias = capacidades.get("transfers")
    if transferencias == "active":
        return VERIFICADA
    if transferencias == "pending" or cuenta.get("details_submitted") is True:
        return PENDIENTE
    return SIN_VERIFICAR


def parametros_de_cuenta(usuaria_id: str) -> dict:
    """Lo ÚNICO que se le manda a Stripe al crear la cuenta: país, quién paga comisiones y pérdidas (la plataforma),
    que Stripe pida los datos (`requirement_collection`), la capacidad de recibir transferencias y el id de la
    usuaria como referencia. Ni nombre, ni correo, ni teléfono: Stripe los pide a la vendedora directamente."""
    return {
        "country": PAIS,
        "controller": {
            "stripe_dashboard": {"type": "express"},
            "fees": {"payer": "application"},
            "losses": {"payments": "application"},
            "requirement_collection": "stripe",
        },
        "capabilities": {"transfers": {"requested": True}},
        "metadata": {"usuaria_id": usuaria_id},
    }


def _urls_de_regreso() -> tuple[str, str]:
    """(return_url, refresh_url). Stripe exige HTTPS. La base sale de PAGOS_URL_BASE (p. ej. la URL del servicio en Render)."""
    base = os.getenv("PAGOS_URL_BASE", "").strip().rstrip("/")
    if not base.startswith("https://"):
        log.error("PAGOS_URL_BASE falta o no empieza con https://: no se pueden crear enlaces de registro")
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Los pagos no están disponibles por ahora")
    return base + "/pagos/cuenta/regreso", base + "/pagos/cuenta/expirado"


# ---------------------------------------------------------------- lo que usarán otros issues

def cuenta_verificada(cur, usuaria_id: str) -> str | None:
    """El id de Stripe (`acct_...`) de la vendedora si su cuenta ya está verificada; si no, None.
    Es la ÚNICA puerta para transferirle dinero (13.9): quien reciba None no debe transferir."""
    cur.execute("SELECT stripe_account_id FROM cuentas_stripe WHERE usuaria_id = %s AND estado = %s",
                (usuaria_id, VERIFICADA))
    fila = cur.fetchone()
    return fila["stripe_account_id"] if fila else None


# ---------------------------------------------------------------- webhook

def manejar_account_updated(cur, evento: dict) -> None:
    """Manejador del evento `account.updated`: actualiza el estado de la vendedora dueña de esa cuenta.
    Va dentro de la transacción del webhook (no hace commit). Un aviso más viejo que el último aplicado no lo pisa.
    Si la cuenta no es de ninguna vendedora (p. ej. la de la propia plataforma) no hace nada."""
    cuenta = ((evento.get("data") or {}).get("object")) or {}
    id_cuenta = cuenta.get("id")
    if not isinstance(id_cuenta, str):
        return
    creado = evento.get("created")
    cuando = datetime.fromtimestamp(creado, tz=timezone.utc) if isinstance(creado, (int, float)) else datetime.now(timezone.utc)
    cur.execute(
        """UPDATE cuentas_stripe SET estado = %s, evento_en = %s, actualizado_en = now()
           WHERE stripe_account_id = %s AND (evento_en IS NULL OR evento_en <= %s)""",
        (estado_de_cuenta(cuenta), cuando, id_cuenta, cuando),
    )


# ---------------------------------------------------------------- rutas

def _leer(cur, usuaria_id: str):
    cur.execute("SELECT stripe_account_id, estado FROM cuentas_stripe WHERE usuaria_id = %s", (usuaria_id,))
    return cur.fetchone()


def _respuesta(fila) -> dict:
    estado = fila["estado"] if fila else SIN_VERIFICAR
    return {"tiene_cuenta": fila is not None, "estado": estado, "puede_recibir_dinero": estado == VERIFICADA}


@router.get("/pagos/cuenta")
def mi_cuenta(usuaria: dict = Depends(usuaria_vendedora), _c: ConfiguracionPagos = Depends(configuracion_o_503)):
    """Estado de la cuenta de la vendedora. Si ya tiene cuenta y no está verificada, se consulta a Stripe en el
    momento: así, al volver del registro, no tiene que esperar a que llegue el webhook."""
    uid = usuaria["id"]
    with obtener_conexion() as conn:
        with conn.cursor() as cur:
            fila = _leer(cur, uid)
    if fila is None or fila["estado"] == VERIFICADA:
        return _respuesta(fila)
    try:
        nuevo = estado_de_cuenta(cliente_stripe().accounts.retrieve(fila["stripe_account_id"]))
    except Exception:
        log.exception("No se pudo consultar la cuenta de Stripe de la usuaria %s", uid)   # se queda con el estado guardado
        return _respuesta(fila)
    if nuevo != fila["estado"]:
        with obtener_conexion() as conn:
            try:
                with conn.cursor() as cur:
                    cur.execute("UPDATE cuentas_stripe SET estado = %s, actualizado_en = now() WHERE usuaria_id = %s",
                                (nuevo, uid))
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        fila = {**fila, "estado": nuevo}
    return _respuesta(fila)


@router.post("/pagos/cuenta/enlace")
def enlace_de_registro(usuaria: dict = Depends(usuaria_vendedora), _c: ConfiguracionPagos = Depends(configuracion_o_503)):
    """Crea la cuenta conectada de la vendedora (si no la tiene) y le da un enlace NUEVO al registro de Stripe.
    El enlace sirve una sola vez y caduca en minutos: si ya empezó o lo dejó a medias, se pide otro aquí.
    Si su cuenta ya está verificada, `enlace` viene vacío.   503 pagos apagados · 502 Stripe no respondió."""
    uid = usuaria["id"]
    url_regreso, url_expirado = _urls_de_regreso()

    with obtener_conexion() as conn:
        with conn.cursor() as cur:
            fila = _leer(cur, uid)
    if fila is not None and fila["estado"] == VERIFICADA:
        return {**_respuesta(fila), "enlace": None}

    try:
        stripe = cliente_stripe()
        if fila is None:
            # La clave de idempotencia evita dos cuentas si la vendedora toca el botón dos veces seguidas.
            cuenta = stripe.accounts.create(params=parametros_de_cuenta(uid),
                                            options={"idempotency_key": f"crisalida-cuenta-{uid}"})
            with obtener_conexion() as conn:
                try:
                    with conn.cursor() as cur:
                        cur.execute("""INSERT INTO cuentas_stripe (usuaria_id, stripe_account_id) VALUES (%s, %s)
                                       ON CONFLICT (usuaria_id) DO NOTHING""", (uid, cuenta["id"]))
                        fila = _leer(cur, uid)
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
        enlace = stripe.account_links.create(params={
            "account": fila["stripe_account_id"], "type": "account_onboarding",
            "return_url": url_regreso, "refresh_url": url_expirado,
        })
    except HTTPException:
        raise
    except Exception:
        log.exception("Stripe falló al preparar el registro de la usuaria %s", uid)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, MENSAJE_STRIPE)
    return {**_respuesta(fila), "enlace": enlace["url"], "expira_en": enlace.get("expires_at")}


_PAGINA = ("<!doctype html><html lang='es'><head><meta charset='utf-8'>"
           "<meta name='viewport' content='width=device-width,initial-scale=1'><title>Crisálida</title></head>"
           "<body style='font-family:sans-serif;max-width:28rem;margin:3rem auto;padding:0 1rem;text-align:center'>"
           "<h2>{titulo}</h2><p>{texto}</p></body></html>")


@router.get("/pagos/cuenta/regreso", response_class=HTMLResponse, include_in_schema=False)
def regreso_de_stripe():
    """Stripe regresa aquí a la vendedora al terminar o salir del registro. No lleva datos ni sesión."""
    return _PAGINA.format(titulo="Listo",
                          texto="Puedes volver a Crisálida. Ahí verás si tu cuenta ya quedó verificada.")


@router.get("/pagos/cuenta/expirado", response_class=HTMLResponse, include_in_schema=False)
def enlace_expirado():
    """Stripe regresa aquí si el enlace ya se usó o caducó. No lleva datos ni sesión."""
    return _PAGINA.format(titulo="Este enlace ya no sirve",
                          texto="Vuelve a Crisálida y toca de nuevo «Verificar mi cuenta» para recibir uno nuevo.")