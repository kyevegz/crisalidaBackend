-- 13.11a: la vendedora entrega su trabajo (texto y/o un archivo) y quien publicó el reto lo revisa.
-- Cada vez que entrega se guarda una fila nueva (numero 1, 2, 3...): si la rechazan y vuelve a entregar, lo anterior se conserva.
-- El archivo vive AQUÍ, en la base (BYTEA), y solo se baja por una ruta con sesión; no hay ninguna URL pública.
-- Es seguro correrla más de una vez.
BEGIN;

CREATE TABLE IF NOT EXISTS reto_entregas (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    aceptacion_id  UUID NOT NULL REFERENCES reto_aceptaciones(id) ON DELETE CASCADE,
    numero         SMALLINT NOT NULL CHECK (numero >= 1),
    texto          VARCHAR(2000),
    archivo_nombre VARCHAR(100),
    archivo_tipo   VARCHAR(100),
    archivo_datos  BYTEA,
    enviada_en     TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (aceptacion_id, numero),
    CONSTRAINT entrega_con_algo CHECK (texto IS NOT NULL OR archivo_datos IS NOT NULL),
    CONSTRAINT entrega_archivo_completo CHECK (
        (archivo_datos IS NULL AND archivo_nombre IS NULL AND archivo_tipo IS NULL)
        OR (archivo_datos IS NOT NULL AND archivo_nombre IS NOT NULL AND archivo_tipo IS NOT NULL
            AND octet_length(archivo_datos) BETWEEN 1 AND 2097152))
);

-- Un reto no puede pasar a «entregado» sin una entrega nueva (la del intento actual = rechazos + 1), venga de donde venga el UPDATE.
-- Lo que ya estaba «entregado» antes de esta migración no se toca.
CREATE OR REPLACE FUNCTION exigir_entrega_al_entregar() RETURNS trigger AS $$
BEGIN
    IF NEW.estado = 'entregado' AND OLD.estado IS DISTINCT FROM 'entregado'
       AND NOT EXISTS (SELECT 1 FROM reto_entregas e WHERE e.aceptacion_id = NEW.id AND e.numero = NEW.rechazos + 1) THEN
        RAISE EXCEPTION 'Una entrega necesita un texto o un archivo' USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_exigir_entrega ON reto_aceptaciones;
CREATE TRIGGER trg_exigir_entrega
BEFORE UPDATE OF estado ON reto_aceptaciones
FOR EACH ROW EXECUTE FUNCTION exigir_entrega_al_entregar();

COMMIT;
