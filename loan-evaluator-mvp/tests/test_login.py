"""The sign-in page both portals share (portal_shell). A demo: it checks the form is filled in, never the
password, and never sends the password back in a page."""
import pytest


@pytest.fixture(params=["employee", "hr"])
def portal(request, client, employee_client):
    """Each test runs on both portals: (test client, the portal's name)."""
    return (employee_client, "Employee Portal") if request.param == "employee" else (client, "HR Portal")


def test_login_page_shows_tuni_and_both_ways_to_sign_in(portal):
    web, name = portal
    r = web.get("/login")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert "<h1" in html
    assert "portal_shell/tuni.svg" in html  # Tuni on the left panel
    assert "Sign in with Microsoft" in html and 'href="/auth/microsoft"' in html
    assert '<label class="lg-label" for="lg-email">Email</label>' in html
    assert '<label class="lg-label" for="lg-password">Password</label>' in html
    assert 'type="password"' in html and 'autocomplete="current-password"' in html
    assert 'id="lg-toggle"' in html and 'aria-label="Show password"' in html
    assert "Entra" not in html  # no security claim the demo can't back up


def test_hr_sign_in_keeps_its_look(client):
    html = client.get("/login").get_data(as_text=True)
    assert "Sign in</h1>" in html and "Use your work account to open the HR Portal." in html
    assert "Sign in with email" in html
    assert 'class="lg lg-playful"' not in html and '<div class="lg">' in html


def test_employee_sign_in_is_the_playful_chat_look(employee_client):
    """Employee Portal: a yellow panel with a big Tuni and tilted question chips, pill buttons, chat wording."""
    html = employee_client.get("/login").get_data(as_text=True)
    assert 'class="lg lg-playful"' in html
    assert "Hi! I&#39;m Tuni.</p>" in html or "Hi! I'm Tuni.</p>" in html
    assert "Sign in to chat</h1>" in html
    assert "Ask about the Salary Loan and the Emergency Loan." in html
    assert "Start chatting with Tuni" in html
    assert "HR approves every loan" in html  # the reassurance stays
    assert html.count('class="lg-chip') == 2  # two questions around Tuni


def test_sign_in_shows_the_product_and_the_portal(portal):
    """Both portals: top left, the Loan Evaluator name and logo. Above the form, a badge naming the portal."""
    web, name = portal
    html = web.get("/login").get_data(as_text=True)
    assert 'class="lg-mark lg-logo"' in html and ">Loan Evaluator</span>" in html
    assert '<p class="lg-portal">' in html and f"{name}</p>" in html


def test_each_portal_has_its_own_words(client, employee_client):
    hr = client.get("/login").get_data(as_text=True)
    employee = employee_client.get("/login").get_data(as_text=True)
    assert "Read a salary card" in hr and "Read a salary card" not in employee  # HR's work stays on HR's page
    assert "Salary Loan and the Emergency Loan" in employee


def test_tuni_avatar_is_served_by_both(portal):
    web, _ = portal
    r = web.get("/portal-shell/static/portal_shell/tuni.svg")
    assert r.status_code == 200 and b"LOAN HELP" in r.data
    r.close()


def test_email_sign_in_goes_to_the_portal(portal):
    web, _ = portal
    r = web.post("/login", data={"email": "juan@centurypacific.com.ph", "password": "anything"})
    assert r.status_code == 302 and r.headers["Location"] == "/"


def test_microsoft_sign_in_goes_to_the_portal(portal):
    web, _ = portal
    r = web.get("/auth/microsoft")
    assert r.status_code == 302 and r.headers["Location"] == "/"


def test_sign_in_asks_for_both_fields_and_keeps_the_email(portal):
    web, _ = portal
    r = web.post("/login", data={"email": "", "password": ""})
    assert r.status_code == 400
    html = r.get_data(as_text=True)
    assert "Enter your work email." in html and "Enter your password." in html
    r = web.post("/login", data={"email": "not-an-email", "password": "secret-pass"})
    html = r.get_data(as_text=True)
    assert r.status_code == 400 and "That doesn&#39;t look like an email address." in html
    assert 'value="not-an-email"' in html  # the email stays filled in
    assert "secret-pass" not in html  # the password never comes back


def test_log_out_goes_to_the_sign_in_page(client, employee_client):
    for html in (employee_client.get("/").get_data(as_text=True),
                 client.get("/loan-evaluator/").get_data(as_text=True)):
        assert 'href="/login">' in html and "Log out</a>" in html
