import gzip
import json
import tempfile
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from .extract import parse_detail,number,safe_image,family,clean
from .collect import main, update, save_state, load_state, ideas_for, export, detail, http_json, StopSource

NOW="2026-12-26T04:35:10+00:00"
def sample(token="abcd1234",title="طرح کلیک ۱۶۰",price="۴۳۰ میلیون تومان",km="۳٬۸۰۰",year="۱۴۰۴"):
    return {"data":{"share":{"title":title},"description":"بیمه دارد. برای تماس 09123456789\nرنگ نشده به گفته فروشنده","city_persian":"تهران","district_persian":"شیخ هادی"},
            "widgets":{"images":[f"https://s100.divarcdn.com/posts/{token}.jpg","https://evildivarcdn.com/posts/x.jpg"],
                       "list":[{"title":"قیمت","value":price},{"label":"کارکرد","value":{"text":km}},
                        {"title":"مدل","value":year},{"label":"رنگ","value":"مشکی"},{"label":"شماره تماس","value":"09123456789"}]}}
def rec(token="abcd1234",title="طرح کلیک ۱۶۰",price="۴۳۰ میلیون تومان",km="۳٬۸۰۰",year="۱۴۰۴",now=NOW):
    return parse_detail(sample(token,title,price,km,year),{"token":token,"title":title},1,now)

class TestContent(unittest.TestCase):
    def test_numbers(self):
        for raw,actual in [("۴۳۰٬۰۰۰٬۰۰۰ تومان",430_000_000),("۴۳۰ میلیون",430_000_000),("۱٫۵ میلیارد تومان",1_500_000_000),
                  ("۴۳۰۰۰۰۰۰۰۰ ریال",430_000_000),("۴۳۰",None),("توافقی",None),("۴۰۰ میلیون - ۵۰۰ میلیون",None),
                  ("۱۰۰ میلیون پیش پرداخت ۲۰ میلیون قسط",None),("۵۰٬۰۰۰ تومان",None)]:
            self.assertEqual(number(raw,"price"),actual,raw)
        self.assertEqual(number("١٢٬٣٠٠ کیلومتر","km"),12300)
        self.assertEqual(number("صفر","km"),0)
        self.assertEqual(number("95","year"),1395)
        self.assertIsNone(number("NS200","year"))
    def test_extract(self):
        r=rec()
        self.assertEqual(r["price_toman"],430_000_000)
        self.assertEqual(r["mileage_km"],3800)
        self.assertEqual(r["year"],1404)
        self.assertEqual(r["family_hint"],"طرح کلیک")
        self.assertEqual(r["color_raw"],"مشکی")
        self.assertEqual(r["district"],"شیخ هادی")
        self.assertNotIn("09123456789",json.dumps(r,ensure_ascii=False))
        self.assertEqual(len(r["image_urls"]),1)
        self.assertIn("وضعیت بدنه/رنگ",r["description_mentions"])
        self.assertIsNone(r["body_condition_raw"])
        self.assertFalse(safe_image("https://divarcdn.com.evil.example/a.jpg"))
        self.assertFalse(safe_image("http://s100.divarcdn.com/a.jpg"))
        self.assertEqual(family("ان اس 200"),"NS200")
    def test_state_and_history(self):
        with tempfile.TemporaryDirectory() as td:
            p=Path(td)/"state.json.gz"
            s=load_state(p)
            a=rec();update(s,a)
            update(s,rec(now="2026-12-26T05:35:10+00:00"))
            update(s,rec(price="۴۰۰ میلیون",now="2026-12-26T06:35:10+00:00"))
            self.assertEqual(len(s["listings"]),1)
            self.assertEqual(len(s["observations"]["abcd1234"]),2)
            save_state(p,s); z=load_state(p)
            self.assertEqual(z["listings"]["abcd1234"]["first_observed_at"],NOW)
    def test_ideas(self):
        s={"schema":1,"listings":{},"observations":{}}
        update(s,rec()); update(s,rec("abcd5678","NS200","۴۵۰ میلیون"))
        ideas=ideas_for(list(s["listings"].values()),s)
        self.assertTrue(any("اختلاف 20 میلیون" in i["hook"] for i in ideas))
        self.assertTrue(all(len(i.get("tokens",[]))==len(set(i.get("tokens",[]))) for i in ideas))
        self.assertFalse(any("پرفروش" in i["hook"] for i in ideas))
    def test_access_denied(self):
        class R: status_code=429
        class S:
            def request(self,*a,**k): return R()
        with self.assertRaises(StopSource): http_json(S(),"GET","https://api.divar.ir")
    def test_collection_flow(self):
        from datetime import datetime,timezone
        now=datetime.now(timezone.utc).isoformat()
        with tempfile.TemporaryDirectory() as td:
            out=Path(td)/"output"; state=Path(td)/"state.json.gz"
            listings=[{"token":"low0001","title":"طرح کلیک","thumb":""},{"token":"new0002","title":"NS200","thumb":""},{"token":"high003","title":"بنلی","thumb":""}]
            data=[rec("low0001","طرح کلیک","۱۵۰ میلیون","صفر",now=now),rec("new0002","NS200","۳۰۰ میلیون","۲۲۰۰۰",now=now),rec("high003","بنلی","۸۶۰ میلیون","۳۰۰۰",now=now)]
            args=["collector","--max-details","10","--pages","2","--state",str(state),"--out",str(out),"--media-mb","0"]
            with patch.object(sys,"argv",args), patch("motoritoo_content.collect.discover",return_value=listings), patch("motoritoo_content.collect.detail",side_effect=data) as getter, patch("motoritoo_content.collect.time.sleep"):
                main()
                self.assertEqual(getter.call_count,3)
            z=load_state(state)
            self.assertEqual(len(z["listings"]),3)
            self.assertEqual(z["listings"]["low0001"]["mileage_km"],0)
            self.assertEqual(z["listings"]["low0001"]["price_toman"],150000000)
            self.assertEqual(z["listings"]["new0002"]["mileage_km"],22000)
            # Second run on same day avoids re-fetching the same listings.
            with patch.object(sys,"argv",args), patch("motoritoo_content.collect.discover",return_value=listings), patch("motoritoo_content.collect.detail") as getter, patch("motoritoo_content.collect.time.sleep"):
                main()
                getter.assert_not_called()
            self.assertEqual(len(load_state(state)["listings"]),3)
    def test_export(self):
        from datetime import datetime,timezone
        s={"schema":1,"listings":{},"observations":{}}
        now=datetime.now(timezone.utc).isoformat()
        update(s,rec(now=now));update(s,rec("abcd5678","NS200","۴۵۰ میلیون",now=now))
        with tempfile.TemporaryDirectory() as td:
            out=Path(td)
            export(s,out,0,0,{},None)
            self.assertEqual(json.loads((out/"summary.json").read_text())["total_unique_listings"],2)
            self.assertTrue((out/"listings.csv").read_bytes().startswith(b"\xef\xbb\xbf"))
            self.assertEqual(len((out/"listings.jsonl").read_text().splitlines()),2)

if __name__=="__main__": unittest.main()
