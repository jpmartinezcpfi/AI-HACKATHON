from policy_chat.prompt import build_system_prompt, load_policy

CLAUSES = ["3.17.1", "3.17.2.1", "3.17.2.2", "3.17.2.3", "3.17.3.1", "3.17.3.2",
           "3.17.3.3", "3.17.3.4", "3.17.3.5", "3.17.3.6"]


def test_policy_has_every_clause():
    text = load_policy()
    for clause in CLAUSES:
        assert clause in text


def test_policy_has_both_limit_tables():
    text = load_policy()
    for amount in ["15,000", "30,000", "25,000", "35,000", "100,000"]:
        assert amount in text
    assert "70% of their net pay" in text


def test_prompt_contains_policy_and_rules():
    prompt = build_system_prompt()
    assert load_policy() in prompt
    assert "Emergency Loan" in prompt and "3.17.3.5" in prompt
    assert "[3.17.2.1]" in prompt
    assert "HR" in prompt
    assert "SSS" in prompt
    assert "Taglish" in prompt
    assert "team leader" in prompt


def test_prompt_does_not_tie_salary_loan_to_hr_manager():
    prompt = build_system_prompt()
    assert "every loan goes through HR's evaluation and approval [3.17.2.1] [3.17.3.1] [3.17.3.6]" not in prompt
    assert "Emergency Loan applications are approved by the Human Resources Manager [3.17.3.6]" in prompt


def test_policy_text_has_no_note_about_the_user():
    assert "the user" not in load_policy()


def test_prompt_points_to_hr_when_declining_a_verdict():
    assert "HR evaluates and approves every loan" in build_system_prompt()


def test_prompt_forbids_citing_its_own_rule_numbers():
    assert "Never cite the numbers of these rules" in build_system_prompt()


def test_prompt_matches_the_question_language_and_skips_repeat_greetings():
    prompt = build_system_prompt()
    assert "If the latest question is in English, reply in English" in prompt
    assert "Don't introduce yourself" in prompt
