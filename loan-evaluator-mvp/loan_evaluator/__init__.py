"""Employee Loan Evaluator: salary card reader and loan assessment.

Plug into any Flask app:
    from loan_evaluator import loan_evaluator_bp
    app.register_blueprint(loan_evaluator_bp)   # serves /loan-evaluator/
"""
from flask import Blueprint

loan_evaluator_bp = Blueprint(
    "loan_evaluator",
    __name__,
    url_prefix="/loan-evaluator",
    template_folder="templates",
    static_folder="static",
)


@loan_evaluator_bp.record_once
def _load_loan_policy(state) -> None:
    """Read the loan policy when the app starts, so a broken policy file stops the app with a clear message
    instead of failing the first assessment."""
    from .policy import policy_from_config, policy_text_from_config

    policy_from_config(state.app.config)
    policy_text_from_config(state.app.config)


from . import routes  # noqa: E402,F401  (registers the views on the blueprint)
