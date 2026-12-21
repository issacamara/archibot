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

variable "evaluation_daily_limit" {
  description = "Share of ask_daily_limit that the evaluation worker may use per UTC day (EVALUATION_DAILY_LIMIT; the rest stays for Ask). Must not exceed ask_daily_limit (checked in worker.tf)."
  type        = number
  default     = 150

  validation {
    condition     = var.evaluation_daily_limit >= 1 && floor(var.evaluation_daily_limit) == var.evaluation_daily_limit
    error_message = "evaluation_daily_limit must be an integer of at least 1."
  }
}

variable "evaluation_lease_ttl_seconds" {
  description = "Stage lease lifetime of the evaluation engine. Must equal archivist.engine.LEASE_TTL_S (600); tests/test_infra_worker_contract.py fails when they differ. The worker timeout and queue retry spacing are checked against it."
  type        = number
  default     = 600

  validation {
    condition     = var.evaluation_lease_ttl_seconds >= 60 && floor(var.evaluation_lease_ttl_seconds) == var.evaluation_lease_ttl_seconds
    error_message = "evaluation_lease_ttl_seconds must be an integer of at least 60."
  }
}

variable "worker_request_timeout_seconds" {
  description = "Cloud Run request timeout of the worker. Must be below evaluation_lease_ttl_seconds: the lease is not renewed during a provider call, so a longer request can lose its result as uncertain_attempt."
  type        = number
  default     = 540

  validation {
    condition     = var.worker_request_timeout_seconds >= 30 && var.worker_request_timeout_seconds <= 3600 && floor(var.worker_request_timeout_seconds) == var.worker_request_timeout_seconds
    error_message = "worker_request_timeout_seconds must be an integer from 30 to 3600."
  }
}

variable "tasks_retry_min_backoff_seconds" {
  description = "Cloud Tasks minimum retry spacing. Must exceed evaluation_lease_ttl_seconds so a 503 retry never meets a live lease."
  type        = number
  default     = 660

  validation {
    condition     = var.tasks_retry_min_backoff_seconds >= 1 && floor(var.tasks_retry_min_backoff_seconds) == var.tasks_retry_min_backoff_seconds
    error_message = "tasks_retry_min_backoff_seconds must be a positive integer."
  }
}

variable "tasks_retry_max_backoff_seconds" {
  description = "Cloud Tasks maximum retry spacing (at least the minimum)."
  type        = number
  default     = 3600

  validation {
    condition     = var.tasks_retry_max_backoff_seconds >= 1 && floor(var.tasks_retry_max_backoff_seconds) == var.tasks_retry_max_backoff_seconds
    error_message = "tasks_retry_max_backoff_seconds must be a positive integer."
  }
}

variable "heartbeat_stale_minutes" {
  description = "Minutes without a successful reconciliation before the stale-heartbeat alert fires (reconciliation runs every 5 minutes; keep at least 15)."
  type        = number
  default     = 20

  validation {
    condition     = var.heartbeat_stale_minutes >= 15 && var.heartbeat_stale_minutes <= 1440 && floor(var.heartbeat_stale_minutes) == var.heartbeat_stale_minutes
    error_message = "heartbeat_stale_minutes must be an integer from 15 to 1440."
  }
}
