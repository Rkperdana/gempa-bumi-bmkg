import importlib.util
from pathlib import Path
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "restore_jakarta",
    ROOT / "scripts" / "restore_dataloka_jakarta_15701.py",
)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class WP:
    def __init__(self, jakarta_status="trash"):
        self.jakarta_status = jakarta_status
        self.calls = []

    def by_id(self, post_id):
        self.calls.append(("GET", post_id))
        if post_id == m.CANONICAL_ID:
            return {
                "id": post_id,
                "status": "publish",
            }
        return {
            "id": post_id,
            "status": self.jakarta_status,
            "slug": m.JAKARTA_SLUG if self.jakarta_status == "publish" else m.JAKARTA_SLUG + "__trashed",
            "content": {"raw": "<p>Jakarta</p>" + m.JAKARTA_MARKER},
            "featured_media": m.JAKARTA_MEDIA_ID,
        }

    def by_slug(self, slug):
        self.calls.append(("GET SLUG", slug))
        return None

    def call(self, method, route, params=None, payload=None):
        self.calls.append((method, route, payload))
        self.jakarta_status = "publish"
        return {"id": m.JAKARTA_ID, "status": "publish"}


def digest(raw):
    if m.JAKARTA_MARKER in raw:
        return m.JAKARTA_DIGEST
    return "unknown"


class RestoreTests(unittest.TestCase):
    def test_restores_trashed_post_and_exact_ledger(self):
        wp = WP("trash")
        state = {"province_periods": {}, "alerts": {}, "pending": {}, "skipped": {}}
        with mock.patch.object(m, "hash_value", side_effect=digest):
            m.restore(wp, state)
        self.assertEqual(state["province_periods"][m.GROUP_KEY]["post_id"], m.JAKARTA_ID)
        self.assertEqual(state["alerts"][m.ALERT_KEY]["post_id"], m.JAKARTA_ID)
        self.assertIn(("POST", f"posts/{m.JAKARTA_ID}", {"status": "publish", "slug": m.JAKARTA_SLUG}), wp.calls)

    def test_idempotent_when_already_published(self):
        wp = WP("publish")
        state = {"province_periods": {}, "alerts": {}, "pending": {}, "skipped": {}}
        with mock.patch.object(m, "hash_value", side_effect=digest):
            m.restore(wp, state)
        self.assertFalse(any(call[0] == "POST" for call in wp.calls))

    def test_later_keeper_starts_do_not_touch_website(self):
        wp = WP("publish")
        state = {m.RESTORED_KEY: m.JAKARTA_ID}
        m.restore(wp, state)
        self.assertEqual(wp.calls, [])

    def test_refuses_slug_taken_by_another_post(self):
        wp = WP("trash")
        wp.by_slug = lambda _: {"id": 999}
        with mock.patch.object(m, "hash_value", side_effect=digest):
            with self.assertRaisesRegex(RuntimeError, "URL is already in use"):
                m.restore(wp, {})
        self.assertFalse(any(call[0] == "POST" for call in wp.calls))

    def test_refuses_changed_content(self):
        wp = WP("trash")
        state = {"province_periods": {}, "alerts": {}, "pending": {}, "skipped": {}}
        with mock.patch.object(m, "hash_value", return_value="changed"):
            with self.assertRaisesRegex(RuntimeError, "content changed"):
                m.restore(wp, state)
        self.assertFalse(any(call[0] == "POST" for call in wp.calls))


if __name__ == "__main__":
    unittest.main()
