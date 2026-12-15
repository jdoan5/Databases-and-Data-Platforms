# A $5 a month alarm. It watches the whole account, not just this project.
#
# Scoping a budget to project = aftershock needs `project` activated as a cost allocation tag, which is an account
# billing setting this project doesn't change (no tag in the account is activated). So the budget is account-wide
# and named to say so. The account's existing "My Zero-Spend Budget" is separate and left alone. Budgets without
# actions cost nothing.

resource "aws_budgets_budget" "monthly" {
  name         = "aftershock-account-wide-monthly"
  budget_type  = "COST"
  limit_amount = "5"
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 50
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_email_addresses = [var.budget_email]
  }

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    notification_type          = "ACTUAL"
    subscriber_email_addresses = [var.budget_email]
  }

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 100
    threshold_type             = "PERCENTAGE"
    notification_type          = "FORECASTED"
    subscriber_email_addresses = [var.budget_email]
  }
}
