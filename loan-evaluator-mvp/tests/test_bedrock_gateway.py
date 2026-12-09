"""AWS Bedrock through the company's AI Gateway (AI_PROVIDER=bedrock): the salary-card reader, the verdict
explainer and Tuni. The gateway's OpenAI-style API is mocked at the HTTP level, so no test reaches a real
gateway. They pin down what is sent, the recovery rules, the messages HR sees, and that the rest of the app
(the verdict above all) works the same with this provider as with Gemini.
"""
import base64
import json

import httpx2
import pytest

from loan_evaluator.ai.claude_extractor import tool_input_schema
from loan_evaluator.ai.factory import EXPLAINER_KEY, EXTENSION_KEY, build_explainer, build_extractor
from loan_evaluator.ai.gateway_client import auth_headers, parse_json_object
from loan_evaluator.ai.gateway_explainer import GatewayExplainer
from loan_evaluator.ai.gateway_extractor import GatewayExtractor
from loan_evaluator.ai.prompts import SYSTEM_PROMPT
from loan_evaluator.errors import AIConfigError, AIServiceError, ExtractionFailedError
from loan_evaluator.schemas import AIExplanation
from loan_evaluator.services.extraction import ExtractionSettings, run_extraction
from loan_evaluator.services.normalizer import normalize_upload
from policy_chat.chat_ai import CHAT_EXTENSION_KEY, ChatTurn, GatewayChatClient, build_chat_client
from policy_chat.errors import ChatConfigError, ChatServiceError

from .test_gemini import ORACLE
from .test_routes import GOOD_WORDS, body

CARD = "01_vertical_list.xlsx"
URL = "https://ai-gateway.example.com/v1"
SETTINGS = {"AI_PROVIDER": "bedrock", "AI_GATEWAY_URL": URL, "AI_GATEWAY_API_KEY": "portal-key",
            "AI_GATEWAY_MODEL": "anthropic.claude-sonnet"}


class GatewayMock:
    """The gateway's /chat/completions: answers from a queue (the last answer repeats) and records requests.
    An answer is a reply body, an httpx2.Response, or an exception to raise."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests: list[httpx2.Request] = []
        self.sleeps: list[float] = []

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, httpx2.Response) else httpx2.Response(200, json=answer)

    def client(self) -> httpx2.Client:
        return httpx2.Client(base_url=URL, headers=auth_headers("portal-key"),
                             transport=httpx2.MockTransport(self.handler))

    def body(self, index: int = -1) -> dict:
        return json.loads(self.requests[index].content)


def tool_reply(name: str, arguments, finish: str = "tool_calls") -> dict:
    args = arguments if isinstance(arguments, str) else json.dumps(arguments)
    return {"choices": [{"index": 0, "finish_reason": finish, "message": {
        "role": "assistant", "content": None,
        "tool_calls": [{"id": "call_1", "type": "function", "function": {"name": name, "arguments": args}}]}}],
        "usage": {"prompt_tokens": 3000, "completion_tokens": 900}}


def text_reply(text: str, finish: str = "stop") -> dict:
    return {"choices": [{"index": 0, "finish_reason": finish, "message": {"role": "assistant", "content": text}}],
            "usage": {"prompt_tokens": 50, "completion_tokens": 20}}


def failure(status: int, message: str) -> httpx2.Response:
    return httpx2.Response(status, json={"error": {"message": message, "type": "invalid_request_error"}})


def reader(mock: GatewayMock, **settings) -> GatewayExtractor:
    extractor = GatewayExtractor(base_url=URL, api_key="portal-key", model="anthropic.claude-sonnet",
                                 client=mock.client(), **settings)
    extractor.caller.sleep = mock.sleeps.append
    return extractor


@pytest.fixture
def doc(samples):
    return lambda name: normalize_upload((samples / name).read_bytes(), name)


# ---------------------------------------------------------------- the salary-card reader

def test_a_spreadsheet_goes_as_text_through_the_forced_function(doc):
    mock = GatewayMock(tool_reply("record_payslip", ORACLE[CARD]))
    result = reader(mock).extract(doc(CARD))
    request, sent = mock.requests[0], mock.body()
    assert request.url == f"{URL}/chat/completions" and request.headers["authorization"] == "Bearer portal-key"
    assert (sent["model"], sent["temperature"], sent["max_tokens"]) == ("anthropic.claude-sonnet", 0, 8000)
    system, user = sent["messages"]
    assert system == {"role": "system", "content": SYSTEM_PROMPT}  # the same prompt Claude gets
    assert user["role"] == "user" and user["content"].startswith('<uploaded_file format="spreadsheet">')
    (tool,) = sent["tools"]
    assert tool["function"]["name"] == "record_payslip" and tool["function"]["parameters"] == tool_input_schema()
    assert sent["tool_choice"] == {"type": "function", "function": {"name": "record_payslip"}}
    assert (result.provider, result.model, result.attempts) == ("bedrock", "anthropic.claude-sonnet", 1)
    assert (result.input_tokens, result.output_tokens) == (3000, 900)


def test_a_digital_pdf_goes_as_its_text_and_page_images(doc):
    mock = GatewayMock(tool_reply("record_payslip", ORACLE["03_digital_taglish.pdf"]))
    reader(mock).extract(doc("03_digital_taglish.pdf"))
    text, *images = mock.body()["messages"][1]["content"]
    assert text["type"] == "text" and "<pdf_text>" in text["text"] and "--- page 1 ---" in text["text"]
    assert 'For evidence locations, use "page N".' in text["text"]
    assert len(images) == 1 and images[0]["image_url"]["url"].startswith("data:image/png;base64,")
    assert base64.b64decode(images[0]["image_url"]["url"].split(",", 1)[1]).startswith(b"\x89PNG")


def test_a_scanned_pdf_goes_as_page_images(doc):
    mock = GatewayMock(tool_reply("record_payslip", ORACLE[CARD]))
    reader(mock).extract(doc("04_scanned.pdf"))
    text, *images = mock.body()["messages"][1]["content"]
    assert "<pdf_text>" not in text["text"] and "The attached image is the uploaded PDF (page 1)" in text["text"]
    assert len(images) == 1


@pytest.mark.parametrize("name", list(ORACLE))
def test_the_same_card_values_as_with_gemini_so_the_same_verdict(samples, name):
    """The verdict comes from these values through the loan rules, which don't change with the provider."""
    from verify_samples import compare  # scripts/ is on sys.path (see the samples fixture)

    summary = run_extraction((samples / name).read_bytes(), name, settings=ExtractionSettings(),
                             extractor=reader(GatewayMock(tool_reply("record_payslip", ORACLE[name]))))
    spec = json.loads((samples / "expected" / f"{name}.json").read_text(encoding="utf-8"))
    assert [result for result in compare(summary, spec) if not result[1]] == []
    assert summary["meta"]["provider"] == "bedrock"


def test_an_answer_that_fails_validation_goes_back_once_with_the_errors(doc):
    wrong = {**ORACLE[CARD], "employee_count": "two"}
    mock = GatewayMock(tool_reply("record_payslip", wrong), tool_reply("record_payslip", ORACLE[CARD]))
    result = reader(mock).extract(doc(CARD))
    assert result.attempts == 2 and result.input_tokens == 6000
    retry = mock.body(1)["messages"]
    assert [m["role"] for m in retry] == ["system", "user", "assistant", "user"]
    assert json.loads(retry[2]["content"]) == wrong and "failed validation" in retry[3]["content"]


def test_a_cut_off_answer_is_asked_again_with_a_bigger_budget(doc):
    mock = GatewayMock(tool_reply("record_payslip", '{"is_payslip": true', finish="length"),
                       tool_reply("record_payslip", ORACLE[CARD]))
    assert reader(mock).extract(doc(CARD)).attempts == 2
    assert [mock.body(i)["max_tokens"] for i in range(2)] == [8000, 16000]


def test_no_usable_answer_twice_is_a_clear_error(doc):
    mock = GatewayMock(text_reply("I can't help with that."))
    with pytest.raises(ExtractionFailedError, match="didn't return any data"):
        reader(mock).extract(doc(CARD))
    assert len(mock.requests) == 2


def test_a_gateway_without_forced_functions_gets_json_in_the_reply(doc):
    fenced = f"```json\n{json.dumps(ORACLE[CARD])}\n```"
    mock = GatewayMock(failure(400, "tool_choice is not supported for this model"), text_reply(fenced))
    extractor = reader(mock)
    assert extractor.extract(doc(CARD)).extraction.net_pay.value is not None
    second = mock.body(1)
    assert "tools" not in second and "Reply with only the JSON object for record_payslip" in second["messages"][0][
        "content"]
    extractor.extract(doc(CARD))  # remembered: no forced function from now on
    assert len(mock.requests) == 3 and "tools" not in mock.body(2)


def test_temperature_is_left_out_when_the_model_turns_it_down(doc):
    mock = GatewayMock(failure(400, "temperature is not supported with this model"),
                       tool_reply("record_payslip", ORACLE[CARD]))
    reader(mock).extract(doc(CARD))
    assert mock.body(0)["temperature"] == 0 and "temperature" not in mock.body(1)


def test_busy_and_rate_limited_answers_are_retried_twice():
    mock = GatewayMock(httpx2.Response(503, json={"error": "busy"}),
                       httpx2.Response(429, headers={"retry-after": "3"}, json={"error": "slow down"}),
                       tool_reply("record_payslip", ORACLE[CARD]))
    extractor = reader(mock)
    reply = extractor.caller.ask_json(system="s", messages=[{"role": "user", "content": "x"}],
                                      tool_name="record_payslip", tool_description="d", schema={}, max_tokens=10)
    assert reply.data == ORACLE[CARD] and len(mock.requests) == 3 and mock.sleeps == [1.0, 3.0]


@pytest.mark.parametrize("answer, error, code, text", [
    (failure(401, "Invalid API key"), AIConfigError, "ai_key_rejected", "AI_GATEWAY_API_KEY"),
    (failure(403, "Model access denied"), AIConfigError, "ai_key_rejected", "isn't turned on for this AWS account"),
    (failure(404, "model not found"), AIConfigError, "ai_not_found", "AI_GATEWAY_MODEL"),
    (failure(413, "payload too large"), AIServiceError, "too_large_for_ai", "too large"),
    (httpx2.Response(429, json={"error": "slow down"}), AIServiceError, "rate_limited", "Wait a minute"),
    (httpx2.Response(500, json={"error": "boom"}), AIServiceError, "ai_busy", "busy or having trouble"),
    (failure(400, "This model doesn't support image input"), AIConfigError, "model_cannot_see", "can't read images"),
    (failure(400, "messages: field required"), AIServiceError, "ai_rejected_request", "messages: field required"),
    (httpx2.ConnectError("connection refused"), AIServiceError, "ai_unreachable", f"AI Gateway at {URL}"),
    (httpx2.ReadTimeout("timed out"), AIServiceError, "ai_timeout", "took too long"),
])
def test_problems_come_back_as_messages_hr_can_act_on(doc, answer, error, code, text):
    with pytest.raises(error) as caught:
        reader(GatewayMock(answer)).extract(doc(CARD))
    assert caught.value.code == code and text in caught.value.message


@pytest.mark.parametrize("missing, text", [
    ("AI_GATEWAY_URL", "AI_GATEWAY_URL is not set"),
    ("AI_GATEWAY_API_KEY", "AI_GATEWAY_API_KEY is not set"),
    ("AI_GATEWAY_MODEL", "AI_GATEWAY_MODEL is not set"),
])
def test_missing_settings_say_which_one(monkeypatch, missing, text):
    monkeypatch.delenv(missing, raising=False)
    with pytest.raises(AIConfigError, match=text):
        build_extractor({**SETTINGS, missing: ""})


def test_bedrock_is_the_default_provider_and_sends_the_key_the_portal_way():
    extractor = build_extractor({key: value for key, value in SETTINGS.items() if key != "AI_PROVIDER"})
    assert isinstance(extractor, GatewayExtractor) and isinstance(build_explainer(SETTINGS), GatewayExplainer)
    client = extractor.caller.client
    assert str(client.base_url).rstrip("/") == URL and client.headers["authorization"] == "Bearer portal-key"
    assert client.timeout.read == 120.0
    custom = build_extractor({**SETTINGS, "AI_GATEWAY_AUTH_HEADER": "x-api-key"}).caller.client
    assert custom.headers["x-api-key"] == "portal-key" and "authorization" not in custom.headers


def test_json_in_a_reply_is_found_with_or_without_fences():
    assert parse_json_object('{"a": 1}') == {"a": 1}
    assert parse_json_object('Here it is:\n```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json_object('Sure! {"a": {"b": 2}} Hope that helps.') == {"a": {"b": 2}}
    assert parse_json_object("no json here") is None and parse_json_object("[1, 2]") is None


# ---------------------------------------------------------------- the verdict explainer

FACTS = {"verdict": "AFFORDABLE", "monthly_installment": "4500.00"}


def explainer(mock: GatewayMock) -> GatewayExplainer:
    writer = GatewayExplainer(base_url=URL, api_key="portal-key", model="anthropic.claude-sonnet", client=mock.client())
    writer.caller.sleep = mock.sleeps.append
    return writer


def test_an_explanation_goes_through_write_explanation_with_only_facts_and_policy():
    mock = GatewayMock(tool_reply("write_explanation", GOOD_WORDS))
    result = explainer(mock).explain(FACTS, "3. Deduction limit\nUp to 40%.", "tl")
    sent = mock.body()
    assert sent["tool_choice"]["function"]["name"] == "write_explanation" and sent["max_tokens"] == 1500
    assert sent["tools"][0]["function"]["parameters"] == tool_input_schema(AIExplanation)
    assert "Taglish" in sent["messages"][0]["content"] and "<policy>" in sent["messages"][1]["content"]
    assert (result.provider, result.explanation.headline) == ("bedrock", GOOD_WORDS["headline"])


def test_an_explanation_that_never_fits_is_an_error_and_the_page_keeps_the_standard_words():
    with pytest.raises(AIServiceError) as caught:
        explainer(GatewayMock(tool_reply("write_explanation", {"headline": 5}))).explain(FACTS, "policy", "en")
    assert caught.value.code == "explanation_failed"


def test_the_page_reads_and_explains_with_the_gateway(app, client, samples):
    app.extensions[EXTENSION_KEY] = reader(GatewayMock(tool_reply("record_payslip", ORACLE[CARD])))
    with (samples / CARD).open("rb") as file:
        data = client.post("/loan-evaluator/extract", data={"file": (file, "card.xlsx")}).get_json()
    assert data["status"] == "ok" and data["meta"]["provider"] == "bedrock"

    app.extensions[EXPLAINER_KEY] = explainer(GatewayMock(tool_reply("write_explanation", GOOD_WORDS)))
    explained = client.post("/loan-evaluator/assess/explanation", json=body("54000", 12)).get_json()
    assert explained["verdict"] == "AFFORDABLE" and explained["explanation"]["source"] == "ai"


def test_the_verdict_still_comes_when_the_gateway_is_down(app, client):
    app.extensions[EXPLAINER_KEY] = explainer(GatewayMock(httpx2.ConnectError("refused")))
    data = client.post("/loan-evaluator/assess/explanation", json=body("54000", 12)).get_json()
    assert data["verdict"] == "AFFORDABLE" and data["explanation"]["source"] == "template"


# ---------------------------------------------------------------- Tuni

def chat(mock: GatewayMock) -> GatewayChatClient:
    return GatewayChatClient(base_url=URL, api_key="portal-key", model="anthropic.claude-sonnet", client=mock.client())


def test_tuni_asks_the_gateway_with_the_conversation():
    mock = GatewayMock(text_reply("The Salary Loan is paid in 24 semi-monthly installments."))
    history = [ChatTurn("user", "Hi"), ChatTurn("assistant", "Hello! Ask me about loans.")]
    assert chat(mock).reply("You are Tuni.", history, "How is it paid?").startswith("The Salary Loan")
    sent = mock.body()
    assert [m["role"] for m in sent["messages"]] == ["system", "user", "assistant", "user"]
    assert sent["messages"][-1]["content"] == "How is it paid?" and "tools" not in sent


@pytest.mark.parametrize("answer, error, code", [
    (failure(401, "bad key"), ChatConfigError, "chat_not_configured"),
    (failure(404, "no such model"), ChatConfigError, "chat_not_configured"),
    (httpx2.Response(429, json={"error": "slow"}), ChatServiceError, "rate_limited"),
    (httpx2.Response(503, json={"error": "busy"}), ChatServiceError, "ai_busy"),
    (httpx2.ReadTimeout("slow"), ChatServiceError, "ai_timeout"),
    (httpx2.ConnectError("down"), ChatServiceError, "ai_unreachable"),
    (text_reply("The Salary Loan is", finish="length"), ChatServiceError, "cut_off"),
    (text_reply("   "), ChatServiceError, "no_answer"),
])
def test_tuni_problems_become_friendly_messages(answer, error, code):
    with pytest.raises(error) as caught:
        chat(GatewayMock(answer)).reply("You are Tuni.", [], "Hi")
    assert caught.value.code == code


def test_tuni_drops_temperature_when_the_model_turns_it_down():
    mock = GatewayMock(failure(400, "temperature is not supported"), text_reply("Hello!"))
    assert chat(mock).reply("You are Tuni.", [], "Hi") == "Hello!"
    assert "temperature" in mock.body(0) and "temperature" not in mock.body(1)


def test_tuni_uses_the_same_gateway_settings():
    client = build_chat_client({key: value for key, value in SETTINGS.items() if key != "AI_PROVIDER"})
    assert isinstance(client, GatewayChatClient) and client.model == "anthropic.claude-sonnet"
    assert client.client.headers["authorization"] == "Bearer portal-key"
    with pytest.raises(ChatConfigError, match="AI_GATEWAY_API_KEY is not set"):
        build_chat_client({**SETTINGS, "AI_GATEWAY_API_KEY": ""})


def test_tuni_answers_on_the_employee_portal_through_the_gateway(employee_app, employee_client):
    employee_app.extensions[CHAT_EXTENSION_KEY] = chat(GatewayMock(text_reply("Up to 70% of net pay.")))
    response = employee_client.post("/policy-chat/ask", json={"message": "What is the limit?", "history": []})
    assert response.status_code == 200 and response.get_json() == {"ok": True, "reply": "Up to 70% of net pay."}


# ---------------------------------------------------------------- Amazon Bedrock directly, with a Bedrock API key

BEDROCK = "https://bedrock-runtime.us-east-1.amazonaws.com"
MODEL = "global.anthropic.claude-sonnet-4-6"
BEDROCK_KEY = "ABSKexample-not-a-real-key"


class BedrockMock(GatewayMock):
    def client(self) -> httpx2.Client:
        return httpx2.Client(base_url=BEDROCK, headers=auth_headers(BEDROCK_KEY),
                             transport=httpx2.MockTransport(self.handler))


def tool_use(name: str, tool_input, stop: str = "tool_use") -> dict:
    return {"output": {"message": {"role": "assistant", "content": [
        {"toolUse": {"toolUseId": "tooluse_1", "name": name, "input": tool_input}}]}},
        "stopReason": stop, "usage": {"inputTokens": 2500, "outputTokens": 800, "totalTokens": 3300}}


def bedrock_text(text: str, stop: str = "end_turn") -> dict:
    return {"output": {"message": {"role": "assistant", "content": [{"text": text}]}}, "stopReason": stop,
            "usage": {"inputTokens": 40, "outputTokens": 12}}


def bedrock_failure(status: int, message: str) -> httpx2.Response:
    return httpx2.Response(status, json={"message": message})


def bedrock_reader(mock: BedrockMock) -> GatewayExtractor:
    extractor = GatewayExtractor(base_url="", api_key=BEDROCK_KEY, model=MODEL, client=mock.client())
    extractor.caller.sleep = mock.sleeps.append
    return extractor


def test_a_bedrock_api_key_calls_bedrock_converse_directly(doc):
    mock = BedrockMock(tool_use("record_payslip", ORACLE[CARD]))
    result = bedrock_reader(mock).extract(doc(CARD))
    request, sent = mock.requests[0], mock.body()
    assert str(request.url) == f"{BEDROCK}/model/{MODEL}/converse"
    assert request.headers["authorization"] == f"Bearer {BEDROCK_KEY}"
    assert sent["system"] == [{"text": SYSTEM_PROMPT}]
    assert sent["inferenceConfig"] == {"maxTokens": 8000, "temperature": 0}
    (user,) = sent["messages"]
    assert user["role"] == "user" and user["content"][0]["text"].startswith('<uploaded_file format="spreadsheet">')
    spec = sent["toolConfig"]["tools"][0]["toolSpec"]
    assert spec["name"] == "record_payslip" and spec["inputSchema"] == {"json": tool_input_schema()}
    assert sent["toolConfig"]["toolChoice"] == {"tool": {"name": "record_payslip"}}
    assert (result.provider, result.model, result.attempts) == ("bedrock", MODEL, 1)
    assert (result.input_tokens, result.output_tokens) == (2500, 800)


def test_bedrock_gets_pdf_pages_as_image_blocks(doc):
    mock = BedrockMock(tool_use("record_payslip", ORACLE["03_digital_taglish.pdf"]))
    bedrock_reader(mock).extract(doc("03_digital_taglish.pdf"))
    text, image = mock.body()["messages"][0]["content"]
    assert "<pdf_text>" in text["text"] and image["image"]["format"] == "png"
    assert base64.b64decode(image["image"]["source"]["bytes"]).startswith(b"\x89PNG")


def test_bedrock_retry_turns_alternate(doc):
    wrong = {**ORACLE[CARD], "employee_count": "two"}
    mock = BedrockMock(tool_use("record_payslip", wrong), tool_use("record_payslip", ORACLE[CARD]))
    assert bedrock_reader(mock).extract(doc(CARD)).attempts == 2
    retry = mock.body(1)["messages"]
    assert [m["role"] for m in retry] == ["user", "assistant", "user"]
    assert json.loads(retry[1]["content"][0]["text"]) == wrong and "failed validation" in retry[2]["content"][0]["text"]


def test_bedrock_cut_off_answer_gets_a_bigger_budget(doc):
    mock = BedrockMock(tool_use("record_payslip", {"is_payslip": True}, stop="max_tokens"),
                       tool_use("record_payslip", ORACLE[CARD]))
    assert bedrock_reader(mock).extract(doc(CARD)).attempts == 2
    assert [mock.body(i)["inferenceConfig"]["maxTokens"] for i in range(2)] == [8000, 16000]


@pytest.mark.parametrize("answer, code, text", [
    (bedrock_failure(403, "Authentication failed: Please make sure your API Key is valid."), "ai_key_rejected",
     "Amazon Bedrock refused the request (403). It said: Authentication failed"),
    (bedrock_failure(400, "The provided model identifier is invalid."), "ai_not_found",
     f"didn't accept the model '{MODEL}' in us-east-1"),
    (bedrock_failure(429, "Too many requests, please wait before trying again."), "rate_limited", "Amazon Bedrock"),
    (bedrock_failure(503, "Bedrock is unable to process your request."), "ai_busy", "Amazon Bedrock is busy"),
])
def test_bedrock_problems_come_back_as_messages_hr_can_act_on(doc, answer, code, text):
    with pytest.raises((AIConfigError, AIServiceError)) as caught:
        bedrock_reader(BedrockMock(answer)).extract(doc(CARD))
    assert caught.value.code == code and text in caught.value.message


def test_bedrock_explanations_go_through_write_explanation():
    mock = BedrockMock(tool_use("write_explanation", GOOD_WORDS))
    writer = GatewayExplainer(base_url="", api_key=BEDROCK_KEY, model=MODEL, client=mock.client())
    assert writer.explain(FACTS, "3. Deduction limit\nUp to 40%.", "en").explanation.headline == GOOD_WORDS["headline"]
    sent = mock.body()
    assert sent["toolConfig"]["toolChoice"] == {"tool": {"name": "write_explanation"}}
    assert sent["inferenceConfig"]["maxTokens"] == 1500 and "<policy>" in sent["messages"][0]["content"][0]["text"]


def test_a_bedrock_key_without_a_url_uses_bedrock_in_the_region():
    settings = {"AI_GATEWAY_API_KEY": BEDROCK_KEY, "AI_GATEWAY_MODEL": MODEL}
    caller = build_extractor(settings).caller
    assert caller.converse and str(caller.client.base_url).rstrip("/") == BEDROCK
    assert caller.client.headers["authorization"] == f"Bearer {BEDROCK_KEY}"
    singapore = build_explainer({**settings, "AI_GATEWAY_REGION": "ap-southeast-1"}).caller
    assert str(singapore.client.base_url).rstrip("/") == "https://bedrock-runtime.ap-southeast-1.amazonaws.com"
    gateway = build_extractor({**settings, "AI_GATEWAY_URL": URL}).caller  # a gateway URL still wins
    assert not gateway.converse and str(gateway.client.base_url).rstrip("/") == URL


def test_converse_messages_join_turns_in_a_row_and_convert_images():
    from loan_evaluator.ai.gateway_client import converse_messages

    messages = converse_messages([
        {"role": "user", "content": "a"}, {"role": "user", "content": [
            {"type": "text", "text": "b"}, {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,QUJD"}}]},
        {"role": "assistant", "content": "c"}])
    assert messages == [
        {"role": "user", "content": [{"text": "a"}, {"text": "b"},
                                     {"image": {"format": "jpeg", "source": {"bytes": "QUJD"}}}]},
        {"role": "assistant", "content": [{"text": "c"}]}]


def bedrock_chat(mock: BedrockMock) -> GatewayChatClient:
    return GatewayChatClient(base_url="", api_key=BEDROCK_KEY, model=MODEL, client=mock.client())


def test_tuni_asks_bedrock_converse_with_a_bedrock_key():
    mock = BedrockMock(bedrock_text("Up to 70% of net pay."))
    history = [ChatTurn("user", "Hi"), ChatTurn("user", "Are you there?"), ChatTurn("assistant", "Yes!")]
    assert bedrock_chat(mock).reply("You are Tuni.", history, "What is the limit?") == "Up to 70% of net pay."
    request, sent = mock.requests[0], mock.body()
    assert str(request.url) == f"{BEDROCK}/model/{MODEL}/converse" and sent["system"] == [{"text": "You are Tuni."}]
    assert [m["role"] for m in sent["messages"]] == ["user", "assistant", "user"]  # two user turns in a row, joined
    assert sent["messages"][0]["content"] == [{"text": "Hi"}, {"text": "Are you there?"}]
    assert sent["inferenceConfig"]["maxTokens"] > 0


@pytest.mark.parametrize("answer, error, code", [
    (bedrock_text("The Salary Loan is", stop="max_tokens"), ChatServiceError, "cut_off"),
    (bedrock_failure(400, "The provided model identifier is invalid."), ChatConfigError, "chat_not_configured"),
    (bedrock_failure(403, "Authentication failed"), ChatConfigError, "chat_not_configured"),
])
def test_tuni_bedrock_problems(answer, error, code):
    with pytest.raises(error) as caught:
        bedrock_chat(BedrockMock(answer)).reply("You are Tuni.", [], "Hi")
    assert caught.value.code == code


def test_tuni_with_a_bedrock_key_and_no_url_uses_bedrock():
    client = build_chat_client({"AI_GATEWAY_API_KEY": BEDROCK_KEY, "AI_GATEWAY_MODEL": MODEL,
                                "AI_GATEWAY_REGION": "ap-southeast-1"})
    assert client.converse and str(client.client.base_url).rstrip("/") == (
        "https://bedrock-runtime.ap-southeast-1.amazonaws.com")


def test_a_refused_key_shows_bedrocks_own_reason_without_the_account_number(doc):
    denied = ("User: arn:aws:iam::123456789012:user/abc-staging is not authorized to perform: bedrock:InvokeModel on "
              "resource: arn:aws:bedrock:us-east-1:123456789012:inference-profile/global.anthropic.claude-sonnet-4-6 "
              "because no identity-based policy allows the bedrock:InvokeModel action")
    with pytest.raises(AIConfigError) as caught:
        bedrock_reader(BedrockMock(bedrock_failure(403, denied))).extract(doc(CARD))
    message = caught.value.message
    assert "not authorized to perform: bedrock:InvokeModel" in message and "123456789012" not in message
    assert "scripts\\check_bedrock.py" in message and caught.value.code == "ai_key_rejected"


def test_a_proxy_page_instead_of_bedrocks_answer_says_so(doc):
    page = httpx2.Response(403, headers={"content-type": "text/html"}, text="<html><body>Access Denied</body></html>")
    with pytest.raises(AIConfigError) as caught:
        bedrock_reader(BedrockMock(page)).extract(doc(CARD))
    assert caught.value.code == "ai_blocked_by_network"
    assert "https://bedrock-runtime.us-east-1.amazonaws.com" in caught.value.message


# ---------------------------------------------------------------- scripts/check_bedrock.py

def test_check_script_finds_the_region_and_model_the_key_may_use():
    from check_bedrock import candidates, check, key_owner  # scripts/ is on sys.path (see the samples fixture)

    fake_key = "ABSK" + base64.b64encode(b"user-1-staging-at-123456789012:secret").decode()
    assert key_owner(fake_key) == "user-1-staging" and key_owner("sk-other") is None
    tried = list(candidates("global.anthropic.claude-sonnet-4-6", "us-east-1"))
    assert tried[:2] == [("us-east-1", "global.anthropic.claude-sonnet-4-6"), ("us-east-1", "us.anthropic.claude-sonnet-4-6")]
    assert ("ap-southeast-1", "apac.anthropic.claude-sonnet-4-6") in tried

    calls, lines = [], []

    def post(url, **kwargs):
        calls.append((url, kwargs["headers"]["Authorization"]))
        if "ap-southeast-1" in url and "/apac." in url:
            return httpx2.Response(200, json={"output": {"message": {"content": [{"text": "OK"}]}}})
        return httpx2.Response(403, json={"message": "User: arn:aws:iam::123456789012:user/u is not authorized"})

    found = check(fake_key, "global.anthropic.claude-sonnet-4-6", "us-east-1", post=post, out=lines.append)
    assert found == ("ap-southeast-1", "apac.anthropic.claude-sonnet-4-6")
    assert all(auth == f"Bearer {fake_key}" for _, auth in calls)
    assert not any("123456789012" in line or fake_key in line for line in lines)
