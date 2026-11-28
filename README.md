# Core bancario simulado (estilo AS400) · SecureBank

PostgreSQL con tablas al estilo IBM i (librería `BANCOLIB`) + API REST (FastAPI) + portal de conocimiento
con aprobación de cuatro ojos + gateway MCP (MFA con TOTP y RAG) para agentes de watsonx Orchestrate.

> Proyecto académico: todos los datos son simulados.

## Arquitectura en Azure

```mermaid
flowchart LR
  C[Cliente: chat + Authenticator] --> W[watsonx Orchestrate]
  W -->|HTTPS + Bearer| M
  subgraph ACA[Azure Container Apps · VNet]
    M[mcp-ENV<br/>Gateway, MFA, RAG<br/>público]
    A[api-ENV<br/>API REST del core<br/>interno]
    D[docs-ENV<br/>Portal cuatro ojos<br/>público con login+TOTP]
    J[dbinit-ENV<br/>job]
  end
  M --> A --> P[(PostgreSQL Flexible<br/>privado · corebanco_ENV)]
  M --> D --> P
  J --> P
  KV[Key Vault] -.secretos.-> ACA
  ACR[ACR] -.imágenes.-> ACA
  M -.tarjeta con montos.-> C
```

El túnel de Cloudflare ya no hace falta: el MCP queda publicado con HTTPS por Container Apps.

## CI/CD por ramas

```mermaid
gitGraph
  commit id: "inicio"
  branch develop
  checkout develop
  branch feature/consulta-cdt
  commit id: "feat"
  checkout develop
  merge feature/consulta-cdt tag: "→ dev"
  checkout main
  merge develop tag: "→ prod (aprobación)"
  branch hotfix/otp
  commit id: "fix"
  checkout main
  merge hotfix/otp tag: "→ prod"
  checkout develop
  merge main
```

| Rama | Para qué | Cómo entra | Despliega a |
|---|---|---|---|
| `feature/*`, `fix/*` | trabajo diario | se crea desde `develop` | — (solo CI en el PR) |
| `develop` | integración | PR con CI en verde | **dev**, automático |
| `main` | producción | PR **solo** desde `develop` o `hotfix/*`, revisión + CI | **prod**, con aprobación manual |
| `hotfix/*` | urgencias en prod | se crea desde `main` y vuelve a `develop` | prod |

Cada PR pasa por: política de ramas · gitleaks · ruff (incluye reglas de seguridad) · pip-audit ·
dependency-review · CodeQL · Bicep + Trivy (IaC) · build + pruebas de integración · Trivy (imágenes).
El CD entra a Azure por OIDC (sin contraseñas), publica imágenes con SBOM, despliega con Bicep,
inicializa la BD y corre smoke tests. Rollback: *Run workflow* en CD con una etiqueta anterior.

Archivos: `.github/workflows/` · `infra/` · `scripts/bootstrap-azure.sh` · `scripts/configurar-github.sh`

## Correr localmente

```bash
cp .env.example .env        # ponga valores propios
docker compose run --rm --no-deps --entrypoint python mcp enrolar.py   # copie TOTP_SECRET a .env
docker compose up -d --build
cd tests && pip install -r requirements.txt && set -a && . ../.env && set +a && pytest -m integracion
```

| Servicio | URL |
|---|---|
| API + Swagger | http://localhost:8000/docs (header `x-api-key: $CORE_API_KEY`) |
| Portal cuatro ojos | http://localhost:8200 |
| MCP | http://localhost:8100/mcp (header `Authorization: Bearer $MCP_TOKEN`) |
| Adminer (opcional) | `docker compose --profile tools up -d adminer` → http://localhost:8080 |

Para regenerar los datos: `docker compose down -v && docker compose up -d`.

## Tablas (BANCOLIB)

| Tabla | Contenido |
|---|---|
| `PRDMAE` | Catálogo de productos (ahorros, corriente, TC, crédito) |
| `CLIMAE` | 50 clientes |
| `CTAMAE` | Cuentas/productos por cliente con saldos, cupo, deuda y estado |
| `MOVHIS` | Unos 40 movimientos por cuenta de depósito, con saldo posterior |
| `PAGMAE` | Pagos Bre-B, PSE, ACH y de servicios públicos |

Convenciones AS400: campos `CHAR` de ancho fijo, fechas `NUMERIC(8)` AAAAMMDD, horas `NUMERIC(6)` HHMMSS.

## Ejemplos

```bash
H="x-api-key: $CORE_API_KEY"
curl -H "$H" localhost:8000/clientes/CC/52007919
curl -H "$H" localhost:8000/clientes/1000000002/productos
curl -H "$H" localhost:8000/cuentas/0011000000000002/saldo
curl -H "$H" "localhost:8000/cuentas/0011000000000002/movimientos?desde=2026-08-01&limite=10"
curl -X POST -H "$H" -H 'Content-Type: application/json' localhost:8000/pagos \
  -d '{"cuenta_origen":"0011000000000002","tipo":"BRB","destino":"@llave12345","valor":50000}'
```

Cuentas embargadas para probar rechazos: `0011000000000013`, `0011000000000029`.
