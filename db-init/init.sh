#!/bin/sh
# Idempotente: solo carga init.sql si el esquema BANCOLIB todavía no existe.
# Variables: PGHOST PGUSER PGPASSWORD PGDATABASE (PGSSLMODE=require en Azure)
set -eu
existe=$(psql -tAc "SELECT 1 FROM information_schema.schemata WHERE schema_name='bancolib'")
if [ "$existe" = "1" ]; then
  echo "BANCOLIB ya existe: no se hace nada."
else
  echo "Cargando init.sql..."
  psql -v ON_ERROR_STOP=1 -f /init.sql
  echo "Listo."
fi
