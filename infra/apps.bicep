// =====================================================================
//  APLICACIONES DE UN ENTORNO (dev o prod). Lo despliega el pipeline de CD
//  en cada merge, con la etiqueta de imagen que acaba de construir.
// =====================================================================
targetScope = 'resourceGroup'

@allowed([ 'dev', 'prod' ])
param entorno string

@description('Mismo prefijo usado en platform.bicep')
param prefijo string

@description('Etiqueta de las imágenes en ACR (hash del árbol de git)')
param imageTag string

param location string = resourceGroup().location

@description('IPs/CIDR que pueden abrir el portal de documentos. Vacío = cualquiera (tiene login + TOTP).')
param ipsPermitidasPortal array = []

@description('Fija el "mes vigente" de la demo (AAAA-MM). Vacío = mes actual')
param mesVigente string = ''

var sufijo = uniqueString(resourceGroup().id)
var tags = { proyecto: 'core-bancario', entorno: entorno, administradoPor: 'bicep' }

// ------------------------------------------------------------- Recursos compartidos (ya existen)
resource acr 'Microsoft.ContainerRegistry/registries@2023-07-01' existing = { name: 'acr${prefijo}${sufijo}' }
resource kv 'Microsoft.KeyVault/vaults@2023-07-01' existing = { name: 'kv-${prefijo}-${take(sufijo, 6)}' }
resource pg 'Microsoft.DBforPostgreSQL/flexibleServers@2024-08-01' existing = { name: 'pg-${prefijo}-${take(sufijo, 6)}' }
resource cae 'Microsoft.App/managedEnvironments@2024-03-01' existing = { name: 'cae-${prefijo}' }
resource idApps 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = { name: 'id-${prefijo}-apps' }

// Base de datos propia del entorno, en el servidor compartido
resource db 'Microsoft.DBforPostgreSQL/flexibleServers/databases@2024-08-01' = {
  parent: pg
  name: 'corebanco_${entorno}'
  properties: { charset: 'UTF8', collation: 'en_US.utf8' }
}

// ------------------------------------------------------------- Comunes
var registro = acr.properties.loginServer
var registries = [ { server: registro, identity: idApps.id } ]
var identidad = {
  type: 'UserAssigned'
  userAssignedIdentities: { '${idApps.id}': {} }
}
// Los secretos viven en Key Vault; la app solo guarda la referencia
func kvRef(kvUri string, nombre string, identityId string) object => {
  name: toLower(nombre)
  keyVaultUrl: '${kvUri}secrets/${nombre}'
  identity: identityId
}
var kvUri = kv.properties.vaultUri

var nApi = 'api-${entorno}'
var nDocs = 'docs-${entorno}'
var nMcp = 'mcp-${entorno}'
var urlMcp = 'https://${nMcp}.${cae.properties.defaultDomain}'

func sondas(puerto int, arranqueSeg int) array => [
  { type: 'Startup', httpGet: { path: '/health', port: puerto }, periodSeconds: 10, failureThreshold: arranqueSeg / 10 }
  { type: 'Liveness', httpGet: { path: '/health', port: puerto }, periodSeconds: 30 }
]

// ------------------------------------------------------------- API del core (solo interna)
resource api 'Microsoft.App/containerApps@2024-03-01' = {
  name: nApi
  location: location
  tags: tags
  identity: identidad
  properties: {
    environmentId: cae.id
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: { external: false, targetPort: 8000, transport: 'http' } // sin URL pública
      registries: registries
      secrets: [
        kvRef(kvUri, '${entorno}-database-url', idApps.id)
        kvRef(kvUri, '${entorno}-core-api-key', idApps.id)
      ]
    }
    template: {
      containers: [
        {
          name: 'api'
          image: '${registro}/core-api:${imageTag}'
          resources: { cpu: json('0.25'), memory: '0.5Gi' }
          env: [
            { name: 'DATABASE_URL', secretRef: toLower('${entorno}-database-url') }
            { name: 'API_KEY', secretRef: toLower('${entorno}-core-api-key') }
          ]
          probes: sondas(8000, 120)
        }
      ]
      scale: { minReplicas: 0, maxReplicas: 2 } // escala a cero: no consume crédito sin tráfico
    }
  }
  dependsOn: [ db ]
}

// ------------------------------------------------------------- Portal cuatro ojos (público, con login + TOTP)
resource docs 'Microsoft.App/containerApps@2024-03-01' = {
  name: nDocs
  location: location
  tags: tags
  identity: identidad
  properties: {
    environmentId: cae.id
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: true
        targetPort: 8200
        allowInsecure: false // solo HTTPS
        ipSecurityRestrictions: [for (ip, i) in ipsPermitidasPortal: { name: 'permitida-${i}', ipAddressRange: ip, action: 'Allow' }]
      }
      registries: registries
      secrets: [
        kvRef(kvUri, '${entorno}-database-url', idApps.id)
        kvRef(kvUri, '${entorno}-docs-api-key', idApps.id)
      ]
    }
    template: {
      containers: [
        {
          name: 'docs'
          image: '${registro}/core-docs:${imageTag}'
          resources: { cpu: json('0.25'), memory: '0.5Gi' }
          env: [
            { name: 'DATABASE_URL', secretRef: toLower('${entorno}-database-url') }
            { name: 'DOCS_API_KEY', secretRef: toLower('${entorno}-docs-api-key') }
          ]
          probes: sondas(8200, 120)
        }
      ]
      scale: { minReplicas: 0, maxReplicas: 1 }
    }
  }
  dependsOn: [ db ]
}

// ------------------------------------------------------------- Gateway MCP (reemplaza el túnel de Cloudflare)
resource mcp 'Microsoft.App/containerApps@2024-03-01' = {
  name: nMcp
  location: location
  tags: tags
  identity: identidad
  properties: {
    environmentId: cae.id
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: { external: true, targetPort: 8100, allowInsecure: false }
      registries: registries
      secrets: [
        kvRef(kvUri, '${entorno}-core-api-key', idApps.id)
        kvRef(kvUri, '${entorno}-docs-api-key', idApps.id)
        kvRef(kvUri, '${entorno}-mcp-token', idApps.id)
        kvRef(kvUri, '${entorno}-totp-secret', idApps.id)
      ]
    }
    template: {
      containers: [
        {
          name: 'mcp'
          image: '${registro}/core-mcp:${imageTag}'
          resources: { cpu: json('1.0'), memory: '2Gi' } // el modelo de embeddings necesita memoria
          env: [
            { name: 'CORE_API_URL', value: 'http://${nApi}' }
            { name: 'CORE_API_KEY', secretRef: toLower('${entorno}-core-api-key') }
            { name: 'DOCS_URL', value: 'http://${nDocs}' }
            { name: 'DOCS_API_KEY', secretRef: toLower('${entorno}-docs-api-key') }
            { name: 'MCP_TOKEN', secretRef: toLower('${entorno}-mcp-token') }
            { name: 'TOTP_SECRET', secretRef: toLower('${entorno}-totp-secret') }
            { name: 'PUBLIC_BASE_URL', value: urlMcp }
            { name: 'MES_VIGENTE', value: mesVigente }
            { name: 'EMBEDDINGS_PROVIDER', value: 'local' }
          ]
          probes: sondas(8100, 300)
        }
      ]
      // Máximo 1 réplica: sesiones MFA, intentos y anti-replay viven en memoria del proceso
      scale: { minReplicas: 0, maxReplicas: 1 }
    }
  }
}

// ------------------------------------------------------------- Job que carga BANCOLIB (idempotente)
resource dbInit 'Microsoft.App/jobs@2024-03-01' = {
  name: 'dbinit-${entorno}'
  location: location
  tags: tags
  identity: identidad
  properties: {
    environmentId: cae.id
    workloadProfileName: 'Consumption'
    configuration: {
      triggerType: 'Manual'
      replicaTimeout: 600
      replicaRetryLimit: 1
      manualTriggerConfig: { parallelism: 1, replicaCompletionCount: 1 }
      registries: registries
      secrets: [ kvRef(kvUri, 'pg-admin-password', idApps.id) ]
    }
    template: {
      containers: [
        {
          name: 'dbinit'
          image: '${registro}/core-dbinit:${imageTag}'
          resources: { cpu: json('0.25'), memory: '0.5Gi' }
          env: [
            { name: 'PGHOST', value: pg.properties.fullyQualifiedDomainName }
            { name: 'PGUSER', value: pg.properties.administratorLogin }
            { name: 'PGPASSWORD', secretRef: 'pg-admin-password' }
            { name: 'PGDATABASE', value: db.name }
            { name: 'PGSSLMODE', value: 'require' }
          ]
        }
      ]
    }
  }
}

output mcpUrl string = urlMcp
output docsUrl string = 'https://${docs.properties.configuration.ingress.fqdn}'
output dbInitJob string = dbInit.name
