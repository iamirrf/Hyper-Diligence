variable "subscription_id" {
  type        = string
  description = "Startup-credit subscription id (az account show --query id -o tsv)."
}

variable "location" {
  type        = string
  description = "Region that offers Postgres Flexible B1ms for this subscription (check before apply)."
  default     = "centralus"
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
