"""Shared look for the two portals (HR Portal and Employee Portal), which run as separate apps.

Holds the header (logo tile, links and the Profile / Settings / Log out menu), its styles, and the sign-in
page with Tuni. Each app registers this blueprint and sets app.config["PORTAL"]:

    {"name": "HR Portal", "icon": "people" | "chat", "home": "<endpoint to open after signing in>",
     "bubble": "<what Tuni says>", "lede": "<line under the headline>",
     "chips_label": "<what the three cards are>", "chips": ["...", "...", "..."]}

Then it includes "_portal_header_styles.html" in <head> and "_portal_header.html" in <body> (see that file).

The sign-in is a DEMO: there are no user accounts yet, so a filled-in form (or the Microsoft button) simply
opens the portal. Nothing is stored and the password is never checked, logged or shown again. Before real
people use it, replace login_submit and login_microsoft with the company's sign-in (Microsoft Entra ID).
"""
import re

from flask import Blueprint, current_app, redirect, render_template, request, url_for

portal_shell_bp = Blueprint("portal_shell", __name__, template_folder="templates",
                            static_folder="static", static_url_path="/portal-shell/static")

EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")  # one @, a dot after it, no spaces


def _portal() -> dict:
    return current_app.config["PORTAL"]


def _home():
    return redirect(url_for(_portal()["home"]))


@portal_shell_bp.get("/login")
def login():
    return render_template("portal_login.html", portal=_portal(), email="", errors={})


@portal_shell_bp.post("/login")
def login_submit():
    email = (request.form.get("email") or "").strip()
    password = request.form.get("password") or ""
    errors = {}
    if not email:
        errors["email"] = "Enter your work email."
    elif not EMAIL.fullmatch(email):
        errors["email"] = "That doesn't look like an email address."
    if not password:
        errors["password"] = "Enter your password."
    if errors:
        return render_template("portal_login.html", portal=_portal(), email=email, errors=errors), 400
    return _home()


@portal_shell_bp.get("/auth/microsoft")
def login_microsoft():
    return _home()
