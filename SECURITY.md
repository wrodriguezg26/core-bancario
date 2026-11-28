# Seguridad

Proyecto académico (simulador). Controles del ciclo CI/CD:

| Control | Dónde |
|---|---|
| Secretos fuera del código (gitleaks en cada PR, `.env` ignorado, Key Vault en Azure) | `ci.yml`, `.gitignore`, `infra/` |
| SAST (CodeQL security-extended) | `codeql.yml` |
| Dependencias vulnerables (pip-audit, dependency-review, Dependabot) | `ci.yml`, `dependabot.yml` |
| Imágenes y IaC (Trivy) + SBOM y provenance en ACR | `ci.yml`, `cd.yml` |
| Ramas protegidas, PR obligatorio, revisión, checks verdes | `scripts/configurar-github.sh` |
| Aprobación manual para producción | entorno `prod` en GitHub |
| Azure sin contraseñas (OIDC) y mínimo privilegio | `scripts/bootstrap-azure.sh` |
| BD sin acceso público, API interna, contenedores sin root | `infra/`, Dockerfiles |

## Excepciones aceptadas

| Hallazgo | Por qué se acepta | Revisar |
|---|---|---|
| ChromaDB PYSEC-2026-311, -3813, -3814, -3815 (CVE-2026-45829/30/31/33) | Afectan el modo servidor HTTP de Chroma; el MCP lo usa embebido (`PersistentClient`) sin exponer su API. No hay versión corregida. | Cuando salga parche: quitar `--ignore-vuln` en `ci.yml` |

Para reportar una vulnerabilidad abra un *security advisory* privado en GitHub, no un issue público.
