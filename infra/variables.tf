variable "subscription_id" {
  type        = string
  description = "Startup-credit subscription id (az account show --query id -o tsv)."
}

variable "location" {
  type        = string
  description = "Region for the workload: needs Postgres Flexible B1ms and Azure OpenAI Standard quota on this subscription (az postgres flexible-server list-skus -l <region>)."
  default     = "northcentralus"
}

variable "registry_location" {
  type        = string
  description = "Region for the resource group and container registry. Kept separate so moving the workload does not rebuild the image."
  default     = "eastus2"
}

variable "prefix" {
  type    = string
  default = "hyperdiligence"
}

variable "image_tag" {
  type        = string
  description = "Tag in ACR to run. Set by scripts/azure_deploy.sh after az acr build."
  default     = "bootstrap"
}

variable "min_replicas" {
  type        = number
  description = "1 = always warm (~$22/mo); 0 = scale to zero (cold starts ~1 min while models load)."
  default     = 1
}

variable "alert_email" {
  type        = string
  description = "Where budget alerts go."
}

variable "budget_amount" {
  type    = number
  default = 200
}

variable "budget_start" {
  type        = string
  description = "First day of the budget period, RFC3339, must be the first of a month."
  default     = "2026-12-01T00:00:00Z"
}

variable "admin_ip" {
  type        = string
  description = "Optional public IP allowed to reach Postgres directly (for psql or local evals). Empty = none."
  default     = ""
}

variable "edgar_user_agent" {
  type        = string
  description = "SEC requires a descriptive User-Agent with contact info."
}

variable "chat_model_name" {
  type        = string
  description = "Azure OpenAI model for answers. gpt-4.1-mini retires 2027-04-14, after the planned teardown."
  default     = "gpt-4.1-mini"
}

variable "chat_model_version" {
  type    = string
  default = "2025-04-14"
}

variable "chat_capacity_k_tpm" {
  type        = number
  description = "Thousands of tokens per minute. 20 is plenty for a demo and keeps spend bounded."
  default     = 20
}
