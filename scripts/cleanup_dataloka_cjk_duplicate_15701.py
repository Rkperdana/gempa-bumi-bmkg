#!/usr/bin/env python3
"""Reversibly trash the bot-created CJK duplicate post 15701.

The canonical Jabodetabek article 15590 is never modified. The duplicate is
moved to WordPress Trash only while both posts still match the exact bot
markers, content digests, statuses, and featured-media IDs recorded at diagnosis.
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.dataloka_wp_gempa import WordPress, hash_value

CANONICAL_ID = 15590
DUPLICATE_ID = 15701
CANONICAL_MARKER = "<!-- dataloka-nowcast:7faba5b206b0263a7e88 -->"
DUPLICATE_MARKER = "<!-- dataloka-nowcast:5858ec66498014fd115c -->"
CANONICAL_DIGEST = "2688c0f7994c665a249a4f6d4ba95c6cd802666d63869d5534532659e99dca4b"
DUPLICATE_DIGEST = "42df7af958a2e6c2b75673f99e1e917de8c3f04728bc19a7588140797639e699"
CANONICAL_MEDIA_ID = 13708
DUPLICATE_MEDIA_ID = 11578


def verified_bot_post(wp, post_id, marker, digest, media_id):
    post = wp.by_id(post_id)
    if int(post.get("id", 0)) != post_id:
        raise RuntimeError(f"Unexpected WordPress post ID for {post_id}")
    if post.get("status") != "publish":
        raise RuntimeError(f"Post {post_id} is no longer published; abort cleanup")
    raw = (post.get("content") or {}).get("raw")
    if not isinstance(raw, str) or marker not in raw:
        raise RuntimeError(f"Bot ownership marker missing from post {post_id}")
    if hash_value(raw) != digest:
        raise RuntimeError(f"Post {post_id} was edited after diagnosis")
    if int(post.get("featured_media") or 0) != media_id:
        raise RuntimeError(f"Featured media changed on post {post_id}")
    return post


def cleanup(wp):
    duplicate = wp.by_id(DUPLICATE_ID)
    if duplicate.get("status") == "trash":
        print("CJK duplicate post 15701 already in Trash; no changes")
        return

    # Re-read and validate through one helper so neither an editor change nor a
    # media replacement can be overwritten by this one-time repair.
    canonical = verified_bot_post(
        wp, CANONICAL_ID, CANONICAL_MARKER, CANONICAL_DIGEST, CANONICAL_MEDIA_ID)
    duplicate = verified_bot_post(
        wp, DUPLICATE_ID, DUPLICATE_MARKER, DUPLICATE_DIGEST, DUPLICATE_MEDIA_ID)
    if int(canonical["id"]) == int(duplicate["id"]):
        raise RuntimeError("Canonical and duplicate IDs unexpectedly match")

    outcome = wp.call("DELETE", f"posts/{DUPLICATE_ID}", params={"force": "false"})
    if outcome.get("status") != "trash":
        raise RuntimeError("WordPress did not confirm reversible trash status")
    print("CJK duplicate post 15701 moved to Trash; Jabodetabek post 15590 preserved.")


def main():
    wp = WordPress(os.getenv("WP_USERNAME"), os.getenv("WP_APP_PASSWORD"))
    cleanup(wp)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"SAFE CLEANUP NOT COMPLETED: {exc}", file=sys.stderr)
        raise
