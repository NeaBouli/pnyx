# FAQ assistant quality correction — 10 December 2026

Scope: #788 / INT-20261129-11, tracked as B6-06 in #802. This is a
correction to the existing deterministic FAQ assistant, not a model change.

## Reproduced problems and changes

- Bare interrogatives such as `who` and `what is` matched the platform FAQ
  for unrelated sports/weather questions. Use bounded platform phrases;
  unsupported questions keep the explicit unknown-answer fallback.
- Recognize the Greek hiding inflections used in questions about protected
  results. Existing privacy/canonical routing retains precedence.
- Explain that HLR does not establish SIM possession. It still sends the
  number transiently to the API/provider; this change adds no verification.
- Explain the current Diavgeia Archive behavior and distinguish the separate
  consensus scale from the planned time-limited voting lifecycle (#801).
- Replace stale Google Play closed-test wording with the public package
  link. F-Droid builds/signs independently; channel availability can differ.
- Questions about current vote totals or latest bills explicitly state that
  fixed answers cannot verify live data and link to the current lists.
  No invented totals or bill summaries are generated.

The live-data branch excludes vote-allowance and Arweave-publication questions.
Four additional EL/EN regressions reproduced that review finding before the
correction; existing FAQ topic ranking is preserved for those questions.

The municipal/download canonical branches reuse the reviewed bilingual fact
blocks to avoid maintaining a second conflicting copy.

## Offline evidence

Baseline: `163ac74025af1dc9aaf863e7874de6ddff2f87bd`.

The new synthetic EL/EN corpus contains 37 questions with required/forbidden
claims and topic/fallback checks. Evaluating the same corpus against the
baseline and candidate gives **18/37 before, 37/37 after**. This measures the
specified cases, not general conversational accuracy. No real user queries
or personal data are included.

`apps/api/tests/test_agent_chat_quality_20261210.py` guards the cases against
database, Redis, HTTP, translation and model calls. The existing evaluation
fixture and privacy/budget suites are unchanged. Focused suites:
**1,026 passed, 1 skipped**; expanded agent regression:
**1,423 passed, 1 skipped**. The private evidence includes both baseline and
candidate responses. No paid project-model requests were used.

## Remaining boundaries

The assistant remains `faq-deterministic`; it is not trained on live bills
and cannot explain arbitrary current bill content. Optional model evaluation
(#787 / B8-02) remains separate. Hybrid mode, budgets, flags, providers,
dependencies and clients are unchanged.

Offline verification is not a production verification. Merge requires the
candidate's CI/review gates; an API rollout requires separate owner approval
and live EL/EN response checks. No mobile build is required for this API-only
change.
