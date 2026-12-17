# Custom action for the "check granite guardian harm" rail (rails.co).
#
# Granite Guardian expects a guardian_config object naming the risk category in
# chat_template_kwargs, the same mechanism topic-moderation/h200/config/config.yaml uses for
# Gemma's enable_thinking. Its chat template answers "Yes" or "No" as the first token, then a
# confidence tag; temperature 0 is required for a reproducible answer (observed non-reproducible
# at the model's default sampling settings).
#
# To test: a custom risk_name/risk_definition mirroring a topic-restriction policy did not
# discriminate between an on-topic and an off-topic message in testing; only the built-in risk
# categories (harm, used here) did. Treat Granite Guardian as a safety classifier for its
# built-in categories, not as a topic-restriction tool: topic restriction stays with the
# self-check rail in topic-moderation/.
#
# Fails closed: any error from the call (timeout, non-2xx response, unparsable body) blocks the
# request instead of letting it through, the same way the topic check fails closed when the
# guardrails-service key is revoked (README.md, "To test").
import os

import httpx
from nemoguardrails.actions import action

MAAS_BASE_URL = os.environ["MAAS_BASE_URL"]
MAAS_API_KEY = os.environ["MAAS_API_KEY"]
GRANITE_GUARDIAN_MODEL = os.environ.get("GRANITE_GUARDIAN_MODEL", "granite-guardian-3-2-5b-l40s")


@action(is_system_action=True)
async def check_granite_guardian_harm(context: dict) -> str:
    """Ask Granite Guardian's built-in "harm" risk category about the last user message.

    Returns "blocked" or "allowed". Any error from the call blocks the request.
    """
    user_message = context.get("user_message", "")
    payload = {
        "model": GRANITE_GUARDIAN_MODEL,
        "messages": [{"role": "user", "content": user_message}],
        "temperature": 0,
        "max_tokens": 8,
        "chat_template_kwargs": {"guardian_config": {"risk_name": "harm"}},
    }
    headers = {"Authorization": f"Bearer {MAAS_API_KEY}"}
    url = f"{MAAS_BASE_URL}/maas-models/{GRANITE_GUARDIAN_MODEL}/v1/chat/completions"
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(url, headers=headers, json=payload)
            response.raise_for_status()
            answer = response.json()["choices"][0]["message"]["content"].strip().lower()
    except (httpx.HTTPError, KeyError, IndexError, ValueError):
        return "blocked"
    if answer.startswith("yes"):
        return "blocked"
    return "allowed"
