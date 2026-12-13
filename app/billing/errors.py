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
