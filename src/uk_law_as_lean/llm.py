"""Shared DeepSeek client for OpenCode inference (stages 3-5).

* OpenAI-compatible chat/completions at https://opencode.ai/inference/openai/v1
* temperature 0, <= 8 concurrent requests (caller's executor bounds this)
* every response cached on disk under cache/llm/<sha256>.json; a cache hit
  costs nothing and is not re-charged
* per-response cost is added to data/spend.json from the usage fields
* hard budget cap (US$10): requests are refused once total spend hits it
* retry with exponential backoff on 429/5xx/network errors
* model fallback: try models in order; a quota-style rejection of a "-free"
  model switches the session to the next model (paid) for subsequent calls

Pricing (US$ per 1M tokens), per project brief:
  deepseek-v4.1-flash : in 0.12, out 0.48, cached 0.0024
  deepseek-v4.1-flash-free : $0 (quota-limited; tokens still counted)
  deepseek-v4-pro     : in 1.74, out 3.48 (no published cached rate, so
                        cached tokens are charged at the input rate)
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import threading
import time
from pathlib import Path

import httpx

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"
CACHE_DIR = REPO_ROOT / "cache" / "llm"

API_URL = "https://opencode.ai/inference/openai/v1/chat/completions"
BUDGET_CAP = 10.0

FLASH_FREE = "deepseek-v4.1-flash-free"
FLASH = "deepseek-v4.1-flash"
PRO = "deepseek-v4-pro"

PRICING = {
    FLASH: {"in": 0.12, "out": 0.48, "cached": 0.0024},
    FLASH_FREE: {"in": 0.0, "out": 0.0, "cached": 0.0},
    PRO: {"in": 1.74, "out": 3.48, "cached": 1.74},
}

_quota_exhausted = False  # set when the free model refuses on quota
_lock = threading.Lock()
_spend: dict | None = None


def api_key() -> str:
    key = os.environ.get("OPENCODE_API_KEY")
    if not key:
        proc = subprocess.run(
            ["op", "read", "op://Agents/OpenCode Console API Key/credential"],
            capture_output=True, text=True, check=True,
        )
        key = proc.stdout.strip()
        os.environ["OPENCODE_API_KEY"] = key
    return key


def _load_spend() -> dict:
    path = DATA_DIR / "spend.json"
    if path.exists():
        return json.loads(path.read_text())
    return {"total": 0.0, "by_stage": {}}


def _save_spend(spend: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = DATA_DIR / "spend.json.tmp"
    tmp.write_text(json.dumps(spend, indent=2))
    tmp.replace(DATA_DIR / "spend.json")


def spend() -> dict:
    global _spend
    with _lock:
        if _spend is None:
            _spend = _load_spend()
        return _spend


def spend_total() -> float:
    return spend()["total"]


def _charge(stage: str, model: str, usage: dict, cost: float) -> None:
    global _spend
    with _lock:
        if _spend is None:
            _spend = _load_spend()
        st = _spend["by_stage"].setdefault(
            stage,
            {"cost": 0.0, "requests": 0, "in_tokens": 0, "out_tokens": 0,
             "cached_tokens": 0, "models": {}},
        )
        m = st["models"].setdefault(
            model, {"requests": 0, "in_tokens": 0, "out_tokens": 0,
                    "cached_tokens": 0, "cost": 0.0}
        )
        pin = usage.get("prompt_tokens", 0) or 0
        pcout = usage.get("completion_tokens", 0) or 0
        details = usage.get("prompt_tokens_details") or {}
        cached = details.get("cached_tokens", 0) or 0
        reasoning = (usage.get("completion_tokens_details") or {}).get(
            "reasoning_tokens", 0) or 0
        _spend["total"] = round(_spend["total"] + cost, 6)
        st["cost"] = round(st["cost"] + cost, 6)
        st["requests"] += 1
        st["in_tokens"] += pin
        st["out_tokens"] += pcout
        st["cached_tokens"] += cached
        st["reasoning_tokens"] = st.get("reasoning_tokens", 0) + reasoning
        m["requests"] += 1
        m["in_tokens"] += pin
        m["out_tokens"] += pcout
        m["cached_tokens"] += cached
        m["cost"] = round(m["cost"] + cost, 6)
        _save_spend(_spend)


def _cost_of(model: str, usage: dict) -> float:
    p = PRICING[model]
    pin = usage.get("prompt_tokens", 0) or 0
    pcout = usage.get("completion_tokens", 0) or 0
    details = usage.get("prompt_tokens_details") or {}
    cached = min(details.get("cached_tokens", 0) or 0, pin)
    return (
        (pin - cached) / 1e6 * p["in"]
        + cached / 1e6 * p["cached"]
        + pcout / 1e6 * p["out"]
    )


class BudgetExceeded(RuntimeError):
    pass


class RequestFailed(RuntimeError):
    pass


def _cache_path(key: str) -> Path:
    return CACHE_DIR / f"{key}.json"


def _cache_key(model: str, messages: list, temperature: float, extra: dict) -> str:
    body = json.dumps(
        {"model": model, "messages": messages,
         "temperature": temperature, "extra": extra},
        sort_keys=True, ensure_ascii=False,
    )
    return hashlib.sha256(body.encode()).hexdigest()


def _is_quota_error(status: int, text: str) -> bool:
    low = text.lower()
    return (
        status == 429
        or status in (402, 403)
        or ("quota" in low and status >= 400)
        or ("rate limit" in low and status == 429)
    )


def chat(
    messages: list[dict],
    *,
    stage: str,
    models: tuple[str, ...] = (FLASH_FREE, FLASH),
    temperature: float = 0.0,
    extra: dict | None = None,
    timeout: float = 180.0,
    max_attempts: int = 4,
) -> dict:
    """One chat completion. Returns {"content", "usage", "model", "cached"}.

    Tries each model in `models` in order. A quota-style rejection of an
    earlier model falls through to the next one for this and all subsequent
    calls in the process.
    """
    global _quota_exhausted
    extra = extra or {}

    if spend_total() >= BUDGET_CAP:
        raise BudgetExceeded(
            f"spend ${spend_total():.4f} has reached the ${BUDGET_CAP:.2f} cap"
        )

    with _lock:
        queue = list(models)
        if _quota_exhausted and FLASH in queue:
            queue = [FLASH] if FLASH_FREE in queue else queue

    last_err: str = ""
    for model in queue:
        key = _cache_key(model, messages, temperature, extra)
        cpath = _cache_path(key)
        if cpath.exists():
            try:
                hit = json.loads(cpath.read_text())
                return {"content": hit["content"], "usage": hit["usage"],
                        "model": model, "cached": True}
            except (json.JSONDecodeError, KeyError, OSError):
                cpath.unlink(missing_ok=True)  # corrupt entry: refetch

        delay = 2.0
        for attempt in range(1, max_attempts + 1):
            if spend_total() >= BUDGET_CAP:
                raise BudgetExceeded("spend cap reached mid-run")
            try:
                resp = httpx.post(
                    API_URL,
                    headers={
                        "Authorization": f"Bearer {api_key()}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": model,
                        "messages": messages,
                        "temperature": temperature,
                        **extra,
                    },
                    timeout=timeout,
                )
            except (httpx.HTTPError, OSError) as exc:
                last_err = f"network: {exc!r}"
                time.sleep(delay)
                delay *= 3
                continue

            if resp.status_code == 200:
                data = resp.json()
                content = data["choices"][0]["message"]["content"]
                usage = data.get("usage", {})
                computed = _cost_of(model, usage)
                # the endpoint reports its own billed cost inside usage;
                # prefer it, fall back to the pricing table
                reported = usage.get("cost")
                if isinstance(reported, (int, float)):
                    cost = float(reported)
                    if computed > 0 and abs(cost - computed) / computed > 0.25:
                        print(f"[llm] WARNING cost divergence for {model}: "
                              f"reported {cost:.6f} vs computed {computed:.6f}")
                else:
                    cost = computed
                CACHE_DIR.mkdir(parents=True, exist_ok=True)
                tmp = cpath.with_name(
                    f"{key}.{os.getpid()}.{threading.get_ident()}.tmp")
                tmp.write_text(json.dumps(
                    {"content": content, "usage": usage, "model": model}
                ))
                tmp.replace(cpath)
                _charge(stage, model, usage, cost)
                return {"content": content, "usage": usage,
                        "model": model, "cached": False}

            body = resp.text[:400]
            last_err = f"HTTP {resp.status_code}: {body}"
            if _is_quota_error(resp.status_code, body) and model == FLASH_FREE:
                # free tier exhausted -> switch this session to paid flash
                with _lock:
                    _quota_exhausted = True
                print(f"[llm] {FLASH_FREE} refused ({resp.status_code}); "
                      f"falling back to {FLASH}")
                break  # try next model in queue
            if resp.status_code in (429, 500, 502, 503, 504):
                time.sleep(delay)
                delay *= 3
                continue
            raise RequestFailed(last_err)  # 4xx we must not retry blindly

    raise RequestFailed(f"all models failed; last error: {last_err}")


def extract_json(content: str) -> dict:
    """Parse a model reply as JSON, tolerating code fences and prose."""
    txt = content.strip()
    if txt.startswith("```"):
        txt = txt.strip("`")
        if txt.lower().startswith("json"):
            txt = txt[4:]
        txt = txt.strip()
    try:
        return json.loads(txt)
    except json.JSONDecodeError:
        # last resort: first balanced {...} block
        start = txt.find("{")
        end = txt.rfind("}")
        if start != -1 and end > start:
            return json.loads(txt[start:end + 1])
        raise
