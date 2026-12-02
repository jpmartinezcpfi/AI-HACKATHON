"""Tuni: a chat assistant that answers employees' questions about company loans (HR Manual 3.17).

Plug into any Flask app:
    from policy_chat import policy_chat_bp
    app.register_blueprint(policy_chat_bp)   # serves POST /policy-chat/ask
and include templates/policy_chat/widget.html plus its CSS and JS in the base template.
"""
from flask import Blueprint

policy_chat_bp = Blueprint(
    "policy_chat",
    __name__,
    url_prefix="/policy-chat",
    template_folder="templates",
    static_folder="static",
)

from . import routes  # noqa: E402,F401  (registers the views on the blueprint)
