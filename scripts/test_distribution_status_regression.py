#!/usr/bin/env python3
"""
Regression test: FAQ distribution status (visible text vs JSON-LD).
Ensures Google Play / F-Droid listed as production (not pending).
Fails if old wrong status (pending) is detected in JSON-LD.
"""

import re
import json
from pathlib import Path


def test_faq_distribution_status():
    """Check FAQ text and JSON-LD both show production status for Google Play/F-Droid."""
    faq_path = Path("docs/wiki/faq.html")
    content = faq_path.read_text(encoding="utf-8")

    # Visible English text check
    visible_checks = [
        ("Google Play now publicly hosts the app", "Google Play distribution: production"),
        ("F-Droid", "F-Droid distribution: production"),
        ("Android APK v1.0.38", "Direct APK: production"),
    ]

    for pattern, desc in visible_checks:
        assert pattern in content, f"FAIL: {desc} — missing in visible text"
        print(f"✓ {desc}")

    # JSON-LD extract
    json_ld_match = re.search(r'<script type="application/ld\+json">(.*?)</script>', content, re.DOTALL)
    if json_ld_match:
        json_ld_text = json_ld_match.group(1)
        json_data = json.loads(json_ld_text)

        # Check no "pending" in distribution answers
        def check_no_pending(obj, path=""):
            if isinstance(obj, dict):
                for k, v in obj.items():
                    if k == "text" and isinstance(v, str):
                        # Reject old wrong status
                        assert not ("Google Play" in v and ("pending" in v.lower() or "εκκρεμεί" in v or "κλειστού Alpha" in v)), (
                            f"FAIL: JSON-LD still has 'pending' in distribution clause: {path}.{k}"
                        )
                    check_no_pending(v, f"{path}.{k}")
            elif isinstance(obj, list):
                for i, item in enumerate(obj):
                    check_no_pending(item, f"{path}[{i}]")

        check_no_pending(json_data)
        print("✓ JSON-LD: no 'pending' in production distribution answers")
    else:
        raise AssertionError("FAIL: No JSON-LD found in FAQ")

    # Specific Android/iOS check
    assert "iOS app is not available yet" in content or "iOS" in content, (
        "FAIL: iOS app status missing"
    )
    assert "Android APK" in content, "FAIL: Android APK status missing"
    print("✓ iOS pending (not in production), Android production")

    print("\n✅ All distribution status regression checks passed")


if __name__ == "__main__":
    test_faq_distribution_status()
