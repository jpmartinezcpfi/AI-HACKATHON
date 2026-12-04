"""Thin demo host standing in for the real HR app. It only wires config, logging and the blueprint."""
import logging

from flask import Flask, redirect, url_for

from .config import Config


def create_app(config_object: type = Config) -> Flask:
    app = Flask(__name__)
    app.config.from_object(config_object)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    from loan_evaluator import loan_evaluator_bp

    app.register_blueprint(loan_evaluator_bp)

    from portal_shell import portal_shell_bp

    app.register_blueprint(portal_shell_bp)  # the header and sign-in page shared with the Employee Portal

    from policy_chat import policy_chat_bp

    app.register_blueprint(policy_chat_bp)  # Tuni, floating in the corner: POST /policy-chat/ask
    app.config["PORTAL"] = {
        "name": "HR Portal", "icon": "people", "home": "home",
        "bubble": "Sign in to read salary cards and check loans with the Loan Evaluator.",
        "lede": "Read a payslip, see what an employee can borrow, and explain it in plain words. HR makes the final decision.",
        "chips_label": "What the Loan Evaluator does",
        "chips": ["Read a salary card", "Check the deduction limit", "Explain the verdict"],
    }

    @app.get("/")
    def home():
        return redirect(url_for("loan_evaluator.index"))

    return app
