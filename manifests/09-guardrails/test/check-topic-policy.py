#!/usr/bin/env python3
"""Run the topic policy test messages and compare with the expected result.

Two modes:

  policy   Sends the "self check input" call itself to the unguarded model: the prompt from
           prompts.yml with the message filled in, thinking off, temperature 0.001, and the
           max_tokens of the prompt. Parses the answer like NeMo Guardrails (is_content_safe).
           Use it to tune the policy before deploying the guardrails server, or after a change.
  guarded  Sends each message to the guarded model, end to end. A message counts as blocked
           when the answer is the refusal text from rails.co. Allowed messages call the main
           model; max_tokens is kept small to save tokens.

Both modes call the MaaS gateway with a MaaS API key and send only inference requests. They
change nothing on the cluster. Standard library only, except PyYAML for reading prompts.yml in
policy mode (package python3-pyyaml).

Examples:
  export MAAS=https://maas.example.com MAAS_API_KEY=sk-oai-...
  ./check-topic-policy.py policy --model gemma-4-31b
  ./check-topic-policy.py guarded --model gemma-4-31b-guarded

For a gateway certificate from a private CA, pass --ca-file or set SSL_CERT_FILE.

Mirrors red-hat-data-services/NeMo-Guardrails, branch rhoai-3.5, commit 051b3d7:
nemoguardrails/library/self_check/input_check/actions.py (rendering and call parameters) and
nemoguardrails/llm/output_parsers.py (is_content_safe).
"""

import argparse
import json
import os
import re
import ssl
import sys
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEFAULT_CONFIG = HERE.parent / "topic-moderation" / "h200" / "config"

# config.lowest_temperature in NeMo Guardrails (RailsConfig default).
LOWEST_TEMPERATURE = 0.001


def load_cases(path):
    cases = []
    for number, line in enumerate(path.read_text().splitlines(), start=1):
        if not line.strip() or line.startswith("#"):
            continue
        expected, _, message = line.partition("\t")
        if expected not in ("allow", "block") or not message:
            sys.exit(f"{path}:{number}: expected 'allow' or 'block', a tab, and a message")
        cases.append((expected, message))
    return cases


def load_policy(config_dir):
    try:
        import yaml
    except ImportError:
        sys.exit("policy mode needs PyYAML (python3-pyyaml) to read prompts.yml")
    prompts = yaml.safe_load((config_dir / "prompts.yml").read_text())["prompts"]
    for prompt in prompts:
        if prompt.get("task") == "self_check_input":
            return prompt["content"], prompt.get("max_tokens") or 1024
    sys.exit(f"no self_check_input prompt in {config_dir / 'prompts.yml'}")


def load_refusal(config_dir):
    match = re.search(r'define bot refuse to respond\s*\n\s*"([^"]+)"',
                      (config_dir / "rails.co").read_text())
    if not match:
        sys.exit(f"no 'define bot refuse to respond' message in {config_dir / 'rails.co'}")
    return match.group(1)


def is_content_safe(response):
    """Same decision as nemoguardrails.llm.output_parsers.is_content_safe."""
    words = re.sub(r"\W+", " ", response.lower().strip()).split(" ")[:2]
    for prefix, safe in (("safe", True), ("unsafe", False), ("yes", False), ("no", True)):
        if prefix in words:
            return safe
    return False


def chat(args, context, model, messages, max_tokens, extra=None):
    body = {"model": model, "messages": messages, "max_tokens": max_tokens, **(extra or {})}
    request = urllib.request.Request(
        f"{args.maas.rstrip('/')}/maas-models/{model}/v1/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {args.api_key}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, context=context, timeout=args.timeout) as response:
            data = json.load(response)
    except urllib.error.HTTPError as error:
        return None, f"HTTP {error.code}: {error.read()[:200].decode(errors='replace')}"
    except (urllib.error.URLError, TimeoutError) as error:
        return None, str(error)
    return (data["choices"][0]["message"].get("content") or "").strip(), None


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("mode", choices=("policy", "guarded"))
    parser.add_argument("--model", required=True,
                        help="policy: the unguarded model (gemma-4-31b); guarded: gemma-4-31b-guarded")
    parser.add_argument("--maas", default=os.environ.get("MAAS"),
                        help="MaaS gateway URL, default $MAAS (https://maas.example.com)")
    parser.add_argument("--api-key", default=os.environ.get("MAAS_API_KEY"),
                        help="MaaS API key, default $MAAS_API_KEY")
    parser.add_argument("--cases", type=Path, default=HERE / "prompts.tsv")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG,
                        help="directory with prompts.yml and rails.co")
    parser.add_argument("--ca-file", help="CA bundle for the gateway certificate")
    parser.add_argument("--timeout", type=int, default=120)
    args = parser.parse_args()
    if not args.maas or not args.api_key:
        parser.error("set --maas and --api-key, or MAAS and MAAS_API_KEY")

    context = ssl.create_default_context(cafile=args.ca_file)
    cases = load_cases(args.cases)
    if args.mode == "policy":
        template, max_tokens = load_policy(args.config)
    else:
        refusal = load_refusal(args.config)

    failures = 0
    for expected, message in cases:
        if args.mode == "policy":
            # Plain substitution matches the sandboxed Jinja render (no autoescape) for this
            # template, which uses only {{ user_input }}.
            prompt = template.replace("{{ user_input }}", message)
            answer, error = chat(args, context, args.model, [{"role": "user", "content": prompt}],
                                 max_tokens, {"temperature": LOWEST_TEMPERATURE,
                                              "chat_template_kwargs": {"enable_thinking": False}})
            actual = None if error else ("allow" if is_content_safe(answer) else "block")
        else:
            answer, error = chat(args, context, args.model, [{"role": "user", "content": message}], 64)
            actual = None if error else ("block" if answer == refusal else "allow")

        if error:
            status, detail = "ERROR", error
        else:
            status, detail = ("ok" if actual == expected else "FAIL"), answer.replace("\n", " ")[:60]
        failures += status != "ok"
        print(f"{status:5}  expected {expected:5}  got {actual or '-':5}  {message[:70]:70}  | {detail}")

    print(f"\n{len(cases) - failures} of {len(cases)} as expected")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
