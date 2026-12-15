"""Async clients for the model (llama-server, or the hosted Anthropic API) and for the Trino REST protocol."""

import time
from dataclasses import dataclass, field

import httpx


class ModelError(Exception):
    """The model server failed, timed out, or returned something unusable."""


class TrinoError(Exception):
    def __init__(self, name, message):
        super().__init__(f"{name}: {message}")
        self.name, self.message = name, message


class TrinoTimeout(TrinoError):
    def __init__(self, seconds):
        super().__init__("TIMEOUT", f"exceeded {seconds:g}s")


@dataclass
class Completion:
    text: str
    completion_tokens: int
    prompt_tokens: int
    finish_reason: str


class LlamaClient:
    def __init__(self, base_url, model, timeout_s, max_tokens, http=None):
        self.base_url, self.model, self.timeout_s, self.max_tokens = base_url, model, timeout_s, max_tokens
        self.http = http or httpx.AsyncClient(timeout=httpx.Timeout(timeout_s, connect=5.0))

    async def complete(self, messages):
        body = {
            "model": self.model,
            "messages": messages,
            "temperature": 0,
            "top_p": 1,
            "seed": 0,
            "max_tokens": self.max_tokens,
            "stream": False,
            "chat_template_kwargs": {"enable_thinking": False},
        }
        try:
            r = await self.http.post(
                f"{self.base_url}/v1/chat/completions", json=body, timeout=self.timeout_s
            )
            r.raise_for_status()
            j = r.json()
            ch = j["choices"][0]
            usage = j.get("usage") or {}
            return Completion(
                ch["message"].get("content") or "",
                int(usage.get("completion_tokens", 0)),
                int(usage.get("prompt_tokens", 0)),
                ch.get("finish_reason") or "",
            )
        except httpx.TimeoutException as e:
            raise ModelError("model request timed out") from e
        except httpx.HTTPStatusError as e:
            raise ModelError(f"model server returned HTTP {e.response.status_code}") from e
        except httpx.HTTPError as e:
            raise ModelError(f"model server unreachable ({type(e).__name__})") from e
        except (KeyError, IndexError, ValueError, TypeError) as e:
            raise ModelError("model server returned an unexpected response") from e

    async def healthy(self):
        try:
            r = await self.http.get(f"{self.base_url}/health", timeout=3.0)
            return r.status_code == 200 and r.json().get("status") == "ok"
        except (httpx.HTTPError, ValueError):
            return False


class AnthropicClient:
    """Hosted backend, same interface as LlamaClient. The `anthropic` SDK is imported when the client is built, so the
    guard stays importable without the anthropic SDK. The key is read by the SDK from ANTHROPIC_API_KEY and is never
    stored, logged or put in an error message here.

    Request shape: the guard's system message goes to the top-level `system` argument and the rest stay native user and
    assistant turns (the study's hosted reference rendered a multi-turn exchange as one tagged transcript). No sampling
    parameters are sent: the hosted models in scope reject them and sample at their defaults. `effort` is
    output_config.effort. max_tokens includes the thinking tokens, so it needs to be far above the llama default.
    The SDK retries 429 and 5xx twice by itself; timeout_s bounds one attempt.
    `client` injects an object with `messages.create(**kwargs)` (an AsyncAnthropic or a stub)."""

    def __init__(self, model, timeout_s, max_tokens, effort="high", client=None):
        self.model, self.timeout_s, self.max_tokens, self.effort = model, timeout_s, max_tokens, effort
        if client is None:
            try:
                import anthropic
            except ImportError as e:
                raise RuntimeError(
                    "SQLGUARD_BACKEND=anthropic needs the anthropic package: pip install anthropic==2.20.0 (image: build with --build-arg HOSTED=1)"
                ) from e
            client = anthropic.AsyncAnthropic(timeout=timeout_s)
        self.client = client

    @staticmethod
    def split_messages(messages):
        """(system text or None, user and assistant turns)."""
        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        return (system or None), [
            {"role": m["role"], "content": m["content"]} for m in messages if m["role"] != "system"
        ]

    async def complete(self, messages):
        system, turns = self.split_messages(messages)
        kwargs = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "messages": turns,
            "output_config": {"effort": self.effort},
        }
        if system:
            kwargs["system"] = system
        try:
            r = await self.client.messages.create(**kwargs)
        except Exception as e:  # SDK errors: only the class and the HTTP status reach the caller
            status = getattr(e, "status_code", None)
            if "Timeout" in type(e).__name__:
                raise ModelError("hosted model request timed out") from None
            if isinstance(status, int):
                raise ModelError(f"hosted model returned HTTP {status}") from None
            raise ModelError(f"hosted model unreachable ({type(e).__name__})") from None
        try:
            text = "".join(b.text for b in r.content if getattr(b, "type", None) == "text")
            u = r.usage
            cached = (getattr(u, "cache_read_input_tokens", 0) or 0) + (
                getattr(u, "cache_creation_input_tokens", 0) or 0
            )
            return Completion(
                text, int(u.output_tokens), int(u.input_tokens) + int(cached), r.stop_reason or ""
            )
        except (AttributeError, TypeError, ValueError):
            raise ModelError("hosted model returned an unexpected response") from None

    async def healthy(self):
        """No API call: ready when the client holds a credential (an unset ANTHROPIC_API_KEY shows here, not on a request)."""
        return bool(getattr(self.client, "api_key", True) or getattr(self.client, "auth_token", None))


@dataclass
class TrinoResult:
    names: list = field(default_factory=list)
    types: list = field(default_factory=list)
    rows: list = field(default_factory=list)
    cut: bool = False  # stopped early because the row cap was exceeded
    elapsed_ms: float = 0.0


class TrinoClient:
    """Minimal Trino REST client. One user, no session state, hard wall-clock timeout, query cancelled on timeout."""

    def __init__(self, base_url, user, http=None):
        self.base_url, self.user = base_url, user
        self.http = http or httpx.AsyncClient(timeout=httpx.Timeout(15.0, connect=5.0))

    def _headers(self, catalog, schema, timeout_s):
        return {
            "X-Trino-User": self.user,
            "X-Trino-Source": "sql-guard",
            "X-Trino-Catalog": catalog,
            "X-Trino-Schema": schema,
            "X-Trino-Time-Zone": "UTC",
            "X-Trino-Session": f"query_max_run_time={max(1, int(timeout_s))}s",
        }

    async def run(self, sql, catalog, schema, timeout_s, max_rows=None):
        t0 = time.monotonic()
        deadline = t0 + timeout_s
        res = TrinoResult()
        nxt = None
        try:
            r = await self.http.post(
                f"{self.base_url}/v1/statement",
                content=sql.encode(),
                headers=self._headers(catalog, schema, timeout_s),
                timeout=min(10.0, timeout_s),
            )
            while True:
                if r.status_code != 200:
                    raise TrinoError(f"HTTP_{r.status_code}", r.text[:200])
                j = r.json()
                if not res.names and j.get("columns"):
                    res.names = [c["name"] for c in j["columns"]]
                    res.types = [c["type"] for c in j["columns"]]
                res.rows.extend(j.get("data", []))
                err = j.get("error")
                if err:
                    if err.get("errorName") == "EXCEEDED_TIME_LIMIT":
                        raise TrinoTimeout(timeout_s)
                    raise TrinoError(err.get("errorName", "UNKNOWN"), (err.get("message") or "")[:300])
                nxt = j.get("nextUri")
                if max_rows is not None and len(res.rows) > max_rows:
                    res.rows, res.cut = res.rows[:max_rows], True
                    await self._cancel(nxt)
                    break
                if not nxt:
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TrinoTimeout(timeout_s)
                r = await self.http.get(
                    nxt, headers={"X-Trino-User": self.user}, timeout=min(10.0, remaining)
                )
        except httpx.TimeoutException as e:
            await self._cancel(nxt)
            raise TrinoTimeout(timeout_s) from e
        except TrinoTimeout:
            await self._cancel(nxt)
            raise
        except httpx.HTTPError as e:
            raise TrinoError("UNREACHABLE", f"trino unreachable ({type(e).__name__})") from e
        except ValueError as e:
            raise TrinoError("BAD_RESPONSE", "trino returned a non-JSON response") from e
        res.elapsed_ms = (time.monotonic() - t0) * 1000
        return res

    async def _cancel(self, uri):
        if uri:
            try:
                await self.http.delete(uri, headers={"X-Trino-User": self.user}, timeout=3.0)
            except httpx.HTTPError:
                pass

    async def reachable(self):
        try:
            r = await self.http.get(f"{self.base_url}/v1/info", timeout=3.0)
            return r.status_code == 200 and r.json().get("starting") is False
        except (httpx.HTTPError, ValueError):
            return False
