import datetime as dt
import unittest
from unittest.mock import Mock,patch
from dataloka_cuaca_nasional_edisi import edition,refresh,same_edition,markup,national_tag_ids,backfill_recent_tags,digest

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
            if route=="tags":
                self.assertEqual(method,"GET")
                return [{"slug":s,"name":n,"id":i} for i,(s,n) in enumerate(
                    [("cuaca","Cuaca"),("bmkg","BMKG"),("peringatan-dini","Peringatan Dini"),("featured","featured")],10)]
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
            self.assertEqual(post["tags"],[10,11,12,13])
            post["tags"].append(42)
            refresh(wp,{},None,now+dt.timedelta(minutes=5))
        creates=[c for c in wp.request.call_args_list if c.args==("POST","posts")]
        self.assertEqual(len(creates),1)
        self.assertIn("baru",post["content"]["raw"])
        self.assertEqual(post["tags"],[10,11,12,13,42])

    def test_creates_only_missing_requested_tag(self):
        wp=Mock()
        wp.request.side_effect=[
            [{"slug":"cuaca","name":"Cuaca","id":1},{"slug":"bmkg","name":"BMKG","id":2},
             {"slug":"featured","name":"featured","id":4}],
            [], {"name":"Peringatan Dini","slug":"peringatan-dini","id":3}
        ]
        self.assertEqual(national_tag_ids(wp),[1,2,3,4])
        self.assertEqual(wp.request.call_args.args,("POST","tags"))
        self.assertEqual(wp.request.call_args.kwargs["payload"],{"name":"Peringatan Dini","slug":"peringatan-dini"})

    def test_backfill_preserves_editorial_edits_and_touches_only_national_tags(self):
        wp=Mock()
        now=dt.datetime.fromisoformat("2026-12-06T13:00:00+07:00")
        slug,title,_=edition(now)
        post={"id":8,"slug":slug,"status":"publish","tags":[42],"title":{"raw":title},
              "featured_media":99,"categories":[9],"content":{"raw":"<p>Editorial content, changed by the editor</p>"}}
        changed={**post,"tags":[1,2,3,4,42]}
        wp.request.side_effect=[[{"id":5,"slug":"peringatan-dini-provinsi","tags":[]},post],
                                post,changed,changed]
        with patch("dataloka_cuaca_nasional_edisi.national_tag_ids",return_value=[1,2,3,4]):
            backfill_recent_tags(wp,now)
        writes=[c for c in wp.request.call_args_list if c.args[0]=="POST"]
        self.assertEqual(len(writes),1)
        self.assertEqual(writes[0].args,("POST","posts/8"))
        self.assertEqual(writes[0].kwargs["payload"],{"tags":[1,2,3,4,42]})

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


class DailyWarningCutoverTest(unittest.TestCase):
    def test_national_wib_boundary_and_identity(self):
        before = dt.datetime.fromisoformat("2026-12-14T23:59:59+07:00")
        after = dt.datetime.fromisoformat("2026-12-15T00:00:00+07:00")
        self.assertTrue(edition(before)[0].endswith("-malam"))
        self.assertTrue(edition(after)[0].endswith("2026-12-15"))
        self.assertEqual(edition(after), edition(after + dt.timedelta(hours=23)))
        with self.assertRaises(ValueError):
            same_edition(after + dt.timedelta(days=1), edition(after)[0])
