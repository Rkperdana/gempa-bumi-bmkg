import datetime as dt
import unittest
from unittest.mock import Mock,patch
from dataloka_cuaca_nasional import (NOWCAST_WEB, UTC, SLUG, TITLE, condition, content_for,
    details, eligible, owned, refresh, render)

class NationalNowcast(unittest.TestCase):
    def setUp(self):
        self.now=dt.datetime.fromisoformat("2026-12-06T06:30:00+00:00")
        self.start=dt.datetime.fromisoformat("2026-12-06T13:00:00+07:00")
        self.end=dt.datetime.fromisoformat("2026-12-06T15:00:00+07:00")
        self.url=NOWCAST_WEB+"/32"
        self.entry=dict(key="k",url=self.url,region="Jawa Barat",issued="2026-12-06T11:58:00+07:00",
                        edition_at="2026-12-06T12:00:00+07:00",effective=self.start.isoformat(),
                        expires=self.end.isoformat(),event="Hujan Sedang hingga Lebat",
                        description="Kilat/petir. Wilayah yang berpotensi terdampak: Kabupaten Bandung: Soreang. Potensi perluasan wilayah: Kota Bandung: Buahbatu.")
        self.state=dict(last_collection_attempt_at=self.now.isoformat(),pending={"k":self.entry})
        self.listing={self.url:("Jawa Barat",self.start,self.end)}

    def test_exact_match_original_edition_and_safety(self):
        rows,missing=eligible(self.state,self.listing,self.now)
        self.assertEqual((len(rows),missing,rows[0]["period"]),(1,0,"Pagi"))
        self.assertEqual(condition(rows),"petir")
        h=render(rows,missing,self.now)
        for value in ("Soreang","Potensi perluasan","Buahbatu","WIB","nowcast-malam","function refresh()"):
            self.assertIn(value,h)
        self.assertEqual(eligible(self.state,self.listing,self.end)[0],None)

    def test_unmatched_link_only(self):
        self.entry["expires"]=(self.end+dt.timedelta(minutes=10)).isoformat()
        rows,missing=eligible(self.state,self.listing,self.now)
        self.assertEqual(missing,1)
        self.assertNotIn("entry",rows[0])
        self.assertEqual(condition(rows),"netral")
        self.assertNotIn("Soreang",render(rows,missing,self.now))

    def test_stale_or_unavailable(self):
        for state,listing in [(self.state,None),({},self.listing)]:
            rows,missing=eligible(state,listing,self.now)
            h=render(rows,missing,self.now)
            self.assertIn("Data belum bisa diperbarui",h)
            self.assertNotIn("Tidak ada peringatan aktif",h)

    def test_cancellation_and_editorial_protection(self):
        self.state["skipped"]={"k":{"reason":"cancelled"}}
        self.assertEqual(eligible(self.state,self.listing,self.now)[1],1)
        page=dict(status="publish",slug=SLUG,title={"raw":TITLE},featured_media=1,
                  content={"raw":content_for("<p>test</p>",1)})
        self.assertTrue(owned(page))
        page["content"]["raw"] += " changed"
        self.assertFalse(owned(page))
        wp=Mock()
        wp.request.return_value=[page]
        with self.assertRaisesRegex(ValueError,"editorially protected"):
            refresh(wp,self.state,self.listing,self.now)
        self.assertEqual(wp.request.call_count,1)

    def test_launch_verifies_and_only_writes_page(self):
        wp=Mock()
        doc={}
        def request(method,route,params=None,payload=None):
            if method=="GET":
                if route=="pages":return []
                self.assertEqual(route,"pages/123")
                return dict(doc)
            self.assertIn(route,("pages","pages/123"))
            if route=="pages":
                doc.update(payload,id=123,title={"raw":payload["title"]},
                           content={"raw":payload["content"],"rendered":payload["content"]})
            else:
                self.assertEqual(payload,{"status":"publish"})
                doc.update(payload)
            return {"id":123}
        wp.request.side_effect=request
        with patch("dataloka_cuaca_nasional.cover",return_value=77):
            refresh(wp,self.state,self.listing,self.now,allow_create=True)
        self.assertEqual(doc["status"],"publish")
        self.assertEqual(doc["featured_media"],77)
