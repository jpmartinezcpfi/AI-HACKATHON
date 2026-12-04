TUNI_PARTS = ['id="tuni-panel"', 'data-ask-url="/policy-chat/ask"',
              "policy_chat/policy_chat.js", "policy_chat/policy_chat.css",
              "Loan policy helper · HR Manual 3.17",
              "How much can I borrow?", "Who can apply?", "What documents do I need?",
              "Based on the HR Manual (CPFI-HRM-OT-05). HR approves every loan. "
              "Please don't type personal details."]


def test_tuni_is_on_the_employee_portal(employee_client):
    r = employee_client.get("/")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert "Employee Portal" in html
    for needle in TUNI_PARTS:
        assert needle in html, needle


def test_employee_portal_is_a_full_page_chat(employee_client):
    html = employee_client.get("/").get_data(as_text=True)
    assert 'data-mode="page"' in html
    assert "Ask Tuni anything" in html
    assert 'class="tuni-starters"' in html  # the three big first questions
    assert 'class="tuni-more"' in html  # the other twelve, as small chips
    assert html.count('class="tuni-chip tuni-starter') == 3
    # the twelve drift slowly in three rows; each row is repeated once (hidden from screen readers and Tab) to loop
    assert html.count('class="tuni-marquee') == 3
    assert html.count('<button type="button" class="tuni-chip">') == 12
    assert html.count('<button type="button" class="tuni-chip" tabindex="-1">') == 12
    assert html.count('class="tuni-track-copy" aria-hidden="true"') == 3
    assert 'class="tuni-reassure"' in html  # the HR note sits at the top, as a reassurance
    assert "tuni-launcher" not in html  # no floating button: the chat is the page
    assert html.count("<h1") == 1


def test_floating_widget_still_has_its_launcher(employee_app):
    from flask import render_template
    with employee_app.test_request_context():
        html = render_template("policy_chat/widget.html")
    assert 'id="tuni-launcher"' in html and "Ask Tuni about company loans" in html
    assert 'data-mode="floating"' in html and "tuni-starters" not in html


def test_floating_tuni_can_be_made_bigger(employee_app):
    """The floating panel has a toggle button that makes it big (and back)."""
    from flask import render_template
    with employee_app.test_request_context():
        html = render_template("policy_chat/widget.html")
    assert 'class="tuni-expand"' in html and 'aria-pressed="false"' in html
    assert 'aria-label="Bigger chat"' in html


def test_hr_portal_has_floating_tuni(client):
    """The HR Portal shows Tuni as a floating button (bottom right) that opens a small chat panel."""
    html = client.get("/loan-evaluator/").get_data(as_text=True)
    assert "HR Portal" in html
    assert 'id="tuni-launcher"' in html and 'data-mode="floating"' in html
    assert "policy_chat.js" in html and "policy_chat.css" in html
    assert client.post("/policy-chat/ask", json={}).status_code != 404  # the HR app answers Tuni's questions too


def test_portals_are_separate(client, employee_client):
    hr = client.get("/loan-evaluator/").get_data(as_text=True)
    assert ">Employee Portal</a>" not in hr and 'href="/employee-portal' not in hr  # no link to the other portal
    assert client.get("/employee-portal/").status_code == 404
    employee = employee_client.get("/").get_data(as_text=True)
    assert ">HR Portal</a>" not in employee and 'href="/loan-evaluator' not in employee


def test_avatar_served(employee_client):
    r = employee_client.get("/policy-chat/static/policy_chat/tuni.svg")
    assert r.status_code == 200 and b"LOAN HELP" in r.data
    r.close()


def test_hr_portal_header_has_the_account_menu_and_greeting(client):
    html = client.get("/loan-evaluator/").get_data(as_text=True)
    assert 'id="hr-account"' in html and 'data-bs-toggle="dropdown"' in html
    for item in ("Profile", "Settings", "Log out"):
        assert f">{item}</a>" in html, item
    assert 'id="hr-greeting"' in html and 'id="hr-today"' in html


def test_hr_greeting_is_plain_text_with_a_role_pill(client):
    """No sun or moon icon: the greeting, a small pill with the role, and the date under it."""
    html = client.get("/loan-evaluator/").get_data(as_text=True)
    assert "hr-greeting-icon" not in html and "SUNSET" not in html
    assert '<span class="hr-role-pill">Human Resources</span>' in html


def test_header_leads_with_the_app_name_and_logo(client, employee_client):
    """Both headers: the Loan Evaluator logo and name first, the portal's name under it."""
    for web, url, portal in ((client, "/loan-evaluator/", "HR Portal"), (employee_client, "/", "Employee Portal")):
        html = web.get(url).get_data(as_text=True)
        assert 'class="hr-mark hr-logo"' in html
        assert '<span class="hr-app">Loan Evaluator</span>' in html
        assert f"{portal}</span>" in html and 'class="hr-portal-name"' in html
    hr = client.get("/loan-evaluator/").get_data(as_text=True)
    assert "Assess a loan" not in hr and 'class="hr-links"' not in hr  # HR has one page, so no page links


def test_account_button_shows_name_and_role(client, employee_client):
    """The account button: a soft avatar, the name with the role under it, after a thin divider."""
    hr = client.get("/loan-evaluator/").get_data(as_text=True)
    assert '<span class="hr-account-name">HR Officer</span>' in hr
    assert '<span class="hr-account-role">Human Resources</span>' in hr
    assert 'class="hr-divider"' in hr


def test_employee_portal_has_the_same_header(employee_client):
    html = employee_client.get("/").get_data(as_text=True)
    assert 'class="hr-header' in html and 'id="hr-account"' in html and 'data-bs-toggle="dropdown"' in html
    for item in ("Profile", "Settings", "Log out"):
        assert f">{item}</a>" in html, item
    assert 'class="hr-links"' not in html  # one page, so no page links (the chat is the page)
