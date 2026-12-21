variable "project_id" {
  description = "GCP project ID of this environment (dev-archibot or prod-archibot)."
  type        = string
}

variable "environment" {
  description = "Environment name (dev or prod). Prod additionally reads the dev Artifact Registry repository."
  type        = string

  validation {
    condition     = contains(["dev", "prod"], var.environment)
    error_message = "environment must be dev or prod."
  }
}

variable "region" {
  description = "Region for all regional resources."
  type        = string
  default     = "europe-west1"
}

variable "owner_email" {
  description = "Google account of the owner. Only IAP accessor besides the deployer SA. No default, never hard-coded."
  type        = string

  validation {
    condition     = can(regex("^[^@\\s]+@[^@\\s]+$", var.owner_email))
    error_message = "owner_email must be an email address."
  }
}

variable "image" {
  description = "Container image for the first apply only (placeholder). Later applies ignore image changes; the deploy workflow rolls digests."
  type        = string
  default     = "us-docker.pkg.dev/cloudrun/container/hello"
}

variable "primary_model_id" {
  description = "Primary generation model (free-tier Gemini API)."
  type        = string
  default     = "gemini-2.5-flash"
}

variable "fallback_model_id" {
  description = "Fallback generation model, used on quota, rate limit, 5xx or timeout."
  type        = string
  default     = "gemini-2.5-flash-lite"
}

variable "embedding_model_id" {
  description = "Single embedding model for index and queries. Changing it requires re-ingest."
  type        = string
  default     = "gemini-embedding-001"
}

variable "model_backend" {
  description = "gemini_api (free tier), openrouter (free OpenRouter models, ADR-008) or vertex (paid upgrade path only, ADR-007; not implemented in code)."
  type        = string
  default     = "gemini_api"

  validation {
    condition     = contains(["gemini_api", "openrouter", "vertex"], var.model_backend)
    error_message = "model_backend must be gemini_api, openrouter or vertex."
  }
}

variable "iap_oauth_client_id" {
  description = "ID of the IAP OAuth client the owner created in the console (custom client, no organisation). Empty until created."
  type        = string
  default     = ""
}

variable "ask_daily_limit" {
  description = "Maximum generation and judge calls per UTC day shared by Ask and the evaluation worker (Firestore counters; evaluation is capped at 150 of 200)."
  type        = number
  default     = 200

  validation {
    condition     = var.ask_daily_limit >= 1 && floor(var.ask_daily_limit) == var.ask_daily_limit
    error_message = "ask_daily_limit must be an integer of at least 1."
  }
}

variable "ask_min_score" {
  description = "Minimum retrieval cosine score for a passage to count as relevant (ASK_MIN_SCORE; BR-010 owner-trial tuning). Change it here and apply; a hand-edited service env is reverted by the next apply."
  type        = number
  default     = 0.30

  validation {
    condition     = var.ask_min_score >= 0 && var.ask_min_score <= 1
    error_message = "ask_min_score must be between 0 and 1."
  }
}

variable "ask_top_k" {
  description = "Number of passages retrieved per question (ASK_TOP_K; BR-010 owner-trial tuning)."
  type        = number
  default     = 8

  validation {
    condition     = var.ask_top_k >= 1 && var.ask_top_k <= 20 && floor(var.ask_top_k) == var.ask_top_k
    error_message = "ask_top_k must be an integer from 1 to 20."
  }
}

variable "prod_deployer_email" {
  description = "Prod deployer SA email (deployer@<prod project>.iam.gserviceaccount.com); granted reader on the dev repo. Used only when environment is dev."
  type        = string
  default     = ""

  validation {
    condition     = var.prod_deployer_email == "" || can(regex("^deployer@[a-z][a-z0-9-]{4,28}[a-z0-9]\\.iam\\.gserviceaccount\\.com$", var.prod_deployer_email))
    error_message = "prod_deployer_email must be empty or deployer@<project>.iam.gserviceaccount.com."
  }
}

variable "secrets_ready" {
  description = "Set true on the second apply, after the owner added a version to gemini-api-key and iap-oauth-client-secret. False keeps secret references and IAP settings out so the first apply succeeds."
  type        = bool
  default     = false
}
