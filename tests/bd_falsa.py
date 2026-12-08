"""Base de datos falsa para las pruebas (issue 12.13).

Las pruebas NO se conectan a Neon. Esta clase guarda en memoria lo que los endpoints probados escriben y
entiende las consultas que ellos hacen. Lo importante: imita las TRANSACCIONES. Lo que se escribe solo queda si
el endpoint hace `commit()`; si hace `rollback()` (o falla), se deshace, igual que en PostgreSQL. Así se puede
probar, por ejemplo, que una clave de idempotencia no queda "reservada" cuando la publicación falló.

Si un endpoint hace una consulta que aquí no está prevista, la prueba falla con "consulta no prevista" y el
texto de la consulta: se agrega un manejador en `Cursor._simular` o una respuesta fija con `bd.responder(...)`.
"""
import copy
import uuid
from contextlib import contextmanager


def _normal(sql: str) -> str:
    return " ".join(sql.split())


class BDFalsa:
    def __init__(self):
        # Lo CONFIRMADO (lo que sobrevive a un rollback)
        self.datos = {
            "operaciones": {},      # (usuaria, clave) -> {"operacion", "respuesta"}
            "publicaciones": [],    # filas insertadas en `publicaciones`
            "retos": [],            # filas insertadas en `retos`
            "aceptaciones": {},     # id -> {"id", "estado", "usuaria_id", "titulo", "duena", "motivo_rechazo"}
            "flores": {},           # id de aceptación -> flores dadas (las da un trigger real al validar)
            "equipo": {},           # id -> {"id", "correo", "nombre", "contrasena_hash", "activo", "version_sesion", "ultimo_acceso"}
            "equipo_intentos": {},  # correo -> {"intentos", "bloqueado_hasta", "actualizado_en"}
        }
        self.usuarias = {}          # id -> {"seudonimo", "correo_verificado", "estado"}
        self.sesiones = {}          # id -> {"version_sesion", "rol"} (lo que lee la dependencia de sesión)
        self.categorias = {("producto", "Tejido"): 1, ("servicio", "Costura"): 2}
        self.categorias_reto = {7}
        self.fijas = []             # [(fragmento de SQL, filas)] respuestas puestas a mano
        self.consultas = []         # (sql, params) de TODAS las consultas, en orden
        self.confirmaciones = 0
        self.deshacer = 0

    # ------------------------------------------------------------ preparar datos
    def agregar_usuaria(self, uid, rol="vendedora", seudonimo="Lunaria", correo_verificado=True, estado="activa"):
        self.usuarias[uid] = {"seudonimo": seudonimo, "correo_verificado": correo_verificado, "estado": estado}
        self.sesiones[uid] = {"version_sesion": 0, "rol": rol}

    def sembrar_reto(self, uid, titulo, estado="en_revision", horas=1):
        """Un reto que la usuaria ya publicó hace `horas` horas."""
        self.datos["retos"].append({"publicado_por": uid, "titulo": titulo, "estado": estado, "horas": horas})

    def sembrar_aceptacion(self, aid, duena, estado="entregado", usuaria_id="hacedora", titulo="Reto de prueba"):
        """Una entrega que `duena` (quien publicó el reto) puede validar o rechazar."""
        self.datos["aceptaciones"][aid] = {"id": aid, "estado": estado, "usuaria_id": usuaria_id,
                                           "titulo": titulo, "duena": duena, "motivo_rechazo": None}

    def agregar_equipo(self, correo, contrasena_hash, nombre="Majo", activo=True, version_sesion=0):
        """Una integrante del equipo (la tabla `equipo` de la migración 026). Devuelve su id."""
        eid = f"eq-{len(self.datos['equipo']) + 1}"
        self.datos["equipo"][eid] = {"id": eid, "correo": correo, "nombre": nombre, "contrasena_hash": contrasena_hash,
                                     "activo": activo, "version_sesion": version_sesion, "ultimo_acceso": None}
        return eid

    def responder(self, fragmento: str, filas):
        """Siempre que una consulta contenga `fragmento`, responde estas filas (lista de diccionarios)."""
        self.fijas.append((fragmento, filas))

    # ------------------------------------------------------------ conexión
    def instalar(self, monkeypatch, *modulos):
        """Reemplaza `obtener_conexion` en los módulos dados por una conexión a esta base falsa."""
        @contextmanager
        def prestar():
            yield Conexion(self)

        for modulo in modulos:
            monkeypatch.setattr(modulo, "obtener_conexion", prestar)

    def cursor(self):
        """Un cursor suelto (para probar funciones que reciben `cur`, como idempotencia.reservar)."""
        return Conexion(self).cursor()

    # ------------------------------------------------------------ para revisar en las pruebas
    def consultas_de(self, empieza: str):
        return [(s, p) for s, p in self.consultas if s.startswith(empieza)]

    def quitar_sesion(self):
        """Las consultas que no son de la sesión (la dependencia que lee el rol). Sirve para ver si se tocó el dato."""
        return [(s, p) for s, p in self.consultas if "version_sesion" not in s]


class Conexion:
    """Una transacción: trabaja sobre una copia y solo `commit()` la hace permanente."""

    def __init__(self, bd: BDFalsa):
        self.bd = bd
        self.trabajo = copy.deepcopy(bd.datos)

    def cursor(self):
        return Cursor(self)

    def commit(self):
        self.bd.datos = self.trabajo
        self.trabajo = copy.deepcopy(self.bd.datos)
        self.bd.confirmaciones += 1

    def rollback(self):
        self.trabajo = copy.deepcopy(self.bd.datos)
        self.bd.deshacer += 1

    def close(self):
        pass


class Cursor:
    def __init__(self, conexion: Conexion):
        self.con = conexion
        self.bd = conexion.bd
        self._filas = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        norm = _normal(sql)
        self.bd.consultas.append((norm, params))
        for fragmento, filas in self.bd.fijas:
            if fragmento in norm:
                self._filas = list(filas)
                return
        self._filas = self._simular(norm, params)

    def fetchone(self):
        return self._filas[0] if self._filas else None

    def fetchall(self):
        return list(self._filas)

    # ------------------------------------------------------------ lo que entiende esta base falsa
    def _simular(self, sql, p):
        t = self.con.trabajo
        bd = self.bd

        # --- sesión (dependencias.py)
        if sql.startswith("SELECT version_sesion, rol FROM usuarias"):
            fila = bd.sesiones.get(p[0])
            return [fila] if fila else []

        # --- idempotencia.py
        if sql.startswith("INSERT INTO operaciones_idempotentes"):
            uid, clave, operacion = p
            llave = (str(uid), clave)
            if llave in t["operaciones"]:
                return []                                   # ON CONFLICT DO NOTHING
            t["operaciones"][llave] = {"operacion": operacion, "respuesta": None}
            return [{"clave": clave}]
        if sql.startswith("SELECT operacion, respuesta FROM operaciones_idempotentes"):
            uid, clave = p
            return [dict(t["operaciones"][(str(uid), clave)])]
        if sql.startswith("UPDATE operaciones_idempotentes SET respuesta"):
            respuesta, uid, clave = p
            t["operaciones"][(str(uid), clave)]["respuesta"] = getattr(respuesta, "adapted", respuesta)
            return []

        # --- publicaciones.py (POST /publicaciones)
        if sql.startswith("SELECT id FROM categorias WHERE ambito"):
            cat = bd.categorias.get((p[0], p[1]))
            return [{"id": cat}] if cat else []
        if sql.startswith("INSERT INTO publicaciones"):
            campos = ("usuaria_id", "tipo", "categoria_id", "titulo", "descripcion", "precio", "nota_precio",
                      "opcion_entrega", "modalidad_servicio", "esquema_cobro", "costo_insumos", "horas_dedicacion",
                      "tiempo_elaboracion_horas", "zona_publica", "punto_entrega_cifrado", "estado")
            fila = dict(zip(campos, p))
            fila["id"] = f"pub-{len(t['publicaciones']) + 1}"
            t["publicaciones"].append(fila)
            return [{"id": fila["id"], "estado": fila["estado"]}]
        if sql.startswith("SELECT flores FROM eventos_progreso"):
            return []

        # --- retos_publicados.py (POST /retos)
        if sql.startswith("SELECT seudonimo, correo_verificado, estado FROM usuarias"):
            fila = bd.usuarias.get(p[0])
            return [fila] if fila else []
        if sql.startswith("SELECT 1 FROM categorias WHERE id"):
            return [{"?column?": 1}] if p[0] in bd.categorias_reto else []
        if sql.startswith("SELECT count(*) FILTER"):
            titulo, uid = p
            suyos = [r for r in t["retos"] if r["publicado_por"] == uid]
            vivos = [r for r in suyos if r["estado"] in ("en_revision", "abierto")]
            return [{"hoy": sum(1 for r in suyos if r["horas"] < 24),
                     "pendientes": len(vivos),
                     "repetido": any(r["titulo"].lower() == titulo.lower() for r in vivos)}]
        if sql.startswith("INSERT INTO retos"):
            uid, categoria_id, titulo, descripcion, compensacion, duracion, dificultad, habilidad, fecha = p
            fila = {"publicado_por": uid, "categoria_id": categoria_id, "titulo": titulo, "descripcion": descripcion,
                    "compensacion": compensacion, "duracion_min": duracion, "dificultad": dificultad,
                    "habilidad_requerida": habilidad, "fecha_limite": fecha, "estado": "en_revision", "horas": 0,
                    "id": f"reto-{len(t['retos']) + 1}"}
            t["retos"].append(fila)
            return [{"id": fila["id"]}]

        # --- retos_publicados.py (validar / rechazar entregas)
        if sql.startswith("SELECT a.id, a.estado, a.usuaria_id, r.titulo"):
            aid, uid = p
            a = t["aceptaciones"].get(aid)
            return [dict(a)] if a and a["duena"] == uid else []
        if sql.startswith("UPDATE reto_aceptaciones SET estado = 'validado'"):
            t["aceptaciones"][p[0]]["estado"] = "validado"
            t["flores"].setdefault(p[0], 5)                  # el trigger real da las flores UNA sola vez
            return []
        if sql.startswith("UPDATE reto_aceptaciones SET estado = 'aceptado'"):
            motivo, aid = p
            t["aceptaciones"][aid].update(estado="aceptado", motivo_rechazo=motivo)
            return []
        if sql.startswith("SELECT COALESCE(sum(flores)"):
            return [{"n": t["flores"].get(p[0], 0)}]

        # --- sesion_equipo.py y crear_integrante.py (migración 026)
        if sql.startswith("DELETE FROM equipo_intentos WHERE actualizado_en <"):
            for correo in [c for c, f in t["equipo_intentos"].items() if f["actualizado_en"] < p[0]]:
                del t["equipo_intentos"][correo]
            return []
        if sql.startswith("DELETE FROM equipo_intentos WHERE correo"):
            t["equipo_intentos"].pop(p[0], None)
            return []
        if sql.startswith("SELECT bloqueado_hasta FROM equipo_intentos"):
            fila = t["equipo_intentos"].get(p[0])
            return [{"bloqueado_hasta": fila["bloqueado_hasta"]}] if fila else []
        if sql.startswith("INSERT INTO equipo_intentos"):      # el INSERT ... ON CONFLICT de los fallos
            correo, ahora, maximo, hasta = p["correo"], p["ahora"], p["maximo"], p["hasta"]
            fila = t["equipo_intentos"].get(correo)
            if fila is None:
                t["equipo_intentos"][correo] = {"intentos": 1, "bloqueado_hasta": None, "actualizado_en": ahora}
            else:
                llega = fila["intentos"] + 1 >= maximo
                fila["intentos"] = 0 if llega else fila["intentos"] + 1
                fila["bloqueado_hasta"] = hasta if llega else fila["bloqueado_hasta"]
                fila["actualizado_en"] = ahora
            return []
        if sql.startswith("SELECT id, nombre, correo, contrasena_hash, activo, version_sesion FROM equipo"):
            return [dict(f) for f in t["equipo"].values() if f["correo"] == p[0]]
        if sql.startswith("SELECT id, correo, nombre, activo, version_sesion FROM equipo WHERE id"):
            return [dict(t["equipo"][p[0]])] if p[0] in t["equipo"] else []
        if sql.startswith("UPDATE equipo SET ultimo_acceso"):
            t["equipo"][p[1]]["ultimo_acceso"] = p[0]
            return []
        if sql.startswith("INSERT INTO equipo "):
            correo, nombre, hash_ = p
            if any(f["correo"] == correo for f in t["equipo"].values()):
                return []                                   # ON CONFLICT DO NOTHING
            eid = f"eq-{len(t['equipo']) + 1}"
            t["equipo"][eid] = {"id": eid, "correo": correo, "nombre": nombre, "contrasena_hash": hash_,
                                "activo": True, "version_sesion": 0, "ultimo_acceso": None}
            return [{"id": eid}]
        if sql.startswith("UPDATE equipo SET contrasena_hash"):
            hash_, correo = p
            for f in t["equipo"].values():
                if f["correo"] == correo:
                    f["contrasena_hash"], f["version_sesion"] = hash_, f["version_sesion"] + 1
                    return [{"id": f["id"]}]
            return []
        if sql.startswith("UPDATE equipo SET activo"):
            activo, correo = p
            for f in t["equipo"].values():
                if f["correo"] == correo:
                    f["activo"] = activo
                    return [{"id": f["id"]}]
            return []

        if sql.startswith(("UPDATE ", "DELETE ")):
            return []                                       # escrituras que la prueba solo quiere ver en `consultas`
        raise AssertionError(f"consulta no prevista en la base falsa: {sql} {p}")


def nuevo_uuid() -> str:
    return str(uuid.uuid4())


# ---------------------------------------------------------------- ayudas para armar las pruebas de rutas

def cabecera(uid: str, rol: str = "vendedora", **extra) -> dict:
    """Encabezados de una sesión real (token firmado con el secreto de pruebas) de una cuenta con ese rol."""
    import seguridad
    return {"Authorization": f"Bearer {seguridad.crear_token(uid, 'normal', rol, 0)}", **extra}


def cliente(*routers):
    """Un FastAPI chiquito con solo los routers dados y su cliente de pruebas."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    app = FastAPI()
    for r in routers:
        app.include_router(r)
    return TestClient(app)