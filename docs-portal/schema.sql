-- =====================================================================
--  Esquema KB: base de conocimiento con aprobación de cuatro ojos
--  Se ejecuta en cada arranque del portal (idempotente).
-- =====================================================================
CREATE EXTENSION IF NOT EXISTS unaccent;
CREATE SCHEMA IF NOT EXISTS kb;

-- Búsqueda en español sin tildes: "credito" encuentra "crédito"
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_ts_config c JOIN pg_namespace n ON n.oid = c.cfgnamespace
                 WHERE c.cfgname = 'es' AND n.nspname = 'kb') THEN
    CREATE TEXT SEARCH CONFIGURATION kb.es (COPY = pg_catalog.spanish);
    ALTER TEXT SEARCH CONFIGURATION kb.es
      ALTER MAPPING FOR hword, hword_part, word WITH public.unaccent, spanish_stem;
  END IF;
END $$;

CREATE TABLE IF NOT EXISTS kb.usuarios (
    usuario      TEXT PRIMARY KEY,
    nombre       TEXT NOT NULL,
    rol          TEXT NOT NULL CHECK (rol IN ('CARGADOR', 'APROBADOR')),
    pwd_hash     TEXT NOT NULL,
    totp_secret  TEXT NOT NULL,
    activo       BOOLEAN NOT NULL DEFAULT TRUE,
    creado_en    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS kb.documentos (
    id              BIGSERIAL PRIMARY KEY,
    titulo          TEXT NOT NULL,
    version         INT NOT NULL,
    descripcion     TEXT,
    archivo_nombre  TEXT NOT NULL,
    tipo            TEXT NOT NULL,
    tamano          INT NOT NULL,
    sha256          TEXT NOT NULL,
    contenido       BYTEA NOT NULL,
    texto           TEXT NOT NULL,
    estado          TEXT NOT NULL DEFAULT 'PENDIENTE'
                    CHECK (estado IN ('PENDIENTE', 'APROBADO', 'RECHAZADO', 'REEMPLAZADO')),
    subido_por      TEXT NOT NULL REFERENCES kb.usuarios(usuario),
    subido_en       TIMESTAMPTZ NOT NULL DEFAULT now(),
    revisado_por    TEXT REFERENCES kb.usuarios(usuario),
    revisado_en     TIMESTAMPTZ,
    comentario      TEXT,
    UNIQUE (titulo, version),
    -- Regla de cuatro ojos a nivel de base de datos
    CONSTRAINT cuatro_ojos CHECK (revisado_por IS NULL OR revisado_por <> subido_por),
    CONSTRAINT revision_completa CHECK (
        (estado = 'PENDIENTE' AND revisado_por IS NULL)
        OR (estado <> 'PENDIENTE' AND revisado_por IS NOT NULL AND revisado_en IS NOT NULL))
);

CREATE TABLE IF NOT EXISTS kb.fragmentos (
    id            BIGSERIAL PRIMARY KEY,
    documento_id  BIGINT NOT NULL REFERENCES kb.documentos(id) ON DELETE CASCADE,
    orden         INT NOT NULL,
    texto         TEXT NOT NULL,
    tsv           TSVECTOR GENERATED ALWAYS AS (to_tsvector('kb.es'::regconfig, texto)) STORED
);
CREATE INDEX IF NOT EXISTS fragmentos_tsv ON kb.fragmentos USING GIN (tsv);

CREATE TABLE IF NOT EXISTS kb.auditoria (
    id            BIGSERIAL PRIMARY KEY,
    fecha         TIMESTAMPTZ NOT NULL DEFAULT now(),
    usuario       TEXT,
    accion        TEXT NOT NULL,
    documento_id  BIGINT,
    detalle       TEXT
);

-- Roles a nivel de base: solo un CARGADOR sube y solo un APROBADOR revisa
CREATE OR REPLACE FUNCTION kb.validar_roles() RETURNS trigger AS $$
BEGIN
  IF TG_OP = 'INSERT' AND
     (SELECT rol FROM kb.usuarios WHERE usuario = NEW.subido_por) <> 'CARGADOR' THEN
    RAISE EXCEPTION 'Solo un usuario CARGADOR puede subir documentos';
  END IF;
  IF NEW.revisado_por IS NOT NULL AND NEW.estado IN ('APROBADO', 'RECHAZADO')
     AND (TG_OP = 'INSERT' OR OLD.estado = 'PENDIENTE') AND
     (SELECT rol FROM kb.usuarios WHERE usuario = NEW.revisado_por) <> 'APROBADOR' THEN
    RAISE EXCEPTION 'Solo un usuario APROBADOR puede revisar documentos';
  END IF;
  RETURN NEW;
END $$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS documentos_roles ON kb.documentos;
CREATE TRIGGER documentos_roles BEFORE INSERT OR UPDATE ON kb.documentos
  FOR EACH ROW EXECUTE FUNCTION kb.validar_roles();
