#!/usr/bin/env python3
"""One Dataloka Berita post for the current national nowcast edition (WIB)."""
import datetime as dt
import html
import json
import os
import re

from dataloka_cuaca_nasional import (CLIENT, NOWCAST_WEB, STATE, UTC, WIB,
    WeatherWordPress, condition, cover, details, digest, eligible, fetch_web,
    stamp, web_listing)
from dataloka_wp_cuaca import DAILY_WARNING_FROM, MONTHS

MARK = re.compile(r"\A<!-- dataloka-national-edition-v1:([0-9]+):([0-9a-f]{64}) -->\n")
CUTS = ((18, "Malam"), (15,"Sore"), (12,"Siang"), (6,"Pagi"), (0,"Malam"))


def edition(now):
    local=now.astimezone(WIB)
    if local.date() >= DAILY_WARNING_FROM:
        day=local.date()
        return (f"peringatan-dini-cuaca-bmkg-nasional-{day.isoformat()}",
                f"Peringatan Dini Cuaca BMKG Nasional {day.day} {MONTHS[day.month-1]} {day.year}", "")
    day=local.date() if local.hour>=6 else local.date()-dt.timedelta(days=1)
    period=next(name for hour,name in CUTS if local.hour>=hour)
    slug=f"peringatan-dini-cuaca-bmkg-nasional-{day.isoformat()}-{period.lower()}"
    title=f"Peringatan Dini Cuaca BMKG Nasional {day.day} {MONTHS[day.month-1]} {day.year} {period}"
    return slug,title,period


def same_edition(now,slug):
    if edition(now)[0] != slug:
        raise ValueError("Edition rolled across the WIB boundary; wait for the next run")


START = "<!-- dataloka-weather-protected:start -->"
END = "<!-- dataloka-weather-protected:end -->"


def entry_card(row):
    entry=row.get("entry")
    region=html.escape(row["region"])
    start,end=row["start"],row["end"]
    label=html.escape(entry["event"]) if entry else "Buka rincian resmi BMKG"
    local_edition=f' · Buletin {html.escape(row["period"])}' if row.get("period") else ""
    expires=html.escape(stamp(end))
    official=html.escape(row["official"],quote=True)
    detail=(details(entry) if entry else
        "<p>Rincian wilayah belum tercocokkan. Periksa tautan BMKG.</p>")
    article_link=(f'<a href="{html.escape(row["link"],quote=True)}">Artikel provinsi Dataloka</a> · '
                  if row.get("link") else "")
    return (
        f'<details data-until="{end.isoformat()}" style="margin:0 0 10px;padding:12px 14px;'
        'border:1px solid #dce5ef;border-radius:10px;background:#fff;">'
        '<summary style="cursor:pointer;line-height:1.5;color:#132856;">'
        f'<strong style="font-size:1.05em;">{region}</strong>'
        f'<span style="display:block;margin:2px 0 0;">{label}</span>'
        f'<small style="display:block;color:#40546c;">Berlaku sampai {expires}{local_edition}</small>'
        '</summary>'
        f'<div style="padding-top:8px;line-height:1.6;"><p>Mulai: {html.escape(stamp(start))}.</p>'
        f'{detail}<p>{article_link}<a href="{official}">Rincian resmi BMKG</a></p></div></details>')


def markup(rows, missing, now, period):
    # Use the same block boundary as the city forecast renderer, so inline
    # related-article insertion cannot split an alert card or its heading.
    checked=html.escape(stamp(now.astimezone(WIB)))
    lead=("Daftar ini mencatat peringatan jangka pendek yang masih berlaku saat diperiksa. "
          "Edisi nasional mengikuti WIB; jam berlaku pada setiap wilayah mengikuti waktu setempat.")
    parts=[START,
           f'<div id="dataloka-nowcast-national" class="dataloka-weather-dashboard dataloka-no-related" '
           f'data-checked="{now.isoformat()}" style="width:100%;max-width:850px;margin:0 auto;color:#132856;">',
           f'<div style="padding:15px 16px;margin:0 0 18px;background:#edf5fc;border:1px solid #dce5ef;border-radius:12px;">'
           f'<p style="margin:0 0 7px;"><strong>Dataloka.id · {("Edisi " + period) if period else "Pembaruan Harian"}</strong></p>'
           f'<p data-summary="1" style="margin:0 0 7px;"><strong>{len(rows)} wilayah memiliki peringatan aktif saat diperiksa.</strong></p>'
           f'<p style="margin:0;">Pembaruan: {checked}.</p></div>',
           f'<p>{lead}</p>',
           '<h2 style="margin-bottom:8px;">Peringatan menurut wilayah</h2>',
           '<div data-list="1">',
           '<div data-filter="1" hidden style="margin:12px 0;">'
           '<label for="nowcast-search"><strong>Cari wilayah</strong></label><br>'
           '<input type="search" id="nowcast-search" placeholder="Contoh: Bogor" '
           'style="box-sizing:border-box;width:100%;max-width:440px;padding:10px 12px;"></div>',
           '<p style="margin-top:0;">Ketuk nama wilayah untuk melihat kecamatan terdampak dan sumbernya.</p>']
    if missing:
        parts.append(f'<p><small>Rincian {missing} wilayah masih merujuk langsung ke BMKG.</small></p>')
    parts.extend(entry_card(row) for row in sorted(rows,key=lambda r:r["region"].casefold()))
    parts.extend(["</div>",
          f'<p><strong>Sumber:</strong> <a href="{NOWCAST_WEB}">BMKG Nowcasting</a>. '
          "Gambar utama berupa ilustrasi, bukan foto kejadian aktual.</p>",
          '</div>',
          CLIENT.replace('if(list)list.hidden=true; if(panel)panel.hidden=true;',
                         'if(list)list.dataset.archived="1"; if(panel)panel.hidden=true;'),
          END])
    # Rubrik adds inline related cards to paragraph tokens even inside a
    # protected wrapper. Use block text rows so it has no paragraph anchors.
    body = re.sub(r'<p(?=[ >])([^>]*)>', lambda m: '<div'+m.group(1)
                  + ('' if 'style=' in m.group(1) else ' style="margin:0 0 12px;"') + '>',
                  "\n".join(parts)).replace("</p>", "</div>")
    # Also suppress any injected related block in this bulletin, not in the
    # rest of the article template or on other posts.
    guard = '<style>#dataloka-nowcast-national .rt-inline-post{display:none!important}</style>'
    return body.replace(START, START+"\n"+guard, 1)


def owned(post,slug,title):
    raw=post.get("content",{}).get("raw","")
    m=MARK.match(raw)
    return bool(m and digest(raw[m.end():])==m.group(2) and post.get("featured_media")==int(m.group(1))
                and post.get("slug")==slug and post.get("title",{}).get("raw")==title
                and post.get("status") in ("draft","publish"))


def find(wp,slug):
    rows=wp.request("GET","posts",{"slug":slug,"context":"edit","status":"any","per_page":2})
    if not isinstance(rows,list) or len(rows)>1 or any(x.get("slug")!=slug for x in rows):
        raise ValueError("National edition slug is not unique")
    return rows[0] if rows else None


TAG_NAMES = {"cuaca":"Cuaca", "bmkg":"BMKG", "peringatan-dini":"Peringatan Dini", "featured":"Featured"}
NATIONAL_SLUG = re.compile(r"peringatan-dini-cuaca-bmkg-nasional-(\d{4}-\d{2}-\d{2})-(pagi|siang|sore|malam)")


def national_tag_ids(wp):
    rows=wp.request("GET","tags",{"slug":",".join(TAG_NAMES),"per_page":20})
    ids=[]
    for slug,name in TAG_NAMES.items():
        exact=[r for r in rows if r.get("slug")==slug and r.get("name","").casefold()==name.casefold()]
        if not exact:
            search=wp.request("GET","tags",{"search":name,"per_page":50})
            exact=[r for r in search if r.get("name","").casefold()==name.casefold()]
        if not exact:
            try:
                exact=[wp.request("POST","tags",payload={"name":name,"slug":slug})]
            except RuntimeError:
                # Reconcile a race or a timed-out creation on a later run. Do not
                # delay a time-sensitive warning because taxonomy is unavailable.
                print(f"National tag unavailable: {name}",flush=True)
                continue
        if len(exact)==1 and exact[0].get("name","").casefold()==name.casefold():
            ids.append(int(exact[0]["id"]))
    return sorted(set(ids))


def backfill_recent_tags(wp,now):
    ids=national_tag_ids(wp)
    if not ids:
        return
    since=(now.astimezone(WIB).date()-dt.timedelta(days=2)).isoformat()+"T00:00:00"
    posts=wp.request("GET","posts",{"context":"edit","status":"publish","search":"Peringatan Dini Cuaca BMKG Nasional",
                                   "after":since,"per_page":25,"_fields":"id,slug,tags"})
    for post in posts:
        slug=post.get("slug","")
        match=NATIONAL_SLUG.fullmatch(slug)
        if not match or set(ids).issubset(post.get("tags",[])):
            continue
        date,period=match.groups()
        hour=next(h for h,p in CUTS if p.lower()==period)
        expected_slug,title,_=edition(dt.datetime.fromisoformat(f"{date}T{hour:02d}:00:00+07:00"))
        route=f"posts/{int(post['id'])}"
        current=wp.request("GET",route,{"context":"edit"})
        # A tag-only update is safe for national posts with editorial changes.
        # Do not use this relaxed identity check to allow content updates.
        raw_title=current.get("title",{}).get("raw","")
        raw_content=current.get("content",{}).get("raw","")
        if (expected_slug!=slug or current.get("slug")!=slug or current.get("status")!="publish"
                or not (raw_title.startswith(title) or MARK.match(raw_content))):
            continue
        tags=sorted(set(current.get("tags") or []) | set(ids))
        if set(tags)==set(current.get("tags") or []):
            continue
        wp.request("POST",route,payload={"tags":tags})
        check=wp.request("GET",route,{"context":"edit"})
        if (set(tags)!=set(check.get("tags",[]))
                or any(current.get(k)!=check.get(k) for k in ("slug","title","content","featured_media","status","categories"))):
            raise ValueError("WordPress did not confirm safe tags-only update")
        print(json.dumps({"result":"national-tags-backfilled","id":post["id"],"tags":tags}),flush=True)


def verify(wp,post_id,slug,title,content,category,status,tags=()):
    p=wp.request("GET",f"posts/{post_id}",{"context":"edit"})
    if (not owned(p,slug,title) or p["status"]!=status or category not in p.get("categories",[])
            or digest(p["content"]["raw"])!=digest(content)):
        raise ValueError("WordPress did not confirm national edition, image, category and status")
    if not set(tags).issubset(p.get("tags",[])):
        print(f"Warning: WordPress has not confirmed all requested tags for post {post_id}",flush=True)
    return p


def refresh(wp,state,listing,now,clock=None):
    clock=clock or (lambda: now)
    slug,title,period=edition(now)
    rows,missing=eligible(state,listing,now)
    if not rows:
        print(json.dumps({"result":"hold-no-verified-active-list","slug":slug}),flush=True)
        return
    old=find(wp,slug)
    if old and not owned(old,slug,title):
        raise ValueError("National edition was edited; no write")
    same_edition(clock(),slug)
    try:
        tag_ids=national_tag_ids(wp)
    except (ValueError,RuntimeError,OSError,TypeError,KeyError) as exc:
        print(f"National tag lookup deferred: {type(exc).__name__}",flush=True)
        tag_ids=[]
    kind=condition(rows)
    media=cover(wp,kind)
    body=markup(rows,missing,now,period)
    content=f"<!-- dataloka-national-edition-v1:{media}:{digest(body)} -->\n{body}"
    category=wp.berita_category_id()
    data={"title":title,"content":content,"featured_media":media,
          "excerpt":f"Cek peringatan dini cuaca aktif dari BMKG di Indonesia{(" edisi " + period) if period else " hari ini"}, lengkap dengan wilayah dan jam berlaku.",
          "categories":[category]}
    same_edition(clock(),slug)
    if not old:
        if tag_ids:
            data["tags"]=tag_ids
        p=wp.request("POST","posts",payload={**data,"slug":slug,"status":"draft"})
        post_id=int(p["id"])
        current=verify(wp,post_id,slug,title,content,category,"draft",tag_ids)
    else:
        post_id=int(old["id"])
        current=wp.request("GET",f"posts/{post_id}",{"context":"edit"})
        if any(old.get(k)!=current.get(k) for k in ("modified_gmt","content","title","featured_media","status","categories","tags")) or not owned(current,slug,title):
            raise ValueError("Article changed during check; no write")
        # Preserve editorial category choices instead of silently removing them.
        if current.get("categories") != [category]:
            raise ValueError("National article categories changed; no write")
        same_edition(clock(),slug)
        if tag_ids:
            data["tags"]=sorted(set(current.get("tags") or []) | set(tag_ids))
        wp.request("POST",f"posts/{post_id}",payload=data)
        current=verify(wp,post_id,slug,title,content,category,old["status"],tag_ids)
    if current["status"]=="draft":
        same_edition(clock(),slug)
        latest=verify(wp,post_id,slug,title,content,category,"draft",tag_ids)
        if current.get("modified_gmt")!=latest.get("modified_gmt"):
            raise ValueError("Draft changed before publication")
        same_edition(clock(),slug)
        wp.request("POST",f"posts/{post_id}",payload={"status":"publish"})
        current=verify(wp,post_id,slug,title,content,category,"publish",tag_ids)
    print(json.dumps({"result":"updated" if old else "published","wp_status":current["status"],
        "id":post_id,"slug":slug,"link":current.get("link"),"edition":period,"regions":len(rows),
        "unmatched":missing,"cover":kind,"media_id":media,"category_id":category,"tags":current.get("tags",[])},ensure_ascii=False),flush=True)


def main():
    if os.getenv("BMKG_NOWCAST_AUTHORIZED")!="true":
        raise ValueError("BMKG reuse authorization missing")
    state=json.loads(STATE.read_text(encoding="utf-8"))
    try:
        listing=web_listing(fetch_web(NOWCAST_WEB))
    except (ValueError,KeyError,OSError,RuntimeError) as exc:
        print("BMKG national listing not verified:",type(exc).__name__,flush=True)
        listing=None
    now=lambda:dt.datetime.now(UTC)
    wp=WeatherWordPress(os.getenv("WP_USERNAME"),os.getenv("WP_APP_PASSWORD"))
    refresh(wp,state,listing,now(),clock=now)


if __name__=="__main__":
    main()
