"""Employee Loan Evaluator: salary card reader.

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

from . import routes  # noqa: E402,F401  (registers the views on the blueprint)
