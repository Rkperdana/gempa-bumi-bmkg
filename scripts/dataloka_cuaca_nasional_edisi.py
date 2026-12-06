#!/usr/bin/env python3
"""One Dataloka Berita post for the current national nowcast edition (WIB)."""
import datetime as dt
import json
import os
import re

from dataloka_cuaca_nasional import (NOWCAST_WEB, STATE, UTC, WIB,
    WeatherWordPress, condition, cover, digest, eligible, fetch_web,
    render, web_listing)
from dataloka_wp_cuaca import MONTHS

MARK = re.compile(r"\A<!-- dataloka-national-edition-v1:([0-9]+):([0-9a-f]{64}) -->\n")
CUTS = ((18, "Malam"), (15,"Sore"), (12,"Siang"), (6,"Pagi"), (0,"Malam"))


def edition(now):
    local=now.astimezone(WIB)
    day=local.date() if local.hour>=6 else local.date()-dt.timedelta(days=1)
    period=next(name for hour,name in CUTS if local.hour>=hour)
    slug=f"peringatan-dini-cuaca-bmkg-nasional-{day.isoformat()}-{period.lower()}"
    title=f"Peringatan Dini Cuaca BMKG Nasional {day.day} {MONTHS[day.month-1]} {day.year} {period}"
    return slug,title,period


def same_edition(now,slug):
    if edition(now)[0] != slug:
        raise ValueError("Edition rolled across the WIB boundary; wait for the next run")


def markup(rows, missing, now, period):
    body=render(rows,missing,now)
    lead=(f'<p><strong>Dataloka.id</strong> · Edisi nasional {period} mengikuti WIB. '
          'Label pada rincian daerah mengikuti waktu terbit buletin BMKG setempat. '
          'Daftar ini mencatat wilayah yang masih berlaku saat pemeriksaan, termasuk buletin dari edisi sebelumnya yang belum berakhir.</p>')
    body=body.replace('<strong>Dataloka.id</strong> · Peringatan','Peringatan',1)
    # Old articles keep the source snapshot visible as an archive. The banner
    # stops describing those rows as active once the snapshot is old.
    body=body.replace('if(list)list.hidden=true; if(panel)panel.hidden=true;',
                      'if(list)list.dataset.archived="1"; if(panel)panel.hidden=true;')
    return lead+body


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


def verify(wp,post_id,slug,title,content,category,status):
    p=wp.request("GET",f"posts/{post_id}",{"context":"edit"})
    if (not owned(p,slug,title) or p["status"]!=status or category not in p.get("categories",[])
            or digest(p["content"]["raw"])!=digest(content)):
        raise ValueError("WordPress did not confirm national edition, image, category and status")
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
    kind=condition(rows)
    media=cover(wp,kind)
    body=markup(rows,missing,now,period)
    content=f"<!-- dataloka-national-edition-v1:{media}:{digest(body)} -->\n{body}"
    category=wp.berita_category_id()
    data={"title":title,"content":content,"featured_media":media,
          "excerpt":f"Cek peringatan dini cuaca aktif dari BMKG di Indonesia edisi {period}, lengkap dengan wilayah dan jam berlaku.",
          "categories":[category]}
    same_edition(clock(),slug)
    if not old:
        p=wp.request("POST","posts",payload={**data,"slug":slug,"status":"draft"})
        post_id=int(p["id"])
        current=verify(wp,post_id,slug,title,content,category,"draft")
    else:
        post_id=int(old["id"])
        current=wp.request("GET",f"posts/{post_id}",{"context":"edit"})
        if any(old.get(k)!=current.get(k) for k in ("modified_gmt","content","title","featured_media","status","categories")) or not owned(current,slug,title):
            raise ValueError("Article changed during check; no write")
        # Preserve editorial category choices instead of silently removing them.
        if current.get("categories") != [category]:
            raise ValueError("National article categories changed; no write")
        same_edition(clock(),slug)
        wp.request("POST",f"posts/{post_id}",payload=data)
        current=verify(wp,post_id,slug,title,content,category,old["status"])
    if current["status"]=="draft":
        same_edition(clock(),slug)
        latest=verify(wp,post_id,slug,title,content,category,"draft")
        if current.get("modified_gmt")!=latest.get("modified_gmt"):
            raise ValueError("Draft changed before publication")
        same_edition(clock(),slug)
        wp.request("POST",f"posts/{post_id}",payload={"status":"publish"})
        current=verify(wp,post_id,slug,title,content,category,"publish")
    print(json.dumps({"result":"updated" if old else "published","wp_status":current["status"],
        "id":post_id,"slug":slug,"link":current.get("link"),"edition":period,"regions":len(rows),
        "unmatched":missing,"cover":kind,"media_id":media,"category_id":category},ensure_ascii=False),flush=True)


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
    refresh(WeatherWordPress(os.getenv("WP_USERNAME"),os.getenv("WP_APP_PASSWORD")),
            state,listing,now(),clock=now)


if __name__=="__main__":
    main()
