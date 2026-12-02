def test_widget_on_page(client):
    html = client.get("/loan-evaluator/").get_data(as_text=True)
    for needle in ['id="tuni-launcher"', 'id="tuni-panel"', 'data-ask-url="/policy-chat/ask"',
                   "policy_chat/policy_chat.js", "policy_chat/policy_chat.css",
                   "Ask Tuni about company loans",
                   "Loan policy helper · HR Manual 3.17",
                   "How much can I borrow?", "Who can apply?", "What documents do I need?",
                   "Based on the HR Manual (CPFI-HRM-OT-05). HR approves every loan. "
                   "Please don't type personal details."]:
        assert needle in html, needle


def test_avatar_served(client):
    r = client.get("/policy-chat/static/policy_chat/tuni.svg")
    assert r.status_code == 200 and b"LOAN HELP" in r.data
    r.close()
