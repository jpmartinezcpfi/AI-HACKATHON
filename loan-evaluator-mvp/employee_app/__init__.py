"""The Employee Portal: a separate app from the HR Portal, where employees ask Tuni (the loan policy
chatbot) about the Salary Loan and the Emergency Loan. It wires config, logging, Tuni and the shared header."""
import logging

from flask import Flask, render_template

from .config import Config


def create_app(config_object: type = Config) -> Flask:
    app = Flask(__name__)
    app.config.from_object(config_object)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    from policy_chat import policy_chat_bp
    from portal_shell import portal_shell_bp

    app.register_blueprint(policy_chat_bp)  # Tuni: POST /policy-chat/ask, plus its CSS, JS and avatar
    app.register_blueprint(portal_shell_bp)  # the header and sign-in page shared with the HR Portal
    app.config["PORTAL"] = {
        "name": "Employee Portal", "icon": "chat", "home": "employee_portal",
        "bubble": "Sign in and ask me anything about the Salary Loan and the Emergency Loan.",
        "lede": "Straight answers from the HR Manual, any time you need them. HR approves every loan.",
        "chips_label": "Questions Tuni can answer",
        "chips": ["How much can I borrow?", "Who can apply?", "What documents do I need?"],
        # the sign-in page's playful look: a yellow panel with a big Tuni, pill buttons, chat wording
        "look": "playful",
        "title": "Sign in to chat",
        "sub": "Ask about the Salary Loan and the Emergency Loan.",
        "go_label": "Start chatting with Tuni",
        "hello_sub": "Your loan helper. Straight answers from the HR Manual, any time. HR approves every loan.",
    }

    @app.get("/")
    def employee_portal():
        """The portal's home page: Tuni fills the page."""
        return render_template("employee_portal.html")

    return app
