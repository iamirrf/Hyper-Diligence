locals {
  image = "${azurerm_container_registry.main.login_server}/hyper-diligence:${var.image_tag}"

  # Same settings for the API and both jobs, so they always see the same corpus.
  common_env = {
    AZURE_CLIENT_ID             = azurerm_user_assigned_identity.app.client_id
    STORAGE_PROVIDER            = "azure_blob"
    AZURE_STORAGE_ACCOUNT       = azurerm_storage_account.main.name
    AZURE_STORAGE_CONTAINER     = azurerm_storage_container.raw.name
    EMBEDDING_PROVIDER          = "local"
    EMBEDDING_MODEL             = "sentence-transformers/all-MiniLM-L6-v2"
    EMBEDDING_DIMENSIONS        = "384"
    CHAT_PROVIDER               = "azure_openai"
    AZURE_OPENAI_ENDPOINT       = azurerm_cognitive_account.openai.endpoint
    AZURE_OPENAI_DEPLOYMENT     = azurerm_cognitive_deployment.chat.name
    RETRIEVAL_MODE              = "hybrid"
    EDGAR_USER_AGENT            = var.edgar_user_agent
    EDGAR_REQUEST_DELAY_SECONDS = "0.5"
  }

  # Role assignments must exist before the first revision tries to pull or read secrets.
  app_prereqs = [
    azurerm_role_assignment.app_acr_pull,
    azurerm_role_assignment.app_kv,
    azurerm_role_assignment.app_blob,
    azurerm_role_assignment.app_openai,
  ]
}

resource "azurerm_container_app" "api" {
  name                         = "ca-${local.name}-api"
  container_app_environment_id = azurerm_container_app_environment.main.id
  resource_group_name          = azurerm_resource_group.main.name
  revision_mode                = "Single"
  tags                         = local.tags

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.app.id]
  }

  registry {
    server   = azurerm_container_registry.main.login_server
    identity = azurerm_user_assigned_identity.app.id
  }

  secret {
    name                = "database-url"
    key_vault_secret_id = azurerm_key_vault_secret.database_url.versionless_id
    identity            = azurerm_user_assigned_identity.app.id
  }

  ingress {
    external_enabled = true
    target_port      = 8000
    transport        = "auto"
    traffic_weight {
      latest_revision = true
      percentage      = 100
    }
  }

  template {
    min_replicas = var.min_replicas
    max_replicas = 1 # hard cost ceiling; the in-process BM25 index also assumes one replica

    container {
      name   = "api"
      image  = local.image
      cpu    = 1
      memory = "2Gi"

      env {
        name        = "DATABASE_URL"
        secret_name = "database-url"
      }
      dynamic "env" {
        for_each = local.common_env
        content {
          name  = env.key
          value = env.value
        }
      }

      startup_probe {
        transport               = "HTTP"
        path                    = "/livez"
        port                    = 8000
        interval_seconds        = 5
        failure_count_threshold = 30
      }
      liveness_probe {
        transport = "HTTP"
        path      = "/livez"
        port      = 8000
      }
      readiness_probe {
        transport = "HTTP"
        path      = "/health"
        port      = 8000
      }
    }

    http_scale_rule {
      name                = "http"
      concurrent_requests = "10"
    }
  }

  depends_on = [local.app_prereqs]
}

# Jobs: run on demand with `az containerapp job start`.
resource "azurerm_container_app_job" "ingest" {
  name                         = "caj-${local.name}-ingest"
  location                     = azurerm_resource_group.main.location
  container_app_environment_id = azurerm_container_app_environment.main.id
  resource_group_name          = azurerm_resource_group.main.name
  replica_timeout_in_seconds   = 3600
  replica_retry_limit          = 0
  tags                         = local.tags

  manual_trigger_config {
    parallelism              = 1
    replica_completion_count = 1
  }

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.app.id]
  }

  registry {
    server   = azurerm_container_registry.main.login_server
    identity = azurerm_user_assigned_identity.app.id
  }

  secret {
    name                = "database-url"
    key_vault_secret_id = azurerm_key_vault_secret.database_url.versionless_id
    identity            = azurerm_user_assigned_identity.app.id
  }

  template {
    container {
      name    = "ingest"
      image   = local.image
      cpu     = 2
      memory  = "4Gi"
      command = ["sh", "-c", "python -m app.db --init && python -m app.ingest.pipeline --manifest app/ingest/corpus_manifest.json && python -m app.financials.run"]

      env {
        name        = "DATABASE_URL"
        secret_name = "database-url"
      }
      dynamic "env" {
        for_each = local.common_env
        content {
          name  = env.key
          value = env.value
        }
      }
    }
  }

  depends_on = [local.app_prereqs, azurerm_postgresql_flexible_server_firewall_rule.app_egress]
}

resource "azurerm_container_app_job" "evals" {
  name                         = "caj-${local.name}-evals"
  location                     = azurerm_resource_group.main.location
  container_app_environment_id = azurerm_container_app_environment.main.id
  resource_group_name          = azurerm_resource_group.main.name
  replica_timeout_in_seconds   = 1800
  replica_retry_limit          = 0
  tags                         = local.tags

  manual_trigger_config {
    parallelism              = 1
    replica_completion_count = 1
  }

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.app.id]
  }

  registry {
    server   = azurerm_container_registry.main.login_server
    identity = azurerm_user_assigned_identity.app.id
  }

  secret {
    name                = "database-url"
    key_vault_secret_id = azurerm_key_vault_secret.database_url.versionless_id
    identity            = azurerm_user_assigned_identity.app.id
  }

  template {
    container {
      name    = "evals"
      image   = local.image
      cpu     = 1
      memory  = "2Gi"
      command = ["sh", "-c", "python -m app.preflight --skip-s3 && python -m app.evals.run_evals --no-write"]

      env {
        name        = "DATABASE_URL"
        secret_name = "database-url"
      }
      dynamic "env" {
        for_each = local.common_env
        content {
          name  = env.key
          value = env.value
        }
      }
    }
  }

  depends_on = [local.app_prereqs, azurerm_postgresql_flexible_server_firewall_rule.app_egress]
}
