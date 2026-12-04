"""Thin demo host standing in for the real HR app. It only wires config, logging and the blueprint."""
import logging

from flask import Flask, redirect, render_template, url_for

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

    from policy_chat import policy_chat_bp

    app.register_blueprint(policy_chat_bp)

    @app.get("/")
    def home():
        return redirect(url_for("loan_evaluator.index"))

    @app.get("/employee-portal/")
    def employee_portal():
        """Stands in for the employee-facing portal, where Tuni (the loan policy chatbot) lives."""
        return render_template("employee_portal.html")

    return app
