-- 027 (issue 14.4a): el equipo revisa y cierra los reportes desde el panel.
--   nota_equipo  lo que el equipo anota al revisar, resolver o descartar (nadie más la ve; no se manda a nadie).
--   cerrado_en   cuándo se resolvió o descartó. Queda vacío mientras el reporte sigue abierto y también en los que
--                se cerraron a mano antes de esta migración (no se inventa una fecha que no se conoce).
-- No toca ningún dato existente. Se puede correr varias veces sin problema.
BEGIN;

ALTER TABLE reportes
    ADD COLUMN IF NOT EXISTS nota_equipo VARCHAR(500),
    ADD COLUMN IF NOT EXISTS cerrado_en  TIMESTAMPTZ;

COMMIT;
