"""Per-test opt-in privacy preferences for persistence-dependent fixtures.

Production defaults stay fail-closed. Network/provider authorization remains
disabled unless a test explicitly installs its own provider preferences.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest


def enable_test_persistence(case: unittest.TestCase) -> Path:
    """Enable result/raw-input persistence for this test only; keep external deny.

    The temporary preference file and environment override are restored through
    unittest cleanups, and the preference cache is invalidated on both edges.
    """
    from mylocalai.core.privacy import DEFAULT_PREFERENCES, invalidate_preferences_cache

    temp = TemporaryDirectory(prefix="mylocalai-test-privacy-")
    path = Path(temp.name) / "privacy.json"
    prefs = json.loads(json.dumps(DEFAULT_PREFERENCES))
    prefs["save_enabled"].update(results=True, raw_input=True)
    # Do not authorize external calls: tests must opt in to providers explicitly.
    prefs["external_processing_enabled"] = False
    prefs["external_processing_providers"] = []
    path.write_text(json.dumps(prefs), encoding="utf-8")

    env_name = "MYLOCALAI_PRIVACY_PREFERENCES_PATH"
    previous = os.environ.get(env_name)
    os.environ[env_name] = str(path)
    invalidate_preferences_cache(path)

    def restore() -> None:
        # Drop the temporary path while it is still addressable, then invalidate
        # whichever path becomes active after restoring the environment.
        invalidate_preferences_cache(path)
        if previous is None:
            os.environ.pop(env_name, None)
        else:
            os.environ[env_name] = previous
        invalidate_preferences_cache()
        temp.cleanup()

    case.addCleanup(restore)
    return path
