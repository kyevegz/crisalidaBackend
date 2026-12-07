-- 023 · Pago a la vendedora (issue 13.9)
-- Se puede correr más de una vez sin problema y no cambia datos existentes.
--
-- Agrega tres columnas a `pagos` para la tarea que transfiere el dinero a la vendedora:
--   reembolso_en_curso      mientras sea verdadera, el pago NO se transfiere. La enciende el proceso de reembolsos (13.10).
--   aviso_cuenta_en         cuándo se le avisó a la vendedora que su pago espera porque su cuenta de Stripe no está
--                           verificada (así se le avisa una sola vez por pago, no en cada corrida de la tarea).
--   liberacion_revisada_en  la última vez que la tarea revisó este pago y no pudo transferirlo todavía. La tarea revisa
--                           primero los que llevan más tiempo sin revisarse, para que unos pocos atorados no impidan
--                           que los demás se paguen.
BEGIN;

ALTER TABLE pagos ADD COLUMN IF NOT EXISTS reembolso_en_curso     BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE pagos ADD COLUMN IF NOT EXISTS aviso_cuenta_en        TIMESTAMPTZ;
ALTER TABLE pagos ADD COLUMN IF NOT EXISTS liberacion_revisada_en TIMESTAMPTZ;

COMMENT ON COLUMN pagos.reembolso_en_curso IS 'Verdadera mientras se procesa un reembolso: el pago no se transfiere a la vendedora (13.9/13.10).';
COMMENT ON COLUMN pagos.aviso_cuenta_en IS 'Cuándo se avisó a la vendedora que este pago espera porque su cuenta de Stripe no está verificada.';
COMMENT ON COLUMN pagos.liberacion_revisada_en IS 'Última vez que la tarea de liberación revisó este pago sin poder transferirlo todavía.';

-- La tarea busca pagos «pagado» ordenados por cuándo se revisaron y cuándo se pueden liberar.
CREATE INDEX IF NOT EXISTS pagos_por_liberar_orden_idx ON pagos (liberacion_revisada_en NULLS FIRST, retenido_hasta)
    WHERE estado = 'pagado';

COMMIT;

-- Para revisar después de correrla:
--   SELECT column_name FROM information_schema.columns
--    WHERE table_name = 'pagos' AND column_name IN ('reembolso_en_curso', 'aviso_cuenta_en', 'liberacion_revisada_en');   -- 3 filas