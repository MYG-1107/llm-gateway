"""Billing and budget domain errors."""


class BillingError(Exception):
    status_code = 503
    error_code = "billing_error"
    public_message = "The gateway could not reserve or reconcile usage."


class ModelPricingNotConfigured(BillingError):
    status_code = 503
    error_code = "model_pricing_not_configured"
    public_message = "Pricing is not configured for the selected provider and model."


class TeamBudgetExceeded(BillingError):
    status_code = 429
    error_code = "team_budget_exceeded"
    public_message = "The team's daily or monthly AI spending budget has been exhausted."



class TeamProviderPolicyViolation(BillingError):
    status_code = 403
    error_code = "team_provider_policy_violation"
    public_message = (
        "This team's provider policy no longer permits the requested route or cached response."
    )


class TeamUsagePolicyViolation(BillingError):
    status_code = 403
    error_code = "team_usage_policy_violation"
    public_message = "The team's updated usage or feature policy no longer permits this request."


class ModelPolicyViolation(BillingError):
    status_code = 403
    error_code = "model_policy_violation"
    public_message = "The provider/model policy no longer permits this request."


class ModelPolicyViolation(BillingError):
    status_code = 403
    error_code = "model_policy_violation"
    public_message = "The provider/model policy no longer permits this request."


class IdempotencyKeyConflict(BillingError):
    status_code = 409
    error_code = "idempotency_key_payload_mismatch"
    public_message = (
        "This Idempotency-Key was already used with a different request payload."
    )


class IdempotencyRequestInProgress(BillingError):
    status_code = 409
    error_code = "idempotency_request_in_progress"
    public_message = (
        "A request using this Idempotency-Key is still being processed. Retry with the same key."
    )


class IdempotencyKeyAlreadyUsed(BillingError):
    status_code = 409
    error_code = "idempotency_key_already_used"
    public_message = (
        "This Idempotency-Key belongs to a request that did not complete successfully. "
        "Use a new key for a new attempt."
    )
