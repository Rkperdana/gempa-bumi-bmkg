#!/usr/bin/env python3
"""Restore the separate Jakarta warning post and its exact weather ledger rows."""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.dataloka_wp_gempa import WordPress, hash_value
from scripts.dataloka_wp_cuaca import load_state, write_state

CANONICAL_ID = 15590
JAKARTA_ID = 15701
CANONICAL_MARKER = "<!-- dataloka-nowcast:7faba5b206b0263a7e88 -->"
JAKARTA_MARKER = "<!-- dataloka-nowcast:5858ec66498014fd115c -->"
CANONICAL_DIGEST = "2688c0f7994c665a249a4f6d4ba95c6cd802666d63869d5534532659e99dca4b"
JAKARTA_DIGEST = "42df7af958a2e6c2b75673f99e1e917de8c3f04728bc19a7588140797639e699"
CANONICAL_MEDIA_ID = 13708
JAKARTA_MEDIA_ID = 11578
GROUP_KEY = "5858ec66498014fd115c"
ALERT_KEY = "1ed956e48e577ba0"
PERIOD_RECORD = json.loads(r'''{"post_id":15701,"media_id":11578,"last_wp_digest":"42df7af958a2e6c2b75673f99e1e917de8c3f04728bc19a7588140797639e699","yoast_meta_digest":"956699b0853887f48681624004dc37259d697c695081907acc44738ec5799426","status":"publish","last_payload_digest":"03f9d8ee963e83907c03bfc0bab73798af0cff6ff2c93f46947b5cdbb1eda76c","link":"https://dataloka.id/berita/15701/peringatan-dini-cuaca-jakarta-7-desember-2026-malam/","published_at":"2026-12-07T14:23:25","modified_at":"2026-12-07T14:23:25","marker_key":"5858ec66498014fd115c","region":"Jakarta","day":"2026-12-07","period":"Malam","latest_key":"1ed956e48e577ba0","entries":[{"key":"1ed956e48e577ba0","identifier":"2.49.0.1.360.0.2026.12.07.13.31.007","url":"https://www.bmkg.go.id/alerts/nowcast/id/CJK20261207007_alert.xml","event":"Hujan Lebat dan Petir","headline":"Hujan Lebat disertai Petir di Jakarta","description":"Hujan lebat disertai petir akan terjadi pada 07 December 2026, 20:35 WIB di sebagian wilayah Jakarta, khususnya di CENGKARENG, KALIDERES, KOSAMBI, PENJARINGAN. Kondisi ini berpotensi menimbulkan dampak berupa jarak pandang berkurang, angin kencang, dan banjir lokal. Masyarakat dihimbau untuk tetap waspada, mengurangi aktivitas di luar ruangan, serta mengambil langkah-langkah pencegahan yang diperlukan guna menjaga keselamatan. Kondisi diperkirakan dapat berlangsung hingga 07 December 2026, 22:35 WIB.","region":"Jakarta","issued":"2026-12-07T20:25:00+07:00","effective":"2026-12-07T20:35:00+07:00","expires":"2026-12-07T22:35:00+07:00","severity":"Moderate","urgency":"Immediate","certainty":"Observed","sender":"Badan Meteorologi Klimatologi dan Geofisika"}],"editorial_version":5}''')
ALERT_RECORD = json.loads(r'''{"fingerprint":"369495a3a309d30b42d0cc93703089a55c35789296eef122e924f0b3d32ab4c2","editorial_version":5,"province_period_key":"5858ec66498014fd115c","expires":"2026-12-07T22:35:00+07:00","post_id":15701,"media_id":11578,"last_wp_digest":"42df7af958a2e6c2b75673f99e1e917de8c3f04728bc19a7588140797639e699","yoast_meta_digest":"956699b0853887f48681624004dc37259d697c695081907acc44738ec5799426","status":"publish","last_payload_digest":"03f9d8ee963e83907c03bfc0bab73798af0cff6ff2c93f46947b5cdbb1eda76c","link":"https://dataloka.id/berita/15701/peringatan-dini-cuaca-jakarta-7-desember-2026-malam/","published_at":"2026-12-07T14:23:25","modified_at":"2026-12-07T14:23:25","marker_key":"5858ec66498014fd115c"}''')


def verify_post(post, post_id, marker, digest, media_id, allowed_statuses):
    if int(post.get("id", 0)) != post_id:
        raise RuntimeError(f"Unexpected WordPress post ID for {post_id}")
    if post.get("status") not in allowed_statuses:
        raise RuntimeError(f"Unexpected status for post {post_id}: {post.get('status')}")
    raw = (post.get("content") or {}).get("raw")
    if not isinstance(raw, str) or marker not in raw:
        raise RuntimeError(f"Ownership marker missing from post {post_id}")
    if hash_value(raw) != digest:
        raise RuntimeError(f"Post {post_id} content changed; refusing restore")
    if int(post.get("featured_media") or 0) != media_id:
        raise RuntimeError(f"Featured media changed on post {post_id}")
    return post


def restore(wp, state):
    canonical = wp.by_id(CANONICAL_ID)
    verify_post(canonical, CANONICAL_ID, CANONICAL_MARKER, CANONICAL_DIGEST,
                CANONICAL_MEDIA_ID, {"publish"})

    jakarta = wp.by_id(JAKARTA_ID)
    verify_post(jakarta, JAKARTA_ID, JAKARTA_MARKER, JAKARTA_DIGEST,
                JAKARTA_MEDIA_ID, {"trash", "publish"})
    if jakarta.get("status") == "trash":
        wp.call("POST", f"posts/{JAKARTA_ID}", payload={"status": "publish"})
        jakarta = wp.by_id(JAKARTA_ID)
        verify_post(jakarta, JAKARTA_ID, JAKARTA_MARKER, JAKARTA_DIGEST,
                    JAKARTA_MEDIA_ID, {"publish"})

    periods = state.setdefault("province_periods", {})
    existing = periods.get(GROUP_KEY)
    if existing and int(existing.get("post_id") or 0) != JAKARTA_ID:
        raise RuntimeError("Jakarta period key is owned by a different post")
    periods[GROUP_KEY] = PERIOD_RECORD

    alerts = state.setdefault("alerts", {})
    existing_alert = alerts.get(ALERT_KEY)
    if existing_alert and int(existing_alert.get("post_id") or 0) != JAKARTA_ID:
        raise RuntimeError("Jakarta alert key is owned by a different post")
    alerts[ALERT_KEY] = ALERT_RECORD
    state.setdefault("pending", {}).pop(ALERT_KEY, None)
    state.setdefault("skipped", {}).pop(ALERT_KEY, None)
    print("RESTORED separate Jakarta post 15701 and ledger; Jabodetabek post 15590 preserved.")


def main():
    wp = WordPress(os.getenv("WP_USERNAME"), os.getenv("WP_APP_PASSWORD"))
    state = load_state()
    restore(wp, state)
    write_state(state)


if __name__ == "__main__":
    main()
