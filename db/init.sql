-- =====================================================================
--  CORE BANCARIO SIMULADO - estilo AS400 / IBM i
--  Librería: BANCOLIB
--  Convenciones AS400: nombres cortos, campos CHAR de ancho fijo,
--  fechas NUMERIC(8) AAAAMMDD, horas NUMERIC(6) HHMMSS, estados de 1 char.
-- =====================================================================

CREATE SCHEMA bancolib;
SET search_path TO bancolib;

-- ---------------------------------------------------------------------
-- PRDMAE - Maestro de productos
-- ---------------------------------------------------------------------
CREATE TABLE prdmae (
    prcod   CHAR(4)       PRIMARY KEY,   -- Código de producto
    prdesc  CHAR(40)      NOT NULL,      -- Descripción
    prtipo  CHAR(2)       NOT NULL,      -- AH=Ahorro CC=Corriente TC=Tarjeta CR=Crédito
    prtasa  NUMERIC(7,4)  NOT NULL       -- Tasa E.A. %
);

-- ---------------------------------------------------------------------
-- CLIMAE - Maestro de clientes
-- ---------------------------------------------------------------------
CREATE TABLE climae (
    clnum   NUMERIC(10)   PRIMARY KEY,   -- Número de cliente (CIF)
    cltdoc  CHAR(2)       NOT NULL,      -- Tipo doc: CC, CE, NI, PA
    clndoc  CHAR(15)      NOT NULL,      -- Número de documento
    clnom   CHAR(40)      NOT NULL,      -- Nombres
    clape   CHAR(40)      NOT NULL,      -- Apellidos
    clfnac  NUMERIC(8),                  -- Fecha nacimiento AAAAMMDD
    clsegm  CHAR(3)       NOT NULL,      -- Segmento: MAS, PRE, PYM
    clest   CHAR(1)       NOT NULL,      -- A=Activo I=Inactivo B=Bloqueado
    clfalt  NUMERIC(8)    NOT NULL,      -- Fecha de alta AAAAMMDD
    UNIQUE (cltdoc, clndoc)
);

-- ---------------------------------------------------------------------
-- CTAMAE - Maestro de cuentas / productos del cliente (saldos)
-- ---------------------------------------------------------------------
CREATE TABLE ctamae (
    ctnum   CHAR(16)       PRIMARY KEY,  -- Número de cuenta / producto
    ctcli   NUMERIC(10)    NOT NULL REFERENCES climae(clnum),
    ctprd   CHAR(4)        NOT NULL REFERENCES prdmae(prcod),
    ctmon   CHAR(3)        NOT NULL DEFAULT 'COP',
    ctsdis  NUMERIC(17,2)  NOT NULL DEFAULT 0,  -- Saldo disponible
    ctscon  NUMERIC(17,2)  NOT NULL DEFAULT 0,  -- Saldo contable
    ctcupo  NUMERIC(17,2)  NOT NULL DEFAULT 0,  -- Cupo (TC / crédito)
    ctdeud  NUMERIC(17,2)  NOT NULL DEFAULT 0,  -- Deuda (TC / crédito)
    ctest   CHAR(1)        NOT NULL DEFAULT 'A',-- A=Activa I=Inactiva E=Embargada C=Cancelada
    ctfape  NUMERIC(8)     NOT NULL             -- Fecha apertura AAAAMMDD
);
CREATE INDEX ctamae_cli ON ctamae(ctcli);

-- ---------------------------------------------------------------------
-- MOVHIS - Histórico de movimientos
-- ---------------------------------------------------------------------
CREATE TABLE movhis (
    mvseq   BIGSERIAL      PRIMARY KEY,
    mvcta   CHAR(16)       NOT NULL REFERENCES ctamae(ctnum),
    mvfec   NUMERIC(8)     NOT NULL,     -- Fecha AAAAMMDD
    mvhor   NUMERIC(6)     NOT NULL,     -- Hora HHMMSS
    mvcod   CHAR(3)        NOT NULL,     -- Código transacción
    mvdc    CHAR(1)        NOT NULL,     -- D=Débito C=Crédito
    mvval   NUMERIC(17,2)  NOT NULL,
    mvsdo   NUMERIC(17,2),               -- Saldo después del movimiento
    mvdesc  CHAR(40)       NOT NULL,
    mvref   CHAR(20),
    mvcan   CHAR(3)        NOT NULL      -- Canal: OFI, ATM, APP, WEB, POS, WAP
);
CREATE INDEX movhis_cta_fec ON movhis(mvcta, mvfec);

-- ---------------------------------------------------------------------
-- PAGMAE - Pagos y transferencias
-- ---------------------------------------------------------------------
CREATE TABLE pagmae (
    pgid    BIGSERIAL      PRIMARY KEY,
    pgcta   CHAR(16)       NOT NULL REFERENCES ctamae(ctnum), -- Cuenta origen
    pgtipo  CHAR(3)        NOT NULL,     -- BRB=Bre-B PSE ACH SVP=Servicios públicos
    pgdest  CHAR(34)       NOT NULL,     -- Cuenta / llave / convenio destino
    pgval   NUMERIC(17,2)  NOT NULL,
    pgest   CHAR(1)        NOT NULL,     -- A=Aprobado R=Rechazado P=Pendiente
    pgfec   NUMERIC(8)     NOT NULL,
    pghor   NUMERIC(6)     NOT NULL,
    pgref   CHAR(20)       NOT NULL,
    pgdesc  CHAR(40)
);
CREATE INDEX pagmae_cta ON pagmae(pgcta);

-- =====================================================================
--  DATOS DE PRUEBA
-- =====================================================================

INSERT INTO prdmae VALUES
 ('AH01', 'CUENTA DE AHORROS TRADICIONAL', 'AH',  0.2500),
 ('AH02', 'CUENTA DE AHORROS NOMINA',      'AH',  0.5000),
 ('CC01', 'CUENTA CORRIENTE',              'CC',  0.0000),
 ('TC01', 'TARJETA DE CREDITO CLASICA',    'TC', 28.5000),
 ('CR01', 'CREDITO DE LIBRE INVERSION',    'CR', 22.9000);

-- 50 clientes
INSERT INTO climae
SELECT 1000000000 + g,
       'CC',
       (52000000 + g * 7919)::text,
       (ARRAY['JUAN','MARIA','CARLOS','ANA','LUIS','LAURA','ANDRES','CAMILA','JORGE','VALENTINA'])[1 + g % 10],
       (ARRAY['GOMEZ','RODRIGUEZ','MARTINEZ','LOPEZ','GARCIA','PEREZ','SANCHEZ','RAMIREZ','TORRES','DIAZ'])[1 + (g * 3) % 10]
         || ' ' ||
       (ARRAY['CASTRO','MORENO','ROJAS','VARGAS','HERRERA','MEDINA','RUIZ','SUAREZ','ORTIZ','CALVO'])[1 + (g * 7) % 10],
       to_char(DATE '1965-01-01' + (g * 271) % 14000, 'YYYYMMDD')::numeric,
       (ARRAY['MAS','PRE','PYM'])[1 + g % 3],
       CASE WHEN g % 17 = 0 THEN 'I' ELSE 'A' END,
       to_char(DATE '2015-01-01' + (g * 97) % 3500, 'YYYYMMDD')::numeric
FROM generate_series(1, 50) g;

-- Cuenta de ahorros para todos
INSERT INTO ctamae (ctnum, ctcli, ctprd, ctfape)
SELECT '0011' || lpad(g::text, 12, '0'),
       1000000000 + g,
       CASE WHEN g % 4 = 0 THEN 'AH02' ELSE 'AH01' END,
       to_char(DATE '2016-01-01' + (g * 53) % 3000, 'YYYYMMDD')::numeric
FROM generate_series(1, 50) g;

-- Cuenta corriente para la mitad
INSERT INTO ctamae (ctnum, ctcli, ctprd, ctfape)
SELECT '0022' || lpad(g::text, 12, '0'),
       1000000000 + g, 'CC01',
       to_char(DATE '2017-01-01' + (g * 41) % 2800, 'YYYYMMDD')::numeric
FROM generate_series(2, 50, 2) g;

-- Tarjeta de crédito para un tercio
INSERT INTO ctamae (ctnum, ctcli, ctprd, ctcupo, ctdeud, ctsdis, ctscon, ctfape)
SELECT '4555' || lpad(g::text, 12, '0'),
       1000000000 + g, 'TC01',
       cupo, deuda, cupo - deuda, -deuda,
       to_char(DATE '2018-01-01' + (g * 37) % 2500, 'YYYYMMDD')::numeric
FROM (
  SELECT g,
         (2 + g % 9) * 1000000::numeric AS cupo,
         round((random() * (2 + g % 9) * 900000)::numeric, 2) AS deuda
  FROM generate_series(3, 50, 3) g
) t;

-- Crédito de libre inversión para algunos
INSERT INTO ctamae (ctnum, ctcli, ctprd, ctcupo, ctdeud, ctscon, ctfape)
SELECT '7700' || lpad(g::text, 12, '0'),
       1000000000 + g, 'CR01',
       monto, round(monto * (0.3 + random() * 0.6)::numeric, 2), 0,
       to_char(DATE '2023-01-01' + (g * 29) % 1000, 'YYYYMMDD')::numeric
FROM (SELECT g, (5 + g % 6) * 5000000::numeric AS monto FROM generate_series(5, 50, 5) g) t;

-- Movimientos para cuentas de ahorro y corriente (40 por cuenta)
WITH base AS MATERIALIZED (
  SELECT c.ctnum, n, random() AS r, random() AS r2, random() AS r3, random() AS r4
  FROM ctamae c CROSS JOIN generate_series(1, 40) n
  WHERE c.ctprd IN ('AH01', 'AH02', 'CC01')
)
INSERT INTO movhis (mvcta, mvfec, mvhor, mvcod, mvdc, mvval, mvdesc, mvref, mvcan)
SELECT ctnum,
       to_char(DATE '2026-05-01' + n * 4, 'YYYYMMDD')::numeric,
       (8 + floor(r3 * 12))::int * 10000 + floor(r4 * 60)::int * 100 + floor(r2 * 60)::int,
       CASE WHEN n = 1 THEN 'DEP' WHEN r < 0.20 THEN 'NOM' WHEN r < 0.30 THEN 'TRC'
            WHEN r < 0.55 THEN 'POS' WHEN r < 0.70 THEN 'ATM' WHEN r < 0.85 THEN 'TRD' ELSE 'PSP' END,
       CASE WHEN n = 1 OR r < 0.30 THEN 'C' ELSE 'D' END,
       CASE WHEN n = 1 THEN round((5000000 + r2 * 25000000)::numeric, 2)
            WHEN r < 0.20 THEN round((800000 + r2 * 2000000)::numeric, 2)
            WHEN r < 0.30 THEN round((20000 + r2 * 500000)::numeric, 2)
            ELSE round((5000 + r2 * 145000)::numeric, 2) END,
       CASE WHEN n = 1 THEN 'DEPOSITO INICIAL'
            WHEN r < 0.20 THEN 'ABONO NOMINA'
            WHEN r < 0.30 THEN 'TRANSFERENCIA RECIBIDA'
            WHEN r < 0.55 THEN (ARRAY['COMPRA EXITO','COMPRA RAPPI','COMPRA D1','COMPRA JUAN VALDEZ','COMPRA FALABELLA'])[1 + floor(r3 * 5)::int]
            WHEN r < 0.70 THEN 'RETIRO CAJERO'
            WHEN r < 0.85 THEN 'TRANSFERENCIA ENVIADA'
            ELSE (ARRAY['PAGO ENEL CODENSA','PAGO VANTI GAS','PAGO ACUEDUCTO','PAGO CLARO'])[1 + floor(r3 * 4)::int] END,
       'R' || lpad(floor(r4 * 1e12)::bigint::text, 12, '0'),
       CASE WHEN n = 1 THEN 'OFI' WHEN r < 0.20 THEN 'WEB' WHEN r < 0.55 AND r >= 0.30 THEN 'POS'
            WHEN r < 0.70 AND r >= 0.55 THEN 'ATM'
            ELSE (ARRAY['APP','WEB','WAP'])[1 + floor(r4 * 3)::int] END
FROM base;

-- Saldo después de cada movimiento (saldo acumulado)
UPDATE movhis m
SET mvsdo = s.saldo
FROM (
  SELECT mvseq,
         SUM(CASE WHEN mvdc = 'C' THEN mvval ELSE -mvval END)
           OVER (PARTITION BY mvcta ORDER BY mvfec, mvhor, mvseq) AS saldo
  FROM movhis
) s
WHERE m.mvseq = s.mvseq;

-- Saldos de las cuentas = suma de movimientos
UPDATE ctamae c
SET ctscon = x.s, ctsdis = x.s
FROM (
  SELECT mvcta, SUM(CASE WHEN mvdc = 'C' THEN mvval ELSE -mvval END) AS s
  FROM movhis GROUP BY mvcta
) x
WHERE c.ctnum = x.mvcta;

-- Algunas cuentas embargadas
UPDATE ctamae SET ctest = 'E', ctsdis = 0 WHERE ctnum IN ('0011000000000013', '0011000000000029');

-- Pagos (6 por cuenta de depósito)
WITH base AS MATERIALIZED (
  SELECT c.ctnum, (ARRAY['BRB','PSE','ACH','SVP'])[1 + floor(random() * 4)::int] AS tipo,
         random() AS r, random() AS r2, random() AS r3, random() AS r4
  FROM ctamae c CROSS JOIN generate_series(1, 6) g
  WHERE c.ctprd IN ('AH01', 'AH02', 'CC01')
)
INSERT INTO pagmae (pgcta, pgtipo, pgdest, pgval, pgest, pgfec, pghor, pgref, pgdesc)
SELECT ctnum, tipo,
       CASE tipo
         WHEN 'BRB' THEN '@llave' || lpad(floor(r * 99999)::int::text, 5, '0')
         WHEN 'PSE' THEN 'PSE-' || (ARRAY['DIAN','SECRETARIA MOVILIDAD','UNIVERSIDAD','EPS'])[1 + floor(r * 4)::int]
         WHEN 'ACH' THEN '0099' || lpad(floor(r * 1e12)::bigint::text, 12, '0')
         ELSE 'CONV-' || (ARRAY['ENEL','VANTI','EAAB','CLARO'])[1 + floor(r * 4)::int]
       END,
       round((10000 + r2 * 2000000)::numeric, 2),
       (ARRAY['A','A','A','A','R','P'])[1 + floor(r3 * 6)::int],
       to_char(DATE '2026-06-01' + floor(r4 * 160)::int, 'YYYYMMDD')::numeric,
       (8 + floor(r3 * 12))::int * 10000 + floor(r2 * 60)::int * 100,
       'PG' || lpad(floor(r4 * 1e14)::bigint::text, 14, '0'),
       CASE tipo WHEN 'BRB' THEN 'TRANSFERENCIA BRE-B' WHEN 'PSE' THEN 'PAGO PSE'
                 WHEN 'ACH' THEN 'TRANSFERENCIA ACH' ELSE 'PAGO SERVICIO PUBLICO' END
FROM base;

-- Usuario de solo lectura (útil para un asistente / RAG / MCP que solo consulta)
-- Sin contraseña en el código: se crea sin login y se habilita aparte, p. ej.
--   ALTER ROLE consulta LOGIN PASSWORD '<desde Key Vault / .env>';
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'consulta') THEN CREATE ROLE consulta NOLOGIN; END IF;
END $$;
GRANT USAGE ON SCHEMA bancolib TO consulta;
GRANT SELECT ON ALL TABLES IN SCHEMA bancolib TO consulta;
