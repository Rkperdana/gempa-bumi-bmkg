#!/usr/bin/env python3
"""BMKG CAP nowcasting -> Dataloka live WordPress publisher, isolated from earthquake automation.

Live mode publishes only validated active CAP alerts with a cover image and
verified Yoast meta. No Featured tag is assigned to weather alerts. Requires BMKG authorization and WordPress credentials.
The default --mode fixture never accesses external services.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import html
import json
import os
from pathlib import Path
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

from dataloka_wp_gempa import EditorialConflict, WordPress, hash_value, slugify

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / "data" / "dataloka-cuaca-state.json"
RSS_URL = "https://www.bmkg.go.id/alerts/nowcast/id"
RSS_FALLBACK_URL = "https://www.bmkg.go.id/alerts/nowcast/id/rss.xml"
CAP_NS = "{urn:oasis:names:tc:emergency:cap:1.2}"
UTC = dt.timezone.utc
WIB = dt.timezone(dt.timedelta(hours=7))
MONTHS = ("Januari", "Februari", "Maret", "April", "Mei", "Juni",
          "Juli", "Agustus", "September", "Oktober", "November", "Desember")
WEEKDAYS = ("Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu")
MARKER = "dataloka-nowcast:"
EDITORIAL_VERSION = 5  # One article per province, local date, and time period
MAX_ALERTS_PER_RUN = min(20, max(1, int(os.getenv("CUACA_MAX_ALERTS", "20"))))
_last_request = 0.0
MAX_BYTES = 600_000


def require_official_url(value):
    parsed = urllib.parse.urlsplit(str(value))
    if (parsed.scheme != "https" or parsed.netloc != "www.bmkg.go.id"
            or not re.fullmatch(r"/alerts/nowcast/id/[A-Za-z0-9_-]+_alert\.xml",
                                parsed.path)
            or parsed.query or parsed.fragment or parsed.username):
        raise ValueError("RSS contained non-official CAP URL")
    return value


def fetch_xml(url):
    if url not in (RSS_URL, RSS_FALLBACK_URL):
        require_official_url(url)
    req = urllib.request.Request(url, headers={
        "User-Agent": "DatalokaNowcastEditorial/0.1 (BMKG official CAP)",
        "Accept": "application/xml,text/xml,application/rss+xml",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
    })
    global _last_request
    time.sleep(max(0, 1.1 - (time.monotonic() - _last_request)))
    _last_request = time.monotonic()
    with urllib.request.urlopen(req, timeout=20) as response:
        if response.status != 200:
            raise RuntimeError(f"BMKG API responded HTTP {response.status}")
        raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("BMKG XML document too large")
    return raw


def text(parent, name):
    return (parent.findtext(name) or "").strip()


def instant(value):
    when = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if when.tzinfo is None:
        raise ValueError("CAP timestamp has no timezone")
    return when


def rss_build_time(raw):
    from email.utils import parsedate_to_datetime
    root = ET.fromstring(raw)
    value = root.findtext("./channel/lastBuildDate")
    if not value:
        return None
    try:
        stamp = parsedate_to_datetime(value)
        return stamp.astimezone(UTC) if stamp.tzinfo else None
    except (ValueError, TypeError, OverflowError):
        return None


def fetch_rss():
    """Use only official Indonesian CAP RSS paths.

    Compare the official alternative on sparse feeds. Select it only if its
    declared build time is strictly newer; never merge snapshots, because
    disappearance from the active feed may mean withdrawal.
    """
    import urllib.error
    try:
        raw = fetch_xml(RSS_URL)
        items = parse_rss(raw)
    except urllib.error.HTTPError as exc:
        if exc.code not in (404, 405):
            raise
    except (ET.ParseError, ValueError):
        pass
    else:
        primary_time = rss_build_time(raw)
        print(f"RSS primary: {len(items)} CAP links, build={primary_time}", flush=True)
        if len(items) <= 1:
            try:
                other = fetch_xml(RSS_FALLBACK_URL)
                other_items = parse_rss(other)
                other_time = rss_build_time(other)
                print(f"RSS alternative: {len(other_items)} CAP links, build={other_time}", flush=True)
                now = dt.datetime.now(UTC)
                if (primary_time is not None and other_time is not None
                        and primary_time < other_time <= now + dt.timedelta(minutes=5)):
                    return other
            except (OSError, RuntimeError, ValueError, ET.ParseError) as exc:
                print(f"WARNING: alternative RSS probe failed: {exc}", file=sys.stderr)
        return raw
    print("WARNING: primary BMKG CAP RSS endpoint unavailable; trying official rss.xml",
          file=sys.stderr)
    raw = fetch_xml(RSS_FALLBACK_URL)
    parse_rss(raw)
    return raw


def parse_rss(raw):
    root = ET.fromstring(raw)
    if root.tag != "rss":
        raise ValueError("Not a BMKG RSS document")
    items = []
    for item in root.findall("./channel/item"):
        url = text(item, "link")
        try:
            require_official_url(url)
        except ValueError:
            continue
        items.append({"url": url, "title": text(item, "title"),
                      "pub_date": text(item, "pubDate")})
    return items


def parse_cap(raw, url):
    require_official_url(url)
    root = ET.fromstring(raw)
    if root.tag != CAP_NS + "alert":
        raise ValueError("Invalid CAP document namespace")
    if text(root, CAP_NS+"status") != "Actual" or text(root, CAP_NS+"scope") != "Public":
        raise ValueError("CAP must be Actual and Public")
    if text(root, CAP_NS+"msgType") in ("Cancel", "Ack", "Error"):
        raise ValueError("Cancelled or non-alert CAP message")
    identifier = text(root, CAP_NS+"identifier")
    if not identifier:
        raise ValueError("CAP identifier missing")
    info = next((x for x in root.findall(CAP_NS+"info")
                 if text(x, CAP_NS+"language").lower().startswith("id")), None)
    if info is None:
        raise ValueError("No Indonesian CAP info")
    event = text(info, CAP_NS+"event")
    headline = text(info, CAP_NS+"headline")
    description = " ".join(text(info, CAP_NS+"description").split())
    areas = list(dict.fromkeys(text(x, CAP_NS+"areaDesc")
                               for x in info.findall(CAP_NS+"area")))
    areas = [a for a in areas if a]
    effective, expires = instant(text(info, CAP_NS+"effective")), instant(
        text(info, CAP_NS+"expires"))
    sent = instant(text(root, CAP_NS+"sent"))
    if expires <= effective or (expires-effective) > dt.timedelta(hours=12):
        raise ValueError("CAP expiry outside permitted range")
    if not event or not headline or not description or not areas:
        raise ValueError("CAP mandatory weather fields missing")
    # CAP references syntax is sender,identifier,sent. Keep a stable key
    # for updates that explicitly refer to an earlier warning.
    refs = text(root, CAP_NS+"references").split()
    original = refs[0].split(",")[1] if refs and len(refs[0].split(",")) >= 3 else identifier
    key = hashlib.sha256(original.encode("utf-8")).hexdigest()[:16]
    return {
        "key": key, "identifier": identifier, "url": url,
        "event": event, "headline": headline, "description": description,
        "region": ", ".join(areas), "issued": sent.isoformat(),
        "effective": effective.isoformat(), "expires": expires.isoformat(),
        "severity": text(info, CAP_NS+"severity"),
        "urgency": text(info, CAP_NS+"urgency"),
        "certainty": text(info, CAP_NS+"certainty"),
        "sender": text(info, CAP_NS+"senderName") or "BMKG",
    }


def active(entry, now):
    """Reject expired, future-dated, implausibly stale, or unverified alerts."""
    try:
        issued = instant(entry["issued"]).astimezone(UTC)
        expiry = instant(entry["expires"]).astimezone(UTC)
        start = instant(entry["effective"]).astimezone(UTC)
    except (ValueError, KeyError, TypeError):
        return False
    if entry.get("source") == "bmkg-website":
        return issued <= now + dt.timedelta(minutes=5) and start <= now < expiry
    return (issued <= now + dt.timedelta(minutes=5)
            and now < expiry
            and start <= now + dt.timedelta(hours=6)
            and now >= issued - dt.timedelta(minutes=5)
            and entry["urgency"] not in ("Past", "Unknown")
            and entry["certainty"] not in ("Unlikely", "Unknown"))


def time_label(value):
    when = instant(value)
    offset = when.utcoffset()
    zone = {dt.timedelta(hours=7): "WIB",
            dt.timedelta(hours=8): "WITA",
            dt.timedelta(hours=9): "WIT"}.get(offset, "UTC")
    return f"{when:%H.%M} {zone}"


def date_label(value):
    when = instant(value)
    return f"{when.day} {MONTHS[when.month-1]} {when.year}"


def dated_time_label(value):
    when = instant(value)
    return f"pukul {time_label(value)} pada {WEEKDAYS[when.weekday()]}, {date_label(value)}"


def cap_details(entry):
    """Extract only fields explicitly present in the official CAP description."""
    description = entry["description"]
    phrase_match = re.match(r"(.{3,100}?)\s+akan terjadi pada\b", description, re.I)
    phenomenon = (phrase_match.group(1).strip() if phrase_match
                  else str(entry["event"]).strip())
    areas_match = re.search(r"\bkhususnya di\s+(.+?)\.\s+Kondisi ini\b",
                            description, re.I)
    areas = []
    if areas_match:
        names = re.sub(r",?\s+dan\s+", ", ", areas_match.group(1))
        for name in names.split(","):
            name = name.strip()
            if name and len(name) <= 80 and name.casefold() not in {
                    item.casefold() for item in areas}:
                areas.append(name)
        if len(areas) > 250:
            areas = []
    impact_match = re.search(
        r"Kondisi ini berpotensi menimbulkan dampak berupa\s+(.+?)\.\s+Masyarakat\b",
        description, re.I)
    advice_match = re.search(r"\bMasyarakat dihimbau\s+(.+?)\.\s+Kondisi diperkirakan\b",
                             description, re.I)
    return phenomenon, areas, (impact_match.group(1).strip() if impact_match else None), (
        advice_match.group(1).strip() if advice_match else None)


def area_label(value):
    roman = {"I", "II", "III", "IV", "V", "VI", "VII", "VIII", "IX", "X"}
    return " ".join(word if word in roman else word.title() for word in value.split())


def media_copy(entry):
    phrase, _, _, _ = cap_details(entry)
    caption = f"Ilustrasi {phrase.lower()}."
    return {
        "alt_text": f"Peringatan dini cuaca BMKG {display_region(entry)}",
        "title": caption,
        "caption": caption,
    }


def normalized_description(value):
    value = " ".join(html.unescape(str(value)).casefold().split())
    # Sort only explicit comma-separated area lists, retaining each district's
    # association and the affected/expansion boundary.
    def areas(match):
        names = re.split(r",\s*(?:dan\s+)?|\s+dan\s+", match.group(2))
        return match.group(1) + ", ".join(sorted(set(n.strip() for n in names if n.strip())))
    value = re.sub(r"(khususnya di\s+)(.+?)(?=\.\s+kondisi ini)", areas, value)
    value = re.sub(r"((?:kabupaten|kota)\s+[^:;.]+:\s*)([^:;.]+?)(?=\s+(?:kabupaten|kota)\s+[^:;.]+:|[.;]|$)", areas, value)
    return value


def fingerprint(entry):
    facts = {k: normalized_description(entry.get(k, ""))
             for k in ("event", "description", "severity", "urgency", "certainty")}
    facts["region"] = canonical_province(entry)
    for key in ("effective", "expires"):
        facts[key] = instant(entry[key]).astimezone(UTC).isoformat()
    return hash_value(json.dumps(facts, sort_keys=True, ensure_ascii=False))


def verification_fingerprint(entry):
    return fingerprint(entry)


def province_day_key(entry):
    """Legacy daily key retained for reading articles published before period mode."""
    province = canonical_province(entry)
    day = instant(entry["issued"]).astimezone(WIB).date().isoformat()
    return hashlib.sha256(f"{province}|{day}".encode("utf-8")).hexdigest()[:20]


def canonical_province(entry):
    province = " ".join(html.unescape(str(entry["region"])).split()).casefold()
    aliases = {
        "kep riau": "kepulauan riau", "kep. riau": "kepulauan riau",
        "dki": "jakarta", "d.k.i. jakarta": "jakarta",
        "dki jakarta": "jakarta",
        "kepulauan bangka belitung": "kep. bangka belitung",
        "di yogyakarta": "diy", "d.i. yogyakarta": "diy",
        "daerah istimewa yogyakarta": "diy",
        "ntb": "nusa tenggara barat", "ntt": "nusa tenggara timur",
        "babel": "kep. bangka belitung",
        "kep bangka belitung": "kep. bangka belitung",
    }
    if entry.get("daily_wib") and province == "jabodetabek":
        return "jakarta"
    return aliases.get(province, province)


def province_zone(entry):
    name = canonical_province(entry)
    if name.startswith("papua") or name in ("maluku", "maluku utara"):
        return dt.timezone(dt.timedelta(hours=9))
    if name.startswith("sulawesi") or name in (
            "bali", "nusa tenggara barat", "nusa tenggara timur", "gorontalo",
            "kalimantan utara", "kalimantan timur", "kalimantan selatan"):
        return dt.timezone(dt.timedelta(hours=8))
    return WIB


DAILY_WARNING_FROM = dt.date(2026, 12, 15)


def period_details(entry):
    """Use the CAP's local time; 00.00–05.59 belongs to the previous night."""
    if entry.get("daily_wib"):
        return dt.date.fromisoformat(entry["daily_wib"]), ""
    issued = instant(entry.get("edition_at", entry["issued"]))
    if issued.utcoffset() not in (dt.timedelta(hours=7), dt.timedelta(hours=8),
                                  dt.timedelta(hours=9)):
        issued = issued.astimezone(province_zone(entry))
    hour = issued.hour
    if hour < 6:
        return (issued.date() - dt.timedelta(days=1), "Malam")
    if hour < 12:
        return (issued.date(), "Pagi")
    if hour < 15:
        return (issued.date(), "Siang")
    if hour < 18:
        return (issued.date(), "Sore")
    return (issued.date(), "Malam")


def morning_handoff(entry, now):
    """Carry active warnings across every local period boundary."""
    day = now.astimezone(WIB).date()
    if day >= DAILY_WARNING_FROM:
        if not active(entry, now) or instant(entry["effective"]) > now:
            return entry
        key = hashlib.sha256(
            f"daily|{day.isoformat()}|{entry['key']}".encode()
        ).hexdigest()[:16]
        return dict(entry, key=key, daily_wib=day.isoformat())
    issued = instant(entry["issued"])
    zone = issued.tzinfo if issued.utcoffset() in (
        dt.timedelta(hours=7), dt.timedelta(hours=8), dt.timedelta(hours=9)) else province_zone(entry)
    local = now.astimezone(zone)
    current_day, current_period = period_details(dict(entry, edition_at=local.isoformat()))
    if (not active(entry, now) or instant(entry["effective"]) > now
            or period_details(entry) == (current_day, current_period)):
        return entry
    hour = {"Pagi": 6, "Siang": 12, "Sore": 15, "Malam": 18}[current_period]
    edition = dt.datetime.combine(current_day, dt.time(hour), zone)
    key = hashlib.sha256(
        f"period|{canonical_province(entry)}|{edition.isoformat()}|{entry['key']}".encode()
    ).hexdigest()[:16]
    return dict(entry, key=key, edition_at=edition.isoformat())


def province_period_key(entry):
    day, period = period_details(entry)
    value = f"{canonical_province(entry)}|{day.isoformat()}|{period.casefold()}"
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:20]


def display_region(entry):
    """BMKG's CJK feed covers Jabodetabek, including areas outside Jakarta."""
    region = entry["region"]
    if (region.strip().casefold() in ("jakarta", "dki jakarta")
            and re.search(r"/CJK[0-9]+_alert\.xml$", entry["url"])):
        return "Jabodetabek"
    return region


def article(entries, marker_key=None, current=None):
    """Build a source-grounded provincial bulletin for one local time period."""
    if isinstance(entries, dict):
        entries = [entries]
    entries = sorted(entries, key=lambda e: (instant(e["issued"]), e["key"]))
    if not entries:
        raise ValueError("Cannot build a weather article without CAP alerts")
    latest = current or entries[-1]
    region = display_region(latest)
    event = latest["event"]
    period_day, period = period_details(latest)
    date = f"{period_day.day} {MONTHS[period_day.month-1]} {period_day.year}"
    issued_at = instant(latest["issued"])
    expires_at = instant(latest["expires"])
    issued, start, end = (time_label(latest[key]) for key in ("issued", "effective", "expires"))
    phenomenon, areas, impact, advice = cap_details(latest)
    clean_region = html.escape(region, quote=True)
    clean_event = html.escape(event, quote=True)
    clean_phenomenon = html.escape(phenomenon, quote=True)
    headline_base = f"BMKG: Peringatan Dini Cuaca {region}, {period} ({date})"
    headline = f"BMKG: Peringatan {event} di {region}, {period} ({date})"
    if len(headline) > 150:
        headline = headline_base

    if latest.get("daily_wib"):
        title_region = ("Jakarta dan Sekitarnya" if canonical_province(latest) == "jakarta" else region)
        headline = f"BMKG: Peringatan Dini Cuaca {title_region}, {date}"
        lead_time = (f"yang masih berlaku pada {date} (WIB), berdasarkan peringatan "
                     f"yang diterbitkan {dated_time_label(latest['issued'])}")
    elif latest.get("edition_at"):
        lead_time = (f"yang masih berlaku pada {WEEKDAYS[period_day.weekday()]} "
                     f"({period_day:%d/%m/%Y}) {period.lower()}, berdasarkan peringatan "
                     f"yang diterbitkan {dated_time_label(latest['issued'])}")
    elif issued_at.date() != period_day:
        lead_time = (f"pada {WEEKDAYS[issued_at.weekday()]} dini hari "
                     f"({issued_at:%d/%m/%Y}), dalam periode malam {date}")
    else:
        lead_time = (f"pada {WEEKDAYS[issued_at.weekday()]} "
                     f"({issued_at:%d/%m/%Y}) {period.lower()}")
    end_detail = (dated_time_label(latest["expires"])
                  if expires_at.date() != issued_at.date() else f"pukul {end}")

    now = dt.datetime.now(UTC)
    history = ""
    if len(entries) > 1:
        items = "".join(
            f'<li><strong>{date_label(item["issued"])} pukul '
            f'{time_label(item["issued"])}</strong> — '
            f'{html.escape(item["event"], quote=True)}; '
            f'berlaku {time_label(item["effective"])}–{time_label(item["expires"])}. '
            f'{html.escape(item["description"], quote=True)}</li>'
            for item in reversed(entries)
        )
        label = f" pada Periode {period}" if period else " Hari Ini"
        history = f'<h2>Riwayat Peringatan BMKG{label}</h2><ul>{items}</ul>'
    source_urls = sorted({item["url"] for item in entries})
    links = ", ".join(
        f'<a href="{html.escape(url, quote=True)}">dokumen peringatan BMKG</a>'
        for url in source_urls
    )
    area_note = (
        '<p><em>Catatan wilayah:</em> Peringatan BMKG berkode Jabodetabek '
        'dapat mencakup wilayah di luar DKI Jakarta. Rincian kecamatan '
        'mengikuti isi peringatan resmi.</p>'
        if region == "Jabodetabek" else ""
    )
    area_heading = f'<h2>Wilayah {clean_region} yang Berpotensi {clean_event}</h2>'
    if areas:
        labels = [area_label(name) for name in areas]
        listed = (labels[0] if len(labels) == 1 else
                  ", ".join(labels[:-1]) + ", dan " + labels[-1])
        area_body = (f'<p>{clean_phenomenon} berpotensi terjadi di {len(areas)} '
                     f'kecamatan di {clean_region}. Wilayah tersebut meliputi '
                     f'{html.escape(listed, quote=True)}.</p>')
    else:
        # Unrecognized CAP wording is displayed faithfully without a guessed count.
        area_body = f'<p>{html.escape(latest["description"], quote=True)}</p>'
        impact = advice = None
    impact_html = (f'<h2>Potensi Dampak Cuaca Buruk di {clean_region}</h2>'
                   f'<p>Menurut BMKG, kondisi ini berpotensi menimbulkan dampak '
                   f'berupa {html.escape(impact, quote=True)}.</p>' if impact else "")
    advice_html = (f'<p>BMKG mengimbau masyarakat '
                   f'{html.escape(advice, quote=True)}.</p>' if advice else "")
    content = (
        f'<p><strong>Dataloka.id</strong> – Badan Meteorologi, Klimatologi, '
        f'dan Geofisika (BMKG) mengeluarkan peringatan dini cuaca {clean_region} '
        f'{lead_time}. {clean_phenomenon} berpotensi terjadi di sejumlah wilayah '
        f'hingga {end_detail}.</p>'
        f'<p><strong>Pembaruan terakhir BMKG: {issued}.</strong> '
        f'peringatan tersebut berlaku mulai pukul {start} hingga {end_detail}.</p>'
        f'{area_heading}{area_body}'
        f'{area_note}'
        f'{impact_html}{advice_html}'
        f'<h2>Masa Berlaku Peringatan Dini Cuaca BMKG</h2>'
        f'<p>Berdasarkan informasi terbaru BMKG, peringatan untuk {clean_region} '
        f'berlaku hingga {dated_time_label(latest["expires"])} '
        f'(setara {time_label(expires_at.astimezone(WIB).isoformat())}).</p>'
        f'<p>Peringatan dini cuaca memiliki masa berlaku terbatas dan dapat '
        f'berubah mengikuti perkembangan kondisi atmosfer. Pembaca dapat '
        f'memantau pembaruan melalui kanal resmi BMKG.</p>'
        f'{history}'
        f'<p><strong>Sumber:</strong> Badan Meteorologi, Klimatologi, dan '
        f'Geofisika (BMKG); {links}. Diperiksa pada '
        f'{date_label(now.astimezone(WIB).isoformat())}.</p>'
        f'<!-- {MARKER}{marker_key or latest["key"]} -->'
    )
    count_copy = (f"Sebanyak {len(areas)} kecamatan berpotensi mengalami "
                  if areas else "Potensi ")
    summary = (f"Peringatan dini BMKG {region} {date} {period.lower()}. "
               f"{count_copy}{phenomenon.lower()} hingga pukul {end}.")
    if len(summary) > 280:
        summary = (f"Peringatan dini cuaca BMKG {region} {date} {period.lower()}, "
                   f"berlaku hingga pukul {end}.")[:280]
    title_seo = f"Peringatan Dini Cuaca {region} {date} {period} - BMKG"
    focus = f"peringatan dini cuaca {region}"
    # Preserve already-published 28 Nov ISO slugs; later periods use readable dates.
    date_slug = (period_day.isoformat() if period_day <= dt.date(2026, 11, 28)
                 else f"{period_day.day}-{MONTHS[period_day.month-1].lower()}-{period_day.year}")
    slug = (f"peringatan-dini-cuaca-{slugify(canonical_province(latest))[:45].rstrip('-')}-"
            f"{date_slug}-{period.casefold()}")
    if latest.get("daily_wib"):
        slug = slug.rstrip("-")
        title_seo = f"Peringatan Dini Cuaca {title_region} {date} - BMKG"
        summary = summary.replace(f"{date} .", f"{date}.").replace(f"{date} ,", f"{date},")
    return {
        "title": html.escape(headline, quote=True),
        "content": content, "excerpt": html.escape(summary, quote=True),
        "slug": slug, "comment_status": "closed",
        "tag_names": ["BMKG", "Cuaca", "Peringatan"],
        "yoast_meta": {
            "_yoast_wpseo_focuskw": focus,
            "_yoast_wpseo_title": title_seo[:100],
            "_yoast_wpseo_metadesc": summary[:280],
        },
    }

class WeatherWordPress(WordPress):
    """Require a featured *image*, but do not require the Featured *tag*."""

    @staticmethod
    def _mapping(post, payload):
        return {**WordPress._mapping(post, payload), "link": post.get("link"),
                "published_at": post.get("date_gmt"), "modified_at": post.get("modified_gmt")}

    def call(self, method, route, params=None, payload=None):
        current_alert = getattr(self, "current_alert", None)
        if method == "POST" and route.split("/")[0] == "posts" and current_alert:
            now = dt.datetime.now(UTC)
            if current_alert.get("daily_wib") and current_alert["daily_wib"] != now.astimezone(WIB).date().isoformat():
                raise AlertChanged("Daily warning rolled across the WIB boundary")
        # The parent publisher creates a draft, verifies Yoast and then switches
        # to publish. The image is required; the Featured taxonomy term is not.
        if (method == "POST" and route.startswith("posts/") and
                isinstance(payload, dict) and payload == {"status": "publish"}):
            draft = self.by_id(int(route.split("/", 1)[1]))
            if draft.get("status") != "draft":
                raise RuntimeError("Weather post is not a verified draft; refusing publication")
            if not int(draft.get("featured_media") or 0):
                raise RuntimeError("Weather featured image missing on draft; refusing publication")
        if (method == "POST" and (payload or {}).get("status") == "publish"
                and getattr(self, "current_alert", None)):
            verify_current(self.current_alert)
        try:
            return self.request(method, route, params=params, payload=payload)
        except RuntimeError as exc:
            # A POST is not safe to retry: WordPress may have committed the
            # draft before the client timed out. Query its stable slug instead.
            if (method == "POST" and route == "posts" and
                    isinstance(payload, dict) and
                    payload.get("status") == "draft" and
                    "network error on POST posts" in str(exc)):
                slug = payload.get("slug")
                if slug:
                    found = self.by_slug(slug)
                    if (found and found.get("slug") == slug and
                            found.get("content", {}).get("raw") == payload.get("content")
                            and found.get("status") == "draft"):
                        print(f"RECOVERED: timed-out draft POST saved by WP: {found['id']}",
                              flush=True)
                        return found
            raise

    def request(self, method, route, params=None, payload=None):
        """Serial, bounded reads; writes are never retried without reconciliation."""
        import urllib.error
        from email.utils import parsedate_to_datetime
        if getattr(self, "retry_after", 0):
            raise RuntimeError("WordPress overload circuit open; retry next cycle")
        url = "https://dataloka.id/wp-json/wp/v2/" + route
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode()
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": self.authorization, "Accept": "application/json",
            "Content-Type": "application/json; charset=utf-8", "User-Agent": "Dataloka-BMKG/1.0"})
        for attempt in range(2 if method == "GET" else 1):
            time.sleep(max(0, 1.0 - (time.monotonic() - getattr(self, "last_request", 0))))
            self.last_request = time.monotonic()
            try:
                with urllib.request.urlopen(req, timeout=45 if method == "GET" else 35) as response:
                    return json.loads(response.read(1_000_000).decode())
            except urllib.error.HTTPError as exc:
                if exc.code in (429, 502, 503, 504, 522):
                    delay = 60
                    retry = exc.headers.get("Retry-After", "") if exc.headers else ""
                    try:
                        delay = max(delay, float(retry) if retry.isdigit() else
                                    (parsedate_to_datetime(retry) - dt.datetime.now(UTC)).total_seconds())
                    except (ValueError, TypeError, OverflowError):
                        pass
                    self.retry_after = delay
                    # Stop the cycle instead of sleeping while holding the publisher.
                    raise RuntimeError(f"WordPress returned HTTP {exc.code} on {method} {route}") from None
                raise RuntimeError(f"WordPress returned HTTP {exc.code} on {method} {route}") from None
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                if method != "GET" or attempt == 1:
                    raise RuntimeError(f"WordPress network error on {method} {route}: {type(exc).__name__}") from None
                time.sleep(2 ** (attempt + 1))

    def remove_featured_tag(self, post_id, marker, expected_digest):
        """Remove only the Featured taxonomy tag from a verified bot-owned post.

        Never overwrite an editor's body, title, image, SEO, or other tags.
        Existing bot-ledger ownership and unchanged text must be verified first.
        """
        post = self.by_id(post_id)
        raw = post.get("content", {}).get("raw", "")
        if (not expected_digest or marker not in raw or
                hash_value(raw) != expected_digest):
            raise EditorialConflict("Existing weather post was edited or lacks bot marker")
        tags = [int(tag) for tag in (post.get("tags") or [])]
        matches = self.call("GET", "tags", {"search": "Featured", "per_page": 100})
        featured = {
            int(term["id"]) for term in matches
            if html.unescape(str(term.get("name", ""))).strip().casefold() == "featured"
            or str(term.get("slug", "")).strip().casefold() == "featured"
        }
        remaining = [tag for tag in tags if tag not in featured]
        if len(remaining) == len(tags):
            return True
        self.call("POST", f"posts/{int(post_id)}", payload={"tags": remaining})
        confirmed = self.by_id(post_id)
        actual = [int(tag) for tag in (confirmed.get("tags") or [])]
        if (set(actual) != set(remaining) or
                hash_value(confirmed.get("content", {}).get("raw", "")) != expected_digest):
            raise RuntimeError("WordPress did not persist a tags-only removal safely")
        print(f"Removed Featured taxonomy tag from weather post {post_id}", flush=True)
        return True

    def cover_image(self, entry):
        from dataloka_cuaca_image import render, select_photo, select_photo_name
        selected = select_photo_name(entry)
        if selected:
            # Six reusable photographs, independent of source and publication date.
            name = "dataloka-cuaca-foto-v2-" + Path(selected).stem
        else:
            name = "dataloka-cuaca-" + entry.get("province_period_key", entry["key"])
            if display_region(entry) != entry["region"]:
                name += "-jabodetabek"
        found = self.call("GET", "media", {
            "slug": name, "context": "edit", "per_page": 2})
        if found:
            return int(found[0]["id"])
        photo = select_photo(entry)
        if selected and photo is None:
            raise ValueError("Latest weather photo asset missing or invalid; refusing legacy cover")
        jpg = photo if photo is not None else render(entry)
        req = urllib.request.Request(
            "https://dataloka.id/wp-json/wp/v2/media",
            data=jpg, method="POST",
            headers={
                "Authorization": self.authorization,
                "Accept": "application/json",
                "Content-Type": "image/jpeg",
                "Content-Disposition": f'attachment; filename="{name}.jpg"',
                "User-Agent": "DatalokaNowcastEditorial/0.1",
            })
        with urllib.request.urlopen(req, timeout=40) as response:
            item = json.loads(response.read(1_000_000))
        media_id = int(item["id"])
        copy = media_copy(entry)
        if photo is not None:
            # Generic metadata is accurate when this media is reused by multiple cities.
            label = selected.removesuffix(".jpg").split("-", 2)[-1].replace("-", " ")
            copy["caption"] = f"Ilustrasi {label}. Gambar: Dataloka.id/AI."
            copy["title"] = f"Ilustrasi {label}"
            copy["alt_text"] = f"Ilustrasi {label}, bukan foto kejadian aktual."
        self.call("POST", f"media/{media_id}", payload=copy)
        return media_id


def load_state():
    if not STATE.exists():
        return {"version": 1, "alerts": {}, "province_days": {}, "province_periods": {}}
    loaded = json.loads(STATE.read_text(encoding="utf-8"))
    if loaded.get("version") != 1 or not isinstance(loaded.get("alerts"), dict):
        raise ValueError("Invalid weather ledger; aborting")
    loaded.setdefault("province_days", {})
    if not isinstance(loaded["province_days"], dict):
        raise ValueError("Invalid provincial weather ledger; aborting")
    loaded.setdefault("province_periods", {})
    if not isinstance(loaded["province_periods"], dict):
        raise ValueError("Invalid period weather ledger; aborting")
    return loaded

def write_state(state):
    tmp = STATE.with_suffix(".tmp")
    STATE.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_text(json.dumps(state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(STATE)


class AlertChanged(ValueError):
    pass


def cancelled_ids(raw):
    root = ET.fromstring(raw)
    if (root.tag != CAP_NS+"alert" or text(root, CAP_NS+"msgType") != "Cancel"
            or text(root, CAP_NS+"status") != "Actual" or text(root, CAP_NS+"scope") != "Public"):
        return set()
    return {ref.split(",")[1] for ref in text(root, CAP_NS+"references").split()
            if len(ref.split(",")) == 3}



NOWCAST_WEB = "https://www.bmkg.go.id/peringatan-dini/curah-hujan/nowcasting"
WEB_MONTHS = {name.casefold(): i for i, name in enumerate(MONTHS, 1)}
WEB_MONTHS.update({name: i for i, name in enumerate(
    ("jan","feb","mar","apr","may","jun","jul","aug","sep","oct","nov","dec"), 1)})
WEB_MONTHS.update({"mei":5,"agu":8,"okt":10,"des":12})
WEB_TIME = r"(\d{1,2})[.:](\d{2})\s*(WIB|WITA|WIT)\b"
WEB_DATE = r"(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})"

def web_url(url):
    if url == NOWCAST_WEB or re.fullmatch(re.escape(NOWCAST_WEB) + r"/\d{2,3}", url):
        return url
    raise ValueError("Unapproved BMKG website URL")

def fetch_web(url):
    global _last_request
    web_url(url)
    time.sleep(max(0, 1.1 - (time.monotonic() - _last_request)))
    _last_request = time.monotonic()
    request = urllib.request.Request(url, headers={
        "User-Agent": "DatalokaNowcastEditorial/0.1 (BMKG official nowcasting)",
        "Accept": "text/html", "Cache-Control": "no-cache"})
    with urllib.request.urlopen(request, timeout=15) as response:
        web_url(response.geturl())
        raw = response.read(2_000_001)
    if len(raw) > 2_000_000:
        raise ValueError("BMKG website response too large")
    return raw.decode("utf-8")

def web_parse(raw):
    from html.parser import HTMLParser
    class Reader(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.parts, self.rows, self.row = [], [], None
            self.ignore = 0
        def handle_starttag(self, tag, attrs):
            if tag in ("script", "style"):
                self.ignore += 1
            if self.ignore:
                return
            if tag == "tr":
                self.row = {"parts": [], "urls": []}
            if tag == "a" and self.row is not None:
                href = dict(attrs).get("href", "")
                url = urllib.parse.urljoin(NOWCAST_WEB + "/", href)
                if re.fullmatch(re.escape(NOWCAST_WEB) + r"/\d{2,3}", url):
                    self.row["urls"].append(url)
        def handle_endtag(self, tag):
            if tag in ("script", "style") and self.ignore:
                self.ignore -= 1
            if tag == "tr" and self.row is not None:
                self.rows.append(self.row)
                self.row = None
        def handle_data(self, data):
            if not self.ignore:
                self.parts.append(data)
                if self.row is not None:
                    self.row["parts"].append(data)
    reader = Reader()
    reader.feed(raw)
    return reader

def web_stamp(date_parts, time_parts):
    day, month, year = date_parts
    hour, minute, zone = time_parts
    offset = {"WIB":7,"WITA":8,"WIT":9}[zone.upper()]
    return dt.datetime(int(year), WEB_MONTHS[month.casefold()], int(day),
                       int(hour), int(minute), tzinfo=dt.timezone(dt.timedelta(hours=offset)))

def web_listing(raw):
    reader = web_parse(raw)
    result = {}
    for row in reader.rows:
        urls = set(row["urls"])
        if len(urls) != 1:
            continue
        line = " ".join(" ".join(row["parts"]).split())
        pattern = WEB_DATE + r"\s*[•·]?\s*" + WEB_TIME
        times = list(re.finditer(pattern, line, re.I))
        if len(times) != 2:
            continue
        try:
            start, end = [web_stamp(m.groups()[:3], m.groups()[3:]) for m in times]
        except (ValueError, KeyError):
            continue
        region = re.sub(r"^\d+\s+", "", line[:times[0].start()].strip())
        if not region or end <= start or end-start > dt.timedelta(hours=12):
            continue
        result[urls.pop()] = (region, start, end)
    if not result:
        raise ValueError("No verified rows in BMKG active nowcast table")
    return result

def parse_web_alert(raw, url, row, now):
    region, listed_start, listed_end = row
    page = " ".join(" ".join(web_parse(raw).parts).split())
    pattern = (r"Peringatan Dini Cuaca Wilayah\s+" + re.escape(region) +
        r"\s+tgl\.?\s*" + WEB_DATE + r"\s+pkl\.?\s*" + WEB_TIME +
        r"\s+berpotensi terjadi\s+(.+?)\s+pada\s+pkl\.?\s*" + WEB_TIME +
        r"\s+di\s+(.+?)\s+Kondisi ini diperkirakan masih dapat berlangsung hingga\s+pkl\.?\s*" + WEB_TIME)
    match = re.search(pattern, page, re.I)
    if not match:
        raise ValueError("BMKG detailed bulletin format or region mismatch")
    g = match.groups()
    issued = web_stamp(g[:3], g[3:6])
    start = web_stamp(g[:3], g[7:10])
    end = web_stamp(g[:3], g[11:14])
    if start < issued:
        start += dt.timedelta(days=1)
    if end <= start:
        end += dt.timedelta(days=1)
    if listed_start is not None and (start != listed_start or end != listed_end):
        raise ValueError("BMKG list and detail validity periods disagree")
    if not (start < end <= start + dt.timedelta(hours=12)
            and issued <= now + dt.timedelta(minutes=5) and start <= now < end):
        raise ValueError("BMKG website bulletin is not currently active")
    weather, places = g[6].strip(), g[10].strip()
    # Some BMKG regional bulletins use compact labels, e.g.
    # "Hujansedang-Lebat, Anginkencang". Normalize only explicit labels.
    weather = re.sub(r"\bhujan\s*sedang\s*(?:[-–—]|hingga)\s*lebat\b",
                     "hujan sedang hingga lebat", weather, flags=re.I)
    weather = re.sub(r"\bangin\s*kencang\b", "angin kencang", weather, flags=re.I)
    if not re.search(r"\bhujan\b", weather, re.I) or not re.search(r"(Kabupaten|Kota)\s+[^:]+:", places):
        raise ValueError("BMKG bulletin lacks explicit weather or affected areas")
    if len(places) > 16000:
        raise ValueError("BMKG bulletin area details too long")
    parts = re.split(r"\s+Dan dapat meluas ke wilayah\s*", places, maxsplit=1, flags=re.I)
    desc = "BMKG memperingatkan potensi " + weather + ". Wilayah yang berpotensi terdampak: " + parts[0].rstrip(" ,.") + "."
    if len(parts) == 2:
        desc += " Potensi perluasan wilayah: " + parts[1].rstrip(" ,.") + "."
    ident = "website:" + url + ":" + issued.isoformat()
    return {"key": hashlib.sha256(ident.encode()).hexdigest()[:16],
            "identifier": ident, "url": url, "source": "bmkg-website",
            "event": "Hujan Sedang hingga Lebat" if re.search(r"sedang hingga lebat", weather, re.I) else "Hujan",
            "headline": "Peringatan Dini Cuaca " + region, "description": desc,
            "region": region, "issued": issued.isoformat(), "effective": start.isoformat(),
            "expires": end.isoformat(), "severity": None, "urgency": None,
            "certainty": None, "sender": "BMKG"}

def collect_web_fallback(entries, state, now, failed):
    # Only the official active table and matching detail pages; CAP wins where
    # the same province/period is represented. Never fabricate CAP metadata.
    try:
        listing = web_listing(fetch_web(NOWCAST_WEB))
    except (ValueError, KeyError, OSError, RuntimeError) as exc:
        print(f"WARNING: BMKG website fallback unavailable: {exc}", file=sys.stderr)
        failed.append(NOWCAST_WEB)
        failed.extend(e["url"] for e in state.get("pending", {}).values()
                      if e.get("source") == "bmkg-website")
        return False
    state["website_checked_at"] = now.isoformat()
    state["website_active_count"] = sum(start <= now < end for _, start, end in listing.values())
    for url, row in listing.items():
        region, start, end = row
        if not start <= now < end:
            continue
        try:
            entry = parse_web_alert(fetch_web(url), url, row, dt.datetime.now(UTC))
            matching = [e for e in entries if canonical_province(e) == canonical_province(entry)
                        and active(e, now)]
            if matching and max(instant(e["issued"]) for e in matching) > instant(entry["issued"]):
                continue
            entries[:] = [e for e in entries if canonical_province(e) != canonical_province(entry)]
            entries.append(entry)
            print(f"BMKG website fallback: {region} until {entry['expires']}", flush=True)
        except (ValueError, KeyError, OSError, RuntimeError) as exc:
            failed.append(url)
            print(f"WARNING: website detail not validated {region}: {exc}", file=sys.stderr)
    return True


# Exact BMKG RSS prefixes and official regional detail links, observed in the
# publisher ledger and verified against BMKG's regional nowcasting pages.
REGIONAL_RSS_FALLBACK = {
    "CBB": ("Kepulauan Bangka Belitung", 19), "CBK": ("Bengkulu", 17),
    "CGT": ("Gorontalo", 75), "CJT": ("Jawa Timur", 35),
    "CKG": ("Kalimantan Tengah", 62), "CKR": ("Kepulauan Riau", 21),
    "CKT": ("Kalimantan Timur", 64), "CNT": ("Nusa Tenggara Timur", 53),
    "CST": ("Sulawesi Tenggara", 74),
}


def read_regional_rss_match(item, now, listing=None):
    from email.utils import parsedate_to_datetime

    cap = require_official_url(item["url"])
    basename = urllib.parse.urlsplit(cap).path.rsplit("/", 1)[1]
    target = REGIONAL_RSS_FALLBACK.get(basename[:3])
    if not target:
        raise ValueError("No verified BMKG regional route for CAP prefix")
    region, code = target
    url = NOWCAST_WEB + f"/{code}"
    stamp = parsedate_to_datetime(item["pub_date"])
    if stamp is None or stamp.tzinfo is None:
        raise ValueError("BMKG RSS publication time has no timezone")
    if listing is not None and url not in listing:
        raise AlertChanged("Website bulletin no longer active")
    row = listing[url] if listing is not None else (region, None, None)
    if canonical_province({"region": row[0]}) != canonical_province({"region": region}):
        raise ValueError("BMKG RSS and listed regions disagree")
    entry = parse_web_alert(fetch_web(url), url, (region, row[1], row[2]), now)
    if abs(instant(entry["issued"]) - stamp) > dt.timedelta(minutes=2):
        raise ValueError("BMKG RSS and regional publication times disagree")
    entry["rss_anchor"] = cap
    return entry


def collect_regional_recovery(entries, state, now, failed, missing_items):
    covered = {canonical_province(e) for e in entries if active(e, now)}
    for item in missing_items[:8]:
        basename = item["url"].rsplit("/", 1)[1]
        if basename[:3] not in REGIONAL_RSS_FALLBACK or not item.get("pub_date"):
            continue
        try:
            entry = read_regional_rss_match(item, now)
            region = canonical_province(entry)
            old = state.get("province_periods", {}).get(province_period_key(entry), {})
            if region in covered or any(
                instant(x["issued"]) >= instant(entry["issued"]) for x in old.get("entries", [])
            ):
                continue
            entries.append(entry)
            covered.add(region)
            failed[:] = [url for url in failed if url != entry["url"]]
            print(f"BMKG regional recovery: {entry['region']} until {entry['expires']}", flush=True)
        except (ValueError, KeyError, OSError, RuntimeError, TypeError) as exc:
            print(f"WARNING: BMKG regional recovery skipped {item['url']}: {exc}", file=sys.stderr)


def verify_current(entry):
    if entry.get("rss_anchor"):
        import urllib.error

        cap = entry["rss_anchor"]
        matching = next((item for item in parse_rss(fetch_rss()) if item["url"] == cap), None)
        if not matching:
            raise AlertChanged("Alert has left the active BMKG feed")
        # If CAP is readable again, let the next cycle prefer the primary source.
        try:
            fetch_xml(cap)
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
        else:
            raise AlertChanged("BMKG CAP is available again")
        try:
            listing = web_listing(fetch_web(NOWCAST_WEB))
        except (ValueError, KeyError, OSError, RuntimeError):
            listing = None
        try:
            current = read_regional_rss_match(matching, dt.datetime.now(UTC), listing)
        except (ValueError, KeyError, TypeError) as exc:
            raise AlertChanged(str(exc)) from exc
        if fingerprint(current) != fingerprint(entry):
            raise AlertChanged("BMKG regional bulletin changed")
        return
    if entry.get("source") == "bmkg-website":
        listing = web_listing(fetch_web(NOWCAST_WEB))
        if entry["url"] not in listing:
            raise AlertChanged("Website bulletin no longer active")
        raw = fetch_web(entry["url"])
        try:
            current = parse_web_alert(raw, entry["url"], listing[entry["url"]], dt.datetime.now(UTC))
        except ValueError as exc:
            raise AlertChanged(str(exc)) from exc
        if fingerprint(current) != fingerprint(entry):
            raise AlertChanged("BMKG website bulletin changed")
        return
    urls = {item["url"] for item in parse_rss(fetch_rss())}
    if entry["url"] not in urls:
        raise AlertChanged("Alert has left the active BMKG feed")
    raw = fetch_xml(entry["url"])
    try:
        current = parse_cap(raw, entry["url"])
    except ValueError as exc:
        raise AlertChanged(str(exc)) from exc
    if verification_fingerprint(current) != verification_fingerprint(entry) or not active(current, dt.datetime.now(UTC)):
        raise AlertChanged("BMKG revised or expired this alert")


def collect(entries, state, now, failed_urls=(), cancelled=()):
    pending = state.setdefault("pending", {})
    history = state.setdefault("skipped", {})
    newest = {}
    cancelled = set(cancelled)
    handoffs = set()
    for entry in entries:
        if entry["identifier"] not in cancelled and entry["key"] not in {
                hashlib.sha256(identifier.encode()).hexdigest()[:16] for identifier in cancelled}:
            original_key = entry["key"]
            entry = morning_handoff(entry, now)
            if entry["key"] != original_key:
                handoffs.add(original_key)
        key = entry["key"]
        if key not in newest or instant(entry["issued"]) >= instant(newest[key]["issued"]):
            newest[key] = entry
    cancelled_keys = {hashlib.sha256(identifier.encode()).hexdigest()[:16] for identifier in cancelled}
    for key, entry in list(pending.items()):
        if key in handoffs:
            history[key] = {"region": entry["region"], "expires": entry["expires"],
                            "reason": "morning handoff"}
            del pending[key]
            continue
        if key in cancelled_keys or entry["identifier"] in cancelled:
            history[key] = {"region": entry["region"], "expires": entry["expires"], "reason": "cancelled"}
            del pending[key]
            continue
        if key not in newest and (entry["url"] not in failed_urls or instant(entry["expires"]) <= now):
            history[key] = {"region": entry["region"], "expires": entry["expires"],
                            "reason": "expired" if instant(entry["expires"]) <= now else "withdrawn"}
            del pending[key]
    for key, entry in newest.items():
        old = state["alerts"].get(key, {})
        if now.astimezone(WIB).date() >= DAILY_WARNING_FROM and not entry.get("daily_wib"):
            pending.pop(key, None)
            continue
        period_record = state.get("province_periods", {}).get(province_period_key(entry), {})
        prior_entries = period_record.get("entries", [])
        latest_prior = max(prior_entries, key=lambda e: instant(e["issued"]), default=None)
        unchanged_period = (period_record.get("status") == "publish" and latest_prior
                            and fingerprint(latest_prior) == fingerprint(entry))
        if key in cancelled_keys or entry["identifier"] in cancelled:
            history[key] = {"region": entry["region"], "expires": entry["expires"], "reason": "cancelled"}
            pending.pop(key, None)
        elif not active(entry, now):
            history[key] = {"region": entry["region"], "expires": entry["expires"],
                            "reason": "expired" if instant(entry["expires"]) <= now else "inactive"}
            pending.pop(key, None)
        elif unchanged_period:
            pending.pop(key, None)
        elif (old.get("fingerprint") == fingerprint(entry)
              and (old.get("post_id") or old.get("editorial_version") in (2, 3, 4, 5))):
            # A format rollout must not republish already-covered CAP messages.
            pending.pop(key, None)
        elif (history.get(key, {}).get("fingerprint") == fingerprint(entry)
              and history[key].get("reason") != "editorial conflict"):
            pending.pop(key, None)
        else:
            pending[key] = entry
            # A conflict is retryable while the CAP is active. Keep its diagnostic
            # visible to monitoring until a verified successful WordPress save.
            if (history.get(key, {}).get("reason") != "editorial conflict"
                    or history[key].get("fingerprint") != fingerprint(entry)):
                history.pop(key, None)
    state["last_collection_attempt_at"] = now.isoformat()
    if newest or not failed_urls:
        state["last_collection_at"] = now.isoformat()
    state["runner_id"] = os.getenv("GITHUB_RUN_ID", "local")
    state["active_province_count"] = len({canonical_province(e) for e in newest.values() if active(e, now)})
    state["unread_urls"] = sorted(set(failed_urls))
    for group, record in state.get("province_periods", {}).items():
        prior = record.get("entries", [])
        if not prior or record.get("status") != "publish" or record.get("expiry_noted"):
            continue
        latest = max(prior, key=lambda e: instant(e["issued"]))
        expired = instant(latest["expires"]) <= now
        revoked = latest["identifier"] in cancelled or latest["key"] in cancelled_keys
        if (expired or revoked) and now - instant(latest["expires"]) < dt.timedelta(hours=24):
            state.setdefault("status_updates", {})[group] = "dicabut oleh BMKG" if revoked else "berakhir"
    if not failed_urls:
        state["last_checked_at"] = now.isoformat()


def draft_snapshot(payload, media_id=None):
    """Record the exact intended bot content before a potentially ambiguous write."""
    return {
        "digest": hash_value(payload["content"]),
        "title": html.unescape(payload["title"]).strip(),
        "yoast": payload["yoast_meta"],
        "media_id": media_id,
    }


def matching_draft_snapshot(wp, post, snapshots, slug, marker):
    raw = post.get("content", {}).get("raw", "")
    if (post.get("slug") != slug or post.get("status") not in ("draft", "publish")
            or f"<!-- {marker} -->" not in raw
            or not int(post.get("featured_media") or 0)):
        return None
    for snapshot in reversed(snapshots):
        if (hash_value(raw) != snapshot["digest"]
                or html.unescape(post.get("title", {}).get("raw", "")).strip() != snapshot["title"]
                or (snapshot.get("media_id") and
                    int(post["featured_media"]) != int(snapshot["media_id"]))):
            continue
        try:
            wp._verified_yoast(post, snapshot["yoast"])
        except RuntimeError:
            continue
        return snapshot
    return None


def save_new_weather_period(wp, payload, state, group_key, marker_key, entry, checkpoint):
    """Use a durable write-ahead intent and publish only a verified active draft."""
    marker = MARKER + marker_key
    intents = state.setdefault("draft_intents", {})
    snapshots = intents.get(group_key, [])
    found = wp.by_slug(payload["slug"])
    old = {}
    if found:
        # Never adopt a manual article or a draft whose recorded content/SEO changed.
        match = matching_draft_snapshot(wp, found, snapshots + [draft_snapshot(payload)], payload["slug"], marker)
        if not match:
            raise EditorialConflict(f"Post {found['id']} has no matching verified weather draft intent")
        old = wp._mapping(found, payload)
        old["bot_previous_titles"] = [match["title"]]
        if found.get("status") == "publish":
            if matching_draft_snapshot(wp, found, [draft_snapshot(payload)],
                                       payload["slug"], marker):
                return old
            return wp.save(payload, old, "publish", marker, event=entry)
    desired = draft_snapshot(payload, old.get("media_id"))
    # Keep the prior confirmed snapshot as well as the proposed write, so a failed
    # POST can be recovered whether WordPress committed it or not.
    intents[group_key] = ([match] if found else []) + [desired]
    checkpoint()
    mapping = wp.save(payload, old, "draft", marker, event=entry)
    confirmed = wp.by_id(mapping["post_id"])
    snapshot = draft_snapshot(payload, mapping["media_id"])
    if not matching_draft_snapshot(wp, confirmed, [snapshot], payload["slug"], marker):
        raise EditorialConflict("Saved weather draft differs from recorded intent")
    intents[group_key] = [snapshot]
    checkpoint()
    # A 500 or timeout may occur after WordPress actually commits publication.
    # Read back once; never issue a blind second POST.
    try:
        wp.call("POST", f"posts/{mapping['post_id']}", payload={"status": "publish"})
    except RuntimeError:
        confirmed = wp.by_id(mapping["post_id"])
        if (confirmed.get("status") != "publish" or not matching_draft_snapshot(
                wp, confirmed, [snapshot], payload["slug"], marker)):
            raise
    confirmed = wp.by_id(mapping["post_id"])
    if (confirmed.get("status") != "publish" or not matching_draft_snapshot(
            wp, confirmed, [snapshot], payload["slug"], marker)):
        raise RuntimeError("Weather publication not verified; draft intent retained")
    return wp._mapping(confirmed, payload)


def save_existing_weather_period(wp, payload, old, state, group_key, marker_key, entry, checkpoint):
    """Persist an update intent before POST; recover only an exact verified write."""
    marker = MARKER + marker_key
    intents = state.setdefault("draft_intents", {})
    found = wp.by_id(old["post_id"])
    snapshots = intents.get(group_key, [])
    desired = draft_snapshot(payload, old.get("media_id"))
    # A previous POST may have committed even if the runner or HTTP response failed.
    # A matching prior intent is proof, not merely the presence of a bot marker.
    match = matching_draft_snapshot(wp, found, snapshots + [desired],
                                   payload["slug"], marker)
    if match and found.get("status") == "publish":
        if match == desired:
            return wp._mapping(found, payload)
        old = {**old, **wp._mapping(found, payload),
               "bot_previous_titles": [match["title"]]}
    intents[group_key] = (snapshots + [desired])[-3:]
    checkpoint()
    try:
        return wp.save(payload, old, "publish", marker, event=entry)
    except RuntimeError:
        confirmed = wp.by_id(old["post_id"])
        if (confirmed.get("status") == "publish" and
                matching_draft_snapshot(wp, confirmed, [desired],
                                        found.get("slug"), marker)):
            return wp._mapping(confirmed, payload)
        raise


def process(entries, mode, now=None, wp=None, state=None):
    if mode not in ("fixture", "dry-run", "live"):
        raise ValueError("Unsupported mode")
    def clock():
        return now or dt.datetime.now(UTC)
    persistent = mode == "live" and state is None
    state = state if state is not None else load_state()
    if entries is not None:
        collect(entries, state, clock())
    pending = state.setdefault("pending", {})
    if state.get("publish_retry_at") and instant(state["publish_retry_at"]) > clock():
        print("WordPress cooldown active; queue retained")
        return 0
    province_periods = state.setdefault("province_periods", {})
    last_served = state.setdefault("last_served", {})
    today = clock().astimezone(WIB).date()
    if today >= DAILY_WARNING_FROM:
        for key, item in list(pending.items()):
            if item.get("daily_wib") != today.isoformat():
                pending.pop(key)
    candidates = [e for e in pending.values() if e["url"] not in state.get("unread_urls", [])
                  and (today < DAILY_WARNING_FROM or e.get("daily_wib") == today.isoformat())]
    grouped = {}
    for entry in candidates:
        grouped.setdefault(province_period_key(entry), []).append(entry)
    groups = list(grouped.items())
    served = {}
    updated = 0
    failures = []
    deadline = time.monotonic() + 480
    while groups and updated < MAX_ALERTS_PER_RUN and time.monotonic() < deadline:
        group_key, group_entries = min(
            groups,
            key=lambda item: (
                bool(province_periods.get(item[0], {}).get("post_id")),
                served.get(item[1][0]["region"], 0),
                min(instant(e["expires"]) for e in item[1]),
                last_served.get(item[1][0]["region"], ""),
                item[0],
            ),
        )
        groups.remove((group_key, group_entries))
        if clock().astimezone(WIB).date() != today:
            break
        region = group_entries[0]["region"]
        eligible = [e for e in group_entries if active(e, clock())]
        if not eligible:
            for item in group_entries:
                pending.pop(item["key"], None)
                state.setdefault("skipped", {})[item["key"]] = {
                    "region": region, "expires": item["expires"], "reason": "expired"
                }
            continue

        entry = max(eligible, key=lambda e: (instant(e["issued"]), e["key"]))
        served[region] = served.get(region, 0) + 1
        old = province_periods.get(group_key, {})
        marker_key = old.get("marker_key")
        if not old:
            # Recover only the same period; an earlier period needs a new post.
            for candidate in sorted(
                eligible, key=lambda e: (instant(e["issued"]), e["key"]), reverse=True
            ):
                prior = state["alerts"].get(candidate["key"], {})
                if prior.get("post_id") and prior.get("province_period_key") == group_key:
                    old = prior
                    marker_key = prior.get("marker_key") or candidate["key"]
                    break
        marker_key = marker_key or group_key
        if old.get("post_id"):
            prior_entries = old.get("entries") or eligible
            prior = max(prior_entries, key=lambda e: (instant(e["issued"]), e["key"]))
            prior_day, prior_period = period_details(prior)
            prior_date = f"{prior_day.day} {MONTHS[prior_day.month-1]} {prior_day.year}"
            prior_region = display_region(prior)
            old = dict(old, bot_previous_titles=[
                f"BMKG: Peringatan {prior['event']} di {prior['region']}",
                f"BMKG Terbitkan Peringatan Dini Cuaca untuk {prior['region']}",
                f"Peringatan Dini Cuaca {prior['region']} "
                f"{date_label(prior['issued'])} - BMKG",
                f"Peringatan Dini Cuaca {prior_region} {prior_date} {prior_period} - BMKG",
                f"BMKG: Peringatan Dini Cuaca {prior_region} {prior_date} {prior_period}",
                f"BMKG: Peringatan Dini Cuaca {prior_region} {prior_date} {prior_period}, "
                f"Waspada {prior['event']}",
                html.unescape(article(prior)["title"]),
            ])

        combined = {}
        for prior_entry in old.get("entries", []):
            if province_period_key(prior_entry) == group_key:
                combined[prior_entry["key"]] = prior_entry
        for current_entry in eligible:
            combined[current_entry["key"]] = current_entry
        article_entries = sorted(
            combined.values(), key=lambda e: (instant(e["issued"]), e["key"])
        )
        payload = article(article_entries, marker_key, current=entry if entry.get("daily_wib") else None)
        print(
            f"{mode}: {payload['title']} | {len(article_entries)} alert(s) | "
            f"{entry['url']}",
            flush=True,
        )
        if mode != "live":
            updated += 1
            continue

        article_entry = dict(entry, province_period_key=group_key)
        try:
            wp.current_alert = entry
            if isinstance(wp, WeatherWordPress):
                def checkpoint():
                    if persistent:
                        write_state(state)
                        if os.environ.get("GITHUB_ACTIONS") == "true":
                            import subprocess
                            if subprocess.run(["bash", "scripts/save-cuaca-state.sh"],
                                              cwd=ROOT).returncode:
                                raise RuntimeError("Cannot persist draft intent; no WordPress write attempted")
                            persisted = load_state()
                            # Preserve live dictionary references while importing all
                            # remote records acknowledged by the state saver.
                            for name, value in persisted.items():
                                if isinstance(value, dict) and isinstance(state.get(name), dict):
                                    state[name].clear()
                                    state[name].update(value)
                                else:
                                    state[name] = value
                if old.get("post_id"):
                    mapping = save_existing_weather_period(
                        wp, payload, old, state, group_key, marker_key, article_entry, checkpoint)
                else:
                    mapping = save_new_weather_period(
                        wp, payload, state, group_key, marker_key, article_entry, checkpoint)
            else:
                mapping = wp.save(
                    payload, old, "publish", f"{MARKER}{marker_key}", event=article_entry
                )
            state.get("draft_intents", {}).pop(group_key, None)
            period_day, period = period_details(entry)
            province_periods[group_key] = {
                **mapping,
                "marker_key": marker_key,
                "region": region,
                "day": period_day.isoformat(),
                "period": period,
                "latest_key": entry["key"],
                "entries": article_entries,
                "editorial_version": EDITORIAL_VERSION,
            }
            for item in group_entries:
                pending.pop(item["key"], None)
                if item not in eligible:
                    state.setdefault("skipped", {})[item["key"]] = {
                        "region": item["region"], "expires": item["expires"],
                        "reason": "expired",
                    }
                    continue
                record = state["alerts"].get(item["key"], {})
                record.update({
                    "fingerprint": fingerprint(item),
                    "editorial_version": EDITORIAL_VERSION,
                    "province_period_key": group_key,
                    "expires": item["expires"],
                })
                record.update(mapping)
                record["marker_key"] = marker_key
                state["alerts"][item["key"]] = record
                state.setdefault("skipped", {}).pop(item["key"], None)
            state["publish_failures"] = 0
            state.pop("publish_retry_at", None)
            metrics = state.setdefault("publication_totals", {"created": 0, "updated": 0})
            metrics["updated" if old.get("post_id") else "created"] += 1
            state["last_publication_at"] = clock().isoformat()
            state["last_publication_post_id"] = mapping["post_id"]
            print(f"VERIFIED PUBLISHED post_id={mapping['post_id']} status={mapping['status']} "
                  f"url={mapping.get('link')} media_id={mapping.get('media_id')}", flush=True)
            last_served[region] = clock().isoformat()
            if persistent:
                write_state(state)
            updated += 1
        except AlertChanged as exc:
            print(f"SKIP {region}: {exc}", file=sys.stderr)
            pending.pop(entry["key"], None)
            state.setdefault("skipped", {})[entry["key"]] = {
                "region": region, "expires": entry["expires"], "reason": str(exc)
            }
        except EditorialConflict as exc:
            # Never replace an editor's changes to a period's canonical post.
            # Retry active messages on the next cycle, not within this cycle.
            for item in group_entries:
                key = item["key"]
                history = state.setdefault("skipped", {})
                if not active(item, clock()):
                    pending.pop(key, None)
                    history[key] = {"region": region, "expires": item["expires"],
                                    "reason": "expired"}
                    continue
                previous = history.get(key, {})
                attempts = (previous.get("attempts", 0)
                            if previous.get("fingerprint") == fingerprint(item) else 0)
                history[key] = {
                    "region": region, "expires": item["expires"],
                    "reason": "editorial conflict", "fingerprint": fingerprint(item),
                    "detail": str(exc), "attempts": attempts + 1,
                    "last_attempt_at": clock().isoformat(),
                }
                pending[key] = item
            print(f"RETRY NEXT CYCLE: editorial revision protected: {exc}", file=sys.stderr)
        except (RuntimeError, OSError, ValueError, KeyError) as exc:
            print(f"ERROR: failed to publish weather alert {entry['key']}: {exc}",
                  file=sys.stderr)
            failures.append(entry["key"])
            attempts = state.get("publish_failures", 0) + 1
            state["publish_failures"] = attempts
            delay = max(min(60 * 2 ** min(attempts - 1, 6), 3600), getattr(wp, "retry_after", 0))
            state["publish_retry_at"] = (clock() + dt.timedelta(seconds=delay)).isoformat()
            # Avoid flooding WordPress after the first failed write.
            break
    if persistent:
        write_state(state)
    state["last_publish_cycle_at"] = clock().isoformat()
    state["last_publish_cycle"] = {"processed": updated, "pending": len(pending), "failures": failures}
    if persistent:
        write_state(state)
    print(f"Queue: {len(pending)} pending, {updated} province-period article(s) processed")
    if failures:
        raise RuntimeError(f"Failed live weather alerts: {','.join(failures)}")
    return updated

def process_status_updates(wp, state, checkpoint, now=None, maximum=2):
    """Annotate recent expired/revoked bot posts once; preserve editorial edits."""
    now = now or dt.datetime.now(UTC)
    if state.get("pending") or (state.get("publish_retry_at") and instant(state["publish_retry_at"]) > now):
        return 0
    count = 0
    for group, reason in list(state.get("status_updates", {}).items())[:maximum]:
        old = state["province_periods"].get(group, {})
        if (now.astimezone(WIB).date() >= DAILY_WARNING_FROM
                and not any(e.get("daily_wib") for e in old.get("entries", []))):
            state["status_updates"].pop(group, None)
            continue
        if not old.get("post_id") or old.get("expiry_noted"):
            state["status_updates"].pop(group, None)
            continue
        entries = old["entries"]
        entry = max(entries, key=lambda e: instant(e["issued"]))
        if reason == "berakhir" and instant(entry["expires"]) > now:
            state["status_updates"].pop(group, None)
            continue
        marker = old.get("marker_key", group)
        payload = article(entries, marker)
        # Use the actual previous body only when its ownership digest matches.
        post = wp.by_id(old["post_id"])
        raw = post.get("content", {}).get("raw", "")
        if hash_value(raw) != old.get("last_wp_digest"):
            state.setdefault("status_conflicts", {})[group] = "manual body edit"
            state["status_updates"].pop(group, None)
            continue
        payload["content"] = (f'<p><strong>Status peringatan: masa berlaku telah {reason}.</strong> '
                              f'Diperbarui {dated_time_label(now.astimezone(WIB).isoformat())}.</p>' + raw)
        if html.unescape(post["title"]["raw"]) != html.unescape(payload["title"]):
            state.setdefault("status_conflicts", {})[group] = "manual title edit"
            state["status_updates"].pop(group, None)
            continue
        payload["title"] = post["title"]["raw"]
        payload["slug"] = post["slug"]
        # Never change SEO for an expiry annotation.
        payload["yoast_meta"] = {k: post["meta"][k] for k in payload["yoast_meta"]}
        wp.current_alert = None
        try:
            mapping = save_existing_weather_period(wp, payload, old, state, group, marker, entry, checkpoint)
        except EditorialConflict as exc:
            state.setdefault("status_conflicts", {})[group] = str(exc)
            state["status_updates"].pop(group, None)
            continue
        state["province_periods"][group].update(mapping, expiry_noted=reason)
        state["draft_intents"].pop(group, None)
        state["status_updates"].pop(group, None)
        state["last_publication_at"] = now.isoformat()
        count += 1
        checkpoint()
    return count


def cleanup_existing_featured(wp, state=None):
    """Gradually remove Featured from old, unmodified, bot-owned weather posts.

    One post per run limits WordPress traffic. Human edits are never overwritten.
    """
    loaded = state if state is not None else load_state()
    for key, record in loaded["alerts"].items():
        if record.get("featured_tag_removed") or not record.get("post_id"):
            continue
        marker = f"<!-- {MARKER}{record.get('marker_key') or key} -->"
        try:
            wp.remove_featured_tag(record["post_id"], marker,
                                   record.get("last_wp_digest"))
        except EditorialConflict as exc:
            print(f"SKIP weather post {record['post_id']}: {exc}", file=sys.stderr)
            continue
        except (RuntimeError, OSError, ValueError, KeyError) as exc:
            print(f"WARNING: weather Featured cleanup delayed: {exc}", file=sys.stderr)
            break
        record["featured_tag_removed"] = True
        if state is None:
            STATE.write_text(json.dumps(loaded, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8")
        return 1
    return 0


def repair_today_website_covers(wp, state=None, now=None, maximum=2):
    """One-time, bounded repair of today's website-fallback covers.

    Keep the current article template, content, SEO, tags and permalinks.
    Never overwrite an editor's cover or touch historical CAP articles.
    """
    from dataloka_cuaca_image import select_photo_name
    now = now or dt.datetime.now(UTC)
    if now.astimezone(WIB).date() != dt.date(2026, 12, 2):
        return 0
    persistent = state is None
    state = load_state() if persistent else state
    if state.get("pending"):
        return 0  # Active warnings take priority over image maintenance.
    repaired = 0
    for group_key, record in state.get("province_periods", {}).items():
        if repaired >= maximum:
            break
        if record.get("day") != "2026-12-02" or record.get("cover_style") in ("photo-v2", "editorial-protected"):
            continue
        entries = record.get("entries") or []
        if not entries or not record.get("post_id") or not record.get("media_id"):
            continue
        entry = max(entries, key=lambda e: instant(e["issued"]))
        if entry.get("source") != "bmkg-website" or not select_photo_name(entry):
            continue
        post_id = record["post_id"]
        post = wp.by_id(post_id)
        raw = post.get("content", {}).get("raw", "")
        marker = MARKER + record.get("marker_key", "")
        if (post.get("status") != "publish" or not record.get("marker_key")
                or marker not in raw or hash_value(raw) != record.get("last_wp_digest")
                or int(post.get("featured_media") or 0) != int(record["media_id"])):
            print(f"SKIP cover repair: editorial protection on post {post_id}", flush=True)
            record["cover_style"] = "editorial-protected"
            continue
        new_id = wp.cover_image(dict(entry, province_period_key=group_key))
        if new_id != int(record["media_id"]):
            # Verify again after media lookup/upload to prevent a concurrent editor change.
            current = wp.by_id(post_id)
            if (current.get("modified_gmt") != post.get("modified_gmt")
                    or current.get("content") != post.get("content")
                    or current.get("featured_media") != post.get("featured_media")):
                print(f"SKIP cover repair: concurrent edit on post {post_id}", flush=True)
                continue
            wp.call("POST", f"posts/{post_id}", payload={"featured_media": new_id})
            confirmed = wp.by_id(post_id)
            if (int(confirmed.get("featured_media") or 0) != int(new_id)
                    or confirmed.get("status") != "publish"
                    or hash_value(confirmed.get("content", {}).get("raw", "")) != record["last_wp_digest"]):
                raise RuntimeError(f"Cover repair verification failed for post {post_id}")
        record["media_id"] = new_id
        record["cover_style"] = "photo-v2"
        for alert in state.get("alerts", {}).values():
            if alert.get("post_id") == post_id:
                alert["media_id"] = new_id
        if persistent:
            write_state(state)
        repaired += 1
        print(f"VERIFIED cover repair: post {post_id}, media {new_id}", flush=True)
    if persistent:
        write_state(state)
    return repaired


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--mode", choices=("fixture", "dry-run", "collect", "publish-queue", "live"),
                   default="fixture")
    args = p.parse_args()
    if args.mode == "fixture":
        # Offline parsing test; samples are published as code examples by BMKG.
        sample = ROOT / "tests" / "fixtures" / "nowcast-sample.xml"
        doc = parse_cap(sample.read_bytes(),
                        "https://www.bmkg.go.id/alerts/nowcast/id/CJB20251013001_alert.xml")
        jpg = __import__("dataloka_cuaca_image").render(doc)
        print(f"BMKG fixture parsed and 1200x675 cover generated ({len(jpg)} bytes)")
        return
    if args.mode in ("live", "publish-queue") and os.environ.get("BMKG_NOWCAST_AUTHORIZED") != "true":
        raise RuntimeError("BMKG written authorization not confirmed for live WordPress publication")
    if args.mode != "publish-queue":
        try:
            raw_rss = fetch_rss()
            items = {item["url"]: item for item in parse_rss(raw_rss)}
        except (OSError, RuntimeError, ValueError, ET.ParseError) as exc:
            print(f"WARNING: RSS unavailable; checking official website: {exc}", file=sys.stderr)
            items = {}
        urls = list(items)
        entries, failed, cancelled, missing = [], [], set(), []
        for url in urls:
            try:
                raw = fetch_xml(url)
                root = ET.fromstring(raw)
                cancelled.update(cancelled_ids(raw))
                if text(root, CAP_NS+"msgType") in ("Cancel", "Ack", "Error"):
                    continue
                entries.append(parse_cap(raw, url))
            except (ValueError, ET.ParseError, OSError, RuntimeError) as exc:
                failed.append(url)
                if isinstance(exc, urllib.error.HTTPError) and exc.code == 404:
                    missing.append(items[url])
                print(f"WARNING: could not validate {url}: {exc}", file=sys.stderr)
        state = load_state()
        now = dt.datetime.now(UTC)
        # A fresh CAP feed can still omit a province whose warning is already
        # active in BMKG's public nowcast. Reconcile every cycle; the fallback
        # verifies list/detail agreement and keeps CAP as the preferred source.
        if not collect_web_fallback(entries, state, now, failed):
            collect_regional_recovery(entries, state, now, failed, missing)
        state["source_errors"] = list(failed)
        web_regions = {canonical_province(e) for e in entries if e.get("source") == "bmkg-website" and active(e, now)}
        failed = [url for url in failed if canonical_province({"region":
                  items.get(url, {}).get("title", "").rsplit(" di ", 1)[-1]}) not in web_regions]
        collect(entries, state, dt.datetime.now(UTC), failed, cancelled)
        print(f"BMKG: {len(urls)} URLs, {len(entries)} parsed, {len(failed)} unread, "
              f"{len(state['pending'])} queued")
        if args.mode == "dry-run":
            process(None, "dry-run", state=state)
            return
        write_state(state)
        if failed and not entries:
            raise RuntimeError("No readable CAP details this cycle")
        if args.mode == "collect":
            return
    wp = WeatherWordPress(os.getenv("WP_USERNAME"), os.getenv("WP_APP_PASSWORD"))
    count = process(None, "live", wp=wp)
    # Historical maintenance is deliberately excluded from the real-time path.
    state = load_state()
    def checkpoint_status():
        write_state(state)
        if os.environ.get("GITHUB_ACTIONS") == "true":
            import subprocess
            subprocess.run(["bash", "scripts/save-cuaca-state.sh"], cwd=ROOT, check=True)
    process_status_updates(wp, state, checkpoint_status)
    write_state(state)
    print(f"{count} weather alerts processed in {args.mode} mode")


if __name__ == "__main__":
    main()
