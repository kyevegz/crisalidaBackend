-- 020 · Pedidos y pagos con Stripe (issue 13.4)
-- Se puede correr más de una vez sin problema y no borra ni cambia datos existentes.
--
-- Qué hace
-- * EXTIENDE la tabla `pedidos` (no crea otra): ahora un pedido puede ser de una publicación O de un reto, y
--   puede ser de una compradora real (`usuarias`) además de los compradores de demo (`externos`).
-- * Crea la tabla `pagos`: cuánto cuesta, cuánto cobra Crisálida, qué tarifa cobra la pasarela, cuánto paga
--   la compradora y en qué punto está el dinero. Todo en CENTAVOS (enteros) para no arrastrar errores de redondeo.
-- * Actualiza el trigger de ventas para que un pedido de reto no sume flores de «venta» (los retos ya dan
--   flores cuando se validan).
--
-- Estados (la columna `estado` de cada tabla; también quedan en COMMENT ON COLUMN y en sql/README.md)
--   pedidos.estado  pendiente    esperando el pago.
--                   entregado    el pago se confirmó = entrega confirmada. El dinero aún puede estar retenido.
--                   completado   el dinero ya se liberó a la vendedora: cuenta como venta y suma flores.
--                   cancelado    se canceló antes de pagar.
--                   reembolsado  se devolvió el dinero a la compradora.
--                   vencido      la ficha de OXXO o de transferencia venció sin pago.
--                   fallido      el pago fue rechazado.
--                   en_custodia  (de antes; ya no se usa, se conserva para no tocar datos viejos).
--   pagos.estado    pendiente → pagado → liberado   (camino normal)
--                   pagado | liberado → reembolsado (se devolvió; si ya se había liberado se revierte la transferencia)
--                   pendiente → vencido | fallido
--   Camino normal de un pedido: pendiente → entregado (pago confirmado) → completado (pago liberado a la vendedora).
BEGIN;

-- ---------------------------------------------------------------------------
-- 1. pedidos: de publicación o de reto, de compradora real o de demo
-- ---------------------------------------------------------------------------
-- Las compradoras reales son filas de `usuarias` (rol 'compradora'), NO de `externos`: por eso `comprador_id`
-- (que apunta a externos) ya no puede ser obligatorio y se agrega `compradora_id`. Los pedidos de demo conservan
-- su `comprador_id` tal cual.
ALTER TABLE pedidos ALTER COLUMN comprador_id   DROP NOT NULL;
ALTER TABLE pedidos ALTER COLUMN publicacion_id DROP NOT NULL;

ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS compradora_id UUID REFERENCES usuarias(id) ON DELETE SET NULL;
ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS vendedora_id  UUID REFERENCES usuarias(id) ON DELETE SET NULL;
ALTER TABLE pedidos ADD COLUMN IF NOT EXISTS reto_id       UUID REFERENCES retos(id);

-- Los pedidos que ya existían quedan con su vendedora (la dueña de la publicación)
UPDATE pedidos pe SET vendedora_id = p.usuaria_id
  FROM publicaciones p
 WHERE p.id = pe.publicacion_id AND pe.vendedora_id IS NULL;

DO $$
BEGIN
    -- De una publicación O de un reto, nunca de las dos ni de ninguna
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'pedidos_origen_ck') THEN
        ALTER TABLE pedidos ADD CONSTRAINT pedidos_origen_ck
            CHECK (num_nonnulls(publicacion_id, reto_id) = 1);
    END IF;
    -- Comprador de demo O compradora real, no los dos (puede quedar vacío si la compradora borra su cuenta)
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'pedidos_comprador_ck') THEN
        ALTER TABLE pedidos ADD CONSTRAINT pedidos_comprador_ck
            CHECK (num_nonnulls(comprador_id, compradora_id) <= 1);
    END IF;
END $$;

-- Estados nuevos (se quita el CHECK de la 001 y se pone uno con los mismos estados de antes más los nuevos)
ALTER TABLE pedidos DROP CONSTRAINT IF EXISTS pedidos_estado_check;
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'pedidos_estado_ck') THEN
        ALTER TABLE pedidos ADD CONSTRAINT pedidos_estado_ck
            CHECK (estado IN ('pendiente', 'en_custodia', 'entregado', 'completado', 'cancelado',
                              'reembolsado', 'vencido', 'fallido'));
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS pedidos_vendedora_idx  ON pedidos (vendedora_id, estado);
CREATE INDEX IF NOT EXISTS pedidos_compradora_idx ON pedidos (compradora_id);
-- Un reto solo puede tener un pedido vivo a la vez
CREATE UNIQUE INDEX IF NOT EXISTS pedidos_reto_vivo_uq ON pedidos (reto_id)
    WHERE reto_id IS NOT NULL AND estado IN ('pendiente', 'entregado', 'completado');

COMMENT ON COLUMN pedidos.estado IS
    'pendiente: esperando pago · entregado: pago confirmado (entrega confirmada) · completado: dinero liberado a la vendedora (cuenta como venta) · cancelado: antes de pagar · reembolsado · vencido: ficha sin pagar · fallido: pago rechazado · en_custodia: ya no se usa';
COMMENT ON COLUMN pedidos.monto IS
    'Precio en pesos (como antes). Con pagos, la fuente de verdad son los centavos de la tabla pagos.';

-- ---------------------------------------------------------------------------
-- 2. pagos
-- ---------------------------------------------------------------------------
-- Montos en centavos (enteros). total = precio + comisión, y la base de datos lo exige.
-- El porcentaje de comisión NO está aquí: viene de la variable COMISION_PORCENTAJE del servidor (8 por defecto);
-- cada pago guarda el porcentaje que se aplicó, para que un cambio futuro no altere los pagos viejos.
-- Aquí NUNCA se guardan datos de identidad de las vendedoras ni datos de tarjeta: eso lo guarda Stripe.
CREATE TABLE IF NOT EXISTS pagos (
    id                        UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    pedido_id                 UUID NOT NULL REFERENCES pedidos(id) ON DELETE CASCADE,
    metodo                    VARCHAR(14) NOT NULL CHECK (metodo IN ('tarjeta', 'oxxo', 'transferencia')),
    estado                    VARCHAR(12) NOT NULL DEFAULT 'pendiente'
                              CONSTRAINT pagos_estado_ck
                              CHECK (estado IN ('pendiente', 'pagado', 'liberado', 'reembolsado', 'vencido', 'fallido')),
    precio_centavos           INTEGER NOT NULL CONSTRAINT pagos_precio_ck CHECK (precio_centavos > 0),
    comision_centavos         INTEGER NOT NULL CONSTRAINT pagos_comision_ck CHECK (comision_centavos >= 0),
    comision_porcentaje       NUMERIC(5,2) NOT NULL
                              CONSTRAINT pagos_porcentaje_ck CHECK (comision_porcentaje BETWEEN 0 AND 100),
    tarifa_pasarela_centavos  INTEGER CONSTRAINT pagos_tarifa_ck CHECK (tarifa_pasarela_centavos >= 0),
                                                       -- vacía hasta que Stripe informa lo que cobró
    total_centavos            INTEGER NOT NULL,
    CONSTRAINT pagos_total_ck CHECK (total_centavos = precio_centavos + comision_centavos),
    stripe_payment_intent_id  VARCHAR(80),
    stripe_charge_id          VARCHAR(80),
    stripe_transfer_id        VARCHAR(80),             -- el pago a la vendedora
    stripe_refund_id          VARCHAR(80),
    vence_en                  TIMESTAMPTZ,             -- fichas de OXXO y de transferencia
    pagado_en                 TIMESTAMPTZ,
    retenido_hasta            TIMESTAMPTZ,             -- el pago a la vendedora no sale antes de esta fecha
    liberado_en               TIMESTAMPTZ,
    reembolsado_en            TIMESTAMPTZ,
    creado_en                 TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Un mismo cobro de Stripe no puede registrarse dos veces
CREATE UNIQUE INDEX IF NOT EXISTS pagos_payment_intent_uq ON pagos (stripe_payment_intent_id)
    WHERE stripe_payment_intent_id IS NOT NULL;
-- Un pedido tiene un solo pago vivo a la vez (si uno vence o falla, se puede intentar otro)
CREATE UNIQUE INDEX IF NOT EXISTS pagos_pedido_vivo_uq ON pagos (pedido_id)
    WHERE estado IN ('pendiente', 'pagado', 'liberado');
CREATE INDEX IF NOT EXISTS pagos_pedido_idx ON pagos (pedido_id);
-- Para la tarea que libera los pagos retenidos
CREATE INDEX IF NOT EXISTS pagos_por_liberar_idx ON pagos (retenido_hasta) WHERE estado = 'pagado';

COMMENT ON TABLE pagos IS 'Dinero de cada pedido, en centavos. Los datos de identidad de las vendedoras los guarda Stripe, no esta tabla.';
COMMENT ON COLUMN pagos.estado IS
    'pendiente: esperando pago · pagado: pago confirmado, aún no liberado · liberado: transferido a la vendedora · reembolsado: devuelto a la compradora · vencido: ficha sin pagar · fallido: rechazado';
COMMENT ON COLUMN pagos.total_centavos IS 'Lo que paga la compradora: siempre precio + comisión.';
COMMENT ON COLUMN pagos.tarifa_pasarela_centavos IS 'Lo que cobra Stripe; la paga Crisálida con su comisión. Vacía hasta que Stripe la informa.';

-- ---------------------------------------------------------------------------
-- 3. Trigger de ventas: un pedido de reto no suma flores de «venta»
-- ---------------------------------------------------------------------------
-- Misma función de la 003; solo agrega «IF NEW.publicacion_id IS NOT NULL» (un pedido de reto no tiene
-- publicación, y los retos ya dan sus flores cuando se validan).
CREATE OR REPLACE FUNCTION registrar_venta_completada()
RETURNS TRIGGER AS $$
DECLARE
    v_usuaria UUID;
    v_flores  SMALLINT;
BEGIN
    IF NEW.estado = 'completado' AND OLD.estado IS DISTINCT FROM 'completado' THEN
        IF NEW.publicacion_id IS NOT NULL THEN
            SELECT usuaria_id INTO v_usuaria FROM publicaciones WHERE id = NEW.publicacion_id;
            SELECT flores INTO v_flores FROM reglas_recompensa WHERE clave = 'venta';

            INSERT INTO eventos_progreso (usuaria_id, tipo, referencia_id, flores, cuenta_para_nivel)
            VALUES (v_usuaria, 'venta', NEW.id, v_flores, TRUE)
            ON CONFLICT DO NOTHING;
        END IF;

        NEW.completado_en := COALESCE(NEW.completado_en, now());
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

COMMIT;

-- Para revisar después de correrla:
--   SELECT estado, count(*) FROM pedidos GROUP BY estado;                -- los mismos pedidos de antes
--   SELECT count(*) FROM pedidos WHERE vendedora_id IS NULL AND publicacion_id IS NOT NULL;   -- debe dar 0
--   SELECT count(*) FROM pagos;                                            -- 0 (todavía no se cobra nada)