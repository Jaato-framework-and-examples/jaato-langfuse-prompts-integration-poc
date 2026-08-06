# jaato-langfuse-prompts

> **Proof of concept.** Langfuse Prompt Management integration for
> [jaato](https://github.com/jaato-framework-and-examples/jaato) — pull
> versioned, label-controlled prompts authored in the **Langfuse UI** into your
> agent personas at prompt-build time. **Langfuse is the source of truth:** edit
> a prompt, move its `production` label, and the next jaato session picks it up —
> no jaato redeploy, no file change.

This is a standalone package (stdlib-only, no jaato or Langfuse SDK dependency).
It plugs into jaato purely through the existing **prefetch directive** seam — the
framework needs no knowledge of it.

## How it works

jaato personas are expanded at session-configure time. The prefetch directive
`{{!py:script.py args}}` runs a `render(context, args) -> str` script whose
return value is spliced into the system prompt. This package provides the client
that script calls:

```
persona.md ──{{!py:scripts/langfuse_prompt.py movie-critic production}}──▶
  render() ──▶ get_prompt("movie-critic", label="production").compiled_text(**agent_params)
           ──▶ Langfuse GET /api/public/v2/prompts/movie-critic?label=production
```

## Design principle: Langfuse owns the words, the repo owns the code

**Langfuse controls the *words*; the repo controls the *code*.** Moving prose
out of git — into a UI where PMs and prompt engineers can iterate without a
redeploy — is the win this integration is for. Letting that same UI move
*executable directives* out of git is the thing to refuse by default.

Concretely: a fetched Langfuse body is **data**, not a directive carrier. jaato
expands prefetch directives (`{{!py:...}}`) exactly once, over the on-disk
persona, *before* this script's return value is spliced in — so a `{{!py:...}}`
string that appears inside a Langfuse-authored body is inert text, never a live
hook. That single-pass expansion is the boundary, and it's the right one: a
prompt author gets the words, an engineer (via code review + git) still owns
anything that executes.

## Install

```bash
pip install jaato-langfuse-prompts        # once published
# or, from source:
pip install -e .
```

Install it into the same environment as your jaato **runner**, so prefetch
scripts can `import jaato_langfuse_prompts`.

## Quickstart

1. **Credentials** (same keys jaato uses for Langfuse tracing):

   ```bash
   export LANGFUSE_PUBLIC_KEY=pk-lf-...
   export LANGFUSE_SECRET_KEY=sk-lf-...
   export LANGFUSE_HOST=https://cloud.langfuse.com   # or your region / self-host
   ```

2. **Author a prompt** in Langfuse with a `production` label and `{{variable}}`
   placeholders — see
   [Langfuse Prompt Management](https://langfuse.com/docs/prompt-management/get-started).
   Example `movie-critic` (text): `As a {{criticlevel}} critic, do you like {{movie}}?`

3. **Copy the example** `.jaato/` into your jaato workspace (or merge the pieces):

   ```
   examples/.jaato/
     scripts/langfuse_prompt.py            # the prefetch script
     prompts/langfuse-managed-critic.md    # persona that body-wires it
     profiles/movie-critic.yaml            # wires keys + spawn schema
   ```

4. **Run** the `movie-critic` agent with `agent_params = {"movie": "Dune 2"}`.
   The prefetch fetches `movie-critic@production`, compiles the placeholders, and
   the persona is built from the Langfuse-managed body.

## Programmatic use

```python
from jaato_langfuse_prompts import get_prompt

prompt = get_prompt("movie-critic", label="production")     # or version=3
text = prompt.compiled_text(criticlevel="expert", movie="Dune 2")
# -> "As an expert critic, do you like Dune 2?"
```

`get_prompt(name, *, label="production", version=None, host=None, public_key=None,
secret_key=None, cache_ttl=60.0, timeout=10.0, fallback=None)`

- **Caching** — short-TTL in-process cache (default 60s) absorbs the repeated
  `configure()` expansions; `cache_ttl=0` disables.
- **Fallback / failure** — pass `fallback=` to return a checked-in copy when
  Langfuse is unreachable; without it the client raises, so a strict `{{!py:}}`
  prefetch fails loud (best-effort `{{!py?:}}` degrades to an inline marker).
- **Text vs chat** — `compile(**vars)` returns a string (text) or `[{role,
  content}]` (chat); `compiled_text()` flattens chat to `ROLE: content` lines for
  embedding in a single-string persona.

## Live check

Mocked-HTTP unit tests need no credentials:

```bash
pip install -e ".[dev]"
pytest -q
```

To hit a real Langfuse project, use the bundled smoke script
[`examples/try_live.py`](examples/try_live.py) — it fetches a prompt by name and
compiles it with `key=value` variables:

```bash
export LANGFUSE_PUBLIC_KEY=pk-lf-... LANGFUSE_SECRET_KEY=sk-lf-...
export LANGFUSE_HOST=https://cloud.langfuse.com   # EU; use us./self-host as needed

# folder-style name + two variables; defaults to the auto 'latest' label
python examples/try_live.py jaato/tests/test1 var1=hello var2=world

# pin a label or version instead
python examples/try_live.py jaato/tests/test1 --label production var1=a var2=b
python examples/try_live.py jaato/tests/test1 --version 2 var1=a var2=b
```

A newly created prompt may only carry Langfuse's auto `latest` label until you
promote a version to `production` in the UI — hence the script defaults to
`latest`.

## Trace linking (per-prompt-version performance)

When the prefetch resolves a prompt, it also links this session's generations to
that prompt version — so Langfuse reports cost/latency/quality **per prompt
version** and you can compare versions on real traffic. It uses jaato's
vendor-neutral hook (`JaatoSession.set_llm_span_attributes`, jaato ≥ the commit
that adds it) to stamp `langfuse.observation.prompt.name` /
`langfuse.observation.prompt.version` on the generation spans. The example
prefetch does this automatically (guarded — a no-op on jaato builds without the
hook); to do it by hand:

```python
from jaato_langfuse_prompts import get_prompt, prompt_link_attributes

prompt = get_prompt("movie-critic", label="production")
context.session.set_llm_span_attributes(prompt_link_attributes(prompt))
```

Requires the [tracing integration](https://github.com/jaato-framework-and-examples/jaato)
to be enabled so generation spans are exported to Langfuse.

## Roadmap
- **Chat-native personas** — today chat prompts are flattened into the single
  persona string.
- **Push / migrate** — a "sync local `.jaato/agents/*.md` → Langfuse" path
  (files-as-authority), the mirror of this pull-first PoC.

## License

MIT
