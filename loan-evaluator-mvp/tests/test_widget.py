TUNI_PARTS = ['id="tuni-launcher"', 'id="tuni-panel"', 'data-ask-url="/policy-chat/ask"',
              "policy_chat/policy_chat.js", "policy_chat/policy_chat.css",
              "Ask Tuni about company loans",
              "Loan policy helper · HR Manual 3.17",
              "How much can I borrow?", "Who can apply?", "What documents do I need?",
              "Based on the HR Manual (CPFI-HRM-OT-05). HR approves every loan. "
              "Please don't type personal details."]


def test_tuni_is_on_the_employee_portal(client):
    r = client.get("/employee-portal/")
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert "Employee Portal" in html
    for needle in TUNI_PARTS:
        assert needle in html, needle


def test_tuni_is_not_on_the_hr_portal(client):
    html = client.get("/loan-evaluator/").get_data(as_text=True)
    assert "HR Portal" in html
    assert "tuni-launcher" not in html
    assert "policy_chat.js" not in html and "policy_chat.css" not in html


def test_portals_link_to_each_other(client):
    assert 'href="/employee-portal/"' in client.get("/loan-evaluator/").get_data(as_text=True)
    assert 'href="/"' in client.get("/employee-portal/").get_data(as_text=True)


def test_avatar_served(client):
    r = client.get("/policy-chat/static/policy_chat/tuni.svg")
    assert r.status_code == 200 and b"LOAN HELP" in r.data
    r.close()
