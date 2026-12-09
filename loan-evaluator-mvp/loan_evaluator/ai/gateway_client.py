"""AWS Bedrock models for AI_PROVIDER=bedrock, with the key from the company's AI Gateway portal.

Two ways in, picked from the settings:
- Amazon Bedrock directly, with an Amazon Bedrock API key (it starts with ABSK; short-term keys start with
  bedrock-api-key-): POST https://bedrock-runtime.{AI_GATEWAY_REGION}.amazonaws.com/model/{model}/converse,
  "Authorization: Bearer <key>". Used when AI_GATEWAY_URL is empty and the key is a Bedrock API key, or when
  AI_GATEWAY_URL points at bedrock-runtime. Claude models on Bedrock take the Converse API, not the
  OpenAI-style one.
- An OpenAI-style gateway in front of Bedrock: POST {AI_GATEWAY_URL}/chat/completions.

Either way every answer is forced through one tool whose input is the JSON Schema made from the Pydantic
model, the same way the Claude provider forces its tool; Pydantic then checks every value. If a gateway or a
model won't take a forced tool, the request is repeated asking for the JSON object in the reply text
(remembered for later requests). Rate limits and busy replies (429, 5xx) are retried twice with a short
wait, like the Claude SDK does. Logs record the HTTP status and the service's error sentence only, never the
salary card or the prompt.
"""
import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import quote, urlsplit

import httpx2

from ..errors import AIConfigError, AIServiceError

log = logging.getLogger("loan_evaluator")

DEFAULT_TIMEOUT_SECONDS = 120.0
DEFAULT_REGION = "us-east-1"
RETRY_STATUSES = {429, 500, 502, 503, 504}
RETRIES = 2
MAX_RETRY_WAIT_SECONDS = 10.0
_BEDROCK_HOST = re.compile(r"(^|\.)bedrock-runtime(-fips)?\.[a-z0-9-]+\.amazonaws\.com$")
_DATA_URL = re.compile(r"^data:image/(png|jpe?g|gif|webp);base64,(.*)$", re.DOTALL)


@dataclass
class GatewayReply:
    data: dict[str, Any] | None  # the JSON object the model wrote, or None when there was none
    raw: str  # the tool input or reply text, sent back when asking again
    cut_off: bool
    input_tokens: int
    output_tokens: int


class _Refused(Exception):
    """The service turned down a part of the request (forced tools, or temperature)."""

    def __init__(self, part: str):
        super().__init__(part)
        self.part = part


def is_bedrock_api_key(api_key: str) -> bool:
    return api_key.startswith(("ABSK", "bedrock-api-key-"))


def is_bedrock_runtime(base_url: str) -> bool:
    return bool(_BEDROCK_HOST.search((urlsplit(base_url).hostname or "").lower()))


def resolve_base_url(base_url: str, api_key: str, region: str = DEFAULT_REGION) -> str:
    """The address to call: AI_GATEWAY_URL, or Amazon Bedrock itself for a Bedrock API key without one."""
    base_url = (base_url or "").strip().rstrip("/")
    if not base_url and is_bedrock_api_key((api_key or "").strip()):
        return f"https://bedrock-runtime.{(region or DEFAULT_REGION).strip()}.amazonaws.com"
    return base_url


def auth_headers(api_key: str, header: str = "Authorization") -> dict[str, str]:
    """Authorization: Bearer <key> (Bedrock API keys and OpenAI-style gateways), or the key as is in another
    header such as x-api-key."""
    header = (header or "Authorization").strip()
    return {header: f"Bearer {api_key}" if header.lower() == "authorization" else api_key}


def check_settings(base_url: str | None, api_key: str | None, model: str, *,
                   error: Callable[[str], Exception]) -> None:
    """Settings HR can fix in .env. base_url and api_key are None when a test passes its own client."""
    if api_key is not None and not api_key:
        raise error("AI_GATEWAY_API_KEY is not set. Copy your key from the AI Gateway portal into .env and "
                    "restart the app.")
    if base_url is not None and not base_url:
        raise error("AI_GATEWAY_URL is not set, and the key isn't an Amazon Bedrock API key (those start with "
                    "ABSK). Copy the gateway address from the AI Gateway portal into .env and restart the app.")
    if not model:
        raise error("AI_GATEWAY_MODEL is not set. Use the Bedrock model name the AI Gateway portal lists "
                    "(a Claude model reads salary cards best), then restart the app.")


def error_text(response: httpx2.Response) -> str:
    """The service's own error sentence: {"error": {"message": ...}}, {"error": "..."}, {"message": ...},
    {"Message": ...} (Bedrock) or {"detail": ...}. Never the request."""
    try:
        data = response.json()
    except ValueError:
        return " ".join(response.text.split())[:300]
    if isinstance(data, dict):
        error = data.get("error")
        if isinstance(error, dict):
            error = error.get("message") or error.get("code")
        message = error or data.get("message") or data.get("Message") or data.get("detail") or ""
        return " ".join(str(message).split())[:300]
    return ""


def retry_wait(response: httpx2.Response, attempt: int) -> float:
    try:
        wait = float(response.headers.get("retry-after", ""))
    except ValueError:
        wait = 1.0 * 2 ** attempt
    return max(0.0, min(wait, MAX_RETRY_WAIT_SECONDS))


def converse_content(content: Any) -> list[dict[str, Any]]:
    """Chat-API message content (a string, or text and image_url parts) as Bedrock Converse content blocks."""
    if isinstance(content, str):
        return [{"text": content}]
    blocks: list[dict[str, Any]] = []
    for part in content or []:
        if part.get("type") == "text":
            blocks.append({"text": part.get("text", "")})
        elif part.get("type") == "image_url":
            match = _DATA_URL.match((part.get("image_url") or {}).get("url", ""))
            if match:
                image_format = "jpeg" if match.group(1).startswith("jp") else match.group(1)
                blocks.append({"image": {"format": image_format, "source": {"bytes": match.group(2)}}})
    return blocks


def converse_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Converse wants user and assistant turns to alternate, so turns in a row from the same side are joined."""
    out: list[dict[str, Any]] = []
    for message in messages:
        blocks = converse_content(message.get("content"))
        if out and out[-1]["role"] == message["role"]:
            out[-1]["content"].extend(blocks)
        else:
            out.append({"role": message["role"], "content": blocks})
    return out


class GatewayCaller:
    def __init__(self, *, base_url: str, api_key: str, model: str,
                 timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS, auth_header: str = "Authorization",
                 region: str = DEFAULT_REGION, client: httpx2.Client | None = None,
                 sleep: Callable[[float], None] = time.sleep):
        own_client = client is None
        base_url = resolve_base_url(base_url, api_key, region)
        check_settings(base_url if own_client else None, api_key if own_client else None, model, error=AIConfigError)
        self.base_url = base_url or (str(client.base_url).rstrip("/") if client is not None else "")
        self.model = model
        self.region = region
        self.converse = is_bedrock_runtime(self.base_url)  # Amazon Bedrock itself, else an OpenAI-style gateway
        self.service = "Amazon Bedrock" if self.converse else "the AI Gateway"
        self.client = client or httpx2.Client(base_url=self.base_url, headers=auth_headers(api_key, auth_header),
                                              timeout=httpx2.Timeout(timeout_seconds, connect=10.0))
        self.sleep = sleep
        self.tools_ok = True  # False once the service turns down a forced tool: JSON in the reply text then
        self.temperature_ok = True

    def ask_json(self, *, system: str, messages: list[dict[str, Any]], tool_name: str, tool_description: str,
                 schema: dict[str, Any], max_tokens: int) -> GatewayReply:
        while True:
            hint = "" if self.tools_ok else (
                f"\n\nReply with only the JSON object for {tool_name}, with no other text. It must follow this JSON "
                f"Schema:\n{json.dumps(schema, ensure_ascii=False, separators=(',', ':'))}")
            tool = (tool_name, tool_description, schema) if self.tools_ok else None
            try:
                if self.converse:
                    body = self._converse_body(system + hint, messages, max_tokens, tool)
                    return self._read_converse(self._post(f"/model/{quote(self.model, safe='')}/converse", body),
                                               tool_name)
                body = self._chat_body(system + hint, messages, max_tokens, tool)
                return self._read_chat(self._post("/chat/completions", body), tool_name)
            except _Refused as refused:
                if refused.part == "tools" and self.tools_ok:
                    self.tools_ok = False
                    log.info("%s turned down a forced tool; asking for JSON in the reply instead", self.service)
                elif refused.part == "temperature" and self.temperature_ok:
                    self.temperature_ok = False
                else:
                    raise AIServiceError(f"{self.service} refused the request. Try again, or check AI_GATEWAY_MODEL "
                                         "in .env.", code="ai_rejected_request") from refused

    # ---------------------------------------------------------------- request bodies

    def _chat_body(self, system: str, messages: list[dict[str, Any]], max_tokens: int,
                   tool: tuple[str, str, dict[str, Any]] | None) -> dict[str, Any]:
        body: dict[str, Any] = {"model": self.model, "max_tokens": max_tokens,
                                "messages": [{"role": "system", "content": system}, *messages]}
        if self.temperature_ok:
            body["temperature"] = 0  # the same card read the same way every time
        if tool:
            name, description, schema = tool
            body["tools"] = [{"type": "function", "function": {
                "name": name, "description": description, "parameters": schema}}]
            body["tool_choice"] = {"type": "function", "function": {"name": name}}
        return body

    def _converse_body(self, system: str, messages: list[dict[str, Any]], max_tokens: int,
                       tool: tuple[str, str, dict[str, Any]] | None) -> dict[str, Any]:
        inference: dict[str, Any] = {"maxTokens": max_tokens}
        if self.temperature_ok:
            inference["temperature"] = 0
        body: dict[str, Any] = {"system": [{"text": system}], "messages": converse_messages(messages),
                                "inferenceConfig": inference}
        if tool:
            name, description, schema = tool
            body["toolConfig"] = {"tools": [{"toolSpec": {"name": name, "description": description,
                                                           "inputSchema": {"json": schema}}}],
                                  "toolChoice": {"tool": {"name": name}}}
        return body

    # ---------------------------------------------------------------- the call and its errors

    def _post(self, path: str, body: dict[str, Any]) -> httpx2.Response:
        for attempt in range(RETRIES + 1):
            try:
                response = self.client.post(path, json=body)
            except httpx2.ConnectError as exc:
                raise AIServiceError(f"Couldn't reach {self.service} at {self.base_url or 'the address in .env'}. "
                                     "Check AI_GATEWAY_URL or AI_GATEWAY_REGION in .env, and that you're on the "
                                     "company network or VPN.", code="ai_unreachable") from exc
            except httpx2.TimeoutException as exc:
                raise AIServiceError("The AI took too long to answer. Try again; scanned PDFs can take longer.",
                                     code="ai_timeout") from exc
            except httpx2.HTTPError as exc:
                raise AIServiceError(f"Couldn't reach {self.service} ({type(exc).__name__}). Try again.",
                                     code="ai_unreachable") from exc
            if response.status_code in RETRY_STATUSES and attempt < RETRIES:
                self.sleep(retry_wait(response, attempt))
                continue
            break
        if response.status_code >= 400:
            raise self._error(response, body)
        return response

    def _error(self, response: httpx2.Response, body: dict[str, Any]) -> Exception:
        status, message = response.status_code, error_text(response)
        log.warning("%s answered %s: %s", self.service, status, message[:300])
        lowered = message.lower()
        sent_tools = "tools" in body or "toolConfig" in body
        sent_temperature = "temperature" in body or "temperature" in body.get("inferenceConfig", {})
        if status == 400 and sent_temperature and "temperature" in lowered:
            return _Refused("temperature")
        if status == 400 and sent_tools and re.search(r"tool|function", lowered):
            return _Refused("tools")
        if status in (401, 403):
            return self._refused(status, message, response)
        if status == 404 or (status == 400 and re.search(r"model identifier|inference profile|model id", lowered)):
            where = f" in {self.region}" if self.converse else ""
            return AIConfigError(f"{self.service} didn't accept the model '{self.model}'{where}. Check AI_GATEWAY_MODEL "
                                 "(copy it from the AI Gateway portal) and "
                                 + ("AI_GATEWAY_REGION" if self.converse else "AI_GATEWAY_URL (it usually ends in /v1)")
                                 + " in .env.", code="ai_not_found")
        if status == 413:
            return AIServiceError(f"This request is too large for {self.service}. Upload one employee's salary card "
                                  "for one pay period.", code="too_large_for_ai")
        if status == 429:
            return AIServiceError(f"{self.service} is limiting requests right now. Wait a minute, then try again.",
                                  code="rate_limited")
        if status == 400 and re.search(r"image|vision|multimodal", lowered):
            return AIConfigError(f"The model {self.model} can't read images, so it can't read PDF salary cards. Set "
                                 "AI_GATEWAY_MODEL to a model that can (for example a Claude model).",
                                 code="model_cannot_see")
        if status == 400:
            return AIServiceError(f"{self.service} refused the request: {message[:200] or 'no reason given'}",
                                  code="ai_rejected_request")
        if status >= 500 or status in (408, 424):
            return AIServiceError(f"{self.service} is busy or having trouble. Try again in a moment.", code="ai_busy")
        return AIServiceError(f"{self.service} returned an error ({status}). Try again.")

    def _refused(self, status: int, message: str, response: httpx2.Response) -> AIConfigError:
        """401/403, with the service's own reason (account numbers hidden) and what to do about it."""
        host = urlsplit(self.base_url).hostname or "the AI service"
        if "html" in response.headers.get("content-type", "").lower() or message.startswith("<"):
            return AIConfigError(f"A proxy or firewall on this network blocked the call to {host} ({status}). Ask IT "
                                 f"to allow https://{host}, or try from another network.", code="ai_blocked_by_network")
        lowered = message.lower()
        if re.search(r"authentication failed|api key|security token|invalid token|token is invalid|expired", lowered):
            advice = ("The key isn't valid (wrong, reset or expired). Copy the newest key from the AI Gateway portal "
                      "into AI_GATEWAY_API_KEY in .env, then restart the app.")
        elif re.search(r"marketplace|model access|use case", lowered):
            advice = (f"{self.model} isn't turned on for this AWS account yet. The account's AWS admin must enable "
                      "access to it in the Amazon Bedrock console.")
        elif "explicit deny" in lowered:
            advice = ("An AWS policy blocks it, often a Region or network rule. Run scripts\\check_bedrock.py to find a "
                      "Region and model ID your key may use, or ask the AI Gateway portal team.")
        elif "not authorized" in lowered:
            advice = ("Your key isn't allowed to do this. Run scripts\\check_bedrock.py to find a Region and model ID "
                      "your key may use, or ask the AI Gateway portal team to allow it.")
        else:
            advice = ("Check AI_GATEWAY_API_KEY, AI_GATEWAY_MODEL and AI_GATEWAY_REGION in .env (scripts\\"
                      "check_bedrock.py tests them), then restart the app.")
        said = f" It said: {mask_account_numbers(message)}" if message else ""
        return AIConfigError(f"{self.service} refused the request ({status}).{said} {advice}", code="ai_key_rejected")

    # ---------------------------------------------------------------- replies

    def _json(self, response: httpx2.Response) -> dict[str, Any]:
        try:
            data = response.json()
        except ValueError as exc:
            raise AIServiceError(f"{self.service} sent an answer the app couldn't read. Try again.") from exc
        if not isinstance(data, dict):
            raise AIServiceError(f"{self.service} sent an answer the app couldn't read. Try again.")
        return data

    def _read_chat(self, response: httpx2.Response, tool_name: str) -> GatewayReply:
        data = self._json(response)
        choices = data.get("choices") or [{}]
        choice = choices[0] if isinstance(choices[0], dict) else {}
        message = choice.get("message") or {}
        raw: Any = None
        for call in message.get("tool_calls") or []:
            function = call.get("function") or {}
            if function.get("name") in (tool_name, None):
                raw = function.get("arguments")
                break
        if raw is None:
            raw = message.get("content")
        if isinstance(raw, list):  # content as parts
            raw = "".join(part.get("text", "") for part in raw if isinstance(part, dict))
        usage = data.get("usage") or {}
        return _reply(raw, choice.get("finish_reason") == "length", usage.get("prompt_tokens"),
                      usage.get("completion_tokens"))

    def _read_converse(self, response: httpx2.Response, tool_name: str) -> GatewayReply:
        data = self._json(response)
        blocks = ((data.get("output") or {}).get("message") or {}).get("content") or []
        raw: Any = next((block["toolUse"].get("input") for block in blocks
                         if isinstance(block, dict) and isinstance(block.get("toolUse"), dict)
                         and block["toolUse"].get("name") in (tool_name, None)), None)
        if raw is None:
            raw = "".join(block.get("text", "") for block in blocks if isinstance(block, dict))
        usage = data.get("usage") or {}
        return _reply(raw, data.get("stopReason") == "max_tokens", usage.get("inputTokens"), usage.get("outputTokens"))


def _reply(raw: Any, cut_off: bool, tokens_in: Any, tokens_out: Any) -> GatewayReply:
    raw_text = raw if isinstance(raw, str) else json.dumps(raw) if raw is not None else ""
    return GatewayReply(data=raw if isinstance(raw, dict) else parse_json_object(raw_text), raw=raw_text,
                        cut_off=cut_off, input_tokens=int(tokens_in or 0), output_tokens=int(tokens_out or 0))


def mask_account_numbers(text: str) -> str:
    """AWS account numbers (12 digits, as in ARNs) hidden from the page."""
    return re.sub(r"(?<!\d)\d{12}(?!\d)", "x" * 12, text)


def parse_json_object(text: str) -> dict[str, Any] | None:
    """The JSON object in a reply: plain, inside ```json fences, or with a sentence around it."""
    text = (text or "").strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if fenced:
        text = fenced.group(1).strip()
    for candidate in (text, text[text.find("{"): text.rfind("}") + 1] if "{" in text else ""):
        try:
            value = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    return None
