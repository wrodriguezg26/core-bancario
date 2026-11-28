// =====================================================================
//  PLATAFORMA COMPARTIDA (se despliega una sola vez con scripts/bootstrap-azure.sh)
//  Pensada para la cuenta gratuita de Azure:
//   - 1 solo PostgreSQL Flexible B1ms (750 h/mes gratis 12 meses) con una BD por entorno
//   - 1 solo entorno de Container Apps (escala a cero) para dev y prod
//   - ACR Basic, Key Vault con RBAC, VNet con la BD sin acceso público
//  En un banco real dev y prod irían en suscripciones separadas.
// =====================================================================
targetScope = 'resourceGroup'

@description('Prefijo corto en minúsculas, p. ej. "corebank"')
@minLength(3)
@maxLength(12)
param prefijo string

param location string = resourceGroup().location

@description('Object ID de quien ejecuta el bootstrap (recibe permiso para escribir secretos en Key Vault)')
param adminPrincipalId string

@description('Usuario administrador de PostgreSQL')
param pgAdminUser string = 'pgadmin'

@secure()
@description('Contraseña del administrador de PostgreSQL (la genera el bootstrap)')
param pgAdminPassword string

var sufijo = uniqueString(resourceGroup().id)
var tags = { proyecto: 'core-bancario', administradoPor: 'bicep' }

// ------------------------------------------------------------- Observabilidad
resource logs 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: 'log-${prefijo}'
  location: location
  tags: tags
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: 30
    workspaceCapping: { dailyQuotaGb: json('0.15') } // tope diario para no gastar el crédito
  }
}

// ------------------------------------------------------------- Red
resource vnet 'Microsoft.Network/virtualNetworks@2024-01-01' = {
  name: 'vnet-${prefijo}'
  location: location
  tags: tags
  properties: {
    addressSpace: { addressPrefixes: [ '10.40.0.0/16' ] }
    subnets: [
      {
        name: 'snet-aca'
        properties: {
          addressPrefix: '10.40.0.0/23'
          delegations: [ { name: 'aca', properties: { serviceName: 'Microsoft.App/environments' } } ]
        }
      }
      {
        name: 'snet-pg'
        properties: {
          addressPrefix: '10.40.2.0/28'
          delegations: [ { name: 'pg', properties: { serviceName: 'Microsoft.DBforPostgreSQL/flexibleServers' } } ]
        }
      }
    ]
  }
}

resource dnsPg 'Microsoft.Network/privateDnsZones@2020-06-01' = {
  name: '${prefijo}.private.postgres.database.azure.com'
  location: 'global'
  tags: tags
}

resource dnsPgLink 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2020-06-01' = {
  parent: dnsPg
  name: 'vnet-link'
  location: 'global'
  properties: {
    registrationEnabled: false
    virtualNetwork: { id: vnet.id }
  }
}

// ------------------------------------------------------------- Identidad de las apps
// Una identidad administrada que las apps usan para bajar imágenes (AcrPull) y leer secretos.
resource idApps 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: 'id-${prefijo}-apps'
  location: location
  tags: tags
}

// ------------------------------------------------------------- Registro de imágenes
resource acr 'Microsoft.ContainerRegistry/registries@2023-07-01' = {
  name: 'acr${prefijo}${sufijo}'
  location: location
  tags: tags
  sku: { name: 'Basic' }
  properties: {
    adminUserEnabled: false // sin usuario/contraseña: solo identidades con RBAC
    anonymousPullEnabled: false
  }
}

var rolAcrPull = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '7f951dda-4ed3-4680-a7ca-43fe172d538d')
var rolKvSecretsUser = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '4633458b-17de-408a-b874-0445c86b69e6')
var rolKvSecretsOfficer = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'b86a8fe4-44ce-4948-aee5-eccb2c155cd7')

resource acrPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(acr.id, idApps.id, 'AcrPull')
  scope: acr
  properties: { roleDefinitionId: rolAcrPull, principalId: idApps.properties.principalId, principalType: 'ServicePrincipal' }
}

// ------------------------------------------------------------- Secretos
resource kv 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: 'kv-${prefijo}-${take(sufijo, 6)}'
  location: location
  tags: tags
  properties: {
    tenantId: subscription().tenantId
    sku: { family: 'A', name: 'standard' }
    enableRbacAuthorization: true
    enableSoftDelete: true
    softDeleteRetentionInDays: 7
    publicNetworkAccess: 'Enabled' // el bootstrap escribe desde Cloud Shell; las apps leen con su identidad
  }
}

resource kvAppsRead 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(kv.id, idApps.id, 'KvSecretsUser')
  scope: kv
  properties: { roleDefinitionId: rolKvSecretsUser, principalId: idApps.properties.principalId, principalType: 'ServicePrincipal' }
}

resource kvAdminWrite 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(kv.id, adminPrincipalId, 'KvSecretsOfficer')
  scope: kv
  properties: { roleDefinitionId: rolKvSecretsOfficer, principalId: adminPrincipalId, principalType: 'User' }
}

// ------------------------------------------------------------- PostgreSQL (privado)
resource pg 'Microsoft.DBforPostgreSQL/flexibleServers@2024-08-01' = {
  name: 'pg-${prefijo}-${take(sufijo, 6)}'
  location: location
  tags: tags
  sku: { name: 'Standard_B1ms', tier: 'Burstable' } // el tamaño incluido en la cuenta gratuita
  properties: {
    version: '16'
    administratorLogin: pgAdminUser
    administratorLoginPassword: pgAdminPassword
    storage: { storageSizeGB: 32, autoGrow: 'Disabled' }
    backup: { backupRetentionDays: 7, geoRedundantBackup: 'Disabled' }
    highAvailability: { mode: 'Disabled' }
    network: {
      delegatedSubnetResourceId: '${vnet.id}/subnets/snet-pg'
      privateDnsZoneArmResourceId: dnsPg.id
      publicNetworkAccess: 'Disabled'
    }
  }
  dependsOn: [ dnsPgLink ]
}

// El portal de documentos usa la extensión unaccent: hay que permitirla en Azure
resource pgExtensiones 'Microsoft.DBforPostgreSQL/flexibleServers/configurations@2024-08-01' = {
  parent: pg
  name: 'azure.extensions'
  properties: { value: 'UNACCENT', source: 'user-override' }
}

// ------------------------------------------------------------- Entorno de Container Apps
resource cae 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: 'cae-${prefijo}'
  location: location
  tags: tags
  properties: {
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: logs.properties.customerId
        sharedKey: logs.listKeys().primarySharedKey
      }
    }
    vnetConfiguration: {
      infrastructureSubnetId: '${vnet.id}/subnets/snet-aca'
      internal: false // solo las apps con ingress externo quedan publicadas
    }
    workloadProfiles: [ { name: 'Consumption', workloadProfileType: 'Consumption' } ]
  }
}

output acrName string = acr.name
output acrLoginServer string = acr.properties.loginServer
output keyVaultName string = kv.name
output keyVaultUri string = kv.properties.vaultUri
output pgServerName string = pg.name
output pgHost string = pg.properties.fullyQualifiedDomainName
output pgAdminUser string = pgAdminUser
output environmentName string = cae.name
output identityName string = idApps.name
