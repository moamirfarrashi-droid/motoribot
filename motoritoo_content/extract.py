"""Public listing fields only; no account/contact endpoints."""
import re
from decimal import Decimal
from urllib.parse import urlparse
import divar_client as base

DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩يك", "01234567890123456789یک")
PHONE = re.compile(r"(?<!\d)(?:(?:\+|00)?98[\s.-]*|0)[\s.-]*9(?:[\s.-]*\d){9}(?!\d)|(?<!\d)0(?:[\s.-]*\d){10}(?!\d)")
EMAIL = re.compile(r"[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}")
def norm(s):
    return str(s or "").translate(DIGITS).replace("\u200c", " ").replace("٬", ",").strip()

def clean(s, n=2500):
    s = str(s or "")
    s = PHONE.sub("[شماره حذف شد]", s.translate(DIGITS))
    s = EMAIL.sub("[ایمیل حذف شد]", s)
    s = re.sub(r"https?://[^\s]+|(?<!\w)@[\w.]+", "[لینک تماس حذف شد]", s)
    return s.strip()[:n]

def scalar(v):
    if isinstance(v, (str, int, float)) and not isinstance(v, bool):
        return clean(v, 500)
    if isinstance(v, dict):
        for k in ("text", "value", "name", "title", "label"):
            t = scalar(v.get(k))
            if t:
                return t
    if isinstance(v, list):
        return "، ".join(filter(None, (scalar(x) for x in v[:20])))[:500]
    return ""

def safe_image(u):
    if not isinstance(u, str): return False
    try:
        p = urlparse(u)
        h = (p.hostname or "").lower()
        return p.scheme == "https" and not p.username and not p.password and p.port in (None, 443) and any(
            h == d or h.endswith("." + d) for d in ("divarcdn.com", "divarcdn.ir"))
    except ValueError:
        return False

def images_of(data, listing):
    found = {}
    low = {}
    def add(u):
        if safe_image(u):
            p = urlparse(u)
            # Divar uses the same UUID filename for WebP, JPEG and thumbnail variants.
            name = p.path.rsplit("/", 1)[-1]
            uuid = re.fullmatch(r"([0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12})\.(?:jpg|jpeg|webp|png|avif)", name, re.I)
            key = ("photo", uuid.group(1).lower()) if uuid else (p.hostname, p.path)
            target = low if "thumbnail" in p.path.lower() else found
            target.setdefault(key, u)
    def visit(obj):
        if isinstance(obj, str): add(obj)
        elif isinstance(obj, list):
            for x in obj: visit(x)
        elif isinstance(obj, dict):
            for k, v in obj.items():
                if k.lower() not in ("icon", "logo", "thumbnail", "avatar"):
                    visit(v)
    for node in base._walk(data):
        for k in ("images", "image_urls", "photos", "pictures", "photo_urls"):
            if k in node: visit(node[k])
        wt = str(node.get("widget_type") or node.get("@type") or "").lower()
        if any(x in wt for x in ("image", "gallery", "photo")) and not any(x in wt for x in ("icon", "avatar", "logo")):
            visit(node.get("data") or node)
    for u in base._extract_images(data): add(u)
    if not found and not low: add(listing.get("thumb"))
    # A thumbnail is only a fallback if no full-size image is available.
    return list((found or low).values())[:40]

def extract_specs(data):
    specs = {}
    for node in base._walk(data):
        label = scalar(node.get("label") or node.get("title") or node.get("key"))
        val = scalar(node.get("value"))
        if not val and "label" in node:
            val = scalar(node.get("text") or node.get("subtitle"))
        if label and val and len(label) <= 75 and not re.search(r"تلفن|تماس|موبایل|شماره|آدرس|نام فروشنده|ایمیل|پشتیبانی|لینک|phone|seller|contact|address", norm(label), re.I):
            specs.setdefault(label, val)
    direct = {"brand":"برند", "manufacturer":"سازنده", "model":"مدل موتور", "model_year":"سال ساخت",
              "year":"سال ساخت", "production_year":"سال ساخت", "mileage":"کارکرد", "mileage_km":"کارکرد",
              "color":"رنگ", "price":"قیمت", "price_text":"قیمت", "engine_capacity":"حجم موتور",
              "condition":"وضعیت بدنه", "fuel_type":"سوخت", "gearbox":"گیربکس", "insurance":"بیمه",
              "body_condition":"وضعیت بدنه", "engine_condition":"وضعیت انجین", "seller_type":"نوع فروشنده"}
    root = data.get("data") if isinstance(data.get("data"),dict) else {}
    for obj in (root, root.get("attributes"), root.get("specifications")):
        if isinstance(obj, dict):
            for k, label in direct.items():
                v = scalar(obj.get(k))
                if v: specs.setdefault(label, v)
    return dict(list(specs.items())[:150])

def spec(specs, *keys):
    wanted = [norm(x).lower() for x in keys]
    for k in wanted:
        for a,b in specs.items():
            if norm(a).lower() == k: return b
    return ""

def number(raw, kind):
    s = norm(raw).lower().replace("٫", ".")
    if not s: return None
    if re.search(r"توافق|معاوضه|اقساط|پیش پرداخت|پیش‌پرداخت|تماس|از .* تا|بین .* و", s): return None
    if kind == "km" and re.fullmatch(r"(?:صفر|صفر کیلومتر|بدون کارکرد|کار نکرده)", s): return 0
    s = re.sub(r"(?<=\d)[,\s](?=\d{3}(?:\D|$))", "", s)
    nums = re.findall(r"(?<!\d)\d+(?:\.\d+)?", s)
    if len(nums) != 1 or re.search(r"[-–~]|[<>]", s): return None
    try:
        v = Decimal(nums[0])
        if "میلیارد" in s: v *= 1_000_000_000
        elif "میلیون" in s: v *= 1_000_000
        elif "هزار" in s: v *= 1000
        if kind == "price" and "ریال" in s: v /= 10
        x = int(v)
        if v != x: return None
        if kind == "price" and not 1_000_000 <= x <= 100_000_000_000: return None
        if kind == "km" and not 0 <= x <= 1_000_000: return None
        if kind == "year":
            if 1300 <= x <= 1500 or 1900 <= x <= 2100: return x
            # Only short Persian years from explicit structured year fields.
            if 70 <= x <= 99: return 1300 + x
            return None
        return x
    except (ValueError, ArithmeticError):
        return None

FAMILIES = [
    ("طرح کلیک", r"طرح\s*کلیک|کلیک\s*(?:طرح|هانی|کبیر|دلتا|کویر)|(?:هانی|کبیر|دلتا)\s*کلیک"),
    ("NS200", r"\bns\s*200\b|ان\s*اس\s*200|پالس\s*200"),
    ("NMAX", r"\bn\s*max\b|ان\s*مکس"), ("PCX", r"\bpcx\b|پی\s*سی\s*ایکس"),
    ("ADV", r"\badv\b|ای\s*دی\s*وی"), ("Aerox", r"aerox|ایروکس|آیروکس"),
    ("Vespa", r"vespa|وسپا"), ("Click", r"\bclick\b|کلیک"),
    ("CFMOTO", r"cf\s*250|cfmoto|سی\s*اف\s*موتو|سی\s*اف\s*250"), ("Keeway", r"keeway|کی\s*وی|کیوی"), ("Benelli", r"benelli|بنلی"), ("Duke", r"duke|دوک"), ("Galaxy", r"galaxy|گالکسی"),
    ("Pulsar", r"pulsar|پالس"), ("Apache", r"apache|آپاچی|اپاچی"),
    ("CG/طرح هوندا", r"\bcg\b|طرح\s*هوندا|ه[و]?ندا\s*(?:125|150)|عرشیا\s*150"),
    ("YBR", r"\bybr\b"), ("XMAX", r"x\s*max|ایکس\s*مکس"),
    ("FZ", r"\bfz\b|اف\s*زد"), ("Vario", r"vario|واریو"),
]
def family(text):
    s=norm(text).lower()
    return next((name for name, pattern in FAMILIES if re.search(pattern,s)), None)

MENTIONS = {"صفر/کم‌کار":r"صفر|کم\s*کار", "بیمه":r"بیمه", "مدارک/سند":r"سند|مدارک|برگ سبز|پلاک",
            "وضعیت بدنه/رنگ":r"رنگ|خط و خش|تصادف|ضربه", "سرویس و تعمیر":r"سرویس|تعمیر|انجین|موتور باز",
            "لوازم جانبی":r"باکس|بادگیر|دزدگیر|لاستیک|گارد", "فروش اقساطی/معاوضه":r"اقساط|معاوضه|تهاتر",
            "ABS":r"\babs\b|ای بی اس", "فوری/تخفیف":r"فوری|تخفیف|زیر قیمت", "دو سیلندر":r"دو\s*سیلندر|2\s*سیلندر"}

def parse_detail(data, listing, city_code, now):
    root = data.get("data") if isinstance(data.get("data"),dict) else {}
    share = root.get("share") if isinstance(root.get("share"),dict) else {}
    title = scalar(share.get("title")) or scalar(root.get("title"))
    desc = scalar(root.get("description"))
    # Keep longer description than the generic spec limit.
    if isinstance(root.get("description"), str): desc = clean(root["description"], 6000)
    city = scalar(root.get("city_persian")) or scalar(root.get("city"))
    district = scalar(root.get("district_persian")) or scalar(root.get("district"))
    age = ""
    for node in base._walk(data):
        wt = str(node.get("widget_type","")).upper()
        w = node.get("data") if isinstance(node.get("data"),dict) else node
        if "POST_TITLE" in wt:
            title = title or scalar(w.get("title"))
            age = age or scalar(w.get("subtitle") or w.get("description"))
        if "DESCRIPTION" in wt and not desc:
            desc = clean(w.get("text") or w.get("description"),6000)
        city = city or scalar(node.get("city_persian"))
        district = district or scalar(node.get("district_persian"))
    title = title or clean(listing.get("title"),250)
    if city and re.fullmatch(r"\d+",norm(city)): city="" 
    if district and re.fullmatch(r"\d+",norm(district)): district=""
    specs = extract_specs(data)
    price_text = spec(specs,"قیمت کل","قیمت")
    price_evidence = "structured_detail" if price_text else None
    if not price_text and spec(specs,"قیمت پایه"):
        price_text = spec(specs,"قیمت پایه")
        price_evidence = "base_price_not_total"
    if not price_text:
        search_price = clean(listing.get("normal_text"),250)
        if re.search(r"تومان|ریال", search_price) and number(search_price,"price") is not None:
            price_text=search_price
            price_evidence="search_row"
    mileage_text = spec(specs,"کارکرد","کارکرد (کیلومتر)","مسافت طی شده")
    year_text = spec(specs,"سال ساخت","سال تولید","مدل (سال تولید)","سال مدل","مدل")
    if year_text and not re.fullmatch(r"\d{2,4}",norm(year_text)): year_text=""
    model = spec(specs,"مدل موتور","مدل موتورسیکلت","نام مدل","تیپ")
    general_model = spec(specs,"مدل")
    if not model and general_model and not re.fullmatch(r"\d{2,4}",norm(general_model)):
        model = general_model
    brand = spec(specs,"برند","سازنده","مارک","برند و مدل")
    displacement=spec(specs,"حجم موتور","حجم انجین","حجم موتور (سی سی)","حجم سیلندر")
    combined = title+" "+brand+" "+model+" "+desc
    tags = [k for k,p in MENTIONS.items() if re.search(p,norm(combined).lower())]
    token = listing["token"]
    return {
        "token":token, "source_url":base.POST_WEB_URL.format(token=token), "city_code":city_code,
        "title":title,"description":desc,"specs":specs,"source_age_text":age,
        "brand_raw":brand or None,"model_raw":model or None,"family_hint":family(title+" "+brand+" "+model),
        "price_raw":price_text or None,"price_toman":number(price_text,"price") if price_evidence!="base_price_not_total" else None,"price_evidence":price_evidence,
        "published_at_raw":scalar(root.get("published_at") or root.get("created_at") or root.get("post_date")) or None,
        "mileage_raw":mileage_text or None,"mileage_km":number(mileage_text,"km"),
        "year_raw":year_text or None,"year":number(year_text,"year"),
        "city":city or ("تهران" if city_code==1 else None),"district":district or None,
        "color_raw":spec(specs,"رنگ") or None,"engine_capacity_raw":displacement or None,
        "body_condition_raw":spec(specs,"وضعیت بدنه","بدنه") or None,
        "engine_condition_raw":spec(specs,"وضعیت انجین","وضعیت موتور","وضعیت فنی","وضعیت فنی موتور") or None,
        "gearbox_raw":spec(specs,"گیربکس","نوع گیربکس") or None,
        "clutch_raw":spec(specs,"نوع کلاچ") or None,
        "start_raw":spec(specs,"نوع استارت") or None,
        "brand_model_raw":spec(specs,"برند و مدل") or None,
        "exchange_raw":spec(specs,"مایل به معاوضه") or None,
        "insurance_raw":spec(specs,"بیمه","مهلت بیمه","بیمه شخص ثالث") or None,
        "documents_raw":spec(specs,"مدارک","وضعیت سند","سند","وضعیت سند و مدارک") or None,
        "seller_type_raw":spec(specs,"نوع فروشنده") or None,
        "description_mentions":tags, "image_urls":images_of(data,listing),
        "observed_at":now, "source":"divar_public_listing", "status":"observed",
    }
