"""Langfuse Prompt Management client (pull / Langfuse-as-authority).

Fetches versioned prompts authored in the Langfuse UI at prompt-build time so
personas can consume externally-managed, label-controlled prompts without a
jaato redeploy. Designed to be called from a ``{{!py:...}}`` prefetch
``render(context, args)`` script wired into an agent's ``.md`` — the sanctioned
seam for network-at-prompt-build (see ``dynamic_instructions.py``).

Design goals mirror the telemetry ``LangfusePlugin``:
  * **Zero new dependencies** — stdlib ``urllib`` (respects ``HTTPS_PROXY``);
    Basic auth over ``base64("<public_key>:<secret_key>")``.
  * **Reuse the same credentials** — ``LANGFUSE_PUBLIC_KEY`` /
    ``LANGFUSE_SECRET_KEY`` / ``LANGFUSE_HOST`` (the keys already set for
    tracing), overridable per call.
  * **Never hang or hard-fail prompt build by surprise** — a short-TTL
    in-process cache absorbs repeated ``configure()`` expansions, and a
    caller-supplied ``fallback`` returns a checked-in copy when Langfuse is
    unreachable. Whether an outage aborts the session or degrades is chosen by
    the directive: strict ``{{!py:}}`` re-raises, best-effort ``{{!py?:}}``
    swallows.

Langfuse public API:
    GET <host>/api/public/v2/prompts/{name}?label=production   (or ?version=N)
Response (text):  {"type": "text", "prompt": "...{{var}}...", "version": N, ...}
Response (chat):  {"type": "chat", "prompt": [{"role": ..., "content": ...}], ...}

Example prefetch script (drop into ``.jaato/scripts/langfuse_prompt.py``)::

    from jaato_langfuse_prompts import get_prompt

    def render(context, args):
        # args: "<prompt-name> [label]"  e.g. "movie-critic production"
        parts = (args or "").split()
        name = parts[0]
        label = parts[1] if len(parts) > 1 else "production"
        prompt = get_prompt(name, label=label)
        return prompt.compiled_text(**(context.agent_params or {}))

Persona ``.md``::

    {{!py:scripts/langfuse_prompt.py movie-critic production}}
"""

from __future__ import annotations

import base64
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Union

_DEFAULT_HOST = "https://cloud.langfuse.com"
_PROMPTS_PATH = "/api/public/v2/prompts/"
_DEFAULT_CACHE_TTL = 60.0  # seconds
_DEFAULT_TIMEOUT = 10.0    # seconds

# ``{{ var }}`` with optional surrounding whitespace (Langfuse variable syntax).
_VAR_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_]+)\s*\}\}")


class LangfusePromptError(RuntimeError):
    """Raised when a prompt cannot be fetched and no fallback is provided."""


ChatMessages = List[Dict[str, str]]


@dataclass
class LangfusePrompt:
    """A fetched Langfuse prompt (text or chat) with variable compilation.

    Attributes:
        name: Prompt name.
        version: Resolved version number.
        type: ``"text"`` or ``"chat"``.
        prompt: The raw template — a string (text) or a list of
            ``{"role", "content"}`` messages (chat).
        labels: Labels attached to this version (e.g. ``["production"]``).
        config: Free-form config object authored alongside the prompt.
        source: ``"langfuse"`` on a live fetch, ``"cache"`` on a cache hit,
            ``"fallback"`` when the fallback was used. Informational.
    """

    name: str
    version: int
    type: str
    prompt: Union[str, ChatMessages]
    labels: List[str] = field(default_factory=list)
    config: Dict[str, Any] = field(default_factory=dict)
    source: str = "langfuse"

    def compile(self, **variables: Any) -> Union[str, ChatMessages]:
        """Substitute ``{{var}}`` placeholders with ``variables``.

        Returns a string for text prompts and a list of compiled messages for
        chat prompts. Unknown placeholders are left intact (so a downstream
        template layer can still resolve them); extra variables are ignored.
        """
        if self.type == "chat" and isinstance(self.prompt, list):
            return [
                {**m, "content": _substitute(str(m.get("content", "")), variables)}
                for m in self.prompt
            ]
        return _substitute(str(self.prompt), variables)

    def compiled_text(self, **variables: Any) -> str:
        """Compile to a single string suitable for a system-instruction block.

        Text prompts return their compiled body verbatim; chat prompts are
        flattened to ``ROLE: content`` lines (personas are a single string, so
        a chat prompt has to be linearized to be embedded).
        """
        compiled = self.compile(**variables)
        if isinstance(compiled, list):
            return "\n\n".join(
                f"{str(m.get('role', '')).upper()}: {m.get('content', '')}".strip()
                for m in compiled
            )
        return compiled


def _substitute(text: str, variables: Dict[str, Any]) -> str:
    if not variables or "{{" not in text:
        return text
    return _VAR_RE.sub(
        lambda m: str(variables[m.group(1)]) if m.group(1) in variables else m.group(0),
        text,
    )


# --- trace linking ---------------------------------------------------------

def prompt_link_attributes(prompt: LangfusePrompt) -> Dict[str, Any]:
    """Langfuse span attributes linking a generation to this prompt version.

    Feed the result to jaato's vendor-neutral hook so Langfuse links the
    trace's generations to the managed prompt and reports per-version
    performance (cost / latency / quality)::

        prompt = get_prompt("movie-critic", label="production")
        context.session.set_llm_span_attributes(prompt_link_attributes(prompt))

    Langfuse reads ``langfuse.observation.prompt.name`` /
    ``langfuse.observation.prompt.version`` off the generation observation.
    """
    return {
        "langfuse.observation.prompt.name": prompt.name,
        "langfuse.observation.prompt.version": prompt.version,
    }


# --- fetch + cache ---------------------------------------------------------

_CACHE: Dict[str, "tuple[float, LangfusePrompt]"] = {}
_CACHE_LOCK = threading.Lock()


def _cache_get(key: str, ttl: float) -> Optional[LangfusePrompt]:
    if ttl <= 0:
        return None
    with _CACHE_LOCK:
        entry = _CACHE.get(key)
        if entry and (time.monotonic() - entry[0]) < ttl:
            cached = entry[1]
            # Return a copy tagged as a cache hit without mutating the stored one.
            return LangfusePrompt(
                name=cached.name, version=cached.version, type=cached.type,
                prompt=cached.prompt, labels=list(cached.labels),
                config=dict(cached.config), source="cache",
            )
    return None


def _cache_put(key: str, prompt: LangfusePrompt) -> None:
    with _CACHE_LOCK:
        _CACHE[key] = (time.monotonic(), prompt)


def clear_cache() -> None:
    """Drop all cached prompts (test/ops helper)."""
    with _CACHE_LOCK:
        _CACHE.clear()


def _resolve_auth(
    host: Optional[str], public_key: Optional[str], secret_key: Optional[str],
) -> "tuple[str, str, str]":
    host = (host or os.environ.get("LANGFUSE_HOST") or _DEFAULT_HOST).rstrip("/")
    public_key = public_key or os.environ.get("LANGFUSE_PUBLIC_KEY")
    secret_key = secret_key or os.environ.get("LANGFUSE_SECRET_KEY")
    if not public_key or not secret_key:
        raise LangfusePromptError(
            "Langfuse credentials missing: set LANGFUSE_PUBLIC_KEY and "
            "LANGFUSE_SECRET_KEY (or pass public_key/secret_key)."
        )
    return host, public_key, secret_key


def _build_url(host: str, name: str, label: Optional[str], version: Optional[int]) -> str:
    url = host + _PROMPTS_PATH + urllib.parse.quote(name, safe="")
    params = {}
    if version is not None:
        params["version"] = str(version)
    elif label:
        params["label"] = label
    if params:
        url += "?" + urllib.parse.urlencode(params)
    return url


def _parse(payload: Dict[str, Any], name: str) -> LangfusePrompt:
    return LangfusePrompt(
        name=payload.get("name", name),
        version=int(payload.get("version", 0) or 0),
        type=payload.get("type", "text"),
        prompt=payload.get("prompt", ""),
        labels=list(payload.get("labels", []) or []),
        config=dict(payload.get("config", {}) or {}),
        source="langfuse",
    )


def fetch_prompt(
    name: str,
    *,
    label: str = "production",
    version: Optional[int] = None,
    host: Optional[str] = None,
    public_key: Optional[str] = None,
    secret_key: Optional[str] = None,
    timeout: float = _DEFAULT_TIMEOUT,
) -> LangfusePrompt:
    """Fetch a prompt from Langfuse (no cache, no fallback). Raises on error.

    Prefer :func:`get_prompt`, which layers caching and fallback on top.
    """
    host, public_key, secret_key = _resolve_auth(host, public_key, secret_key)
    url = _build_url(host, name, label, version)
    token = base64.b64encode(f"{public_key}:{secret_key}".encode("utf-8")).decode("ascii")
    req = urllib.request.Request(
        url, headers={"Authorization": f"Basic {token}", "Accept": "application/json"}
    )
    try:
        # build_opener() with no args installs a ProxyHandler that honors
        # HTTPS_PROXY/HTTP_PROXY from the environment.
        opener = urllib.request.build_opener()
        with opener.open(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        raise LangfusePromptError(
            f"Langfuse prompt '{name}' (label={label}, version={version}): "
            f"HTTP {e.code} {e.reason}"
        ) from e
    except (urllib.error.URLError, OSError) as e:
        raise LangfusePromptError(
            f"Langfuse prompt '{name}': request failed: {e}"
        ) from e
    try:
        payload = json.loads(body)
    except json.JSONDecodeError as e:
        raise LangfusePromptError(
            f"Langfuse prompt '{name}': malformed JSON response"
        ) from e
    return _parse(payload, name)


def get_prompt(
    name: str,
    *,
    label: str = "production",
    version: Optional[int] = None,
    host: Optional[str] = None,
    public_key: Optional[str] = None,
    secret_key: Optional[str] = None,
    cache_ttl: float = _DEFAULT_CACHE_TTL,
    timeout: float = _DEFAULT_TIMEOUT,
    fallback: Optional[Union[str, ChatMessages]] = None,
) -> LangfusePrompt:
    """Fetch a Langfuse prompt with caching and an optional local fallback.

    Resolution:
      1. Fresh cache entry (< ``cache_ttl`` seconds old) for
         (host, name, label|version) → returned as a ``source="cache"`` copy.
      2. Live fetch → cached and returned.
      3. On any fetch error: if ``fallback`` is given, return it as a
         ``source="fallback"`` prompt (chat if a list, else text); otherwise
         re-raise ``LangfusePromptError`` so a strict ``{{!py:}}`` prefetch
         fails loud (and ``{{!py?:}}`` degrades).

    ``cache_ttl=0`` disables caching (always fetch).
    """
    host_r, _, _ = _resolve_auth(host, public_key, secret_key)
    cache_key = f"{host_r}|{name}|{'v' + str(version) if version is not None else label}"

    cached = _cache_get(cache_key, cache_ttl)
    if cached is not None:
        return cached

    try:
        prompt = fetch_prompt(
            name, label=label, version=version, host=host,
            public_key=public_key, secret_key=secret_key, timeout=timeout,
        )
        _cache_put(cache_key, prompt)
        return prompt
    except LangfusePromptError:
        if fallback is not None:
            is_chat = isinstance(fallback, list)
            return LangfusePrompt(
                name=name, version=0,
                type="chat" if is_chat else "text",
                prompt=fallback, source="fallback",
            )
        raise
