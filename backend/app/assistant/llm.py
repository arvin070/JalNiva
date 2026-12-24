"""Optional language-model provider for the assistant.

Providers: "none" (default; nothing is called), "ollama" (local model) or
"openai_compatible" (any /v1/chat/completions server, local or hosted). The model is used
only to (a) pick an intent from a fixed list when the rule-based router is unsure and
(b) rephrase facts that tools already produced. Its output is validated: an unknown intent
is ignored and a rephrased answer that fails verification is discarded.
"""

import json
from typing import Any

import httpx

from app.core.logging import get_logger

log = get_logger("jalniva.assistant.llm")


class LLM:
    def __init__(self, settings):
        self.provider = settings.llm_provider
        self.base = settings.llm_base_url.rstrip("/")
        self.model = settings.llm_model
        self.key = settings.llm_api_key
        self.timeout = settings.llm_timeout_s

    @property
    def enabled(self) -> bool:
        return self.provider != "none"

    def describe(self) -> dict[str, Any]:
        return {"provider": self.provider, "model": self.model if self.enabled else None,
                "base_url": self.base if self.enabled else None,
                "role": "routing of ambiguous questions and rephrasing of verified facts only"}

    def status(self) -> dict[str, Any]:
        if not self.enabled:
            return {**self.describe(), "available": False,
                    "reason": "No model configured; deterministic answers are used"}
        try:
            url = f"{self.base}/api/tags" if self.provider == "ollama" else f"{self.base}/v1/models"
            r = httpx.get(url, timeout=5, headers=self._headers())
            return {**self.describe(), "available": r.status_code == 200,
                    "reason": None if r.status_code == 200 else f"HTTP {r.status_code}"}
        except httpx.HTTPError as exc:
            return {**self.describe(), "available": False, "reason": type(exc).__name__}

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.key}"} if self.key else {}

    def chat(self, system: str, user: str, json_mode: bool = False) -> str | None:
        """One completion, or None on any failure (the caller falls back)."""
        if not self.enabled:
            return None
        msgs = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        try:
            if self.provider == "ollama":
                body: dict[str, Any] = {"model": self.model, "messages": msgs, "stream": False,
                                        "options": {"temperature": 0}}
                if json_mode:
                    body["format"] = "json"
                r = httpx.post(f"{self.base}/api/chat", json=body, timeout=self.timeout)
                r.raise_for_status()
                return r.json()["message"]["content"]
            body = {"model": self.model, "messages": msgs, "temperature": 0}
            if json_mode:
                body["response_format"] = {"type": "json_object"}
            r = httpx.post(f"{self.base}/v1/chat/completions", json=body, timeout=self.timeout,
                           headers=self._headers())
            r.raise_for_status()
            return r.json()["choices"][0]["message"]["content"]
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            log.warning("llm call failed", extra={"error": type(exc).__name__})
            return None

    def classify(self, query: str, intents: dict[str, str]) -> str | None:
        sys = ("Classify the user's question about a water-conservation project into exactly "
               "one intent. Reply as JSON {\"intent\": \"<id>\"}. Allowed intents:\n" +
               "\n".join(f"- {k}: {v}" for k, v in intents.items()))
        out = self.chat(sys, query, json_mode=True)
        try:
            intent = json.loads(out or "{}").get("intent")
        except ValueError:
            return None
        return intent if intent in intents else None

    def rephrase(self, query: str, language: str, facts: dict[str, Any], draft: str) -> str | None:
        lang = "Tamil" if language == "ta" else "English"
        sys = ("You rewrite a draft answer for a government water-conservation planning tool. "
               f"Answer in {lang}. Use ONLY the facts given; do not add numbers, names, sites, "
               "approvals or recommendations that are not in the facts. Keep every number "
               "exactly as written. Keep warnings. Be concise.")
        fj = json.dumps(facts, ensure_ascii=False)[:6000]
        user = f"Question: {query}\n\nFacts (JSON):\n{fj}\n\nDraft answer:\n{draft}"
        return self.chat(sys, user)
