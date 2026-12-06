-- 022 · Cuentas de vendedoras en Stripe Connect (issue 13.5a)
-- Se puede correr más de una vez sin problema y no cambia datos existentes.
--
-- Para recibir dinero, cada vendedora se verifica con Stripe. Aquí se guarda SOLO el id de su cuenta conectada
-- y en qué punto de la verificación va. Nunca se guardan datos de identidad (nombre legal, CURP, RFC, cuenta
-- bancaria, documentos): eso lo captura y custodia Stripe en su propia página.
BEGIN;

CREATE TABLE IF NOT EXISTS cuentas_stripe (
    usuaria_id         UUID PRIMARY KEY REFERENCES usuarias(id) ON DELETE CASCADE,
    stripe_account_id  VARCHAR(80) NOT NULL UNIQUE,                 -- acct_...
    estado             VARCHAR(20) NOT NULL DEFAULT 'sin_verificar',
    evento_en          TIMESTAMPTZ,                                 -- fecha del último aviso de Stripe aplicado (evita que uno viejo pise a uno nuevo)
    creado_en          TIMESTAMPTZ NOT NULL DEFAULT now(),
    actualizado_en     TIMESTAMPTZ NOT NULL DEFAULT now()
);

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'cuentas_stripe_estado_ck') THEN
        ALTER TABLE cuentas_stripe ADD CONSTRAINT cuentas_stripe_estado_ck
            CHECK (estado IN ('sin_verificar', 'pendiente', 'verificada'));
    END IF;
END $$;

COMMENT ON TABLE cuentas_stripe IS 'Cuenta conectada de Stripe de cada vendedora: solo su id y el estado de su verificación. Sin datos de identidad.';
COMMENT ON COLUMN cuentas_stripe.estado IS 'sin_verificar (no ha terminado de dar sus datos) · pendiente (los dio y Stripe los revisa) · verificada (ya se le puede transferir dinero)';

COMMIT;