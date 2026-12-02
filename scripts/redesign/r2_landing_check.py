#!/usr/bin/env python3
"""Fail-closed validator for the production landing-page redesign.

Checks:
 1. R0 byte-parity for every public page outside the separately gated Landing,
    Community and Wiki surfaces.
 2. docs/index.html preservation — metadata, JSON-LD, API/storage/external-host
    contracts, form semantics, script count and all non-navigation bilingual
    content remain present while the owner-approved design structure may change.
 3. Structural additions — semantic shell, exact handoff hero/live/history
    structures, local stylesheet links and prototype-runtime exclusion.
 4. CSS file checks — all redesign CSS files must exist inside
    docs/assets/redesign-v2/, be contained within docs/, and the CSS files
    must not introduce gradients, non-none box-shadows, negative
    letter-spacing, viewport-scaled font sizes, or external @import rules.

Exit code 0 = clean; exit code 2 = violations found (nothing written).

Run with:
    python3 scripts/redesign/r2_landing_check.py
    python3 scripts/redesign/r2_landing_check.py --json
"""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import re
import sys
from html.parser import HTMLParser
from pathlib import Path

# same-directory import
sys.path.insert(0, str(Path(__file__).resolve().parent))
import r0_inventory  # noqa: E402
import approved_analytics_delta  # noqa: E402

REPO_ROOT = r0_inventory.REPO_ROOT
DOCS_DIR = r0_inventory.DOCS_DIR
R0_INVENTORY_FILE = REPO_ROOT / "docs/planning/r0/R0_DOCS_SURFACE_INVENTORY.json"

# Relative paths of the R2 CSS files (relative to docs/)
R2_CSS_RELS: list[str] = [
    "assets/redesign-v2/tokens.css",
    "assets/redesign-v2/foundation.css",
    "assets/redesign-v2/r2-landing.css",
    "assets/redesign-v2/r5-landing-fidelity.css",
]

# These parser-backed categories are functional/content contracts. R2 may not
# alter them at all; visual additions are represented by the explicit allowed
# deltas below instead of brittle string/regex counts.
PRESERVED_EXACT_KEYS: tuple[str, ...] = (
    "document",
    "meta",
    "seo",
    "json_ld",
    "forms",
    "api_contracts",
    "storage",
    "media",
    "interactions",
    "scripts",
    "external_hosts",
    "states",
    "errors",
)

# Landing R5 intentionally adds presentation markup and an aria-live region.
# Forms, media and scripts use stricter purpose-built checks below while the
# shared exact-key constant remains intact for the wiki preservation gate.
LANDING_PRESERVED_EXACT_KEYS: tuple[str, ...] = tuple(
    key for key in PRESERVED_EXACT_KEYS
    if key not in {"forms", "media", "scripts", "states"}
)

GATED_PUBLIC_PAGES = {
    "docs/index.html",
    "docs/community.html",
    "docs/wiki/index.html",
    "docs/wiki/api.html",
    "docs/wiki/architecture.html",
    "docs/wiki/broadcasting.html",
    "docs/wiki/contributing.html",
    "docs/wiki/database.html",
    "docs/wiki/delete-account.html",
    "docs/wiki/faq.html",
    "docs/wiki/modules.html",
    "docs/wiki/privacy.html",
    "docs/wiki/roadmap.html",
    "docs/wiki/security.html",
    "docs/wiki/whitepaper.html",
    "docs/wiki/zk-voting.html",
    # T-346: representative download section repaired (broken APK link + nonexistent web route removed).
    "docs/representative.html",
}

REMOVABLE_HEADER_PAIRS = {
    ("Beta", "Beta"),
    ("Πώς λειτουργεί", "How it works"),
    ("Διαφάνεια", "Transparency"),
    ("Χαρακτηριστικά", "Features"),
    ("Charts", "Charts"),
    ("Forum", "Forum"),
    ("Roadmap", "Roadmap"),
    ("Wiki", "Wiki"),
    ("Community", "Community"),
    ("Δήμος", "Municipality"),
    ("Λήψη App", "Download App"),
    ("Επικοινωνία", "Contact"),
}

ALLOWED_R5_INLINE_SCRIPTS = {
    0: {
        "index": 0,
        # T-9043 / Q-GH356: owner-approved same-bill comparison display;
        # reported party positions are explicitly not MP vote percentages.
        "sha256": "2d2fbe06400ef46b59e5044c0c1faeac986710cf04f7f27fbcda06d41826247f",
        "bytes": 10497,
    },
    1: {
        "index": 1,
        # T-9128: nullable CPLM hides dot/arrow and clears stale bilingual labels.
        # T-9039: owner-confirmed CPLM quadrant language follows currentLang
        # and the existing data-el/data-en toggle, including delayed responses.
        "sha256": "3b3cc40c0cad6c65fabb6d655dbb3ec1199d8478c39b7eff4d4a1a5913484b4e",
        "bytes": 2903,
    },
    3: {
        "index": 3,
        # T-9106 / T-9132 review: legal-modal copy describes pseudonymous
        # storage, expiring IP counters versus size-rotated logs, ordinary
        # Arweave aggregates versus paused ZK, and key replacement with the
        # nullifier retained. No behavior change.
        "sha256": "d5dc177aa0f9ca9460ba46af7048c880db44ca97d75f9d28e2c57789caf8fc01",
        "bytes": 4216,
    },
    4: {
        "index": 4,
        # T-9048: the existing EL/EN toggle also sets documentElement.lang.
        # No other script behavior or fingerprint is exempted.
        "sha256": "eb7fa7f5de3c172fd478774f0a567c40a6a8250a60db2562f4023aac7a16617d",
        "bytes": 647,
    },
    5: {
        "index": 5,
        # T-394 (EKA-14): ticket login/avatar rendered via DOM properties with
        # an https GitHub-avatar allowlist instead of innerHTML concatenation.
        # #356: six-phase cycle status labels and live result bars.
        # T-9128: nullable latest-result/ticker counts, shares and participation.
        "sha256": "f0758af21846772ff7a7512a8f70c115aa862b92b90d187ffa2cb901dc36d353",
        "bytes": 21493,
    },
    6: {
        "index": 6,
        # T-415 (EKA-62): chat widget renders question, answer and sources
        # via textContent on created nodes, shows a distinct bilingual 429
        # state with retry, closes on Escape, and renders every public-safe
        # source returned by the API.
        "sha256": "213091827168f7076f0d0bfa29a1f009d18ff2ae3ea88ad8742198d45fa7ffee",
        "bytes": 5554,
    },
}

# The representative APK link was broken (dead download path) and replaced with
# a truthful availability link, removing the old identical-pair label.
ALLOWED_R5_BILINGUAL_REMOVALS = {
    ("📲 APK", "📲 APK"),
}

# T-9153 (owner-requested): donation intake stays paused; remove the active
# Beta roadmap claim in both languages. All other roadmap content is preserved.
ALLOWED_PAUSED_DONATION_BILINGUAL_REMOVALS = {
    ("Stripe Δωρεές", "Stripe Donations"),
}

# #356: approved democracy-cycle rework. The legacy phase copy is
# replaced by the six handoff phases, the result tile's permanently hidden
# representativity widget is removed (the Rep/CPLM row now sits directly
# below), and the cycle gains a pause/play button with fold-aware timers.
ALLOWED_DEMO_CYCLE_BILINGUAL_REMOVALS = {
    ("Κάθε απόφαση διανύει 6 φάσεις — από τη Βουλή στους πολίτες.",
     "Every decision goes through 6 phases — from Parliament to citizens."),
    ("Ανάλυση Νόμου", "Law Analysis"),
    ("AI Σύνοψη...", "AI Summary..."),
    ("Ενεργοποίηση", "Activation"),
    ("Ψηφοφορία ανοιχτή", "Voting open"),
    ("Ψηφοφορία Πολιτών", "Citizen Vote"),
    ("24ω Παράθυρο", "24h Window"),
    ("Αντιπροσωπευτικότητα", "Representativity"),
}
# T-592 (owner-approved 2026-10-04): the roadmap line no longer says the guarded Parliament
# ZK rollout is live; it is paused since 2026-10-03 for a security review.
ALLOWED_ZK_PAUSE_BILINGUAL_REMOVALS = {
    ("Semaphore ZK Proofs — guarded Parliament rollout ενεργό",
     "Semaphore ZK Proofs — guarded Parliament rollout live"),
    ("ZK Arweave — αυτόματη δημοσίευση για Βουλή από ομάδα 5+",
     "ZK Arweave — auto-publication for Parliament groups of 5+"),
}
# T-614 (coordinator-approved 2026-10-09, Gio delegation): the Android download card moves from
# the v1.0.32/vC61 Direct APK to the published v1.0.33/vC62 asset, and the Google Play card
# subtitle reflects vC62 in closed testing with production pending (title stays "Υπό έλεγχο").
ALLOWED_V62_BILINGUAL_REMOVALS = {
    ("v1.0.32 · vC61 δημοσιευμένο", "v1.0.32 · vC61 published"),
    ("vC61 υποβλήθηκε · αναμονή έγκρισης", "vC61 submitted · approval pending"),
}
# T-9106 (Gio approved "correct now", 2026-10-11): public claims match the
# current implementation. The key pair is created on the server and handed to
# the device (EVA-001); votes are pseudonymous, not anonymous (EVA-006);
# unproven GDPR/"no personal data" badges are removed (EVA-015); iOS is not
# available and TrueRepublic/PnyxCoin is labelled planned (EVA-032).
# Counts are exact: "Πλήρης Ανωνυμία" appeared twice (feature card + values).
ALLOWED_T9106_CLAIMS_BILINGUAL_REMOVALS = Counter({
    ("Πλήρης Ανωνυμία", "Full Anonymity"): 2,
})
ALLOWED_T9106_CLAIMS_BILINGUAL_REMOVALS.update({
    # T-9132 review: signatures do not conceal vote choices from the server.
    ("Κάθε ψήφος υπογράφεται ψηφιακά. Ο server δεν γνωρίζει τι ψηφίσατε.",
     "Every vote is digitally signed. The server never knows what you voted."),
    ("Πλήρης συμμόρφωση", "Fully compliant"),
    ("Ed25519 κλειδί μόνο στη συσκευή σας.", "Ed25519 key only on your device."),
    ("Ed25519 κρυπτογραφία. Κανένα προσωπικό δεδομένο στον server.",
     "Ed25519 cryptography. No personal data on server."),
    ("Ανώνυμη Συμμετοχή", "Anonymous Participation"),
    ("TrueRepublic Bridge και PnyxCoin", "TrueRepublic Bridge and PnyxCoin"),
    ("Κανένα email · Κανένα προσωπικό δεδομένο · Η κοινότητα αποφασίζει",
     "No email · No personal data · Community decides"),
    ("Ed25519 υπογραφή — πλήρως ανώνυμο", "Ed25519 signature — fully anonymous"),
    ("Ψηφίστε απευθείας από το κινητό σας. Ανώνυμα, ασφαλή, κρυπτογραφημένα. Android APK διαθέσιμο — iOS μέσω PWA.",
     "Vote directly from your phone. Anonymous, secure, encrypted. Android APK available — iOS via PWA."),
    ("Secure Enclave · Ed25519 · Βιομετρική Επαλήθευση",
     "Secure Enclave · Ed25519 · Biometric Verification"),
    ("Κανένα όνομα, email ή λογαριασμός. Μόνο κρυπτογραφικό κλειδί στη συσκευή σας.",
     "No name, email, or account. Only a cryptographic key on your device."),
})
# T-9106: meta description/og/twitter and the JSON-LD featureList/description
# drop "Ανώνυμο"/"Anonymous" and "GDPR compliant"; exact category hashes.
ALLOWED_T9106_CLAIMS_HASH = {
    "meta": "eb846fa69692692139d693340e54f627ed00bcb29061e6e2e2b0ad4d1bc22c98",
    "json_ld": "1993c92ba1d33cb012e4cda04885e2582642a1a738343502a592ba1696db3755",  # B08: conditional Arweave featureList claim
}
ALLOWED_APK_HREF_REPLACEMENT = {
    # Owner-authorized Direct download refresh to v1.0.40/vC69; publication requires verified artifact.
    "https://github.com/NeaBouli/pnyx/releases/download/v1.0.32/ekklesia-v1.0.32-vC61-DIRECT.apk":
        "https://github.com/NeaBouli/pnyx/releases/download/v1.0.40/ekklesia-v1.0.40-vC69-DIRECT.apk",
}
ALLOWED_DEMO_CYCLE_INTERACTION_COUNTS = {"add_event_listener_count": 8, "set_timeout_count": 2}
ALLOWED_DEMO_CYCLE_FORM_CONTROLS = ({"tag": "button", "type": "button", "id": "cycleToggle"},)

# T-346: nav logo changed from pnx.png to the supplied owl handoff asset.
# Exactly one baseline pnx.png occurrence is replaced; the others remain.
ALLOWED_NAV_MEDIA_REPLACEMENT = {"old": "pnx.png", "new": "assets/redesign-v2/ekklesia-mark.png", "count": 1}

# The fold/panel JS is a presentation-only deferred script added in R5.
ALLOWED_R5_EXTERNAL_SCRIPT = {
    "src": "assets/redesign-v2/landing-folds.js",
    "attrs": {"src": "assets/redesign-v2/landing-folds.js", "defer": ""},
}

ALLOWED_R2_BILINGUAL_PAIR = {
    "data_el": "Μετάβαση στο κύριο περιεχόμενο",
    "data_en": "Skip to main content",
    "tag": "a",
}
ALLOWED_R2_LINK = {
    "class": "pnx2-skip",
    "data_el": "Μετάβαση στο κύριο περιεχόμενο",
    "data_en": "Skip to main content",
    "href": "#main",
    "kind": "fragment",
    "text": "Μετάβαση στο κύριο περιεχόμενο",
}
ALLOWED_R2_FRAGMENT = {"href": "#main", "resolved": True, "target_id": "main"}
ALLOWED_R2_RESOURCES: tuple[dict[str, str], ...] = tuple(
    {"kind": "relative-file", "source": "link.href", "url": href}
    for href in R2_CSS_RELS
)
ALLOWED_R2_RESOURCES = (*ALLOWED_R2_RESOURCES, {"kind": "fragment", "source": "a.href", "url": "#main"})

# (regex pattern, human-readable label) — prohibited in all R2 CSS files.
# box-shadow: none is explicitly permitted (it is a removal rule).
CSS_PROHIBITED: list[tuple[str, str]] = [
    (r"(?:linear|radial|conic)-gradient\s*\(", "gradient"),
    (r"box-shadow\s*:[^;]*?(?:px|em|rem|%|vw|vh|rgba?\(|#[0-9a-fA-F])", "non-none box-shadow"),
    (r"letter-spacing\s*:\s*-", "negative letter-spacing"),
    (r"font-size\s*:[^;{}]*\b[\d.]+\s*vw\b", "viewport-scaled font size"),
    (r"@import\s+(?:url\(\s*)?['\"]?\s*(?:https?:)?//", "external @import"),
]

VOID_ELEMENTS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
    "meta", "param", "source", "track", "wbr",
})


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _load_r0_inventory(inv_file: Path | None = None) -> dict:
    path = inv_file or R0_INVENTORY_FILE
    if not path.is_file():
        sys.exit(f"r2_landing_check: R0 inventory missing: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Check 1 — 34-page byte-parity
# ---------------------------------------------------------------------------

def check_parity(inv: dict, repo_root: Path) -> list[str]:
    """Return violations for public pages outside their approved phase gates."""
    violations: list[str] = []
    for page in inv["pages"]:
        if page["path"] in GATED_PUBLIC_PAGES:
            continue
        file_path = repo_root / page["path"]
        if not file_path.is_file():
            violations.append(f"parity: {page['path']}: missing file")
            continue
        actual = _sha256_file(file_path)
        expected = approved_analytics_delta.expected_sha256(page["path"], page["sha256"])
        if actual != expected:
            violations.append(
                f"parity: {page['path']}: sha256 changed — "
                f"page is outside the Landing/Community/Wiki phase gates "
                f"(got {actual[:12]}…, expected {expected[:12]}…)"
            )
    return violations


# ---------------------------------------------------------------------------
# Check 2 — docs/index.html content preservation (direct presence checks)
# ---------------------------------------------------------------------------

def _counter(values: list[object] | tuple[object, ...]) -> Counter[str]:
    return Counter(r0_inventory.canonical_json(value) for value in values)


def _check_exact_delta(
    label: str,
    baseline: list[object],
    current: list[object],
    allowed_additions: list[object] | tuple[object, ...],
) -> list[str]:
    expected = _counter(baseline) + _counter(allowed_additions)
    actual = _counter(current)
    if actual == expected:
        return []
    missing = list((expected - actual).elements())
    extra = list((actual - expected).elements())
    details: list[str] = []
    if missing:
        details.append(f"missing={missing}")
    if extra:
        details.append(f"unexpected={extra}")
    return [f"preservation: {label} differs ({'; '.join(details)})"]


# Q-GH356 approved 10.10.2026: same-bill comparison, existing public endpoint.
# The parser records the literal prefix; the reviewed inline-script pin also
# protects encodeURIComponent(billId) + '/results' and its visibility guards.
ALLOWED_COMPARISON_API_ADDITIONS = {
    "absolute_urls": ["https://api.ekklesia.gr/api/v1/public/bills/"],
    "relative_paths": ["/api/v1/public/bills/"],
    "fetch_arguments": ["https://api.ekklesia.gr/api/v1/public/bills/"],
}


# T-9149: only these parser categories change when scripts/listeners leave HTML.
# External asset bodies are independently pinned by the CSP inventory gate.
APPROVED_CSP_CONTRACT_HASH = {
    "api_contracts": "bad500148801f6c2532af0302ba86c0c1f982df01b5df5e2c24fbe9b73e9e4c4",
    "interactions": "daf7df31f77ee761506f250e183afb2901194973daf281ecfc8d1b3a8ca025fb",
    "storage": "229f39dd472e01defa0472206c29c05702166ebeae527c4e8048b1445cf6ede2",
    "external_hosts": "b928fe51f13071df9a72b058b67ebd1a597099a1c93d32c6ea48d2f6a2ad559a",
    # T-9170: shared Parliament attribution renderer on the live landing titles.
    "scripts": "6b4a24320f970ef522bc5360d96bb7960bc3219087ebd02f31756bef60284419"
}


def check_index_preservation(baseline: dict, current: dict) -> list[str]:
    """Preserve functional/content contracts while permitting the new layout."""
    baseline = approved_analytics_delta.baseline_without_analytics(baseline)
    violations: list[str] = []

    for key in LANDING_PRESERVED_EXACT_KEYS:
        if r0_inventory.hash_category(current.get(key)) == APPROVED_CSP_CONTRACT_HASH.get(key):
            continue
        if key == "api_contracts":
            b_api = baseline.get(key, {})
            c_api = current.get(key, {})
            if set(c_api) != set(b_api):
                violations.append("preservation: exact contract changed: api_contracts (keys)")
            for api_key, additions in ALLOWED_COMPARISON_API_ADDITIONS.items():
                violations.extend(_check_exact_delta(
                    f"api_contracts ({api_key})", b_api.get(api_key, []),
                    c_api.get(api_key, []), additions,
                ))
            continue
        if key == "interactions":
            # DOM reorder changes element_handler sequence but not the set.
            # Compare handler sets and scalar counts independently.
            b_int = baseline.get(key, {})
            c_int = current.get(key, {})
            b_sorted = sorted(
                tuple(sorted(
                    {**h, "href": ALLOWED_APK_HREF_REPLACEMENT.get(h["href"], h["href"])}.items()
                    if "href" in h else h.items()
                ))
                for h in b_int.get("element_handlers", [])
            )
            c_sorted = sorted(
                tuple(sorted(h.items())) for h in c_int.get("element_handlers", [])
            )
            if b_sorted != c_sorted:
                violations.append(f"preservation: exact contract changed: {key} (element_handlers)")
            scalar_keys = {k for k in b_int if k != "element_handlers"}
            for sk in scalar_keys:
                if ALLOWED_DEMO_CYCLE_INTERACTION_COUNTS.get(sk, b_int.get(sk)) != c_int.get(sk):
                    violations.append(f"preservation: exact contract changed: {key} ({sk})")
            continue
        if key == "seo" and r0_inventory.hash_category(current.get(key)) == (
            approved_analytics_delta.APPROVED_SEO_HASH.get("docs/index.html")
        ):
            continue
        if key in ALLOWED_T9106_CLAIMS_HASH and r0_inventory.hash_category(current.get(key)) == (
            ALLOWED_T9106_CLAIMS_HASH[key]
        ):
            continue
        if current.get(key) != baseline.get(key):
            violations.append(f"preservation: exact contract changed: {key}")

    # Header navigation is intentionally consolidated. Subtract exactly the
    # one known R0 header occurrence of each replaced pair; same-valued body
    # content remains protected.
    # B09: the exact approved schema-card correction is a content delta.
    from approved_audit_delta import APPROVED_LANDING_FACT_REPLACEMENTS
    baseline_pairs = Counter(
        APPROVED_LANDING_FACT_REPLACEMENTS.get(
            (item.get("data_el", ""), item.get("data_en", "")),
            approved_analytics_delta.LANDING_BILINGUAL_REPLACEMENTS.get(
                (item.get("data_el", ""), item.get("data_en", "")),
                (item.get("data_el", ""), item.get("data_en", "")),
            ),
        )
        for item in baseline["bilingual"]["pairs"]
    )
    for pair in (REMOVABLE_HEADER_PAIRS | ALLOWED_R5_BILINGUAL_REMOVALS
                 | ALLOWED_DEMO_CYCLE_BILINGUAL_REMOVALS | ALLOWED_ZK_PAUSE_BILINGUAL_REMOVALS
                 | ALLOWED_V62_BILINGUAL_REMOVALS | ALLOWED_PAUSED_DONATION_BILINGUAL_REMOVALS):
        if baseline_pairs[pair]:
            baseline_pairs[pair] -= 1
            if not baseline_pairs[pair]:
                del baseline_pairs[pair]
    baseline_pairs -= ALLOWED_T9106_CLAIMS_BILINGUAL_REMOVALS
    current_pairs = Counter(
        (item.get("data_el", ""), item.get("data_en", ""))
        for item in current["bilingual"]["pairs"]
    )
    if baseline_pairs - current_pairs:
        violations.append(
            "preservation: non-navigation bilingual content removed: "
            f"{list((baseline_pairs - current_pairs).elements())}"
        )

    # Form behavior is compared without visual/accessibility-only attributes.
    functional_form_keys = ("tag", "type", "id", "name", "value", "form", "required", "checked")
    normalize_controls = lambda controls: Counter(
        tuple((key, item.get(key)) for key in functional_form_keys if key in item)
        for item in controls
    )
    expected_controls = [*baseline["forms"]["controls"], *ALLOWED_DEMO_CYCLE_FORM_CONTROLS]
    if normalize_controls(current["forms"]["controls"]) != normalize_controls(expected_controls):
        violations.append("preservation: functional form controls changed")
    if current["forms"]["forms"] != baseline["forms"]["forms"]:
        violations.append("preservation: form definitions changed")

    # Runtime scripts may populate the new live presentation IDs, but only the
    # two reviewed R5 fingerprints may differ from the R0 baseline.
    # The R5 fold/panel JS is an allowed presentation-only addition.
    expected_external = list(baseline["scripts"]["external"])
    expected_external.insert(0, ALLOWED_R5_EXTERNAL_SCRIPT)
    if r0_inventory.hash_category(current["scripts"]) != APPROVED_CSP_CONTRACT_HASH["scripts"] and current["scripts"]["external"] != expected_external:
        violations.append("preservation: external scripts changed")
    expected_inline = [
        ALLOWED_R5_INLINE_SCRIPTS.get(item["index"], item)
        for item in baseline["scripts"]["inline"]
    ]
    if r0_inventory.hash_category(current["scripts"]) != APPROVED_CSP_CONTRACT_HASH["scripts"] and current["scripts"]["inline"] != expected_inline:
        violations.append("preservation: inline script fingerprints changed")

    # Existing media sources are content contracts. New decorative reuse is
    # allowed and alt text may improve, but no previous source may disappear.
    # T-346: one nav pnx.png replaced by the supplied owl asset.
    baseline_media = Counter(
        item.get("src") for item in baseline["media"]["elements"] if item.get("src")
    )
    baseline_media[ALLOWED_NAV_MEDIA_REPLACEMENT["old"]] -= ALLOWED_NAV_MEDIA_REPLACEMENT["count"]
    if not baseline_media[ALLOWED_NAV_MEDIA_REPLACEMENT["old"]]:
        del baseline_media[ALLOWED_NAV_MEDIA_REPLACEMENT["old"]]
    current_media = Counter(
        item.get("src") for item in current["media"]["elements"] if item.get("src")
    )
    if baseline_media - current_media:
        violations.append(
            f"preservation: media sources removed: {list((baseline_media - current_media).elements())}"
        )

    for key in ("duplicate_ids", "unresolved_fragment_targets"):
        if current["navigation"][key]:
            violations.append(f"preservation: navigation.{key} is not empty")

    expected_hrefs = [entry["href"] for entry in baseline["styles"]["external"]] + list(R2_CSS_RELS)
    current_hrefs = [entry["href"] for entry in current["styles"]["external"]]
    if current_hrefs != expected_hrefs:
        violations.append(
            f"preservation: external stylesheet order differs "
            f"(got {current_hrefs}, expected {expected_hrefs})"
        )

    if current["responsive"]["viewport_meta"] != baseline["responsive"]["viewport_meta"]:
        violations.append("preservation: viewport metadata changed")

    return violations


# ---------------------------------------------------------------------------
# Check 3 — structural additions
# ---------------------------------------------------------------------------

class _StructureParser(HTMLParser):
    """Collect only the live relationships required by the R2 shell."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, dict[str, str]]] = []
        self.skip_links: list[dict[str, str]] = []
        self.main_count = 0
        self.hero_in_main_count = 0
        self.header_count = 0
        self.footer_count = 0
        self.stylesheets: list[str] = []
        self.ids: Counter[str] = Counter()
        self.classes: Counter[str] = Counter()
        self.header_hrefs: list[str] = []

    @staticmethod
    def _classes(attrs: dict[str, str]) -> set[str]:
        return set(attrs.get("class", "").split())

    def handle_starttag(self, tag: str, attrs_list: list[tuple[str, str | None]]) -> None:
        attrs = {key: value or "" for key, value in attrs_list}
        classes = self._classes(attrs)
        if attrs.get("id"):
            self.ids[attrs["id"]] += 1
        self.classes.update(classes)
        if tag == "a" and any(parent_tag == "nav" and "pnx2-header" in self._classes(parent_attrs) for parent_tag, parent_attrs in self.stack):
            self.header_hrefs.append(attrs.get("href", ""))
        if tag == "a" and "pnx2-skip" in classes:
            self.skip_links.append(attrs)
        if tag == "main" and attrs.get("id") == "main":
            self.main_count += 1
        if tag == "section" and "landing-hero" in classes:
            if any(parent_tag == "main" and parent_attrs.get("id") == "main" for parent_tag, parent_attrs in self.stack):
                self.hero_in_main_count += 1
        if tag == "nav" and "pnx2-header" in classes:
            self.header_count += 1
        if tag == "footer" and "pnx2-footer" in classes:
            self.footer_count += 1
        if tag == "link" and "stylesheet" in attrs.get("rel", "").lower().split():
            self.stylesheets.append(attrs.get("href", ""))
        if tag not in VOID_ELEMENTS:
            self.stack.append((tag, attrs))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in VOID_ELEMENTS:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                return


def check_structural(html: str) -> list[str]:
    """Validate live R2 nodes and relationships with an HTML parser."""
    violations: list[str] = []
    parser = _StructureParser()
    parser.feed(html)
    parser.close()

    if len(parser.skip_links) != 1 or parser.skip_links[0].get("href") != "#main":
        violations.append("structural: expected one live pnx2-skip link targeting #main")
    if parser.main_count != 1:
        violations.append("structural: expected one live main#main landmark")
    if parser.hero_in_main_count != 1:
        violations.append("structural: landing hero must be nested inside main#main")
    if parser.header_count != 1:
        violations.append("structural: expected one live nav.pnx2-header")
    if parser.footer_count != 1:
        violations.append("structural: expected one live footer.pnx2-footer")
    for href in R2_CSS_RELS:
        if parser.stylesheets.count(href) != 1:
            violations.append(f"structural: expected one live stylesheet link: {href}")

    for class_name in (
        "pnx2-header-frame",
        "pnx2-live-panel",
        "pnx2-democracy-data",
        "pnx2-history-band",
    ):
        if parser.classes[class_name] != 1:
            violations.append(f"structural: expected one live .{class_name}")
    for id_name in (
        "heroParliamentDecision",
        "heroLiveStatus",
        "heroCitizenDecision",
        "heroCitizenMeta",
        "heroTier1",
        "heroTier2",
        "heroTier3",
        "historyTitle",
    ):
        if parser.ids[id_name] != 1:
            violations.append(f"structural: expected one live #{id_name}")

    # T-346: Documentation targets the wiki-section fold, separate Wiki link targets wiki/.
    expected_header_hrefs = ["#main", "#main", "#votes", "#roadmap", "#wiki-section", "wiki/", "community.html", "#download"]
    if parser.header_hrefs != expected_header_hrefs:
        violations.append(
            f"structural: consolidated header targets differ "
            f"(got {parser.header_hrefs}, expected {expected_header_hrefs})"
        )

    for marker in ("support.js", "text/x-dc", "<sc-if", "{{"):
        if marker in html:
            violations.append(f"structural: prototype runtime marker present: {marker}")
    return violations


# ---------------------------------------------------------------------------
# Check 4 — CSS file quality
# ---------------------------------------------------------------------------

def check_css_files(docs_dir: Path) -> list[str]:
    """Return violations for missing, escaped, or prohibited-pattern CSS files."""
    violations: list[str] = []
    for rel in R2_CSS_RELS:
        css_path = docs_dir / rel
        # 4a. File must exist
        if not css_path.is_file():
            violations.append(f"css: missing file: {rel}")
            continue
        # 4b. Resolved path must stay inside docs/
        try:
            css_path.resolve().relative_to(docs_dir.resolve())
        except ValueError:
            violations.append(f"css: path escapes docs/: {rel}")
            continue
        # 4c. Prohibited pattern scan
        content = css_path.read_text(encoding="utf-8")
        for pattern, label in CSS_PROHIBITED:
            if re.search(pattern, content):
                violations.append(
                    f"css: {Path(rel).name}: prohibited: {label}"
                )
    return violations


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def check_r2(
    docs_dir: Path | None = None,
    inv_file: Path | None = None,
) -> list[str]:
    """Run all R2 checks and return a list of violation strings.

    An empty list means clean.

    *docs_dir* and *inv_file* allow tests to inject alternative roots and
    inventories without touching the real docs/ tree.
    """
    target_docs = docs_dir if docs_dir is not None else DOCS_DIR
    inv = _load_r0_inventory(inv_file)
    return _run_all(inv, target_docs)


def _run_all(inv: dict, docs_dir: Path) -> list[str]:
    violations: list[str] = []
    violations.extend(check_parity(inv, docs_dir.parent))
    if (docs_dir / "index.html").is_file():
        html = (docs_dir / "index.html").read_text(encoding="utf-8")
        baseline = next(
            (page for page in inv["pages"] if page["path"] == "docs/index.html"),
            None,
        )
        if baseline is None:
            violations.append("preservation: R0 landing baseline missing")
        else:
            saved_root = r0_inventory.REPO_ROOT
            saved_docs = r0_inventory.DOCS_DIR
            try:
                r0_inventory.REPO_ROOT = docs_dir.parent
                r0_inventory.DOCS_DIR = docs_dir
                current = r0_inventory.inventory_page("docs/index.html")
            finally:
                r0_inventory.REPO_ROOT = saved_root
                r0_inventory.DOCS_DIR = saved_docs
            violations.extend(check_index_preservation(baseline, current))
        violations.extend(check_structural(html))
    else:
        violations.append("structural: docs/index.html missing")
    violations.extend(check_css_files(docs_dir))
    return violations


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--json", action="store_true", help="Output JSON array")
    args = ap.parse_args()

    violations = check_r2()
    if args.json:
        print(json.dumps(violations, ensure_ascii=False, indent=2))
    else:
        if violations:
            for v in violations:
                print(f"FAIL  {v}")
        else:
            print("OK  r2_landing_check: all checks passed")
    return 2 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
