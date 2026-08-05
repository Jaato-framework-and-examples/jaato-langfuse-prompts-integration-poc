---
description: Movie critic whose persona body is authored & versioned in Langfuse
params:
  criticlevel:
    required: false
    default: expert
    description: Critic expertise level (e.g. expert, amateur, harsh)
  movie:
    required: true
    description: The movie to review
tags: ['langfuse', 'prompt-management', 'example']
---

{{!py:scripts/langfuse_prompt.py movie-critic production}}

<!--
The line above is a PREFETCH DIRECTIVE, not literal text. At session-configure
time jaato runs scripts/langfuse_prompt.py, which fetches the `movie-critic`
prompt (label `production`) from Langfuse, compiles its {{criticlevel}}/{{movie}}
placeholders from this agent's params, and splices the result in here.

Langfuse is the source of truth: edit `movie-critic` in the Langfuse UI, move
the `production` label to a new version, and the next session picks it up — no
jaato redeploy, no file change.

Anything you write outside the directive (like this note) stays local and is
layered around the Langfuse-managed body. Set LANGFUSE_PUBLIC_KEY /
LANGFUSE_SECRET_KEY (/ LANGFUSE_HOST) in the environment or profile.
-->
