terraform {
  required_version = ">= 1.5"
  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "~> 4.20"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }
  # Local state on purpose: one operator, ~3-month lifetime, torn down by Mar 1.
  # infra/terraform.tfstate is git-ignored and holds the DB password: keep it private.
}

provider "azurerm" {
  features {
    key_vault {
      purge_soft_delete_on_destroy = true
    }
    resource_group {
      prevent_deletion_if_contains_resources = false
    }
  }
  subscription_id = var.subscription_id
  # Storage has shared keys disabled, so data-plane calls use Entra ID.
  storage_use_azuread = true
}
