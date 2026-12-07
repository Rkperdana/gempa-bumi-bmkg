import importlib.util
from pathlib import Path
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "cjk_cleanup", ROOT / "scripts" / "cleanup_dataloka_cjk_duplicate_15701.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class CleanupTests(unittest.TestCase):
    def wp(self, *, duplicate_status="publish", duplicate_marker=True,
           canonical_media=m.CANONICAL_MEDIA_ID, duplicate_media=m.DUPLICATE_MEDIA_ID):
        canonical_raw = "<p>Canonical Jabodetabek</p>" + m.CANONICAL_MARKER
        duplicate_raw = "<p>Accidental Jakarta duplicate</p>"
        if duplicate_marker:
            duplicate_raw += m.DUPLICATE_MARKER

        class WP:
            def __init__(self):
                self.calls = []

            def by_id(self, post_id):
                self.calls.append(("GET", post_id))
                if post_id == m.CANONICAL_ID:
                    return {"id": post_id, "status": "publish",
                            "content": {"raw": canonical_raw},
                            "featured_media": canonical_media}
                return {"id": post_id, "status": duplicate_status,
                        "content": {"raw": duplicate_raw},
                        "featured_media": duplicate_media}

            def call(self, method, route, params=None, payload=None):
                self.calls.append((method, route, params))
                return {"id": m.DUPLICATE_ID, "status": "trash"}

        return WP()

    def test_verified_duplicate_moves_to_reversible_trash(self):
        wp = self.wp()
        with mock.patch.object(
                m, "hash_value", side_effect=[m.CANONICAL_DIGEST, m.DUPLICATE_DIGEST]):
            m.cleanup(wp)
        self.assertEqual(wp.calls, [
            ("GET", m.DUPLICATE_ID),
            ("GET", m.CANONICAL_ID),
            ("GET", m.DUPLICATE_ID),
            ("DELETE", f"posts/{m.DUPLICATE_ID}", {"force": "false"}),
        ])

    def test_editor_change_aborts_cleanup(self):
        wp = self.wp()
        with mock.patch.object(m, "hash_value", return_value="changed"):
            with self.assertRaisesRegex(RuntimeError, "edited"):
                m.cleanup(wp)
        self.assertNotIn(("DELETE", f"posts/{m.DUPLICATE_ID}", {"force": "false"}),
                         wp.calls)

    def test_missing_marker_aborts_cleanup(self):
        wp = self.wp(duplicate_marker=False)
        with mock.patch.object(
                m, "hash_value", side_effect=[m.CANONICAL_DIGEST, m.DUPLICATE_DIGEST]):
            with self.assertRaisesRegex(RuntimeError, "ownership"):
                m.cleanup(wp)
        self.assertEqual(wp.calls[-1], ("GET", m.DUPLICATE_ID))

    def test_media_change_aborts_cleanup(self):
        wp = self.wp(duplicate_media=999)
        with mock.patch.object(
                m, "hash_value", side_effect=[m.CANONICAL_DIGEST, m.DUPLICATE_DIGEST]):
            with self.assertRaisesRegex(RuntimeError, "Featured media"):
                m.cleanup(wp)

    def test_idempotent_if_already_trashed(self):
        wp = self.wp(duplicate_status="trash")
        m.cleanup(wp)
        self.assertEqual(wp.calls, [("GET", m.DUPLICATE_ID)])


if __name__ == "__main__":
    unittest.main()
