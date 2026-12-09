"""Check the Amazon Bedrock settings in .env: does the key work, and with which Region and model ID?

Run it from the project folder (the one with requirements.txt):

    .venv\\Scripts\\python scripts\\check_bedrock.py

It sends one tiny request ("Say OK", at most 10 tokens) for each Region and model ID it tries, prints what
Amazon Bedrock answered, and stops at the first one that works, saying what to put in .env. It never
prints the key, and hides AWS account numbers. It goes through the same proxy settings as the app.
"""
import base64
import os
import re
import sys
from pathlib import Path
from typing import Callable, Iterator

import httpx2
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
REGIONS = ["us-east-1", "us-west-2", "ap-southeast-1", "ap-northeast-1", "eu-west-1"]
PREFIXES = ("global.", "us.", "apac.", "eu.", "jp.", "au.")
GEO = {"us": "us.", "ap": "apac.", "eu": "eu."}


def key_owner(key: str) -> str | None:
    """The IAM user an Amazon Bedrock API key belongs to (the part before the secret), or None."""
    if not key.startswith("ABSK"):
        return None
    body = key[4:]
    try:
        decoded = base64.b64decode(body + "=" * (-len(body) % 4)).decode("utf-8", "replace")
    except ValueError:
        return None
    user = decoded.split(":", 1)[0]
    return user.rsplit("-at-", 1)[0] if "-at-" in user else None


def candidates(model: str, region: str) -> Iterator[tuple[str, str]]:
    """The settings in .env first, then the same model as a global and as a regional inference profile, in
    the Regions most companies allow."""
    base = model.split(".", 1)[1] if model.startswith(PREFIXES) else model
    for name in dict.fromkeys([region, *REGIONS]):
        for model_id in dict.fromkeys([model, f"global.{base}", GEO.get(name[:2], "us.") + base]):
            yield name, model_id


def reason(response: httpx2.Response) -> str:
    if "html" in response.headers.get("content-type", "").lower() or response.text.lstrip().startswith("<"):
        return "a web page instead of Bedrock's answer: a proxy or firewall on this network blocked the call"
    try:
        data = response.json()
        text = str(data.get("message") or data.get("Message") or data) if isinstance(data, dict) else str(data)
    except ValueError:
        text = response.text
    return re.sub(r"(?<!\d)\d{12}(?!\d)", "x" * 12, " ".join(text.split()))[:300]


def check(key: str, model: str, region: str, post: Callable[..., httpx2.Response] = httpx2.post,
          out: Callable[[str], None] = print) -> tuple[str, str] | None:
    """Try each Region and model ID until one works; returns it, or None."""
    for name, model_id in candidates(model, region):
        url = f"https://bedrock-runtime.{name}.amazonaws.com/model/{model_id}/converse"
        try:
            response = post(url, headers={"Authorization": f"Bearer {key}"}, timeout=60,
                            json={"messages": [{"role": "user", "content": [{"text": "Say OK"}]}],
                                  "inferenceConfig": {"maxTokens": 10}})
        except httpx2.HTTPError as exc:
            out(f"  {name:15} {model_id:45} can't connect ({type(exc).__name__}): network, VPN or proxy")
            continue
        if response.status_code == 200:
            out(f"  {name:15} {model_id:45} 200 OK: this works")
            return name, model_id
        out(f"  {name:15} {model_id:45} {response.status_code}: {reason(response)}")
    return None


def main() -> int:
    load_dotenv(ROOT / ".env", override=True)
    key = os.getenv("AI_GATEWAY_API_KEY", "").strip()
    model = os.getenv("AI_GATEWAY_MODEL", "").strip()
    region = os.getenv("AI_GATEWAY_REGION", "").strip() or "us-east-1"
    if not key or not model:
        print("Set AI_GATEWAY_API_KEY and AI_GATEWAY_MODEL in .env first.")
        return 1
    if os.getenv("AI_GATEWAY_URL", "").strip():
        print("AI_GATEWAY_URL is set, so the app calls that gateway, not Amazon Bedrock directly. This script "
              "checks Amazon Bedrock directly.")
    owner = key_owner(key)
    print(f"Key: {'an Amazon Bedrock API key for IAM user ' + owner if owner else 'not an Amazon Bedrock API key (ABSK...)'}")
    print(f"Settings in .env: AI_GATEWAY_REGION={region}  AI_GATEWAY_MODEL={model}\n")
    found = check(key, model, region)
    print()
    if found == (region, model):
        print("Your settings work. If the page still shows an error, stop the app (Ctrl+C), start it again, and "
              "press Ctrl+F5 on the page.")
        return 0
    if found:
        print(f"Put these in .env, then restart the app:\n  AI_GATEWAY_REGION={found[0]}\n  AI_GATEWAY_MODEL={found[1]}")
        return 0
    print("Nothing worked. What the answers mean:\n"
          "  'Authentication failed' or 'API key': the key is wrong, reset or expired; copy the newest one.\n"
          "  'not authorized to perform ...': the key's permissions don't cover that model or Region; send this "
          "output to the AI Gateway portal team.\n"
          "  'explicit deny': an AWS policy (often a Region or network rule) blocks it; ask the portal team.\n"
          "  'model access', 'Marketplace' or 'use case': the model isn't turned on for the AWS account; an AWS admin "
          "must enable it.\n"
          "  'proxy or firewall' or 'can't connect': ask IT to allow https://bedrock-runtime.<region>.amazonaws.com.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
