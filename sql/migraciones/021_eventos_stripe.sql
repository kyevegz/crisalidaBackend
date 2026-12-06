-- 021 · Eventos de Stripe ya recibidos (issue 13.3)
-- Se puede correr más de una vez sin problema y no cambia datos existentes.
--
-- Stripe puede mandar el mismo aviso (webhook) más de una vez. Aquí se guarda el id de cada evento que ya se
-- procesó para no hacerlo dos veces. A propósito NO se guarda el contenido del evento: puede traer datos personales.
BEGIN;

CREATE TABLE IF NOT EXISTS eventos_stripe (
    id           VARCHAR(80) PRIMARY KEY,       -- el id del evento de Stripe, p. ej. evt_...
    tipo         VARCHAR(80) NOT NULL,          -- p. ej. payment_intent.succeeded
    recibido_en  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS eventos_stripe_recibido_idx ON eventos_stripe (recibido_en);

COMMENT ON TABLE eventos_stripe IS 'Ids de los avisos de Stripe ya procesados (para no procesar uno dos veces). No guarda su contenido.';

COMMIT;

-- Limpieza opcional (Stripe reintenta un aviso hasta por unos 3 días, así que conviene guardarlos al menos un mes):
-- DELETE FROM eventos_stripe WHERE recibido_en < now() - interval '90 days';