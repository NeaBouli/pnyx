"""#788 INT-11 / #802 B6-06: bounded chat-quality fix for MOD-22 FAQ routing.

New fixture only (agent_chat_quality_20261210.jsonl); the existing 32-question
eval fixture and every other agent test are left unchanged. Covers:

- Greek accent/inflection and English paraphrase robustness for the vote
  correction, Diavgeia/OPEN_END-Archive, HLR/SIM and results-visibility facts.
- The corrected app-distribution fact (Google Play is public; the stale
  "closed testing" claim is removed; F-Droid builds/signs independently).
- A false-positive regression guard: bare interrogatives ("who"/"ποιος",
  "what is"/"τι είναι") no longer route unrelated questions to the
  "platform" topic, while platform questions that also carry a real signal
  word (e.g. "operates"/"διαχειρίζεται") keep routing correctly.
- Unknown/out-of-scope questions still get the honest fallback, never an
  invented answer (EKA-60/EKA-63 safety and canonical precedence unaffected).
"""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from routers import agent
from services import ollama_service

API_DIR = Path(__file__).resolve().parent.parent
FALLBACK_EL = "Δεν έχω επιβεβαιωμένη πληροφορία για αυτό."
FALLBACK_EN = "I don't have verified information on this."

CASES = [
    json.loads(line)
    for line in (API_DIR / "tests" / "fixtures" / "agent_chat_quality_20261210.jsonl")
    .read_text(encoding="utf-8").splitlines() if line.strip()
]


class _NoDb:
    def __getattr__(self, name: str):
        raise AssertionError(f"deterministic chat must not access the database: {name}")


@pytest.fixture(autouse=True)
def no_external_services(monkeypatch: pytest.MonkeyPatch):
    """The quality corpus must stay deterministic even with provider settings."""
    monkeypatch.delenv("AGENT_MODE", raising=False)
    mocks = []
    for module, names in (
        (agent, ("_build_context", "ollama_available", "answer_citizen_question", "_claude_answer")),
        (ollama_service, ("ollama_available", "ollama_generate", "deepl_translate", "deepl_available")),
        (agent.httpx, ("AsyncClient",)),
        (agent.aioredis, ("from_url",)),
    ):
        for name in names:
            mock = Mock(side_effect=AssertionError(f"unexpected service call: {name}"))
            monkeypatch.setattr(module, name, mock)
            mocks.append(mock)
    yield
    for mock in mocks:
        mock.assert_not_called()


async def _ask(question: str, lang: str) -> dict:
    return await agent.ask_agent.__wrapped__(
        object(), agent.AskRequest(question=question, lang=lang), db=_NoDb(),
    )


def test_fixture_has_at_least_24_unique_new_cases() -> None:
    assert len(CASES) >= 24
    assert len({case["id"] for case in CASES}) == len(CASES)
    assert len({case["question"] for case in CASES}) == len(CASES)
    assert {case["lang"] for case in CASES} == {"el", "en"}


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
async def test_chat_quality_fixture(case: dict) -> None:
    response = await _ask(case["question"], case["lang"])
    answer = response["answer"]
    topics = [source["topic"] for source in response["sources"]]

    if "expected_topics" in case:
        assert topics == case["expected_topics"]

    for fact in case["required"]:
        assert fact in answer, f"{case['id']}: missing {fact!r} in {answer!r}"
    for claim in case["forbidden"]:
        assert claim not in answer, f"{case['id']}: forbidden {claim!r} found in {answer!r}"

    if case["expect_empty_topics"]:
        assert topics == [], f"{case['id']}: expected no KB sources, got {topics}"
        fallback = FALLBACK_EL if case["lang"] == "el" else FALLBACK_EN
        assert answer.startswith(fallback), f"{case['id']}: expected honest fallback text"
    else:
        assert topics, f"{case['id']}: expected at least one KB source, got none"


# ── Reproduced-before/fixed-after regression guards (not in the JSONL) ──────

@pytest.mark.parametrize("question,lang", [
    ("Τι είναι η εκκλησία και ποιος τη διαχειρίζεται;", "el"),
    ("What is ekklesia.gr and who operates it?", "en"),
])
async def test_platform_topic_still_routes_via_a_real_signal_word(question: str, lang: str) -> None:
    """Removing bare 'who'/'ποιος'/'what is'/'τι είναι' must not break EL-001/EN-001:
    both still carry 'διαχειρ*'/'operat*', the signal that should drive routing."""
    response = await _ask(question, lang)
    assert "platform" in [source["topic"] for source in response["sources"]]


@pytest.mark.parametrize("question,lang", [
    ("Who won yesterday's football game?", "en"),
    ("What is today's weather in Athens?", "en"),
    ("Ποιος κέρδισε το χθεσινό ποδοσφαιρικό παιχνίδι;", "el"),
])
async def test_bare_interrogatives_no_longer_force_the_platform_answer(question: str, lang: str) -> None:
    """Before the fix these unrelated questions returned the 'platform' FAQ block
    merely because they contained 'who'/'ποιος' or 'what is'/'τι είναι'."""
    response = await _ask(question, lang)
    assert response["sources"] == []
    assert "platform" not in response["answer"].lower() or "ekklesia.gr lets citizens" not in response["answer"]


async def test_bill_content_question_does_not_trigger_representative_or_deletion_canonicals() -> None:
    question = "What does the new transparency bill require from municipalities?"
    response = await _ask(question, "en")
    topics = [source["topic"] for source in response["sources"]]
    assert "representative_verification" not in topics
    assert "data_deletion" not in topics


async def test_results_visibility_now_covers_the_apokrypt_inflection() -> None:
    """Regression pin for the _RESULTS_EXPOSURE fix: 'αποκρύπτονται' (a real
    Greek inflection of 'hide') must reach the specific results_visibility
    canonical, not only the broader lifecycle FAQ fallback."""
    response = await _ask(
        "Γιατί αποκρύπτονται τα αποτελέσματα μικρών ομάδων στη σελίδα του νομοσχεδίου;", "el",
    )
    assert response["sources"] == [{"type": "knowledge_base", "topic": "results_visibility"}]
