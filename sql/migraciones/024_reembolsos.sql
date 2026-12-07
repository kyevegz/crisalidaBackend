-- 024 · Reembolsos (issue 13.10a)
-- Se puede correr más de una vez sin problema y no cambia datos existentes.
--
-- * `reembolsos`: la solicitud de la compradora y lo que se resolvió. Una solicitud pasa por
--     solicitado → aprobado → reembolsado     (o  solicitado → rechazado)
--   «aprobado» significa que una administradora la aceptó pero Stripe todavía no terminó (por ejemplo, Stripe falló y se
--   reintenta); mientras tanto el pago NO se transfiere a la vendedora (`pagos.reembolso_en_curso`, de la 023).
-- * `descuentos_vendedora`: lo que una vendedora le debe a Crisálida por un reembolso y que se descuenta de sus
--   siguientes pagos (la tarifa de la pasarela cuando ella falló, y el precio cuando ya no tenía saldo para revertir
--   la transferencia). El pago a la vendedora (liberacion.py) lo descuenta antes de transferir.
-- Todo en CENTAVOS. Aquí no se guarda ningún dato personal ni bancario de la compradora.
BEGIN;

CREATE TABLE IF NOT EXISTS reembolsos (
    id                         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    pago_id                    UUID NOT NULL REFERENCES pagos(id) ON DELETE CASCADE,
    pedido_id                  UUID NOT NULL REFERENCES pedidos(id) ON DELETE CASCADE,
    solicitante_id             UUID REFERENCES usuarias(id) ON DELETE SET NULL,
    motivo                     VARCHAR(20) NOT NULL,      -- lo que pidió la compradora
    detalle                    VARCHAR(500),              -- lo que escribió (opcional)
    estado                     VARCHAR(12) NOT NULL DEFAULT 'solicitado',
    causa                      VARCHAR(20),               -- lo que decidió la administradora al aprobar
    monto_reembolso_centavos   INTEGER,                   -- lo que se devuelve a la compradora
    tarifa_descontada_centavos INTEGER,                   -- tarifa de la pasarela que se le cobra a la vendedora (solo si ella falló)
    descuento_centavos         INTEGER,                   -- total que la vendedora le debe a Crisálida y se descuenta de sus pagos
    motivo_rechazo             VARCHAR(300),
    stripe_refund_id           VARCHAR(80),
    solicitado_en              TIMESTAMPTZ NOT NULL DEFAULT now(),
    aprobado_en                TIMESTAMPTZ,
    resuelto_en                TIMESTAMPTZ
);

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'reembolsos_motivo_ck') THEN
        ALTER TABLE reembolsos ADD CONSTRAINT reembolsos_motivo_ck
            CHECK (motivo IN ('arrepentimiento', 'falta_de_entrega'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'reembolsos_estado_ck') THEN
        ALTER TABLE reembolsos ADD CONSTRAINT reembolsos_estado_ck
            CHECK (estado IN ('solicitado', 'aprobado', 'rechazado', 'reembolsado'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'reembolsos_causa_ck') THEN
        ALTER TABLE reembolsos ADD CONSTRAINT reembolsos_causa_ck
            CHECK (causa IS NULL OR causa IN ('arrepentimiento', 'falla_vendedora'));
    END IF;
END $$;

-- Un pago solo puede tener una solicitud abierta a la vez (si se rechaza, la compradora puede pedir otra por otro motivo)
CREATE UNIQUE INDEX IF NOT EXISTS reembolsos_abierto_uq ON reembolsos (pago_id) WHERE estado IN ('solicitado', 'aprobado');
CREATE INDEX IF NOT EXISTS reembolsos_estado_idx ON reembolsos (estado, solicitado_en);
CREATE INDEX IF NOT EXISTS reembolsos_pedido_idx ON reembolsos (pedido_id);

CREATE TABLE IF NOT EXISTS descuentos_vendedora (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    vendedora_id     UUID NOT NULL REFERENCES usuarias(id) ON DELETE CASCADE,
    reembolso_id     UUID NOT NULL UNIQUE REFERENCES reembolsos(id) ON DELETE CASCADE,   -- uno por reembolso: no se descuenta dos veces
    monto_centavos   INTEGER NOT NULL CONSTRAINT descuentos_monto_ck CHECK (monto_centavos > 0),
    saldo_centavos   INTEGER NOT NULL CONSTRAINT descuentos_saldo_ck CHECK (saldo_centavos >= 0),   -- lo que falta por descontar
    creado_en        TIMESTAMPTZ NOT NULL DEFAULT now(),
    actualizado_en   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS descuentos_pendientes_idx ON descuentos_vendedora (vendedora_id, creado_en) WHERE saldo_centavos > 0;

COMMENT ON TABLE reembolsos IS 'Solicitudes de reembolso de las compradoras y su resolución (13.10).';
COMMENT ON COLUMN reembolsos.estado IS 'solicitado: esperando a una administradora · aprobado: aceptado, falta terminar con Stripe (se reintenta) · reembolsado: ya se devolvió · rechazado';
COMMENT ON COLUMN reembolsos.causa IS 'Lo que decidió la administradora: arrepentimiento (se devuelve el precio) o falla_vendedora (se devuelve el total y se le cobra la tarifa de la pasarela).';
COMMENT ON TABLE descuentos_vendedora IS 'Dinero que una vendedora debe a Crisálida por un reembolso y que se descuenta de sus siguientes pagos.';

COMMIT;