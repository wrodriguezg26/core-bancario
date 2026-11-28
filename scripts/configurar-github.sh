#!/usr/bin/env bash
# =====================================================================
#  Configura el repositorio de GitHub para el flujo por ramas:
#   - rama develop, borrado automático de ramas fusionadas
#   - seguridad: secret scanning + push protection, alertas y parches de Dependabot
#   - entornos: dev (solo desde develop) y prod (solo desde main, con aprobación)
#   - rulesets: main y develop solo cambian por PR con todos los checks en verde
#  Requiere: gh auth login (con permiso de admin sobre el repo). Se puede repetir.
#
#  Uso:  REPO=usuario/core-bancario ./scripts/configurar-github.sh
#  Opcional: APROBACIONES_MAIN=1  APROBACIONES_DEVELOP=0  REVISOR_PROD=<usuario>
#  Si trabaja solo, use APROBACIONES_MAIN=0 (GitHub no deja aprobar su propio PR);
#  la puerta a producción sigue siendo la aprobación del entorno prod.
# =====================================================================
set -euo pipefail

REPO="${REPO:?Defina REPO=usuario/repositorio}"
APROBACIONES_MAIN="${APROBACIONES_MAIN:-1}"
APROBACIONES_DEVELOP="${APROBACIONES_DEVELOP:-0}"
REVISOR_PROD="${REVISOR_PROD:-$(gh api user -q .login)}"
REVISOR_ID=$(gh api "users/$REVISOR_PROD" -q .id)

paso () { printf '\n\033[1;34m==> %s\033[0m\n' "$*"; }

paso "Rama develop"
if ! gh api "repos/$REPO/git/ref/heads/develop" >/dev/null 2>&1; then
  SHA=$(gh api "repos/$REPO/git/ref/heads/main" -q .object.sha)
  gh api "repos/$REPO/git/refs" -f ref=refs/heads/develop -f sha="$SHA" >/dev/null
  echo "  + develop creada desde main"
else
  echo "  = develop ya existe"
fi

paso "Opciones del repositorio"
gh api -X PATCH "repos/$REPO" --silent \
  -F delete_branch_on_merge=true -F allow_rebase_merge=false \
  -F allow_squash_merge=true -F allow_merge_commit=true -F allow_auto_merge=true

paso "Seguridad del repositorio"
gh api -X PATCH "repos/$REPO" --silent --input - <<'EOF' || echo "  (secret scanning requiere repo público o GitHub Advanced Security)"
{ "security_and_analysis": {
    "secret_scanning": { "status": "enabled" },
    "secret_scanning_push_protection": { "status": "enabled" } } }
EOF
gh api -X PUT "repos/$REPO/vulnerability-alerts" --silent && echo "  ✔ alertas de Dependabot"
gh api -X PUT "repos/$REPO/automated-security-fixes" --silent && echo "  ✔ PRs automáticos de seguridad"

paso "Entornos de despliegue"
entorno () { # nombre rama json_extra
  gh api -X PUT "repos/$REPO/environments/$1" --silent --input - <<EOF
{ "deployment_branch_policy": { "protected_branches": false, "custom_branch_policies": true } $3 }
EOF
  # Solo la rama indicada puede desplegar a este entorno
  gh api "repos/$REPO/environments/$1/deployment-branch-policies" -f name="$2" -f type=branch --silent 2>/dev/null || true
  echo "  ✔ $1 <- $2"
}
entorno dev develop ""
entorno prod main ", \"reviewers\": [ { \"type\": \"User\", \"id\": $REVISOR_ID } ], \"prevent_self_review\": false, \"wait_timer\": 0"
echo "    prod requiere aprobación de @$REVISOR_PROD"

paso "Reglas de rama (rulesets)"
CHECKS='[
  {"context": "Secretos (gitleaks)"},
  {"context": "Lint (ruff)"},
  {"context": "Dependencias (pip-audit) (api)"},
  {"context": "Dependencias (pip-audit) (docs-portal)"},
  {"context": "Dependencias (pip-audit) (mcp)"},
  {"context": "Dependencias (pip-audit) (tests)"},
  {"context": "Revisión de dependencias del PR"},
  {"context": "IaC (bicep + trivy config)"},
  {"context": "Build, pruebas e imágenes"},
  {"context": "Política de ramas"},
  {"context": "analizar"}
]'
ruleset () { # nombre rama aprobaciones
  local cuerpo
  cuerpo=$(cat <<EOF
{
  "name": "$1", "target": "branch", "enforcement": "active",
  "conditions": { "ref_name": { "include": ["refs/heads/$2"], "exclude": [] } },
  "rules": [
    { "type": "deletion" },
    { "type": "non_fast_forward" },
    { "type": "pull_request", "parameters": {
        "required_approving_review_count": $3,
        "dismiss_stale_reviews_on_push": true,
        "require_code_owner_review": $( [ "$3" -gt 0 ] && echo true || echo false ),
        "require_last_push_approval": $( [ "$3" -gt 0 ] && echo true || echo false ),
        "required_review_thread_resolution": true } },
    { "type": "required_status_checks", "parameters": {
        "strict_required_status_checks_policy": true,
        "required_status_checks": $CHECKS } }
  ]
}
EOF
)
  local id
  id=$(gh api "repos/$REPO/rulesets" -q ".[] | select(.name==\"$1\") | .id")
  if [ -n "$id" ]; then
    gh api -X PUT "repos/$REPO/rulesets/$id" --input - --silent <<<"$cuerpo"; echo "  = $1 actualizado"
  else
    gh api -X POST "repos/$REPO/rulesets" --input - --silent <<<"$cuerpo"; echo "  + $1 creado"
  fi
}
ruleset "proteger-main" main "$APROBACIONES_MAIN"
ruleset "proteger-develop" develop "$APROBACIONES_DEVELOP"

cat <<EOF

✅ Repositorio configurado. Rama por defecto para trabajar: develop
   git fetch && git switch develop && git switch -c feature/mi-cambio
EOF
