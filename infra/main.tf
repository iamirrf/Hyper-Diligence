data "azurerm_client_config" "current" {}

resource "random_string" "sfx" {
  length  = 5
  upper   = false
  special = false
}

resource "random_password" "pg" {
  length  = 32
  special = false # keeps the connection URL free of characters that need escaping
}

locals {
  name    = var.prefix
  compact = replace(var.prefix, "-", "")
  tags    = { project = "hyper-diligence", teardown_by = "2027-03-01" }
}

resource "azurerm_resource_group" "main" {
  name     = "rg-${local.name}-prod"
  location = var.registry_location
  tags     = local.tags
}

resource "azurerm_log_analytics_workspace" "main" {
  name                = "log-${local.name}-${var.location}"
  location            = var.location
  resource_group_name = azurerm_resource_group.main.name
  sku                 = "PerGB2018"
  retention_in_days   = 30
  daily_quota_gb      = 0.5 # hard cap on log spend
  tags                = local.tags
}

resource "azurerm_container_registry" "main" {
  name                = "acr${local.compact}${random_string.sfx.result}"
  location            = var.registry_location
  resource_group_name = azurerm_resource_group.main.name
  sku                 = "Basic"
  admin_enabled       = false
  tags                = local.tags
}

resource "azurerm_storage_account" "main" {
  name                            = "st${local.compact}${random_string.sfx.result}"
  location                        = var.location
  resource_group_name             = azurerm_resource_group.main.name
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  min_tls_version                 = "TLS1_2"
  shared_access_key_enabled       = false
  allow_nested_items_to_be_public = false
  tags                            = local.tags
}

resource "azurerm_role_assignment" "deployer_blob" {
  scope                = azurerm_storage_account.main.id
  role_definition_name = "Storage Blob Data Owner"
  principal_id         = data.azurerm_client_config.current.object_id
}

resource "azurerm_storage_container" "raw" {
  name                  = "raw-filings"
  storage_account_id    = azurerm_storage_account.main.id
  container_access_type = "private"
  depends_on            = [azurerm_role_assignment.deployer_blob]
}

resource "azurerm_user_assigned_identity" "app" {
  name                = "id-${local.name}-app"
  location            = var.location
  resource_group_name = azurerm_resource_group.main.name
  tags                = local.tags
}

resource "azurerm_role_assignment" "app_acr_pull" {
  scope                = azurerm_container_registry.main.id
  role_definition_name = "AcrPull"
  principal_id         = azurerm_user_assigned_identity.app.principal_id
}

resource "azurerm_role_assignment" "app_blob" {
  scope                = azurerm_storage_account.main.id
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = azurerm_user_assigned_identity.app.principal_id
}

resource "azurerm_key_vault" "main" {
  name                       = "kv-${substr(local.compact, 0, 12)}-${random_string.sfx.result}"
  location                   = var.location
  resource_group_name        = azurerm_resource_group.main.name
  tenant_id                  = data.azurerm_client_config.current.tenant_id
  sku_name                   = "standard"
  rbac_authorization_enabled = true
  purge_protection_enabled   = false # allows a clean purge at teardown
  soft_delete_retention_days = 7
  tags                       = local.tags
}

resource "azurerm_role_assignment" "deployer_kv" {
  scope                = azurerm_key_vault.main.id
  role_definition_name = "Key Vault Secrets Officer"
  principal_id         = data.azurerm_client_config.current.object_id
}

resource "azurerm_role_assignment" "app_kv" {
  scope                = azurerm_key_vault.main.id
  role_definition_name = "Key Vault Secrets User"
  principal_id         = azurerm_user_assigned_identity.app.principal_id
}

resource "azurerm_postgresql_flexible_server" "main" {
  name                          = "psql-${local.name}-${random_string.sfx.result}"
  location                      = var.location
  resource_group_name           = azurerm_resource_group.main.name
  version                       = "16"
  sku_name                      = "B_Standard_B1ms"
  storage_mb                    = 32768
  backup_retention_days         = 7
  administrator_login           = "hdadmin"
  administrator_password        = random_password.pg.result
  public_network_access_enabled = true # firewall admits Azure services only (see rule below)
  tags                          = local.tags

  lifecycle {
    ignore_changes = [zone, high_availability]
  }
}

resource "azurerm_postgresql_flexible_server_configuration" "extensions" {
  name      = "azure.extensions"
  server_id = azurerm_postgresql_flexible_server.main.id
  value     = "VECTOR"
}

resource "azurerm_postgresql_flexible_server_database" "app" {
  name      = "hyper_diligence"
  server_id = azurerm_postgresql_flexible_server.main.id
  charset   = "UTF8"
  collation = "en_US.utf8"
}

resource "azurerm_key_vault_secret" "database_url" {
  name         = "database-url"
  key_vault_id = azurerm_key_vault.main.id
  value        = "postgresql://hdadmin:${random_password.pg.result}@${azurerm_postgresql_flexible_server.main.fqdn}:5432/${azurerm_postgresql_flexible_server_database.app.name}?sslmode=require"
  depends_on   = [azurerm_role_assignment.deployer_kv]
}

resource "azurerm_container_app_environment" "main" {
  name                       = "cae-${local.name}"
  location                   = var.location
  resource_group_name        = azurerm_resource_group.main.name
  log_analytics_workspace_id = azurerm_log_analytics_workspace.main.id
  tags                       = local.tags

  lifecycle {
    ignore_changes = [workload_profile] # Azure adds the default Consumption profile
  }
}

# Consumption Container Apps environments egress from a large shared pool
# (184 addresses in North Central US), and Postgres applies firewall rules
# one at a time, so per-IP rules are impractical. This is Azure's standard
# "allow Azure services" rule (0.0.0.0): connections still need TLS and the
# Key Vault-held password. Next step: VNet integration + private endpoint.
resource "azurerm_postgresql_flexible_server_firewall_rule" "azure_services" {
  name             = "allow-azure-services"
  server_id        = azurerm_postgresql_flexible_server.main.id
  start_ip_address = "0.0.0.0"
  end_ip_address   = "0.0.0.0"
}

resource "azurerm_postgresql_flexible_server_firewall_rule" "admin" {
  count            = var.admin_ip == "" ? 0 : 1
  name             = "admin"
  server_id        = azurerm_postgresql_flexible_server.main.id
  start_ip_address = var.admin_ip
  end_ip_address   = var.admin_ip
}

resource "azurerm_consumption_budget_resource_group" "main" {
  name              = "budget-${local.name}"
  resource_group_id = azurerm_resource_group.main.id
  amount            = var.budget_amount
  time_grain        = "Annually" # one pot for the whole credit window, not monthly resets

  time_period {
    start_date = var.budget_start
  }

  dynamic "notification" {
    for_each = [30, 60, 80] # $60 / $120 / $160 of $200
    content {
      enabled        = true
      threshold      = notification.value
      operator       = "GreaterThanOrEqualTo"
      threshold_type = "Actual"
      contact_emails = [var.alert_email]
    }
  }

  notification {
    enabled        = true
    threshold      = 100
    operator       = "GreaterThanOrEqualTo"
    threshold_type = "Forecasted"
    contact_emails = [var.alert_email]
  }
}
