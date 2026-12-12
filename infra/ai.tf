# Azure OpenAI for the answer step. Keyless: local auth is off and the app's
# managed identity gets "Cognitive Services OpenAI User", so no API key exists
# anywhere. Standard (regional) keeps prompts and completions in this region.
resource "azurerm_cognitive_account" "openai" {
  name                  = "oai-${local.name}-${random_string.sfx.result}"
  location              = azurerm_resource_group.main.location
  resource_group_name   = azurerm_resource_group.main.name
  kind                  = "OpenAI"
  sku_name              = "S0"
  custom_subdomain_name = "oai-${local.compact}-${random_string.sfx.result}"
  local_auth_enabled    = false
  tags                  = local.tags
}

resource "azurerm_cognitive_deployment" "chat" {
  name                 = "chat"
  cognitive_account_id = azurerm_cognitive_account.openai.id
  rai_policy_name      = "Microsoft.DefaultV2"

  model {
    format  = "OpenAI"
    name    = var.chat_model_name
    version = var.chat_model_version
  }

  sku {
    name     = "Standard"
    capacity = var.chat_capacity_k_tpm
  }
}

resource "azurerm_role_assignment" "app_openai" {
  scope                = azurerm_cognitive_account.openai.id
  role_definition_name = "Cognitive Services OpenAI User"
  principal_id         = azurerm_user_assigned_identity.app.principal_id
}
