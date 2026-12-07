"""Cosas que se hacen DESPUÉS de que la transacción del webhook ya se guardó (por ejemplo, mandar un correo).

Un manejador del webhook corre dentro de una transacción que puede deshacerse y que Stripe reintenta. Si mandara el
correo en medio, un reintento lo mandaría otra vez, o saldría un aviso de algo que al final no se guardó. Por eso el
manejador solo ANOTA lo que quiere hacer con `agregar(...)` y `webhook_stripe._procesar` lo ejecuta hasta que el commit
salió bien (`ejecutar`) o lo olvida si hubo error (`descartar`).

Si nadie abrió una cola con `iniciar()` (por ejemplo, un manejador llamado a mano), `agregar` lo ejecuta de inmediato.
Nada de lo anotado puede romper la respuesta al webhook: los errores se registran (sin sus datos) y se siguen las demás.
"""
import logging
import threading

log = logging.getLogger("crisalida.despues_del_commit")

_hilo = threading.local()


def iniciar() -> None:
    _hilo.cola = []


def descartar() -> None:
    _hilo.cola = None


def agregar(funcion, *args) -> None:
    cola = getattr(_hilo, "cola", None)
    if cola is None:
        _correr(funcion, args)
    else:
        cola.append((funcion, args))


def ejecutar() -> None:
    cola, _hilo.cola = getattr(_hilo, "cola", None) or [], None
    for funcion, args in cola:
        _correr(funcion, args)


def _correr(funcion, args) -> None:
    try:
        funcion(*args)
    except Exception as e:
        log.error("Falló una tarea posterior al commit (%s)", type(e).__name__)