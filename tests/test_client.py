"""Tests for the Langfuse Prompt Management client (shared.langfuse_prompts).

Network is mocked at ``urllib.request.build_opener`` so no live Langfuse is
needed — the tests pin URL/auth construction, text/chat compilation, caching,
and the fallback/error posture a prefetch script relies on.
"""

import json
from contextlib import contextmanager

import pytest

import jaato_langfuse_prompts as lp
from jaato_langfuse_prompts import (
    LangfusePrompt,
    LangfusePromptError,
    fetch_prompt,
    get_prompt,
    clear_cache,
    prompt_link_attributes,
)

_KEYS = ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST")


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    clear_cache()
    for k in _KEYS:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-1")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-2")
    yield
    clear_cache()


class _FakeResp:
    def __init__(self, body: bytes):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class _FakeOpener:
    """Records requests and returns a canned JSON body (or raises)."""

    def __init__(self, payload=None, error=None):
        self._payload = payload
        self._error = error
        self.calls = []

    def open(self, req, timeout=None):
        self.calls.append(req)
        if self._error is not None:
            raise self._error
        return _FakeResp(json.dumps(self._payload).encode("utf-8"))


@contextmanager
def _patch_opener(monkeypatch, opener):
    monkeypatch.setattr(lp.urllib.request, "build_opener", lambda *a, **k: opener)
    yield opener


# --- compilation (no network) ---------------------------------------------

class TestCompile:
    def test_text_compile_substitutes_vars(self):
        p = LangfusePrompt(name="n", version=1, type="text",
                           prompt="As a {{level}} critic, do you like {{movie}}?")
        assert p.compile(level="expert", movie="Dune 2") == \
            "As a expert critic, do you like Dune 2?"

    def test_chat_compile_per_message(self):
        p = LangfusePrompt(name="n", version=1, type="chat", prompt=[
            {"role": "system", "content": "You are an {{level}} movie critic"},
            {"role": "user", "content": "Do you like {{movie}}?"},
        ])
        out = p.compile(level="expert", movie="Dune 2")
        assert out[0] == {"role": "system", "content": "You are an expert movie critic"}
        assert out[1] == {"role": "user", "content": "Do you like Dune 2?"}

    def test_unknown_placeholder_left_intact(self):
        p = LangfusePrompt(name="n", version=1, type="text",
                           prompt="hi {{known}} and {{unknown}}")
        assert p.compile(known="X") == "hi X and {{unknown}}"

    def test_prompt_link_attributes(self):
        p = LangfusePrompt(name="jaato/tests/test1", version=3, type="text",
                           prompt="x")
        assert prompt_link_attributes(p) == {
            "langfuse.observation.prompt.name": "jaato/tests/test1",
            "langfuse.observation.prompt.version": 3,
        }

    def test_compiled_text_flattens_chat(self):
        p = LangfusePrompt(name="n", version=1, type="chat", prompt=[
            {"role": "system", "content": "sys {{v}}"},
            {"role": "user", "content": "usr"},
        ])
        assert p.compiled_text(v="A") == "SYSTEM: sys A\n\nUSER: usr"


# --- url / auth / fetch -----------------------------------------------------

class TestFetch:
    def test_build_url_label_vs_version(self):
        assert lp._build_url("https://h", "movie-critic", "production", None) == \
            "https://h/api/public/v2/prompts/movie-critic?label=production"
        # version wins over label
        assert lp._build_url("https://h", "movie-critic", "production", 3) == \
            "https://h/api/public/v2/prompts/movie-critic?version=3"

    def test_build_url_encodes_folder_style_name(self):
        # Slashes in a prompt name (Langfuse "folders", e.g. jaato/tests/test1)
        # must be percent-encoded, or the fetch 404s on the wrong path.
        assert lp._build_url("https://h", "jaato/tests/test1", "latest", None) == \
            "https://h/api/public/v2/prompts/jaato%2Ftests%2Ftest1?label=latest"

    def test_fetch_parses_text_prompt_and_sends_basic_auth(self, monkeypatch):
        opener = _FakeOpener(payload={
            "name": "movie-critic", "version": 4, "type": "text",
            "prompt": "hi {{x}}", "labels": ["production"], "config": {"t": 0},
        })
        with _patch_opener(monkeypatch, opener):
            p = fetch_prompt("movie-critic", label="production")
        assert p.version == 4 and p.type == "text" and p.prompt == "hi {{x}}"
        assert p.labels == ["production"]
        req = opener.calls[0]
        assert req.get_full_url().endswith("/prompts/movie-critic?label=production")
        assert req.get_header("Authorization").startswith("Basic ")

    def test_missing_credentials_raises(self, monkeypatch):
        for k in _KEYS:
            monkeypatch.delenv(k, raising=False)
        with pytest.raises(LangfusePromptError):
            fetch_prompt("x")

    def test_http_error_raises_langfuse_error(self, monkeypatch):
        import urllib.error
        opener = _FakeOpener(error=urllib.error.HTTPError(
            "u", 404, "Not Found", {}, None))
        with _patch_opener(monkeypatch, opener):
            with pytest.raises(LangfusePromptError):
                fetch_prompt("missing")


# --- caching + fallback -----------------------------------------------------

class TestGetPromptCachingAndFallback:
    def test_second_call_is_cached(self, monkeypatch):
        opener = _FakeOpener(payload={"type": "text", "prompt": "p", "version": 1})
        with _patch_opener(monkeypatch, opener):
            a = get_prompt("n", label="production", cache_ttl=60)
            b = get_prompt("n", label="production", cache_ttl=60)
        assert len(opener.calls) == 1          # network hit once
        assert a.source == "langfuse" and b.source == "cache"

    def test_cache_ttl_zero_always_fetches(self, monkeypatch):
        opener = _FakeOpener(payload={"type": "text", "prompt": "p", "version": 1})
        with _patch_opener(monkeypatch, opener):
            get_prompt("n", cache_ttl=0)
            get_prompt("n", cache_ttl=0)
        assert len(opener.calls) == 2

    def test_fallback_used_on_error(self, monkeypatch):
        import urllib.error
        opener = _FakeOpener(error=urllib.error.URLError("down"))
        with _patch_opener(monkeypatch, opener):
            p = get_prompt("n", fallback="local copy {{v}}")
        assert p.source == "fallback"
        assert p.compile(v="Z") == "local copy Z"

    def test_no_fallback_reraises(self, monkeypatch):
        import urllib.error
        opener = _FakeOpener(error=urllib.error.URLError("down"))
        with _patch_opener(monkeypatch, opener):
            with pytest.raises(LangfusePromptError):
                get_prompt("n")


# --- example prefetch script: render() arg contract ------------------------
# jaato calls render(context, args) with args as a List[str] (dynamic_instructions
# splits the directive tail). The example must accept that — a `(args or "").split()`
# assuming a string raises AttributeError on every directive at session-config time.

def _load_example_render():
    import importlib.util
    import pathlib

    path = (pathlib.Path(__file__).resolve().parent.parent
            / "examples" / ".jaato" / "scripts" / "langfuse_prompt.py")
    spec = importlib.util.spec_from_file_location("_example_langfuse_prompt", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.render


class _Ctx:
    agent_params = {"movie": "Dune 2"}


class TestExampleRenderArgs:
    _PAYLOAD = {"name": "movie-critic", "version": 1, "type": "text",
                "prompt": "As a {{level}} critic, do you like {{movie}}?",
                "labels": ["production"], "config": {}}

    def test_render_accepts_list_args(self, monkeypatch):
        # The real jaato contract; regression for the AttributeError bug.
        render = _load_example_render()
        with _patch_opener(monkeypatch, _FakeOpener(payload=self._PAYLOAD)):
            out = render(_Ctx(), ["movie-critic", "production"])
        assert not out.startswith("[script error")
        assert "do you like Dune 2?" in out

    def test_render_tolerates_string_args(self, monkeypatch):
        render = _load_example_render()
        with _patch_opener(monkeypatch, _FakeOpener(payload=self._PAYLOAD)):
            out = render(_Ctx(), "movie-critic production")
        assert "do you like Dune 2?" in out

    def test_render_empty_args_returns_marker(self):
        render = _load_example_render()
        assert render(_Ctx(), []).startswith("[script error")
