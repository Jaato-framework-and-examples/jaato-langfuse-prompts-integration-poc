#!/usr/bin/env python3
"""Fetch a Langfuse-managed prompt and compile it — a live smoke check.

Reads credentials from the environment (same keys jaato uses for tracing):

    LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY, LANGFUSE_HOST

Usage:
    python examples/try_live.py <prompt-name> [key=value ...] [options]

Examples:
    # text prompt "var1={{var1}} var2={{var2}}" on the auto 'latest' label
    python examples/try_live.py jaato/tests/test1 var1=hello var2=world

    # pin a label or a specific version
    python examples/try_live.py jaato/tests/test1 --label production var1=a var2=b
    python examples/try_live.py jaato/tests/test1 --version 2 var1=a var2=b

Options:
    --label LABEL     Label to fetch (default: latest)
    --version N       Fetch a specific version (overrides --label)
    --host URL        Langfuse base URL (default: $LANGFUSE_HOST or EU cloud)
    --raw             For chat prompts, print the raw message list instead of
                      the flattened ROLE: content text.

Notes:
    * A prompt name may contain slashes ("folders", e.g. jaato/tests/test1);
      it is percent-encoded automatically.
    * A newly created prompt may only carry Langfuse's auto 'latest' label
      until you promote a version to 'production' in the UI — hence the
      default here is 'latest'.
"""

import argparse
import sys

from jaato_langfuse_prompts import LangfusePromptError, get_prompt


def _parse_args(argv):
    parser = argparse.ArgumentParser(
        prog="try_live.py",
        description="Fetch + compile a Langfuse-managed prompt (live smoke check).",
    )
    parser.add_argument("name", help="Prompt name (may contain slashes)")
    parser.add_argument("--label", default="latest",
                        help="Label to fetch (default: latest)")
    parser.add_argument("--version", type=int, default=None,
                        help="Specific version (overrides --label)")
    parser.add_argument("--host", default=None,
                        help="Langfuse base URL (default: $LANGFUSE_HOST or EU cloud)")
    parser.add_argument("--raw", action="store_true",
                        help="Print the raw chat message list instead of flattened text")
    parser.add_argument("vars", nargs="*", metavar="key=value",
                        help="Compile variables, e.g. var1=hello var2=world")
    return parser.parse_args(argv)


def _parse_vars(pairs):
    variables = {}
    for item in pairs:
        if "=" not in item:
            raise SystemExit(f"error: variable '{item}' is not in key=value form")
        key, value = item.split("=", 1)
        variables[key] = value
    return variables


def main(argv=None):
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    variables = _parse_vars(args.vars)

    try:
        prompt = get_prompt(
            args.name,
            label=args.label,
            version=args.version,
            host=args.host,
            cache_ttl=0,  # always fetch fresh for a smoke check
        )
    except LangfusePromptError as e:
        print(f"FAILED: {e}", file=sys.stderr)
        print(
            "\nHints:\n"
            "  * Set LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY (and LANGFUSE_HOST\n"
            "    for US / self-host).\n"
            "  * If the prompt has no 'production' version yet, use --label latest\n"
            "    (the default) or --version N.",
            file=sys.stderr,
        )
        return 1

    print(f"name    : {prompt.name}")
    print(f"version : {prompt.version}")
    print(f"type    : {prompt.type}")
    print(f"labels  : {', '.join(prompt.labels) or '(none)'}")
    print(f"source  : {prompt.source}")
    print("-" * 40)
    if args.raw and prompt.type == "chat":
        for msg in prompt.compile(**variables):
            print(msg)
    else:
        print(prompt.compiled_text(**variables))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
