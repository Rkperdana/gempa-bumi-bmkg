#!/usr/bin/env python3
"""Read the provincial ledger and refresh only Dataloka's national WordPress page."""
import argparse
import datetime as dt
import hashlib
import html
import io
import json
import os
import re
import urllib.parse
import urllib.request

from dataloka_wp_cuaca import (NOWCAST_WEB, ROOT, STATE, UTC, WIB, WeatherWordPress,
    canonical_province, cap_details, display_region, fetch_web, instant,
    period_details, require_official_url, time_label, web_listing, web_url)

SLUG = "peringatan-dini-cuaca"
TITLE = "Peringatan Dini Cuaca BMKG Hari Ini di Indonesia"
PERIODS = ("Pagi", "Siang", "Sore", "Malam")
COVERS = {"petir": "cuaca-06-petir-perbukitan.jpg", "hujan": "cuaca-01-hujan-perkotaan.jpg",
          "netral": "cuaca-04-awan-cumulonimbus.jpg"}
LABELS = {"petir": "hujan dan petir", "hujan": "hujan", "netral": "awan"}
MARK = re.compile(r"\A<!-- dataloka-national-nowcast-v1:([0-9]+):([0-9a-f]{64}) -->\n")
URL = "https://dataloka.id/wp-json/wp/v2/"
MAX_AGE = dt.timedelta(minutes=25)


def digest(body):
    return hashlib.sha256(body.strip().encode("utf-8")).hexdigest()


def content_for(body, media):
    return f"<!-- dataloka-national-nowcast-v1:{media}:{digest(body)} -->\n{body}"


def owned(page):
    raw = page.get("content", {}).get("raw", "")
    marker = MARK.match(raw)
    return bool(marker and int(marker.group(1)) == page.get("featured_media")
                and marker.group(2) == digest(raw[marker.end():])
                and page.get("title", {}).get("raw") == TITLE and page.get("slug") == SLUG
                and page.get("status") in {"draft", "publish"})


def safe_article(link):
    p = urllib.parse.urlsplit(str(link or ""))
    return link if p.scheme == "https" and p.netloc == "dataloka.id" and re.fullmatch(
        r"/berita/\d+/(?:peringatan-dini-cuaca|bmkg-peringatan-dini-cuaca)-[a-z0-9-]+/?", p.path) else None


def safe_source(url):
    return web_url(url) if "/peringatan-dini/curah-hujan/nowcasting/" in url else require_official_url(url)


def region_key(region):
    k = canonical_province({"region": region})
    return "jabodetabek" if k in ("jakarta", "jabodetabek") else k


def eligible(state, listing, now):
    """Never infer current alerts from historical WordPress posts alone."""
    try:
        checked = instant(state["last_collection_attempt_at"])
        fresh = dt.timedelta(0) <= now-checked <= MAX_AGE
    except (ValueError, TypeError, KeyError):
        fresh = False
    if listing is None or not fresh:
        return None, 0
    best = {}
    def take(entry, link):
        try:
            reg = region_key(display_region(entry))
            key = (reg, instant(entry["effective"]), instant(entry["expires"]))
            issued = instant(entry["issued"])
            if issued > now or not key[1] <= now < key[2]:
                return
            safe_source(entry["url"])
            if state.get("skipped", {}).get(entry["key"], {}).get("reason") in {"cancelled", "withdrawn"}:
                return
            old = best.get(key)
            if not old or (issued, bool(link)) > (instant(old[0]["issued"]), bool(old[1])):
                best[key] = (entry, link)
        except (ValueError, TypeError, KeyError):
            return
    for entry in state.get("pending", {}).values():
        if entry.get("url") not in state.get("unread_urls", []):
            take(entry, None)
    for group in state.get("province_periods", {}).values():
        if group.get("status") != "publish":
            continue
        for entry in group.get("entries", ()):
            take(entry, safe_article(group.get("link")))
    rows, missing = [], 0
    for url,(region, start, end) in listing.items():
        if not start <= now < end:
            continue
        key = (region_key(region), start, end)
        matched = best.get(key)
        if not matched:
            missing += 1
            rows.append(dict(region=region, start=start, end=end, official=safe_source(url)))
            continue
        entry, link = matched
        clean = {k:v for k,v in entry.items() if k != "edition_at"}
        day, period = period_details(clean)
        rows.append(dict(region=region, start=start, end=end, official=safe_source(url),
                         entry=entry, link=link, period=period, day=day))
    return rows, missing


def condition(rows):
    conditions = [((r.get("entry") or {}).get("event", "")+" "+(r.get("entry") or {}).get("description", "")).casefold()
                  for r in (rows or ())]
    if any(re.search(r"\b(?:petir|kilat)\b", x) for x in conditions):
        return "petir"
    return "hujan" if any("hujan" in x for x in conditions) else "netral"


def stamp(x):
    return f"{x:%d-%m-%Y} {time_label(x.isoformat())}"


def paragraph(v):
    return html.escape(" ".join(str(v).split()))


def details(entry):
    desc = " ".join(entry.get("description", "").split())
    m = re.search(r"W(i|I)layah yang berpotensi terdampak:\s*(.*?)(?:\.\s*Potensi perluasan wilayah:\s*(.*)|$)", desc)
    if m:
        first, second = m.group(2).rstrip("."), (m.group(3) or "").rstrip(".")
        return (f"<p><strong>Wilayah dalam peringatan:</strong> {paragraph(first)}.</p>"
                + (f"<p><strong>Potensi perluasan:</strong> {paragraph(second)}.</p>" if second else ""))
    _, areas, _, _ = cap_details(entry)
    return ("<p><strong>Wilayah dalam buletin:</strong> "+paragraph(", ".join(areas))+".</p>"
            if areas else "<p>Rincian wilayah tersedia pada tautan resmi BMKG.</p>")


def row_html(row):
    region, start, end = (row[k] for k in ("region","start","end"))
    entry = row.get("entry")
    heading = html.escape(region)
    if entry:
        heading += " · " + paragraph(entry["event"])
    return (
        f'<details data-until="{end.isoformat()}" style="margin:0 0 10px;padding:13px 15px;border:1px solid #dce5ef;border-radius:10px;background:#fff;">'
        f'<summary style="cursor:pointer;color:#132856"><strong>{heading}</strong><br>'
        f'<small>Berlaku {stamp(start)} sampai {stamp(end)}</small></summary>'
        + (details(entry) if entry else '<p>Rincian belum tercocokkan dengan buletin. Buka sumber resmi untuk melihat detailnya.</p>')
        + '<p>'
        + (f'<a href="{html.escape(row["link"], quote=True)}">Artikel Dataloka</a> · ' if row.get("link") else "")
        + f'<a href="{html.escape(row["official"], quote=True)}">Sumber resmi BMKG</a></p></details>')


CLIENT = """<script>(function(){
const root=document.getElementById("dataloka-nowcast-national");
if(!root)return;
const panel=root.querySelector("[data-filter]");
const input=root.querySelector("input");
const cards=Array.from(root.querySelectorAll("details[data-until]"));
const status=root.querySelector("[data-summary]");
const list=root.querySelector("[data-list]");
const checked=Date.parse(root.dataset.checked);
function refresh(){
 const now=Date.now(), stale=now-checked>1500000;
 if(stale){ if(list)list.hidden=true; if(panel)panel.hidden=true;
  if(status)status.textContent="Data belum bisa diperbarui. Cek peringatan terkini melalui BMKG."; return; }
 const term=input?input.value.trim().toLocaleLowerCase("id"):"";
 let active=0,visible=0;
 cards.forEach(function(card){
  const valid=Date.parse(card.dataset.until)>now;
  if(valid)active++;
  card.hidden=!valid||!card.textContent.toLocaleLowerCase("id").includes(term);
  if(!card.hidden)visible++;
 });
 if(status&&cards.length)status.textContent=active ?
  active+" wilayah dengan peringatan aktif"+(term?" · "+visible+" cocok":"") :
  "Tidak ada peringatan dari cuplikan ini yang masih berlaku. Cek BMKG untuk pembaruan.";
}
if(panel&&cards.length&&input){panel.hidden=false;input.addEventListener("input",refresh);}
refresh();setInterval(refresh,30000);
})();</script>"""


def render(rows, missing, checked):
    checked_wib = checked.astimezone(WIB)
    body = [f'<div id="dataloka-nowcast-national" data-checked="{checked.isoformat()}" style="max-width:850px;margin:0 auto;color:#132856;">',
            '<div style="padding:18px;background:#edf5fc;border:1px solid #dce5ef;border-radius:14px;">',
            '<p style="margin:0 0 8px;"><strong>Dataloka.id</strong> · Peringatan jangka pendek BMKG, bukan prakiraan harian. Masa berlaku mengikuti waktu setempat.</p>',
            f'<p style="margin:0 0 6px;">Pemeriksaan terakhir: <strong>{stamp(checked_wib)}</strong>.</p>']
    if rows is None:
        body.append('<p><strong>Data belum bisa diperbarui.</strong> Jangan anggap semua wilayah aman.</p>')
    elif rows:
        body.append(f'<p data-summary="1"><strong>{len(rows)} wilayah</strong> tercantum aktif saat pemeriksaan.</p>')
        if missing:
            body.append(f'<p>{missing} wilayah belum memiliki rincian yang tercocokkan; lihat tautan BMKG pada barisnya.</p>')
    else:
        body.append('<p>Tidak ada peringatan aktif pada tabel BMKG saat pemeriksaan. Kondisi dapat berubah.</p>')
    body.extend([f'<p><a href="{NOWCAST_WEB}">Buka peringatan terkini di BMKG</a></p></div>'])
    if rows:
        body.append('<div data-list="1"><p><strong>Edisi:</strong> '+ ' · '.join(
            f'<a href="#nowcast-{p.lower()}">{p}</a>' for p in PERIODS) + '</p>')
        body.append('<div data-filter="1" hidden><label for="nowcast-search">Cari provinsi, kabupaten, kota, atau kecamatan</label><br>'
                    '<input type="search" id="nowcast-search" style="width:100%;padding:9px;" placeholder="Contoh: Bogor"></div>')
        for period in (*PERIODS, "Rincian belum tercocokkan"):
            key = period.lower().replace(" ", "-")
            group = sorted((r for r in rows if r.get("period","Rincian belum tercocokkan")==period),
                           key=lambda r:r["region"].casefold())
            body.append(f'<h2 id="nowcast-{key}">{period}</h2>')
            body.extend([row_html(r) for r in group] or ["<p>Tidak ada peringatan aktif edisi ini saat pemeriksaan.</p>"])
        body.append("</div>")
    body.append('<p><small>Sumber data: Badan Meteorologi, Klimatologi, dan Geofisika (BMKG). Gambar utama merupakan ilustrasi editorial, bukan dokumentasi kejadian.</small></p></div>')
    if rows:
        body.append(CLIENT)
    return "\n".join(body)


def cover(wp, kind):
    from PIL import Image
    slug = "dataloka-nowcast-nasional-" + kind
    media = wp.request("GET","media",{"slug":slug,"per_page":2})
    if len(media)>1:
        raise ValueError("National cover slug is not unique")
    if media:
        return int(media[0]["id"])
    data = (ROOT/"assets"/COVERS[kind]).read_bytes()
    with Image.open(io.BytesIO(data)) as image:
        if image.format!="JPEG" or image.width < 1200 or abs(image.width/image.height-16/9)>.005 or len(data)>600000:
            raise ValueError("National cover does not meet image checks")
        image.verify()
    label = "Ilustrasi "+LABELS[kind]+" untuk peringatan dini cuaca nasional"
    req = urllib.request.Request(URL+"media", data=data, method="POST", headers={
        "Authorization":wp.authorization,"Content-Type":"image/jpeg",
        "Content-Disposition":'attachment; filename="'+slug+'.jpg"',
        "Accept":"application/json","User-Agent":"Dataloka-BMKG-Nasional/1.0"})
    with urllib.request.urlopen(req,timeout=30) as response:
        media_id = int(json.load(response)["id"])
    wp.request("POST", f"media/{media_id}", payload={"slug":slug,"title":label,
               "alt_text":label,"caption":"Ilustrasi editorial, bukan foto kejadian aktual."})
    return media_id


def page_by_slug(wp):
    pages=wp.request("GET","pages",{"slug":SLUG,"context":"edit","status":"any","per_page":2})
    if not isinstance(pages,list) or len(pages)>1 or any(p.get("slug")!=SLUG for p in pages):
        raise ValueError("National page lookup did not return a unique expected slug")
    return pages[0] if pages else None


def verify(wp, page_id, expected, status):
    page=wp.request("GET",f"pages/{page_id}",{"context":"edit"})
    if not owned(page) or page["status"]!=status or digest(expected)!=digest(page["content"]["raw"]):
        raise ValueError("WordPress did not confirm national page content, image or status")
    return page


def refresh(wp, state, listing, now, *, allow_create=False):
    rows, missing=eligible(state,listing,now)
    old=page_by_slug(wp)
    if old and not owned(old):
        raise ValueError("National page is editorially protected; no writes")
    if not old and (not allow_create or not rows):
        raise ValueError("National page not created without initial authorization and a verified active listing")
    kind=condition(rows)
    # Keep the previous authored cover when the upstream is unavailable. The
    # page is explicit about freshness; an outage is not a weather condition.
    media=old["featured_media"] if old and rows is None else cover(wp,kind)
    content=content_for(render(rows,missing,now),media)
    data={"slug":SLUG,"title":TITLE,"content":content,"featured_media":media,
          "excerpt":"Cek wilayah dengan peringatan dini cuaca aktif dari BMKG, masa berlaku, dan rincian tiap provinsi."}
    if old:
        page_id=int(old["id"])
        current=wp.request("GET",f"pages/{page_id}",{"context":"edit"})
        if any(old.get(k)!=current.get(k) for k in ("modified_gmt","content","title","featured_media","status")) or not owned(current):
            raise ValueError("National page changed during refresh; no writes")
        wp.request("POST",f"pages/{page_id}",payload=data)
        page=verify(wp,page_id,content,old["status"])
    else:
        created=wp.request("POST","pages",payload={**data,"status":"draft"})
        page_id=int(created["id"])
        page=verify(wp,page_id,content,"draft")
    if page["status"]=="draft":
        if not allow_create or not rows:
            raise ValueError("Draft not published without launch opt-in and verified active listing")
        wp.request("POST",f"pages/{page_id}",payload={"status":"publish"})
        page=verify(wp,page_id,content,"publish")
    print(json.dumps({"wp_status":page["status"],"id":page_id,"link":page.get("link"),
                      "active_snapshot": None if rows is None else len(rows),"unmatched":missing,
                      "cover_condition":kind,"featured_media":media,
                      "search_verified": bool(rows and "function refresh()" in page["content"].get("rendered",""))},
                     ensure_ascii=False),flush=True)


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--launch",action="store_true")
    args=p.parse_args()
    state=json.loads(STATE.read_text(encoding="utf-8"))
    try:
        listing=web_listing(fetch_web(NOWCAST_WEB))
    except (ValueError,KeyError,OSError,RuntimeError) as exc:
        print("BMKG national list not verified:",type(exc).__name__,flush=True)
        listing=None
    now=dt.datetime.now(UTC)
    if os.getenv("BMKG_NOWCAST_AUTHORIZED")!="true":
        raise ValueError("BMKG reuse authorization missing")
    refresh(WeatherWordPress(os.getenv("WP_USERNAME"),os.getenv("WP_APP_PASSWORD")),
            state,listing,now,allow_create=args.launch)


if __name__=="__main__":
    main()
