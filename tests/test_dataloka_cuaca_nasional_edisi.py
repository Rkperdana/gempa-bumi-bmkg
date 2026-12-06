import datetime as dt
import unittest
from unittest.mock import Mock,patch
from dataloka_cuaca_nasional_edisi import edition,refresh,same_edition,markup

class NationalEdition(unittest.TestCase):
    def test_wib_boundaries_and_night_date(self):
        for h,p,day in [(0,"Malam","05"),(5,"Malam","05"),(6,"Pagi","06"),(12,"Siang","06"),(15,"Sore","06"),(18,"Malam","06")]:
            t=dt.datetime.fromisoformat(f"2026-12-06T{h:02d}:00:00+07:00")
            slug,_,period=edition(t)
            self.assertEqual(period,p)
            self.assertTrue(slug.endswith(day+"-"+p.lower()))
        with self.assertRaises(ValueError):
            same_edition(dt.datetime.fromisoformat("2026-12-06T15:00:00+07:00"),"siang")

    def test_no_pages_or_existing_editorial_write(self):
        wp=Mock()
        now=dt.datetime.fromisoformat("2026-12-06T13:00:00+07:00")
        slug=edition(now)[0]
        wp.request.return_value=[{"slug":slug,"content":{"raw":"Human edit"}}]
        with patch("dataloka_cuaca_nasional_edisi.eligible",return_value=([{}],0)):
            with self.assertRaisesRegex(ValueError,"edited"):
                refresh(wp,{},None,now)
        self.assertEqual(wp.request.call_args.args[:2],("GET","posts"))
        self.assertEqual(wp.request.call_count,1)

    def test_unavailable_source_never_writes(self):
        wp=Mock()
        now=dt.datetime.fromisoformat("2026-12-06T13:00:00+07:00")
        refresh(wp,{},None,now)
        wp.request.assert_not_called()

    def test_only_expected_post_is_created_and_updated(self):
        wp=Mock(); wp.berita_category_id.return_value=9
        now=dt.datetime.fromisoformat("2026-12-06T13:00:00+07:00")
        post={}
        def call(method,route,params=None,payload=None):
            self.assertIn(route,("posts","posts/8"))
            if method=="GET":
                return ([dict(post)] if post else []) if route=="posts" else dict(post)
            post.update(payload)
            if "title" in payload: post["title"]={"raw":payload["title"]}
            if "content" in payload: post["content"]={"raw":payload["content"]}
            post.update(id=8,link="https://dataloka.id/berita/8/test/")
            return dict(post)
        wp.request.side_effect=call
        with patch("dataloka_cuaca_nasional_edisi.eligible",return_value=([{}],0)),\
             patch("dataloka_cuaca_nasional_edisi.cover",return_value=99),\
             patch("dataloka_cuaca_nasional_edisi.markup",side_effect=["<p>awal</p>","<p>baru</p>"]):
            refresh(wp,{},None,now)
            self.assertEqual(post["status"],"publish")
            refresh(wp,{},None,now+dt.timedelta(minutes=5))
        creates=[c for c in wp.request.call_args_list if c.args==("POST","posts")]
        self.assertEqual(len(creates),1)
        self.assertIn("baru",post["content"]["raw"])

    def test_mobile_cards_are_one_protected_content_block(self):
        now=dt.datetime.fromisoformat("2026-12-06T13:10:00+07:00")
        end=now+dt.timedelta(hours=1)
        row=dict(region="Jawa Barat",start=now,end=end,period="Pagi",
                 entry={"event":"Hujan dan Petir","description":"Kilat/petir. Wilayah yang berpotensi terdampak: Kabupaten Bandung: Soreang."},
                 official="https://www.bmkg.go.id/peringatan-dini/curah-hujan/nowcasting/32")
        body=markup([row],0,now,"Siang")
        self.assertIn("dataloka-no-related",body)
        self.assertNotIn("</p>", body)
        self.assertIn("#dataloka-nowcast-national .rt-inline-post{display:none", body)
        self.assertIn("nowcast-search",body)
        self.assertIn("Soreang",body)
        self.assertIn("Buletin Pagi",body)
        self.assertLess(body.index("dataloka-weather-protected:start"),body.index("<details"))
        self.assertLess(body.index("</details>"),body.index("dataloka-weather-protected:end"))
