#!/usr/bin/env python3
"""Offline safety and copy tests for BMKG weather live publisher."""
import datetime as dt
import json
from io import BytesIO
from pathlib import Path
import sys
import unittest
from unittest import mock
import urllib.error
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import dataloka_wp_cuaca as pub

from dataloka_wp_cuaca import (
    UTC, active, article, parse_cap, parse_rss, process, require_official_url,
    fingerprint,
)
from dataloka_cuaca_image import render
from PIL import Image

SOURCE = "https://www.bmkg.go.id/alerts/nowcast/id/CJB20251013001_alert.xml"
FIXTURE = ROOT / "tests" / "fixtures" / "nowcast-sample.xml"


def example():
    return parse_cap(FIXTURE.read_bytes(), SOURCE)


class DummyWP:
    def __init__(self):
        self.calls = []

    def save(self, payload, ledger, status, marker, event=None):
        assert status == "publish"
        assert "Featured" not in payload["tag_names"]
        assert marker in payload["content"]
        assert event is not None
        self.calls.append((payload, dict(ledger)))
        return {"post_id": ledger.get("post_id") or 122 + len(self.calls), "status": "publish",
                "media_id": 456, "last_wp_digest": "abc",
                "yoast_meta_digest": "xyz"}


class WeatherTests(unittest.TestCase):
    def test_rss_ignores_unofficial_links(self):
        rss = (f"<rss><channel><item><link>{SOURCE}</link></item>"
               "<item><link>http://evil.invalid/attack</link></item>"
               "</channel></rss>")
        self.assertEqual(len(parse_rss(rss)), 1)
        with self.assertRaises(ValueError):
            require_official_url("https://www.bmkg.go.id.evil.invalid/alerts/nowcast/id/X_alert.xml")

    def test_official_rss_api_path_and_fallback(self):
        self.assertEqual(pub.RSS_URL, "https://www.bmkg.go.id/alerts/nowcast/id")
        self.assertEqual(pub.RSS_FALLBACK_URL,
                         "https://www.bmkg.go.id/alerts/nowcast/id/rss.xml")
        rss = f"<rss><channel><item><link>{SOURCE}</link></item></channel></rss>"
        with mock.patch.object(pub, "fetch_xml", side_effect=[
                urllib.error.HTTPError(pub.RSS_URL, 404, "not found", {}, None),
                rss.encode("utf-8")]) as fetch:
            items = parse_rss(pub.fetch_rss())
        self.assertEqual(len(items), 1)
        self.assertEqual(fetch.call_args_list[0].args[0], pub.RSS_URL)
        self.assertEqual(fetch.call_args_list[1].args[0], pub.RSS_FALLBACK_URL)

    def test_html_success_response_falls_back_to_official_rss(self):
        rss = f"<rss><channel><item><link>{SOURCE}</link></item></channel></rss>"
        with mock.patch.object(pub, "fetch_xml", side_effect=[
                b"<html><body>not an RSS feed</body></html>", rss.encode()]) as fetch:
            items = parse_rss(pub.fetch_rss())
        self.assertEqual(len(items), 1)
        self.assertEqual(fetch.call_count, 2)

    def test_no_fallback_for_forbidden_response(self):
        with mock.patch.object(pub, "fetch_xml", side_effect=urllib.error.HTTPError(
                pub.RSS_URL, 403, "forbidden", {}, None)) as fetch:
            with self.assertRaises(urllib.error.HTTPError):
                pub.fetch_rss()
        self.assertEqual(fetch.call_count, 1)

    def test_sparse_rss_prefers_newer_official_snapshot(self):
        from email.utils import format_datetime
        now = dt.datetime.now(UTC)
        def feed(stamp, links):
            items = "".join(f"<item><link>{url}</link></item>" for url in links)
            return (f"<rss><channel><lastBuildDate>{format_datetime(stamp)}</lastBuildDate>"
                    f"{items}</channel></rss>").encode()
        old = feed(now - dt.timedelta(minutes=20), [SOURCE])
        new = feed(now - dt.timedelta(minutes=1), [
            SOURCE, "https://www.bmkg.go.id/alerts/nowcast/id/CJB20251013002_alert.xml"])
        with mock.patch.object(pub, "fetch_xml", side_effect=[old, new]):
            self.assertEqual(pub.fetch_rss(), new)
        with mock.patch.object(pub, "fetch_xml", side_effect=[old, feed(
                now - dt.timedelta(minutes=30), [])]):
            self.assertEqual(pub.fetch_rss(), old)

    def test_collect_reconciles_provinces_even_when_rss_is_fresh_and_populated(self):
        from email.utils import format_datetime

        now = dt.datetime.now(UTC)
        published = dict(example(), issued=(now - dt.timedelta(minutes=20)).isoformat(),
                         effective=(now - dt.timedelta(minutes=10)).isoformat(),
                         expires=(now + dt.timedelta(hours=1)).isoformat())
        extra = SOURCE.replace("001_alert", "002_alert")
        feed = (f"<rss><channel><lastBuildDate>{format_datetime(now)}</lastBuildDate>"
                f"<item><link>{SOURCE}</link></item><item><link>{extra}</link></item>"
                "</channel></rss>").encode()
        missing_url = pub.NOWCAST_WEB + "/21"
        covered_url = pub.NOWCAST_WEB + "/32"
        expired_url = pub.NOWCAST_WEB + "/13"
        listing = {
            missing_url: ("Kepulauan Riau", now - dt.timedelta(minutes=5),
                          now + dt.timedelta(hours=1)),
            covered_url: ("Jawa Barat", now - dt.timedelta(minutes=10),
                          now + dt.timedelta(hours=1)),
            expired_url: ("Sumatera Barat", now - dt.timedelta(hours=2),
                          now - dt.timedelta(minutes=1)),
        }
        fallback = dict(published, key="web-kepri", identifier="web-kepri",
                        region="Kepulauan Riau", url=missing_url, source="bmkg-website")
        with (mock.patch.object(sys, "argv", ["bot", "--mode", "collect"]),
              mock.patch.object(pub, "fetch_rss", return_value=feed),
              mock.patch.object(pub, "fetch_xml", return_value=FIXTURE.read_bytes()),
              mock.patch.object(pub, "parse_cap", return_value=published),
              mock.patch.object(pub, "fetch_web", return_value="BMKG") as web,
              mock.patch.object(pub, "web_listing", return_value=listing),
              mock.patch.object(pub, "parse_web_alert", return_value=fallback),
              mock.patch.object(pub, "load_state", return_value={"alerts": {}}),
              mock.patch.object(pub, "write_state") as write):
            pub.main()
        self.assertEqual(web.call_args_list, [mock.call(pub.NOWCAST_WEB), mock.call(missing_url), mock.call(covered_url)])
        queue = write.call_args.args[0]["pending"]
        self.assertEqual({entry["region"] for entry in queue.values()},
                         {"Jawa Barat", "Kepulauan Riau"})

    def test_regional_recovery_when_cap_404_and_national_table_unreadable(self):
        from email.utils import format_datetime
        real_datetime = dt.datetime
        now = real_datetime(2026, 12, 3, 5, 20, tzinfo=UTC)

        class FrozenDateTime(real_datetime):
            @classmethod
            def now(cls, tz=None):
                return now.astimezone(tz) if tz else now.replace(tzinfo=None)

        cap = pub.RSS_URL + "/CJT20261203001_alert.xml"
        pubdate = format_datetime(real_datetime(2026, 12, 3, 4, 30, tzinfo=UTC))
        feed = (f"<rss><channel><item><link>{cap}</link>"
                f"<pubDate>{pubdate}</pubDate></item></channel></rss>").encode()
        detail_url = pub.NOWCAST_WEB + "/35"
        detail = ("Peringatan Dini Cuaca Wilayah Jawa Timur tgl 03 Desember 2026 "
                  "pkl. 11:30 WIB berpotensi terjadi hujan sedang hingga lebat "
                  "pada pkl 11:40 WIB di Kabupaten Gresik: Sangkapura "
                  "Kondisi ini diperkirakan masih dapat berlangsung hingga pkl 14:40 WIB")
        missing = urllib.error.HTTPError(cap, 404, "not found", {}, None)
        def web(url):
            return "<html>Table unavailable</html>" if url == pub.NOWCAST_WEB else detail
        with (mock.patch.object(pub.dt, "datetime", FrozenDateTime),
              mock.patch.object(sys, "argv", ["bot", "--mode", "collect"]),
              mock.patch.object(pub, "fetch_rss", return_value=feed),
              mock.patch.object(pub, "fetch_xml", side_effect=missing),
              mock.patch.object(pub, "fetch_web", side_effect=web),
              mock.patch.object(pub, "load_state", return_value={"alerts": {}}),
              mock.patch.object(pub, "write_state") as write):
            pub.main()
            state = write.call_args.args[0]
            self.assertEqual(state["unread_urls"], [cap, pub.NOWCAST_WEB])
            self.assertEqual(len(state["pending"]), 1)
            entry = next(iter(state["pending"].values()))
            self.assertEqual((entry["region"], entry["url"], entry["rss_anchor"]),
                             ("Jawa Timur", detail_url, cap))
            pub.verify_current(entry)
            with (mock.patch.object(pub, "fetch_rss", return_value=b"<rss><channel/></rss>"),
                  self.assertRaises(pub.AlertChanged)):
                pub.verify_current(entry)
            with (mock.patch.object(pub, "fetch_xml", return_value=b"<xml/>"),
                  self.assertRaises(pub.AlertChanged)):
                pub.verify_current(entry)
        item = {"url": cap, "pub_date": pubdate}
        with mock.patch.object(pub, "fetch_web", return_value=detail):
            with self.assertRaises(ValueError):
                pub.read_regional_rss_match(item, now + dt.timedelta(hours=4))
            with self.assertRaises(ValueError):
                pub.read_regional_rss_match(
                    dict(item, pub_date=(now - dt.timedelta(hours=1)).strftime("%a, %d %b %Y %H:%M:%S GMT")),
                    now)
            with self.assertRaises(pub.AlertChanged):
                pub.read_regional_rss_match(item, now, listing={})

    def test_changed_web_alert_does_not_block_remaining_queue(self):
        entry = dict(example(), source="bmkg-website")
        entry["url"] = pub.NOWCAST_WEB + "/35"
        with (mock.patch.object(pub, "fetch_web", return_value="bulletin"),
              mock.patch.object(pub, "web_listing", return_value={entry["url"]: ("Jawa Timur", None, None)}),
              mock.patch.object(pub, "parse_web_alert", side_effect=ValueError("BMKG website bulletin is not currently active"))):
            with self.assertRaises(pub.AlertChanged):
                pub.verify_current(entry)
        other = dict(example(), key="other-alert", region="Jawa Tengah")
        state = {"version": 1, "alerts": {}}
        wp = DummyWP()
        original_save = wp.save
        def save(payload, ledger, status, marker, event=None):
            if event.get("source") == "bmkg-website":
                raise pub.AlertChanged("Website bulletin changed")
            return original_save(payload, ledger, status, marker, event)
        wp.save = save
        now = dt.datetime(2026, 11, 22, 4, 30, tzinfo=UTC)
        self.assertEqual(process([entry, other], "live", now, wp, state), 1)
        self.assertEqual(len(wp.calls), 1)

    def test_web_fallback_matches_list_and_detail(self):
        now = dt.datetime(2026, 12, 2, 4, 30, tzinfo=UTC)
        url = pub.NOWCAST_WEB + "/35"
        rows = pub.web_listing('<table><tr><td>1</td><td>Jawa Timur</td>'
            '<td>2 Dec 2026 • 10.30 WIB</td><td>2 Dec 2026 • 13.30 WIB</td>'
            '<td><a href="' + url + '">Lihat Wilayah</a></td></tr></table>')
        detail = ('Peringatan Dini Cuaca Wilayah Jawa Timur tgl 02 Desember 2026 pkl. 10:00 WIB '
            'berpotensi terjadi hujan dengan intensitas sedang hingga lebat yang dapat disertai kilat/petir '
            'dan angin kencang pada pkl 10:30 WIB di Kabupaten Sumenep: Batang Batang, Batu Putih '
            'Dan dapat meluas ke wilayah Kabupaten Gresik: Sangkapura '
            'Kondisi ini diperkirakan masih dapat berlangsung hingga pkl 13:30 WIB')
        entry = pub.parse_web_alert(detail, url, rows[url], now)
        self.assertTrue(active(entry, now))
        self.assertIsNone(entry["severity"])
        self.assertIn("Sangkapura", article(entry)["content"])
        self.assertIn(url, article(entry)["content"])
        with self.assertRaises(ValueError):
            pub.parse_web_alert(detail.replace("13:30", "13:31"), url, rows[url], now)
        with self.assertRaises(ValueError):
            pub.parse_web_alert(detail, url, rows[url], now + dt.timedelta(hours=3))

    def test_web_accepts_compact_gorontalo_weather_labels(self):
        now = dt.datetime(2026, 12, 3, 0, 20, tzinfo=UTC)
        wita = dt.timezone(dt.timedelta(hours=8))
        row = ("Gorontalo", dt.datetime(2026, 12, 3, 8, 14, tzinfo=wita),
               dt.datetime(2026, 12, 3, 9, 14, tzinfo=wita))
        url = pub.NOWCAST_WEB + "/75"
        detail = ("Peringatan Dini Cuaca Wilayah Gorontalo tgl 03 Desember 2026 "
                  "pkl. 08:02 WITA berpotensi terjadi Hujansedang-Lebat, Anginkencang "
                  "pada pkl 08:14 WITA di Kabupaten Boalemo: Tilamuta "
                  "Dan dapat meluas ke wilayah Kabupaten Boalemo: Dulupi "
                  "Kondisi ini diperkirakan masih dapat berlangsung hingga pkl 09:14 WITA")
        entry = pub.parse_web_alert(detail, url, row, now)
        self.assertEqual(entry["event"], "Hujan Sedang hingga Lebat")
        self.assertIn("hujan sedang hingga lebat, angin kencang", entry["description"])
        self.assertIn("Tilamuta", entry["description"])
        with self.assertRaises(ValueError):
            pub.parse_web_alert(detail.replace("Hujansedang-Lebat, ", ""), url, row, now)
        with self.assertRaises(ValueError):
            pub.parse_web_alert(detail.replace("09:14", "09:15"), url, row, now)

    def test_cap_details_and_region_exact(self):
        entry = example()
        self.assertEqual(entry["region"], "Jawa Barat")
        self.assertEqual(entry["event"], "Hujan Lebat dan Petir")
        self.assertEqual(entry["severity"], "Moderate")
        self.assertTrue(entry["identifier"].startswith("EXAMPLE"))
        self.assertNotIn("kota terdampak", entry["description"].lower())

    def test_lifecycle_reject_expired_or_unverified(self):
        entry = example()
        inside = dt.datetime(2026, 11, 22, 4, 30, tzinfo=UTC)
        late = dt.datetime(2026, 11, 22, 7, 0, tzinfo=UTC)
        self.assertTrue(active(entry, inside))
        self.assertFalse(active(entry, late))
        entry["certainty"] = "Unlikely"
        self.assertFalse(active(entry, inside))

    def test_safe_copy_complete_seo(self):
        entry = example()
        payload = article(entry)
        self.assertIn("Jawa Barat", payload["title"])
        self.assertIn("<strong>Sumber:</strong>", payload["content"])
        self.assertIn('>dokumen peringatan BMKG</a>', payload["content"])
        self.assertIn("Masa Berlaku Peringatan Dini Cuaca BMKG", payload["content"])
        self.assertNotIn("Potensi Dampak Cuaca Buruk", payload["content"])
        self.assertEqual(payload["content"].count("<p>"), payload["content"].count("</p>"))
        self.assertIn('<p><strong>Sumber:</strong>', payload["content"])
        self.assertEqual(payload["content"].count("<li>"), 0)
        self.assertNotIn("Sumber:", payload["content"].split("<p>")[3])
        self.assertIn(SOURCE, payload["content"])
        self.assertIn("dataloka-nowcast:", payload["content"])
        self.assertEqual(set(payload["yoast_meta"]), {
            "_yoast_wpseo_focuskw", "_yoast_wpseo_title", "_yoast_wpseo_metadesc"})
        self.assertLessEqual(len(payload["excerpt"]), 300)
        self.assertNotIn("Featured", payload["tag_names"])
        self.assertEqual(payload["tag_names"], ["BMKG", "Cuaca", "Peringatan"])
        self.assertNotIn("(RK/D-1)", payload["content"])
        self.assertNotIn("Kecamatan C", payload["content"])
        self.assertNotIn("kecamatan di Jawa Barat", payload["content"])

    def test_live_bmkg_cap_generates_58_area_bulletin_without_inferred_administration(self):
        entry = json.loads((ROOT / "tests" / "fixtures" / "sumsel-live-sample.json")
                           .read_text(encoding="utf-8"))
        payload = article(entry)
        self.assertEqual(payload["title"],
            "BMKG: Peringatan Hujan Lebat dan Petir di Sumatera Selatan, "
            "Malam (28 November 2026)")
        self.assertEqual(payload["yoast_meta"]["_yoast_wpseo_title"],
            "Peringatan Dini Cuaca Sumatera Selatan 28 November 2026 Malam - BMKG")
        self.assertIn("Sebanyak 58 kecamatan", payload["yoast_meta"]["_yoast_wpseo_metadesc"])
        self.assertIn("58 kecamatan di Sumatera Selatan", payload["content"])
        self.assertIn("Banyuasin II", payload["content"])
        self.assertIn("Tungkal Jaya", payload["content"])
        self.assertIn("jarak pandang berkurang, angin kencang, dan banjir lokal",
                      payload["content"])
        self.assertNotIn("Kabupaten Banyuasin", payload["content"])
        self.assertEqual(pub.media_copy(entry)["caption"],
                         "Ilustrasi hujan lebat disertai petir.")
        self.assertEqual(pub.media_copy(entry)["alt_text"],
                         "Peringatan dini cuaca BMKG Sumatera Selatan")
        self.assertEqual(payload["slug"],
                         "peringatan-dini-cuaca-sumatera-selatan-2026-11-28-malam")

    def test_jabodetabek_warning_uses_stable_period_slug(self):
        entry = dict(example(), region="Jakarta",
                     url="https://www.bmkg.go.id/alerts/nowcast/id/CJK20261122001_alert.xml",
                     description="Hujan di sebagian wilayah Jakarta, khususnya di BOGOR SELATAN.")
        payload = article(entry)
        self.assertIn("di Jabodetabek,", payload["title"])
        self.assertIn("di luar DKI Jakarta", payload["content"])
        self.assertIn("BOGOR SELATAN", payload["content"])
        self.assertEqual(payload["slug"], "peringatan-dini-cuaca-jabodetabek-2026-11-22-pagi")
        self.assertEqual(pub.canonical_province(entry), "jabodetabek")
        self.assertEqual(pub.province_period_key(entry), pub.province_period_key(
            dict(entry, region="Jabodetabek",
                 url="https://www.bmkg.go.id/peringatan-dini/curah-hujan/nowcasting/31")))
        self.assertEqual(pub.province_period_key(entry), pub.province_period_key(
            dict(entry, region="DKI Jakarta")))
        self.assertEqual(pub.province_day_key(entry), pub.province_day_key(
            dict(entry, url="https://www.bmkg.go.id/alerts/nowcast/id/CJK20261122002_alert.xml")))
        self.assertEqual(pub.province_day_key(entry), pub.province_day_key(
            dict(entry, region="DKI Jakarta")))

    def test_period_boundaries_and_local_bmkg_time(self):
        entry = example()
        cases = [
            ("2026-11-29T05:59:00+07:00", "2026-11-28", "Malam"),
            ("2026-11-29T06:00:00+07:00", "2026-11-29", "Pagi"),
            ("2026-11-29T11:59:00+07:00", "2026-11-29", "Pagi"),
            ("2026-11-29T12:00:00+07:00", "2026-11-29", "Siang"),
            ("2026-11-29T15:00:00+07:00", "2026-11-29", "Sore"),
            ("2026-11-29T18:00:00+07:00", "2026-11-29", "Malam"),
            ("2026-11-30T00:15:00+07:00", "2026-11-29", "Malam"),
            ("2026-11-29T06:00:00+09:00", "2026-11-29", "Pagi"),
        ]
        for issued, day, period in cases:
            with self.subTest(issued=issued):
                warning = dict(entry, issued=issued)
                self.assertEqual(pub.period_details(warning),
                                 (dt.date.fromisoformat(day), period))
                date_slug = (day if day <= "2026-11-28" else
                             f"{int(day[-2:])}-november-2026")
                self.assertTrue(article(warning)["slug"].endswith(
                    f"{date_slug}-{period.lower()}"))
        night = dict(entry, issued="2026-11-30T00:15:00+07:00")
        self.assertIn("Malam (29 November 2026)", article(night)["title"])
        self.assertEqual(pub.province_period_key(night), pub.province_period_key(
            dict(entry, issued="2026-11-29T20:00:00+07:00")))

    def test_new_period_creates_new_post_and_second_warning_reuses_it(self):
        morning = example()
        noon = dict(morning, key="noon", identifier="NEW-NOON",
                    issued="2026-11-22T12:05:00+07:00",
                    effective="2026-11-22T12:10:00+07:00",
                    expires="2026-11-22T14:00:00+07:00")
        later = dict(noon, key="later", identifier="NEW-LATER",
                     issued="2026-11-22T12:30:00+07:00",
                     effective="2026-11-22T12:35:00+07:00")
        state = {"version": 1, "alerts": {}}
        wp = DummyWP()
        self.assertEqual(process([morning], "live",
            dt.datetime(2026, 11, 22, 4, 30, tzinfo=UTC), wp, state), 1)
        # Still-active warnings carry into the next period.
        self.assertEqual(process([morning], "live",
            dt.datetime(2026, 11, 22, 5, 5, tzinfo=UTC), wp, state), 1)
        self.assertEqual(process([noon], "live",
            dt.datetime(2026, 11, 22, 5, 15, tzinfo=UTC), wp, state), 1)
        self.assertEqual(process([later], "live",
            dt.datetime(2026, 11, 22, 5, 45, tzinfo=UTC), wp, state), 1)
        self.assertEqual([call[1].get("post_id") for call in wp.calls],
                         [None, None, 124, 124])
        self.assertEqual(len(state["province_periods"]), 2)
        self.assertEqual({p["post_id"] for p in state["province_periods"].values()},
                         {123, 124})
        self.assertEqual(wp.calls[-1][0]["content"].count("<li>"), 3)
        self.assertEqual(process([later], "live",
            dt.datetime(2026, 11, 22, 5, 50, tzinfo=UTC), wp, state), 0)

    def test_cap_revision_across_period_does_not_reuse_old_post(self):
        first = example()
        changed = dict(first, issued="2026-11-22T12:05:00+07:00",
                       effective="2026-11-22T12:10:00+07:00",
                       expires="2026-11-22T14:00:00+07:00",
                       description=first["description"] + " Kondisi terbaru.")
        state = {"version": 1, "alerts": {}}
        wp = DummyWP()
        process([first], "live", dt.datetime(2026, 11, 22, 4, 30, tzinfo=UTC), wp, state)
        process([changed], "live", dt.datetime(2026, 11, 22, 5, 15, tzinfo=UTC), wp, state)
        self.assertEqual(wp.calls[-1][1].get("post_id"), None)
        self.assertEqual({p["post_id"] for p in state["province_periods"].values()},
                         {123, 124})

    def test_midnight_warning_stays_in_previous_night_article(self):
        first = dict(example(), issued="2026-11-29T20:00:00+07:00",
                     effective="2026-11-29T20:05:00+07:00",
                     expires="2026-11-29T22:00:00+07:00")
        later = dict(first, key="after-midnight", identifier="AFTER-MIDNIGHT",
                     issued="2026-11-30T00:15:00+07:00",
                     effective="2026-11-30T00:20:00+07:00",
                     expires="2026-11-30T02:00:00+07:00")
        state = {"version": 1, "alerts": {}}
        wp = DummyWP()
        self.assertEqual(process([first], "live",
            dt.datetime(2026, 11, 29, 13, 30, tzinfo=UTC), wp, state), 1)
        self.assertEqual(process([later], "live",
            dt.datetime(2026, 11, 29, 17, 30, tzinfo=UTC), wp, state), 1)
        self.assertEqual(wp.calls[-1][1]["post_id"], 123)
        self.assertEqual(len(state["province_periods"]), 1)
        self.assertEqual(next(iter(state["province_periods"].values()))["day"],
                         "2026-11-29")
        self.assertIn("30 November 2026 pukul 00.15 WIB",
                      wp.calls[-1][0]["content"])

    def test_jabodetabek_update_preserves_existing_cover(self):
        entry = dict(example(), region="Jakarta",
                     url="https://www.bmkg.go.id/alerts/nowcast/id/CJK20261122001_alert.xml")
        wp = pub.WeatherWordPress("example", "not-a-secret")
        ledger = {"post_id": 123, "media_id": 456,
                  "last_wp_digest": pub.hash_value("bot article")}
        with (mock.patch.object(wp, "by_id", return_value={
                  "content": {"raw": "bot article"}, "featured_media": 456}),
              mock.patch.object(wp, "cover_image", return_value=789) as cover,
              mock.patch.object(pub.WordPress, "save", return_value={"post_id": 123}) as save):
            wp.save(article(entry), ledger, "publish", "dataloka-nowcast:old", entry)
        cover.assert_not_called()
        self.assertNotIn("featured_media", save.call_args.args[0])

    def test_jabodetabek_update_does_not_replace_editor_cover(self):
        entry = dict(example(), region="Jakarta",
                     url="https://www.bmkg.go.id/alerts/nowcast/id/CJK20261122001_alert.xml")
        wp = pub.WeatherWordPress("example", "not-a-secret")
        ledger = {"post_id": 123, "media_id": 456,
                  "last_wp_digest": pub.hash_value("bot article")}
        with (mock.patch.object(wp, "by_id", return_value={
                  "content": {"raw": "editor article"}, "featured_media": 456}),
              mock.patch.object(wp, "cover_image") as cover,
              mock.patch.object(pub.WordPress, "save", return_value={"post_id": 123}) as save):
            wp.save(article(entry), ledger, "publish", "dataloka-nowcast:old", entry)
        cover.assert_not_called()
        self.assertNotIn("featured_media", save.call_args.args[0])

    def test_prepublish_rejects_missing_featured_image(self):
        wp = pub.WeatherWordPress("example", "not-a-secret")
        draft = {"status": "draft", "featured_media": 0, "tags": [7]}
        with (
            mock.patch.object(wp, "by_id", return_value=draft),
            mock.patch.object(pub.WeatherWordPress, "request") as write,
        ):
            with self.assertRaisesRegex(RuntimeError, "featured image missing"):
                wp.call("POST", "posts/123", payload={"status": "publish"})
            write.assert_not_called()

    def test_prepublish_allows_draft_without_featured_tag(self):
        wp = pub.WeatherWordPress("example", "not-a-secret")
        draft = {"status": "draft", "featured_media": 901, "tags": [3]}
        with (
            mock.patch.object(wp, "by_id", return_value=draft),
            mock.patch.object(pub.WeatherWordPress, "request", return_value={
                "id": 123, "status": "publish"}) as write,
            mock.patch.object(wp, "resolve_tags") as resolve,
        ):
            result = wp.call("POST", "posts/123", payload={"status": "publish"})
            self.assertEqual(result["status"], "publish")
            resolve.assert_not_called()
            write.assert_called_once_with(
                "POST", "posts/123", params=None, payload={"status": "publish"})

    def test_featured_cleanup_only_removes_term_from_bot_owned_post(self):
        wp = pub.WeatherWordPress("example", "not-a-secret")
        marker = "<!-- dataloka-nowcast:abc -->"
        content = "<p>Unchanged weather warning.</p>" + marker
        digest = pub.hash_value(content)
        post = {"id": 123, "content": {"raw": content}, "tags": [3, 7, 9]}
        verified = {"id": 123, "content": {"raw": content}, "tags": [3, 9]}
        with (
            mock.patch.object(wp, "by_id", side_effect=[post, verified]),
            mock.patch.object(pub.WeatherWordPress, "request", side_effect=[
                [{"id": 7, "name": "Featured", "slug": "featured"}],
                {"id": 123},
            ]) as call,
        ):
            self.assertTrue(wp.remove_featured_tag(123, marker, digest))
            call.assert_any_call("POST", "posts/123", params=None,
                                 payload={"tags": [3, 9]})

    def test_featured_cleanup_does_not_modify_human_edited_post(self):
        wp = pub.WeatherWordPress("example", "not-a-secret")
        marker = "<!-- dataloka-nowcast:abc -->"
        post = {"id": 123, "content": {"raw": "<p>Human edit</p>" + marker},
                "tags": [3, 7]}
        with (
            mock.patch.object(wp, "by_id", return_value=post),
            mock.patch.object(pub.WeatherWordPress, "request") as call,
        ):
            with self.assertRaises(pub.EditorialConflict):
                wp.remove_featured_tag(123, marker, "digest-from-ledger")
            call.assert_not_called()

    def test_tag_cleanup_does_not_republish_existing_unchanged_article(self):
        entry = example()
        state = {"version": 1, "alerts": {
            entry["key"]: {
                "post_id": 123,
                "fingerprint": fingerprint(entry),
                "editorial_version": pub.EDITORIAL_VERSION,
                "featured_tag_removed": False,
                "status": "publish",
            },
        }}
        wp = DummyWP()
        now = dt.datetime(2026, 11, 22, 4, 30, tzinfo=UTC)
        self.assertEqual(process([entry], "live", now, wp, state), 0)
        self.assertEqual(wp.calls, [])

    def test_featured_cleanup_marks_at_most_one_ledger_post(self):
        class RemoveWP:
            calls = []
            def remove_featured_tag(self, post_id, marker, digest):
                self.calls.append(post_id)
                return True
        wp = RemoveWP()
        ledger = {"version": 1, "alerts": {
            "first": {"post_id": 123, "last_wp_digest": "abc"},
            "second": {"post_id": 456, "last_wp_digest": "xyz"},
        }}
        self.assertEqual(pub.cleanup_existing_featured(wp, state=ledger), 1)
        self.assertEqual(wp.calls, [123])
        self.assertTrue(ledger["alerts"]["first"]["featured_tag_removed"])
        self.assertNotIn("featured_tag_removed", ledger["alerts"]["second"])

    def test_new_period_marker_is_stable_across_replaced_cap(self):
        first = example()
        second = dict(first, key="replacement", identifier="REPLACEMENT")
        now = dt.datetime(2026, 11, 22, 4, 30, tzinfo=UTC)
        for item in (first, second):
            state = {"version": 1, "alerts": {}}
            wp = DummyWP()
            process([item], "live", now, wp, state)
            self.assertIn("<!-- dataloka-nowcast:" + pub.province_period_key(first) + " -->",
                          wp.calls[0][0]["content"])

    def test_draft_intent_recovers_only_unchanged_bot_content(self):
        wp = pub.WeatherWordPress("example", "not-a-secret")
        entry = example()
        key = pub.province_period_key(entry)
        payload = article(entry, key)
        post = {"id": 321, "status": "draft", "slug": payload["slug"],
                "content": {"raw": payload["content"]},
                "title": {"raw": payload["title"]}, "meta": payload["yoast_meta"],
                "featured_media": 456}
        snapshot = pub.draft_snapshot(payload, 456)
        self.assertEqual(pub.matching_draft_snapshot(wp, post, [snapshot],
                         payload["slug"], pub.MARKER + key), snapshot)
        edited = dict(post, content={"raw": payload["content"] + "manual edit"})
        self.assertIsNone(pub.matching_draft_snapshot(wp, edited, [snapshot],
                          payload["slug"], pub.MARKER + key))
        self.assertIsNone(pub.matching_draft_snapshot(wp, dict(post, featured_media=999),
                          [snapshot], payload["slug"], pub.MARKER + key))

    def test_publish_500_recovers_committed_status_without_second_write(self):
        wp = pub.WeatherWordPress("example", "not-a-secret")
        entry = example()
        key = pub.province_period_key(entry)
        payload = article(entry, key)
        draft = {"id": 321, "status": "draft", "slug": payload["slug"],
                 "content": {"raw": payload["content"]}, "title": {"raw": payload["title"]},
                 "meta": payload["yoast_meta"], "featured_media": 456}
        published = dict(draft, status="publish")
        state = {}
        checkpoint = mock.Mock()
        with (mock.patch.object(wp, "by_slug", return_value=None),
              mock.patch.object(wp, "save", return_value=wp._mapping(draft, payload)),
              mock.patch.object(wp, "by_id", side_effect=[draft, published, published]),
              mock.patch.object(wp, "call", side_effect=RuntimeError("HTTP 500")) as write):
            mapping = pub.save_new_weather_period(wp, payload, state, key, key, entry, checkpoint)
        self.assertEqual(mapping["status"], "publish")
        self.assertEqual(checkpoint.call_count, 2)
        write.assert_called_once()

    def test_active_overnight_warning_creates_separate_morning_edition(self):
        entry = dict(example(), issued="2026-11-29T04:30:00+07:00",
                     effective="2026-11-29T04:45:00+07:00",
                     expires="2026-11-29T08:00:00+07:00")
        now = dt.datetime(2026, 11, 28, 23, 20, tzinfo=UTC)
        morning = pub.morning_handoff(entry, now)
        self.assertEqual(pub.period_details(entry), (dt.date(2026, 11, 28), "Malam"))
        self.assertEqual(pub.period_details(morning), (dt.date(2026, 11, 29), "Pagi"))
        self.assertNotEqual(pub.province_period_key(entry), pub.province_period_key(morning))
        self.assertEqual(morning["issued"], entry["issued"])
        self.assertEqual(morning["expires"], entry["expires"])
        self.assertEqual(pub.verification_fingerprint(morning),
                         pub.verification_fingerprint(entry))
        self.assertIn("masih berlaku", article(morning)["content"])
        self.assertEqual(pub.morning_handoff(entry, now + dt.timedelta(minutes=5))["key"],
                         morning["key"])
        self.assertEqual(pub.morning_handoff(entry, now + dt.timedelta(hours=2)), entry)
        state = {"version": 1, "alerts": {entry["key"]: {
            "fingerprint": fingerprint(entry), "post_id": 123}}}
        wp = DummyWP()
        self.assertEqual(process([entry], "live", now, wp, state), 1)
        self.assertIn("Pagi (29 November 2026)", wp.calls[0][0]["title"])
        self.assertEqual(process([entry], "live", now, wp, state), 0)

    def test_cap_transport_id_change_does_not_change_verified_warning(self):
        original = example()
        changed_id = dict(original, identifier="new transport identifier")
        self.assertEqual(fingerprint(original), fingerprint(changed_id))
        self.assertEqual(pub.verification_fingerprint(original),
                         pub.verification_fingerprint(changed_id))
        self.assertNotEqual(pub.verification_fingerprint(original),
                            pub.verification_fingerprint(dict(changed_id, description="changed facts")))

    def test_existing_period_recovers_committed_update_after_http_500(self):
        wp = pub.WeatherWordPress("example", "not-a-secret")
        entry = example()
        key = pub.province_period_key(entry)
        payload = article(entry, key)
        published = {"id": 321, "status": "publish", "slug": payload["slug"],
                     "content": {"raw": payload["content"]},
                     "title": {"raw": payload["title"]}, "meta": payload["yoast_meta"],
                     "featured_media": 456}
        previous = dict(published, content={"raw": "old content"})
        state = {}
        checkpoint = mock.Mock()
        with (mock.patch.object(wp, "by_id", side_effect=[previous, published]),
              mock.patch.object(wp, "save", side_effect=RuntimeError("HTTP 500")) as save):
            mapping = pub.save_existing_weather_period(
                wp, payload, {"post_id": 321, "media_id": 456}, state,
                key, key, entry, checkpoint)
        self.assertEqual(mapping["status"], "publish")
        self.assertEqual(state["draft_intents"][key], [pub.draft_snapshot(payload, 456)])
        checkpoint.assert_called_once()
        save.assert_called_once()

    def test_existing_period_preserves_unverified_editor_change(self):
        wp = pub.WeatherWordPress("example", "not-a-secret")
        entry = example()
        key = pub.province_period_key(entry)
        payload = article(entry, key)
        edited = {"id": 321, "status": "publish", "slug": payload["slug"],
                  "content": {"raw": payload["content"] + "human edit"},
                  "title": {"raw": payload["title"]}, "meta": payload["yoast_meta"],
                  "featured_media": 456}
        with (mock.patch.object(wp, "by_id", return_value=edited),
              mock.patch.object(wp, "save", side_effect=pub.EditorialConflict("human edit"))):
            with self.assertRaises(pub.EditorialConflict):
                pub.save_existing_weather_period(
                    wp, payload, {"post_id": 321, "media_id": 456}, {},
                    key, key, entry, mock.Mock())

    def test_timeout_draft_post_recovers_only_identical_slug_and_content(self):
        wp = pub.WeatherWordPress("example", "not-a-secret")
        entry = example()
        payload = article(entry)
        draft = {
            "id": 321, "status": "draft",
            "slug": payload["slug"],
            "content": {"raw": payload["content"]},
        }
        with (
            mock.patch.object(pub.WeatherWordPress, "request", side_effect=RuntimeError(
                "WordPress network error on POST posts: TimeoutError")),
            mock.patch.object(wp, "by_slug", return_value=draft) as lookup,
        ):
            self.assertEqual(
                wp.call("POST", "posts", payload={
                    "status": "draft",
                    "slug": payload["slug"],
                    "content": payload["content"],
                })["id"], 321)
            lookup.assert_called_once_with(payload["slug"])

    def test_timeout_draft_post_rejects_unrelated_existing_content(self):
        wp = pub.WeatherWordPress("example", "not-a-secret")
        entry = example()
        payload = article(entry)
        draft = {
            "id": 321, "status": "draft",
            "slug": payload["slug"],
            "content": {"raw": "unrelated article"},
        }
        with (
            mock.patch.object(pub.WeatherWordPress, "request", side_effect=RuntimeError(
                "WordPress network error on POST posts: TimeoutError")),
            mock.patch.object(wp, "by_slug", return_value=draft),
        ):
            with self.assertRaisesRegex(RuntimeError, "network error on POST posts"):
                wp.call("POST", "posts", payload={
                    "status": "draft",
                    "slug": payload["slug"],
                    "content": payload["content"],
                })

    @mock.patch.object(pub, "MAX_ALERTS_PER_RUN", 5)
    def test_five_regions_then_resume_older_active_warning(self):
        first = example()
        now = dt.datetime(2026, 11, 22, 4, 30, tzinfo=UTC)
        entries = [dict(first, key=str(i), identifier=f"warning{i}", region=region,
                        issued=(now - dt.timedelta(minutes=100)).isoformat())
                   for i, region in enumerate(["Bali", "Bali", "Jawa Barat",
                                               "Aceh", "Sumatera Barat", "Kalimantan Utara", "Bengkulu"])]
        state = {"version": 1, "alerts": {}}
        wp = DummyWP()
        self.assertEqual(process(entries, "live", now, wp, state), 5)
        self.assertEqual(len(set(call[0]["title"] for call in wp.calls)), 5)
        self.assertEqual(len({pub.province_period_key(item)
                              for item in state["pending"].values()}), 1)
        self.assertEqual(process(entries, "live", now, wp, state), 1)
        self.assertEqual(process(entries, "live", now, wp, state), 0)
        self.assertEqual(len(wp.calls), 6)
        bali = [call for call in wp.calls if " di Bali, " in call[0]["title"]]
        self.assertEqual(len(bali), 1)
        self.assertEqual(bali[0][0]["content"].count("<li>"), 2)

    def test_cancelled_and_withdrawn_queue_entries(self):
        first = example()
        second = dict(first, key="second", identifier="other")
        state = {"version": 1, "alerts": {}}
        now = dt.datetime(2026, 11, 22, 4, 30, tzinfo=UTC)
        pub.collect([first, second], state, now)
        pub.collect([first], state, now, cancelled={first["identifier"]})
        self.assertFalse(state["pending"])
        self.assertEqual(state["skipped"][first["key"]]["reason"], "cancelled")
        self.assertEqual(state["skipped"]["second"]["reason"], "withdrawn")

    def test_editorial_conflict_retries_and_clears_only_on_success(self):
        entry = example()
        now = dt.datetime(2026, 11, 22, 4, 30, tzinfo=UTC)
        state = {"version": 1, "alerts": {}}
        wp = DummyWP()
        with mock.patch.object(wp, "save", side_effect=pub.EditorialConflict("editor changed title")):
            self.assertEqual(process([entry], "live", now, wp, state), 0)
            self.assertIn(entry["key"], state["pending"])
            self.assertEqual(state["skipped"][entry["key"]]["attempts"], 1)
            self.assertEqual(process([entry], "live", now, wp, state), 0)
            self.assertEqual(state["skipped"][entry["key"]]["attempts"], 2)
            self.assertEqual(state["skipped"][entry["key"]]["detail"], "editor changed title")
        self.assertEqual(process([entry], "live", now, wp, state), 1)
        self.assertNotIn(entry["key"], state["pending"])
        self.assertNotIn(entry["key"], state["skipped"])
        self.assertEqual(process([entry], "live", now, wp, state), 0)
        self.assertEqual(len(wp.calls), 1)

    def test_legacy_editorial_conflict_is_requeued_while_active(self):
        entry = example()
        now = dt.datetime(2026, 11, 22, 4, 30, tzinfo=UTC)
        key = entry["key"]
        state = {"version": 1, "alerts": {}, "skipped": {key: {
            "region": entry["region"], "expires": entry["expires"],
            "reason": "editorial conflict", "fingerprint": fingerprint(entry)}}}
        pub.collect([entry], state, now)
        self.assertIn(key, state["pending"])
        self.assertIn(key, state["skipped"])
        pub.collect([entry], state, pub.instant(entry["expires"]) + dt.timedelta(seconds=1))
        self.assertNotIn(key, state["pending"])
        self.assertEqual(state["skipped"][key]["reason"], "expired")

    def test_wordpress_timeout_stops_following_alerts(self):
        first = example()
        second = dict(first, key="1234567890abcdef", identifier="ANOTHER")
        state = {"version": 1, "alerts": {}}
        now = dt.datetime(2026, 11, 22, 4, 30, tzinfo=UTC)
        class FailWP:
            calls = 0
            def save(self, *args, **kwargs):
                self.calls += 1
                raise RuntimeError("WordPress network error on POST posts: TimeoutError")
        wp = FailWP()
        with self.assertRaisesRegex(RuntimeError, "Failed live weather alerts"):
            process([first, second], "live", now, wp, state)
        self.assertEqual(wp.calls, 1)

    def test_uploaded_weather_photo_bank(self):
        from dataloka_cuaca_image import PHOTO_DIR, PHOTO_NAMES
        self.assertEqual(len(PHOTO_NAMES), 6)
        for name in PHOTO_NAMES:
            with self.subTest(name=name):
                raw = (PHOTO_DIR / name).read_bytes()
                self.assertLess(len(raw), 500_000)
                with Image.open(BytesIO(raw)) as image:
                    self.assertEqual(image.format, "JPEG")
                    self.assertEqual(image.size, (1600, 900))
                    image.verify()

    def test_weather_photo_selection_stable_and_region_safe(self):
        from dataloka_cuaca_image import select_photo, photo_candidates, PHOTO_NAMES
        entry = dict(example(), event="Hujan Lebat dan Petir", region="Jawa Barat",
                     province_period_key="stable-period")
        self.assertEqual(len(photo_candidates(entry)), 4)
        self.assertNotIn(PHOTO_NAMES[1], photo_candidates(entry))
        self.assertNotIn(PHOTO_NAMES[4], photo_candidates(entry))
        photo = select_photo(entry)
        self.assertIsNotNone(photo)
        self.assertEqual(photo, select_photo(dict(entry, key="updated-alert")))
        self.assertEqual(len(photo_candidates(dict(entry, region="Jakarta"))), 6)
        self.assertIsNone(select_photo(dict(entry, event="Angin Kencang")))

    def test_website_weather_uses_same_photo_collection(self):
        from dataloka_cuaca_image import photo_candidates, select_photo, select_photo_name, PHOTO_NAMES
        entry = dict(example(), source="bmkg-website", event="Hujan Sedang hingga Lebat",
                     description="Hujan dapat disertai kilat/petir.", region="Jawa Barat",
                     province_period_key="stable-period")
        self.assertEqual(len(photo_candidates(entry)), 4)
        self.assertIn(select_photo_name(entry), PHOTO_NAMES)
        self.assertEqual(select_photo(entry), select_photo(dict(entry, source="cap", event="Hujan Lebat dan Petir")))
        self.assertNotIn(PHOTO_NAMES[5], photo_candidates(dict(entry, description="Hujan sedang.")))
        self.assertEqual(len(photo_candidates(dict(entry, region="Jabodetabek"))), 6)

    def test_weather_photo_missing_falls_back_to_original(self):
        from dataloka_cuaca_image import select_photo
        entry = dict(example(), event="Hujan Lebat dan Petir")
        with mock.patch("dataloka_cuaca_image.Path.read_bytes", side_effect=OSError):
            self.assertIsNone(select_photo(entry))
        with Image.open(BytesIO(render(entry))) as image:
            self.assertEqual(image.size, (1200, 675))

    def test_cover_reuses_existing_media_without_new_upload(self):
        entry = dict(example(), event="Hujan Lebat dan Petir")
        wp = pub.WeatherWordPress("example", "not-a-secret")
        with (mock.patch.object(wp, "call", return_value=[{"id": 789}]) as call,
              mock.patch("dataloka_cuaca_image.select_photo") as select):
            self.assertEqual(wp.cover_image(entry), 789)
            select.assert_not_called()
            call.assert_called_once()

    def test_original_featured_image(self):
        data = render(example())
        self.assertLess(len(data), 500_000)
        im = Image.open(BytesIO(data))
        self.assertEqual(im.size, (1200, 675))
        self.assertEqual(im.format, "JPEG")

    def test_no_duplicate_publish_and_update_same_post(self):
        entry = example()
        state = {"version": 1, "alerts": {}}
        wp = DummyWP()
        now = dt.datetime(2026, 11, 22, 4, 30, tzinfo=UTC)
        self.assertEqual(process([entry], "live", now, wp, state), 1)
        self.assertEqual(process([entry], "live", now, wp, state), 0)
        self.assertEqual(len(wp.calls), 1)
        updated = dict(entry, description=entry["description"] + " BMKG memperbarui informasi.")
        self.assertNotEqual(fingerprint(entry), fingerprint(updated))
        self.assertEqual(process([updated], "live", now, wp, state), 1)
        self.assertEqual(len(wp.calls), 2)
        self.assertEqual(wp.calls[-1][1]["post_id"], 123)

    def test_second_provincial_warning_updates_first_article(self):
        first = example()
        second = dict(first, key="another-cap", identifier="ANOTHER",
                      url="https://www.bmkg.go.id/alerts/nowcast/id/CJB20261122002_alert.xml",
                      issued="2026-11-22T11:30:00+07:00",
                      effective="2026-11-22T11:35:00+07:00")
        state = {"version": 1, "alerts": {}}
        wp = DummyWP()
        now = dt.datetime(2026, 11, 22, 4, 30, tzinfo=UTC)
        self.assertEqual(process([first], "live", now, wp, state), 1)
        self.assertEqual(process([second], "live", now, wp, state), 1)
        self.assertEqual(len(wp.calls), 2)
        self.assertEqual(wp.calls[1][1]["post_id"], 123)
        self.assertEqual(wp.calls[1][0]["content"].count("<li>"), 2)
        self.assertLess(wp.calls[1][0]["content"].index("pukul 11.30 WIB</strong>"),
                        wp.calls[1][0]["content"].index("pukul 11.00 WIB</strong>"))

    def test_changed_event_accepts_previous_bot_headline(self):
        first = example()
        second = dict(first, key="new-event", identifier="NEW-EVENT",
                      event="Angin Kencang",
                      issued="2026-11-22T11:30:00+07:00", expires="2026-11-22T13:30:00+07:00")
        state = {"version": 1, "alerts": {}}
        wp = DummyWP()
        now = dt.datetime(2026, 11, 22, 4, 30, tzinfo=UTC)
        process([first], "live", now, wp, state)
        process([second], "live", now, wp, state)
        self.assertEqual(wp.calls[-1][1]["post_id"], 123)
        self.assertIn("BMKG: Peringatan Hujan Lebat dan Petir di Jawa Barat",
                      wp.calls[-1][1]["bot_previous_titles"])
        self.assertIn("Peringatan Dini Cuaca Jawa Barat 22 November 2026 Pagi - BMKG",
                      wp.calls[-1][1]["bot_previous_titles"])

    def test_jabodetabek_existing_period_article_accepts_previous_bot_title(self):
        first = dict(example(), region="Jakarta",
                     url="https://www.bmkg.go.id/alerts/nowcast/id/CJK20261122001_alert.xml")
        next_warning = dict(first, key="second-cjk", identifier="ANOTHER",
                            issued="2026-11-22T11:30:00+07:00", expires="2026-11-22T13:30:00+07:00")
        state = {"version": 1, "alerts": {}}
        wp = DummyWP()
        now = dt.datetime(2026, 11, 22, 4, 30, tzinfo=UTC)
        process([first], "live", now, wp, state)
        process([next_warning], "live", now, wp, state)
        self.assertEqual(wp.calls[-1][1]["post_id"], 123)
        self.assertIn("BMKG: Peringatan Hujan Lebat dan Petir di Jakarta",
                      wp.calls[-1][1]["bot_previous_titles"])

    def test_rollout_does_not_republish_existing_daily_article(self):
        entry = example()
        old = {
            "post_id": 123, "status": "publish",
            "fingerprint": fingerprint(entry),
            "editorial_version": 3,
            "last_wp_digest": "last-bot-written-content",
        }
        old_key = pub.province_day_key(entry)
        state = {"version": 1, "alerts": {entry["key"]: old},
                 "province_days": {old_key: dict(old, region=entry["region"])}}
        wp = DummyWP()
        now = dt.datetime(2026, 11, 22, 4, 30, tzinfo=UTC)
        self.assertEqual(process([entry], "live", now, wp, state), 0)
        self.assertFalse(wp.calls)
        self.assertFalse(state["province_periods"])
        self.assertEqual(state["province_days"][old_key]["post_id"], 123)

    def test_new_alert_does_not_overwrite_legacy_daily_post(self):
        old = example()
        fresh = dict(old, key="new-cap", identifier="NEW-CAP",
                     issued="2026-11-22T11:30:00+07:00",
                     effective="2026-11-22T11:35:00+07:00")
        daily = {"post_id": 900, "fingerprint": fingerprint(old),
                 "editorial_version": 3}
        daily_key = pub.province_day_key(old)
        state = {"version": 1, "alerts": {old["key"]: daily},
                 "province_days": {daily_key: dict(daily, region=old["region"])}}
        wp = DummyWP()
        self.assertEqual(process([old, fresh], "live",
            dt.datetime(2026, 11, 22, 4, 30, tzinfo=UTC), wp, state), 1)
        self.assertFalse(wp.calls[0][1].get("post_id"))
        self.assertEqual(state["province_days"][daily_key]["post_id"], 900)
        self.assertEqual(len(state["province_periods"]), 1)

    def test_only_explicit_live_mode_can_publish(self):
        with self.assertRaises(ValueError):
            process([example()], "draft", dt.datetime.now(UTC))

    def test_no_publishing_expired_alert(self):
        state = {"version": 1, "alerts": {}}
        wp = DummyWP()
        self.assertEqual(process([example()], "live",
            dt.datetime(2026, 11, 22, 7, 0, tzinfo=UTC), wp, state), 0)
        self.assertFalse(wp.calls)



class CjkLedgerCleanupTests(unittest.TestCase):
    def test_prunes_only_trashed_legacy_cjk_record(self):
        entry = dict(example(), region="Jakarta",
                     url="https://www.bmkg.go.id/alerts/nowcast/id/CJK20261207007_alert.xml")
        canonical_key = pub.province_period_key(entry)
        state = {
            "version": 1,
            "alerts": {"old": {"post_id": 15701}},
            "province_periods": {
                canonical_key: {"post_id": 15590, "status": "publish"},
                "legacy-jakarta": {
                    "post_id": 15701, "status": "publish", "entries": [entry]
                },
            },
        }

        class WP:
            def by_id(self, post_id):
                self.assertEqual(post_id, 15701)
                return {"id": post_id, "status": "trash"}

        wp = WP()
        wp.assertEqual = self.assertEqual
        self.assertEqual(pub.prune_trashed_cjk_duplicate_records(wp, state), 1)
        self.assertNotIn("legacy-jakarta", state["province_periods"])
        self.assertIn(canonical_key, state["province_periods"])
        self.assertNotIn("old", state["alerts"])

    def test_keeps_published_legacy_record(self):
        entry = dict(example(), region="Jakarta",
                     url="https://www.bmkg.go.id/alerts/nowcast/id/CJK20261207007_alert.xml")
        canonical_key = pub.province_period_key(entry)
        state = {
            "version": 1,
            "alerts": {},
            "province_periods": {
                canonical_key: {"post_id": 15590, "status": "publish"},
                "legacy-jakarta": {
                    "post_id": 15701, "status": "publish", "entries": [entry]
                },
            },
        }

        class WP:
            def by_id(self, post_id):
                return {"id": post_id, "status": "publish"}

        self.assertEqual(pub.prune_trashed_cjk_duplicate_records(WP(), state), 0)
        self.assertIn("legacy-jakarta", state["province_periods"])


if __name__ == "__main__":
    unittest.main()
