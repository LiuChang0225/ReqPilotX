"""Local V3 provider boundary. Only validated text and fixed error messages leave it."""

import json
import math
import shutil
import subprocess
import time
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Literal
from uuid import uuid4

import httpx
from pydantic import BaseModel, Field, PrivateAttr, SecretStr, model_validator

from .opencode_go import BASE_URL, MODEL, session_headers

BRIDGE = Path(__file__).resolve().parents[4] / "pair-provider/bridge.mjs"
PAIR_VERSION = "0.3.0-rc.6"


def pair_installed():
    return (BRIDGE.parent / "node_modules/@pair/llm-provider/package.json").is_file()


class ModelConfig(BaseModel):
    provider: Literal["qwen", "go", "azure"]
    model: str = Field(min_length=1, max_length=150, pattern=r"^[\w./:-]+$")
    analysis_model: str = Field(default="", max_length=150, pattern=r"^[\w./:-]*$")
    key: SecretStr = Field(min_length=1, max_length=1024)
    resource: str = Field(default="", max_length=64, pattern=r"^[a-zA-Z0-9-]*$")
    # The server binds the session. Never trust a browser-supplied task or transport.
    _session: str = PrivateAttr(default_factory=lambda: uuid4().hex)
    _pair: bool = PrivateAttr(default=False)

    @model_validator(mode="after")
    def valid_provider(self):
        key = self.key.get_secret_value().strip()
        if not key or not key.isascii() or not key.isprintable() or " " in key:
            raise ValueError("请检查 API Key")
        self.key = SecretStr(key)
        if self.provider == "azure" and not self.resource:
            raise ValueError("请填写 Azure 资源名")
        if self.provider == "go" and (
            self.model != MODEL or self.analysis_model not in ("", MODEL)
        ):
            raise ValueError("OpenCode Go 使用工作台指定的模型")
        self._pair = self.provider in ("go", "qwen") and pair_installed()
        return self

    @property
    def runtime(self):
        return f"@pair/llm-provider/{PAIR_VERSION}" if self._pair else "httpx"

    def bind_task(self, task):
        self._session = task


class BatchTooLarge(RuntimeError):
    """Retry smaller groups without splitting an individual source item."""


class TransientError(RuntimeError):
    def __init__(self, message, retry_after=None):
        super().__init__(message)
        self.retry_after = _retry_seconds(retry_after)


def _retry_seconds(raw):
    if not isinstance(raw, str):
        return 0
    try:
        if raw.strip().isascii() and raw.strip().isdigit():
            return int(raw.strip())
        return max(0, math.ceil(parsedate_to_datetime(raw).timestamp() - time.time()))
    except (TypeError, ValueError, OverflowError, OSError):
        return 0


def with_recovery(attempt, *, notify=None, check_stop=None, delays=(2, 5)):
    """One retry budget per batch, with interruptible waits and no provider switch."""
    for index in range(len(delays) + 1):
        try:
            if check_stop:
                check_stop()
            if index and notify:
                notify(f"正在自动重试 {index}/{len(delays)}")
            return attempt()
        except TransientError as exc:
            if index == len(delays) or exc.retry_after > 120:
                raise
            wait = max(delays[index], exc.retry_after)
            if notify:
                cause = "模型超时" if "超时" in str(exc) else "模型暂不可用"
                notify(f"{cause}，{wait} 秒后自动重试 {index + 1}/{len(delays)}")
            if check_stop:
                for _ in range(wait * 4):
                    check_stop()
                    time.sleep(0.25)
            else:
                time.sleep(wait)


def _http_failure(code, retry_after=None):
    if code == 413:
        raise BatchTooLarge("模型服务返回内容过长，请使用支持更长上下文的模型。")
    hint = {
        400: "请检查模型名称、请求长度和模型兼容性。",
        401: "请检查供应商与密钥。",
        403: "请检查密钥权限、模型授权和服务区域。",
        404: "请检查模型名称、资源名和部署名称。",
        408: "请求超时，请稍后继续。",
        429: "服务限流或额度不足，请核对额度并稍后继续。",
        504: "网关超时，请稍后继续。",
    }.get(code, "请检查服务状态并稍后继续。")
    message = f"模型服务返回 HTTP {code}，{hint}"
    if code in (408, 429, 500, 502, 503, 504):
        raise TransientError(message, retry_after)
    raise RuntimeError(message)


def _pair_choice(config, body, timeout):
    """Call PAIR over private pipes. Neither the key nor document data belongs in argv."""
    node = shutil.which("node")
    unavailable = "连接模型失败，请检查 Node.js 和本机 PAIR 模型套件。"
    if not node:
        raise RuntimeError(unavailable)
    request = dict(
        body,
        provider=config.provider,
        key=config.key.get_secret_value(),
        session=config._session,
        timeout=timeout * 1000,
    )
    try:
        output = subprocess.run(
            [node, str(BRIDGE)],
            input=json.dumps(request, ensure_ascii=False).encode(),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=timeout + 5,
        )
        result = json.loads(output.stdout)
    except subprocess.TimeoutExpired:
        raise TransientError("连接模型失败，请求超时，请稍后继续。") from None
    except (OSError, subprocess.CalledProcessError, ValueError):
        raise RuntimeError(unavailable) from None
    error = result.get("error")
    if error == "http" and isinstance(result.get("status"), int):
        _http_failure(result["status"], result.get("retryAfter"))
    if error == "timeout":
        raise TransientError("连接模型失败，请求超时，请稍后继续。")
    if error == "network":
        raise TransientError("连接模型失败，请检查网络及模型服务。")
    if error == "length":
        raise BatchTooLarge("模型服务返回内容过长，未写入本批。")
    if error == "configuration":
        raise RuntimeError("连接模型失败，请检查 PAIR 配置与模型名称。")
    if error or not isinstance(result.get("content"), str):
        raise RuntimeError("模型服务返回异常或中断的响应，未写入本批。")
    return {"message": {"content": result["content"]}, "finish_reason": "stop"}


def completion(config, body, timeout):
    if config._pair:
        return _pair_choice(config, body, timeout)
    # Python-only distributions and Azure API-key deployments need no Node process.
    url = {
        "qwen": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "go": BASE_URL,
        "azure": f"https://{config.resource}.openai.azure.com/openai/v1",
    }[config.provider]
    key = config.key.get_secret_value()
    headers = (
        {"api-key": key}
        if config.provider == "azure"
        else {"Authorization": "Bearer " + key}
    )
    if config.provider == "go":
        headers.update(session_headers("reqpilotx-" + config._session))
        headers["User-Agent"] = "ReqPilotX/3.0"
    try:
        response = httpx.post(
            url + "/chat/completions",
            headers=headers,
            json=body,
            timeout=timeout,
            follow_redirects=False,
        )
    except httpx.TimeoutException:
        raise TransientError("连接模型失败，请求超时，请稍后继续。") from None
    except (httpx.NetworkError, httpx.RemoteProtocolError):
        raise TransientError("连接模型失败，请检查网络及模型服务。") from None
    except httpx.HTTPError:
        raise RuntimeError("连接模型失败，请检查网络及模型服务。") from None
    if response.status_code == 400:
        try:
            if response.json()["error"]["code"] == "context_length_exceeded":
                raise BatchTooLarge(
                    "模型服务返回 HTTP 400，内容过长，请使用支持更长上下文的模型。"
                )
        except (ValueError, KeyError, TypeError):
            pass
    if not 200 <= response.status_code < 300:
        _http_failure(response.status_code, response.headers.get("Retry-After"))
    return response.json()["choices"][0]
