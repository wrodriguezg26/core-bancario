#!/usr/bin/env bash
# =====================================================================
#  Arranque de Azure (se corre UNA vez, desde Azure Cloud Shell - Bash).
#  Crea: grupo de recursos, plataforma compartida (platform.bicep), secretos
#  en Key Vault y la identidad OIDC que GitHub Actions usa para desplegar.
#  Se puede volver a correr sin dañar nada (reutiliza lo que ya existe).
#
#  Uso:
#    git clone https://github.com/<usuario>/core-bancario && cd core-bancario
#    GITHUB_REPO=<usuario>/core-bancario ./scripts/bootstrap-azure.sh
#  Opcionales: PREFIJO (corebank)  UBICACION (eastus2)
# =====================================================================
set -euo pipefail

GITHUB_REPO="${GITHUB_REPO:?Defina GITHUB_REPO=usuario/repositorio}"
PREFIJO="${PREFIJO:-corebank}"
UBICACION="${UBICACION:-eastus2}"
RG="rg-${PREFIJO}"
APP_NAME="gh-${PREFIJO}-cicd"

paso () { printf '\n\033[1;34m==> %s\033[0m\n' "$*"; }

SUB_ID=$(az account show --query id -o tsv)
TENANT_ID=$(az account show --query tenantId -o tsv)
ME=$(az ad signed-in-user show --query id -o tsv)
echo "Suscripción: $(az account show --query name -o tsv) ($SUB_ID)"

paso "1/6 Registrando proveedores de recursos (la primera vez tarda unos minutos)"
for p in Microsoft.App Microsoft.OperationalInsights Microsoft.ContainerRegistry \
         Microsoft.DBforPostgreSQL Microsoft.KeyVault Microsoft.Network Microsoft.ManagedIdentity; do
  az provider register --namespace "$p" --wait -o none && echo "  ✔ $p"
done

paso "2/6 Grupo de recursos $RG en $UBICACION"
az group create -n "$RG" -l "$UBICACION" -o none

paso "3/6 Plataforma compartida (ACR, Key Vault, VNet, PostgreSQL B1ms, Container Apps) ~10-15 min"
# Si ya existe el Key Vault con la contraseña de la BD, se reutiliza (no se cambia la clave)
KV_EXISTENTE=$(az keyvault list -g "$RG" --query "[0].name" -o tsv 2>/dev/null || true)
PG_PASS=""
if [ -n "$KV_EXISTENTE" ]; then
  PG_PASS=$(az keyvault secret show --vault-name "$KV_EXISTENTE" -n pg-admin-password --query value -o tsv 2>/dev/null || true)
fi
[ -n "$PG_PASS" ] || PG_PASS=$(openssl rand -hex 24)

OUT=$(az deployment group create -g "$RG" -n platform \
  --template-file infra/platform.bicep \
  --parameters prefijo="$PREFIJO" adminPrincipalId="$ME" pgAdminPassword="$PG_PASS" \
  --query properties.outputs -o json)
salida () { jq -r ".$1.value" <<<"$OUT"; }
KV=$(salida keyVaultName); ACR=$(salida acrName); PG_HOST=$(salida pgHost); PG_USER=$(salida pgAdminUser)
echo "  Key Vault: $KV   ACR: $ACR   PostgreSQL: $PG_HOST"

paso "4/6 Secretos en Key Vault (solo se crean si no existen)"
poner () { # nombre valor
  if az keyvault secret show --vault-name "$KV" -n "$1" -o none 2>/dev/null; then
    echo "  = $1 (ya existía)"
  else
    # El permiso RBAC recién creado puede tardar en propagarse: reintentar
    for i in 1 2 3 4 5 6 7 8 9 10; do
      az keyvault secret set --vault-name "$KV" -n "$1" --value "$2" -o none 2>/dev/null && { echo "  + $1"; return; }
      echo "    esperando permisos de Key Vault ($i/10)..."; sleep 20
    done
    echo "No se pudo escribir $1 en Key Vault"; exit 1
  fi
}
aleatorio () { openssl rand -hex 32; }
totp () { python3 -c "import base64,secrets;print(base64.b32encode(secrets.token_bytes(20)).decode().rstrip('='))"; }

poner pg-admin-password "$PG_PASS"
for ENTORNO in dev prod; do
  poner "$ENTORNO-database-url" "postgresql://$PG_USER:$PG_PASS@$PG_HOST:5432/corebanco_$ENTORNO?sslmode=require"
  poner "$ENTORNO-core-api-key" "$(aleatorio)"
  poner "$ENTORNO-docs-api-key" "$(aleatorio)"
  poner "$ENTORNO-mcp-token"    "$(aleatorio)"
  poner "$ENTORNO-totp-secret"  "$(totp)"
done

paso "5/6 Identidad OIDC para GitHub Actions (sin contraseñas)"
APP_ID=$(az ad app list --display-name "$APP_NAME" --query "[0].appId" -o tsv)
if [ -z "$APP_ID" ]; then
  APP_ID=$(az ad app create --display-name "$APP_NAME" --query appId -o tsv)
fi
az ad sp show --id "$APP_ID" -o none 2>/dev/null || az ad sp create --id "$APP_ID" -o none
SP_ID=$(az ad sp show --id "$APP_ID" --query id -o tsv)

# GitHub solo puede pedir token desde estas ramas y entornos de ESTE repositorio
federar () { # nombre  subject
  if az ad app federated-credential list --id "$APP_ID" --query "[?name=='$1']" -o tsv | grep -q .; then
    echo "  = $1"
  else
    az ad app federated-credential create --id "$APP_ID" -o none --parameters "{
      \"name\": \"$1\", \"issuer\": \"https://token.actions.githubusercontent.com\",
      \"subject\": \"$2\", \"audiences\": [\"api://AzureADTokenExchange\"] }"
    echo "  + $1 -> $2"
  fi
}
federar rama-develop  "repo:$GITHUB_REPO:ref:refs/heads/develop"
federar rama-main     "repo:$GITHUB_REPO:ref:refs/heads/main"
federar entorno-dev   "repo:$GITHUB_REPO:environment:dev"
federar entorno-prod  "repo:$GITHUB_REPO:environment:prod"

# Mínimo privilegio: solo sobre el grupo de recursos del proyecto (no la suscripción)
RG_ID=$(az group show -n "$RG" --query id -o tsv)
ACR_ID=$(az acr show -n "$ACR" --query id -o tsv)
asignar () { # rol scope
  az role assignment create --assignee-object-id "$SP_ID" --assignee-principal-type ServicePrincipal \
    --role "$1" --scope "$2" -o none 2>/dev/null || true
  echo "  ✔ $1"
}
asignar Contributor "$RG_ID"
asignar AcrPush "$ACR_ID"

paso "6/6 Variables del repositorio en GitHub"
declare -A VARS=(
  [AZURE_CLIENT_ID]="$APP_ID" [AZURE_TENANT_ID]="$TENANT_ID" [AZURE_SUBSCRIPTION_ID]="$SUB_ID"
  [AZURE_RG]="$RG" [PREFIJO]="$PREFIJO" [ACR_NAME]="$ACR"
)
if command -v gh >/dev/null && gh auth status >/dev/null 2>&1; then
  for k in "${!VARS[@]}"; do gh variable set "$k" --repo "$GITHUB_REPO" --body "${VARS[$k]}"; done
  echo "  ✔ Variables guardadas en $GITHUB_REPO"
else
  echo "  gh no está autenticado. Créelas en GitHub > Settings > Secrets and variables > Actions > Variables:"
  for k in "${!VARS[@]}"; do echo "    $k = ${VARS[$k]}"; done
fi

cat <<EOF

✅ Listo. Siguiente:
  • Enrolar Google Authenticator para dev (clave manual, "basado en tiempo"):
      az keyvault secret show --vault-name $KV -n dev-totp-secret --query value -o tsv
  • Token MCP para watsonx Orchestrate (dev):
      az keyvault secret show --vault-name $KV -n dev-mcp-token --query value -o tsv
  • Haga un PR de feature/* a develop: el CD desplegará dev.
EOF
