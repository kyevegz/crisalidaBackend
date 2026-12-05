-- 019 · Moderación de publicaciones (issue 12.12)
-- Se puede correr más de una vez sin problema.
-- El estado 'rechazado' ya existía en publicaciones; faltaba guardar el motivo y cuándo se revisó.
BEGIN;
ALTER TABLE publicaciones ADD COLUMN IF NOT EXISTS motivo_rechazo VARCHAR(300);
ALTER TABLE publicaciones ADD COLUMN IF NOT EXISTS revisado_en TIMESTAMPTZ;
-- para listar rápido lo que espera revisión (los más viejos primero)
CREATE INDEX IF NOT EXISTS publicaciones_en_revision_idx ON publicaciones (creada_en) WHERE estado = 'en_revision';
COMMIT;