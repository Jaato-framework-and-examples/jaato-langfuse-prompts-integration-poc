"""Prefetch script: inject a Langfuse-managed prompt into a persona.

Drop this into your ``.jaato/scripts/`` directory and reference it from an
agent's ``.md`` with a ``{{!py:...}}`` directive, e.g.:

    {{!py:scripts/langfuse_prompt.py movie-critic production}}

Strict form (``{{!py:}}``) aborts session creation if Langfuse is unreachable
and no fallback is configured; the best-effort form (``{{!py?:}}``) degrades
to an inline ``[script error: ...]`` marker instead.

Credentials are reused from the tracing setup:
    LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY, LANGFUSE_HOST

Compile variables come from the spawn ``agent_params`` (validated by the
profile's ``spawn_payload_schema`` when present), so a Langfuse prompt body
like ``As a {{criticlevel}} critic, do you like {{movie}}?`` is filled from
``agent_params = {"criticlevel": "expert", "movie": "Dune 2"}``.
"""

from jaato_langfuse_prompts import get_prompt, prompt_link_attributes


def render(context, args):
    # jaato hands render() ``args`` as a ``List[str]`` — dynamic_instructions splits
    # the directive tail on whitespace before calling. Accept a plain string too so
    # manual/test callers (e.g. examples/try_live.py) still work.
    #   {{!py?:scripts/langfuse_prompt.py <prompt-name> [label]}}  (label default: production)
    parts = args.split() if isinstance(args, str) else list(args or [])
    if not parts:
        return "[script error: langfuse_prompt.py needs a prompt name]"
    name = parts[0]
    label = parts[1] if len(parts) > 1 else "production"

    prompt = get_prompt(
        name,
        label=label,
        # A short cache TTL absorbs repeated configure() expansions; the prompt
        # is still refreshed within the session lifetime.
        cache_ttl=60,
        # Optional: uncomment to degrade gracefully to a checked-in copy instead
        # of failing the turn when Langfuse is unreachable.
        # fallback="You are a helpful assistant.",
    )

    # Link this session's generations to the resolved prompt version so Langfuse
    # reports per-prompt-version performance. Guarded: no-op on jaato versions
    # without the hook, and never fails the prefetch.
    session = getattr(context, "session", None)
    if session is not None and hasattr(session, "set_llm_span_attributes"):
        try:
            session.set_llm_span_attributes(prompt_link_attributes(prompt))
        except Exception:
            pass

    # Fill {{var}} placeholders from the spawn params; unknown placeholders are
    # left intact so a downstream template layer can still resolve them.
    return prompt.compiled_text(**(context.agent_params or {}))
