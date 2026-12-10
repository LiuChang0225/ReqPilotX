"""OpenCode Go's pinned OpenAI-compatible document model."""

from functools import lru_cache

from openai import DefaultHttpxClient, OpenAI


PROVIDER = "opencode-go"
MODEL = "deepseek-v4.1-flash"
BASE_URL = "https://opencode.ai/inference/go/openai/v1"
API_KEY_SETTING = "REQPILOT_OPENCODE_GO_API_KEY"


def model_id(value: str = "") -> str:
    if value not in {"", MODEL, f"{PROVIDER}/{MODEL}"}:
        raise ValueError(f"OpenCode Go document tasks use {PROVIDER}/{MODEL}.")
    return MODEL


def session_headers(session_id: str) -> dict[str, str]:
    return {"x-opencode-session": session_id}


def new_client(api_key: str, *, timeout: float = 300, max_retries: int = 0) -> OpenAI:
    return OpenAI(api_key=api_key, base_url=BASE_URL, timeout=timeout, max_retries=max_retries,
                  default_headers={"User-Agent": "ReqPilotX/1.0"},
                  http_client=DefaultHttpxClient(follow_redirects=False))


cached_client = lru_cache(maxsize=4)(new_client)
