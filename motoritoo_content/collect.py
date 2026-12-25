"""Independent data collector. Never posts to Telegram/Instagram or changes bot files."""
import argparse
import csv
import gzip
import json
import os
import re
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse
import requests
import divar_client as base
from .extract import parse_detail, clean, safe_image

STATE_SCHEMA = 1

class StopSource(Exception):
    """Stop requests to the source for this run."""

def iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")

def http_json(session, method, url, **kwargs):
    try:
        r=session.request(method,url,headers=base.HEADERS,timeout=20,allow_redirects=False,**kwargs)
    except requests.RequestException:
        return None
    if r.status_code in (401,403,429):
        raise StopSource(f"HTTP {r.status_code}; no more source requests this run")
    if r.status_code != 200: return None
    try:
        obj=r.json()
        return obj if isinstance(obj,dict) else None
    except ValueError: return None

def discover(session, city, pages, pause):
    rows=[]; seen=set(); pagination=None
    for _ in range(pages):
        payload={"city_ids":[str(city)],"source_view":"CATEGORY","disable_recommendation":True,
                 "search_data":{"form_data":{"data":{"category":{"str":{"value":"motorcycles"}},"sort":{"str":{"value":"sort_date"}}}}}}
        if pagination: payload["pagination_data"]=pagination
        data=http_json(session,"POST",base.POSTLIST_URL,json=payload)
        if not data: break
        new=base._parse_posts(data,seen)
        rows.extend(new)
        nxt=base._find_pagination(data)
        if not new or not nxt or nxt == pagination: break
        pagination=nxt
        time.sleep(pause)
    return rows

def detail(session, listing, city, now):
    t=listing["token"]
    if not re.fullmatch(r"[A-Za-z0-9_-]{3,64}",t): return None
    for template in (base.POST_V8_URL,base.POST_V5_URL):
        data=http_json(session,"GET",template.format(token=t))
        if not data: continue
        r=parse_detail(data,listing,city,now)
        # A listing title from search alone is insufficient to confirm details.
        if r["specs"] or r["description"] or (r["image_urls"] and "widgets" in data and r["image_urls"] != [listing.get("thumb")]):
            return r
    return None

def load_state(path):
    if not path.exists(): return {"schema":STATE_SCHEMA,"listings":{},"observations":{}}
    with gzip.open(path,"rt",encoding="utf-8") as f: s=json.load(f)
    if s.get("schema")!=STATE_SCHEMA or not isinstance(s.get("listings"),dict) or not isinstance(s.get("observations"),dict):
        raise ValueError("Invalid archive state")
    return s

def update(s,r):
    token=r["token"]; old=s["listings"].get(token,{})
    r["first_observed_at"]=old.get("first_observed_at",r["observed_at"])
    s["listings"][token]=r
    # Keep one sample per UTC day plus intra-day price/mileage changes (up to 8 per date).
    rows=s["observations"].setdefault(token,[])
    sample={k:r[k] for k in ("observed_at","price_toman","mileage_km","year","city_code","family_hint")}
    prev=rows[-1] if rows else None
    today=sum(x["observed_at"][:10]==r["observed_at"][:10] for x in rows)
    if not prev or prev["observed_at"][:10]!=sample["observed_at"][:10] or today<8 and any(prev.get(k)!=sample.get(k) for k in ("price_toman","mileage_km")):
        rows.append(sample)

def prune(s, days, max_records):
    cut=(datetime.now(timezone.utc)-timedelta(days=days)).isoformat()
    ordered=sorted(s["listings"].values(),key=lambda x:x["observed_at"],reverse=True)
    s["listings"]={r["token"]:r for r in ordered[:max_records] if r["observed_at"]>=cut}
    s["observations"]={t:[r for r in rows if r["observed_at"]>=cut] for t,rows in s["observations"].items() if t in s["listings"]}

def save_state(path,s):
    path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix(".tmp")
    with gzip.open(tmp,"wt",encoding="utf-8",compresslevel=6) as f: json.dump(s,f,ensure_ascii=False,separators=(",",":"))
    tmp.replace(path)

def write_json(path,o):
    path.write_text(json.dumps(o,ensure_ascii=False,indent=2),encoding="utf-8")

def write_jsonl(path,rows):
    with path.open("w",encoding="utf-8") as f:
        for r in rows: f.write(json.dumps(r,ensure_ascii=False,separators=(",",":"))+"\n")

def csv_rows(path,rows,fields):
    with path.open("w",encoding="utf-8-sig",newline="") as f:
        w=csv.DictWriter(f,fieldnames=fields,extrasaction="ignore")
        w.writeheader()
        for row in rows:
            out={}
            for k,v in row.items():
                if isinstance(v,(list,dict)): v=json.dumps(v,ensure_ascii=False)
                # Prevent formula injection when opening in spreadsheet software.
                if isinstance(v,str) and v.lstrip().startswith(("=","+","-","@","\t","\r")): v="'"+v
                out[k]=v
            w.writerow(out)

def diverse(rows,n):
    # At most one of each exact first-photo path, then round-robin model/price bands.
    groups=defaultdict(list); seen=set()
    for r in rows:
        photo=urlparse(r["image_urls"][0]).path if r["image_urls"] else None
        if photo and photo in seen: continue
        if photo: seen.add(photo)
        p=r.get("price_toman")
        groups[(r.get("family_hint") or "unknown",p//100_000_000 if p else -1)].append(r)
    out=[]
    while groups and len(out)<n:
        for k in list(groups):
            out.append(groups[k].pop(0))
            if not groups[k]: del groups[k]
            if len(out)==n: break
    return out

def ideas_for(rows, state):
    recent=[r for r in rows if r["price_toman"] is not None and r["image_urls"]]
    result=[]
    def add(kind,title,selection,n=5):
        unique=diverse(selection,n)
        if len(unique)<2: return
        result.append({"format":kind,"hook":title,"tokens":[r["token"] for r in unique],
                       "examples":[{k:r[k] for k in ("token","title","price_toman","mileage_km","year","family_hint","source_url","observed_at")} for r in unique],
                       "note":"نمونه آگهی مشاهده‌شده؛ قیمت پیشنهادی فروشنده و موجودی مجدداً بررسی شود."})
    for lo,hi in [(0,200),(200,300),(300,400),(400,500),(500,650),(650,850),(850,1200),(1200,100000)]:
        group=[r for r in recent if lo*1e6 <= r["price_toman"] < hi*1e6]
        heading=f"با بودجه {'زیر '+str(hi) if lo==0 else str(lo)+' تا '+str(hi) if hi<100000 else 'بالای '+str(lo)} میلیون چه گزینه‌هایی داریم؟"
        add("reel",heading,group)
    for f,count in Counter(r["family_hint"] for r in recent if r["family_hint"]).most_common(8):
        add("carousel",f"مقایسه قیمت و کارکرد آگهی‌های {f}",sorted([r for r in recent if r["family_hint"]==f],key=lambda r:r["price_toman"]))
    low=[r for r in recent if r["mileage_km"] is not None]
    add("reel","کم‌کارترین گزینه‌ها در آگهی‌های اخیر",sorted(low,key=lambda r:r["mileage_km"])[:12])
    add("reel","چند موتور با قیمت پایین‌تر در آگهی‌های اخیر",sorted(recent,key=lambda r:r["price_toman"])[:12])
    add("carousel","موتورهای مدل جدید در آگهی‌های اخیر",sorted([r for r in recent if r["year"] and 1300<=r["year"]<=1500],key=lambda r:r["year"],reverse=True)[:12])
    # Meaningful price differences, different family, both listed prices known.
    by_price=sorted(recent,key=lambda r:r["price_toman"])
    pairs=0
    for i,a in enumerate(by_price):
        if pairs>=4: break
        for b in by_price[i+1:i+12]:
            delta=b["price_toman"]-a["price_toman"]
            if delta>30_000_000: break
            if a["family_hint"] and b["family_hint"] and a["family_hint"]!=b["family_hint"] and delta<=30_000_000:
                before=len(result)
                add("reel",f"{a['family_hint']} یا {b['family_hint']} با اختلاف {delta/1e6:g} میلیون تومان؟",[a,b],2)
                if len(result)>before: pairs+=1; break
    changes=[]
    for r in recent:
        obs=state["observations"].get(r["token"],[])
        prev=next((x for x in reversed(obs[:-1]) if x["price_toman"] is not None and x["price_toman"]!=r["price_toman"]),None)
        if prev:
            changes.append({"token":r["token"],"old_price":prev["price_toman"],"new_price":r["price_toman"],
                            "old_observed_at":prev["observed_at"],"new_observed_at":r["observed_at"]})
    if changes: result.append({"format":"story","hook":"آگهی‌هایی که قیمت پیشنهادی‌شان تغییر کرده","changes":changes[:15],"note":"فقط تغییر ثبت‌شده برای همان شناسه؛ نشانه کاهش قیمت کل بازار نیست."})
    return result

def download_media(session,rows,folder,max_bytes,max_files):
    folder.mkdir(parents=True,exist_ok=True)
    manifest=[]; total=0; cached={}
    types={"image/jpeg":".jpg","image/png":".png","image/webp":".webp","image/avif":".avif"}
    for j in range(3):
        for r in rows:
            if len(r["image_urls"])<=j: continue
            url=r["image_urls"][j]
            if total>=max_bytes or len(cached)>=max_files: return manifest,total
            if not safe_image(url): continue
            if url in cached:
                manifest.append({"token":r["token"],"url":url,"file":cached[url]}); continue
            try:
                with session.get(url,timeout=(8,15),stream=True,allow_redirects=False,headers={"User-Agent":base.HEADERS["User-Agent"]}) as resp:
                    if resp.status_code in (401,403,429):
                        return manifest,total
                    ext=types.get(resp.headers.get("Content-Type","").split(";")[0].strip().lower())
                    if resp.status_code!=200 or not ext: continue
                    limit=min(3*1024*1024,max_bytes-total)
                    if resp.headers.get("Content-Length","").isdigit() and int(resp.headers["Content-Length"])>limit: continue
                    body=bytearray()
                    for chunk in resp.iter_content(64*1024):
                        body.extend(chunk)
                        if len(body)>limit: break
                    if not body or len(body)>limit: continue
                    name=f"{r['token']}_{j+1:02d}{ext}"
                    (folder/name).write_bytes(body)
                    cached[url]="photos/"+name; total+=len(body)
                    manifest.append({"token":r["token"],"url":url,"file":cached[url],"bytes":len(body)})
            except requests.RequestException: continue
            time.sleep(.25)
    return manifest,total

FIELDS=["token","title","source_url","observed_at","first_observed_at","city_code","city","district","family_hint","brand_raw","model_raw","price_toman","price_raw","price_evidence","mileage_km","mileage_raw","year","year_raw","color_raw","engine_capacity_raw","body_condition_raw","engine_condition_raw","gearbox_raw","insurance_raw","documents_raw","seller_type_raw","source_age_text","published_at_raw","description_mentions","description","specs","image_urls"]

def export(s, out, media_mb, media_files, counters, session):
    out.mkdir(parents=True,exist_ok=True)
    rows=sorted(s["listings"].values(),key=lambda r:r["observed_at"],reverse=True)
    write_jsonl(out/"listings.jsonl",rows)
    csv_rows(out/"listings.csv",rows,FIELDS)
    obs=[{"token":t,**r} for t,rr in s["observations"].items() for r in rr]
    csv_rows(out/"price_observations.csv",obs,["token","observed_at","price_toman","mileage_km","year","city_code","family_hint"])
    cut=(datetime.now(timezone.utc)-timedelta(days=3)).isoformat()
    fresh=[r for r in rows if r["observed_at"]>=cut]
    ideas=ideas_for(fresh,s)
    write_json(out/"content_ideas.json",ideas)
    # Select varied ads and prioritize first images of proposed comparisons.
    priority=[]
    idx={r["token"]:r for r in fresh}
    for idea in ideas:
        for t in idea.get("tokens",[]):
            if t not in priority: priority.append(t)
    selection=diverse([idx[t] for t in priority if t in idx]+[r for r in fresh if r["token"] not in priority],30)
    manifest,media_bytes=download_media(session,selection,out/"photos",int(media_mb*1024*1024),media_files) if media_mb>0 and not counters.get("source_stopped") else ([],0)
    write_json(out/"media_manifest.json",manifest)
    # The existing file has no source token. Keep separate; not valid per-listing history.
    legacy=Path("price_stats.json")
    legacy_count=0
    if legacy.exists():
        try:
            l=json.loads(legacy.read_text(encoding="utf-8"))
            filtered=[{"date":r.get("date"),"brand":clean(r.get("brand"),100),"title":clean(r.get("title"),250),
                       "price":r.get("price"),"mileage":r.get("mileage")} for r in l if isinstance(r,dict)]
            write_jsonl(out/"legacy_stats_unverified_identity.jsonl",filtered)
            legacy_count=len(filtered)
        except (ValueError,OSError,TypeError):
            print("[content] Legacy stats could not be read")
    summary={"run_at":iso(),**counters,"total_unique_listings":len(rows),"observed_in_last_3_days":len(fresh),
             "price_observations":len(obs),"idea_count":len(ideas),"downloaded_photos":len({m["file"] for m in manifest}),
             "media_megabytes":round(media_bytes/1024/1024,2),"legacy_stats_rows":legacy_count,
             "coverage":{k:sum(r.get(k) is not None and r.get(k)!=[] and r.get(k)!="" for r in rows)
                         for k in ("price_toman","year","mileage_km","family_hint","brand_raw","description","image_urls","district")},
             "warning":"این داده‌ها نمونه آگهی‌های مشاهده‌شده‌اند، قیمت پیشنهادی و تاریخ مشاهده‌اند، فروش/موجودی یا صحت ادعاها تأیید نشده است."}
    write_json(out/"summary.json",summary)
    print(json.dumps(summary,ensure_ascii=False))

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--cities",default=os.getenv("CONTENT_CITY_CODES","1"))
    p.add_argument("--pages",type=int,default=8)
    p.add_argument("--max-details",type=int,default=100)
    p.add_argument("--refresh",type=int,default=20)
    p.add_argument("--pause",type=float,default=1.5)
    p.add_argument("--days",type=int,default=60)
    p.add_argument("--max-records",type=int,default=18000)
    p.add_argument("--media-mb",type=float,default=12)
    p.add_argument("--media-files",type=int,default=36)
    p.add_argument("--state",type=Path,default=Path("content_state/state.json.gz"))
    p.add_argument("--out",type=Path,default=Path("content_export"))
    a=p.parse_args()
    cities=list(dict.fromkeys(int(c.strip()) for c in a.cities.split(",") if c.strip()))
    if not cities or min(cities)<=0 or not 1<=a.pages<=10 or not 1<=a.max_details<=200 or not 0<=a.refresh<=200 or a.pause<1 or a.days<1 or a.max_records<1 or not 0<=a.media_mb<=60 or not 0<=a.media_files<=100:
        p.error("Invalid collection limits")
    s=load_state(a.state); session=requests.Session()
    counters={"search_rows":0,"detail_attempts":0,"new":0,"refreshed":0,"detail_failed":0,"source_stopped":False}
    now=iso()
    new_groups=[]; refresh_groups=[]
    try:
        for city in cities:
            rows=discover(session,city,a.pages,max(2,a.pause))
            counters["search_rows"]+=len(rows)
            fresh=[]; revisit=[]
            for l in rows:
                t=l["token"]; prior=s["listings"].get(t)
                if not prior: fresh.append((city,l))
                elif prior["observed_at"][:10]!=now[:10]: revisit.append((city,l))
            # Also check older saved listings occasionally, even if they fell outside current search pages.
            found={l["token"] for l in rows}
            older=sorted([r for r in s["listings"].values() if r["city_code"]==city and r["token"] not in found and r["observed_at"][:10]!=now[:10]],key=lambda r:r["observed_at"])
            revisit = [(city,{"token":r["token"],"title":r["title"],"thumb":""}) for r in older[:max(1,a.refresh//3)]] + revisit
            new_groups.append(fresh); refresh_groups.append(revisit)
        if not counters["search_rows"]: raise StopSource("No search results; check endpoint or network")
        def weave(groups):
            while any(groups):
                for g in groups:
                    if g: yield g.pop(0)
        new=list(weave(new_groups)); refresh=list(weave(refresh_groups)); reserve=min(a.refresh,len(refresh),max(0,a.max_details//3))
        queue=new[:a.max_details-reserve]+refresh[:reserve]
        if len(queue)<a.max_details: queue+=refresh[reserve:reserve+a.max_details-len(queue)]
        seen=set(); consecutive_failures=0
        for city,l in queue:
            t=l["token"]
            if t in seen: continue
            seen.add(t); counters["detail_attempts"]+=1
            r=detail(session,l,city,iso())
            if r:
                old=t in s["listings"]; update(s,r); counters["refreshed" if old else "new"]+=1
                consecutive_failures=0
            else:
                counters["detail_failed"]+=1; consecutive_failures+=1
                if consecutive_failures>=10: raise StopSource("10 detail failures in a row")
            time.sleep(a.pause)
    except StopSource as e:
        counters["source_stopped"]=True
        print("[content]",e)
    prune(s,a.days,a.max_records)
    save_state(a.state,s)
    export(s,a.out,a.media_mb,a.media_files,counters,session)
    if counters["source_stopped"] or counters["detail_attempts"] and not (counters["new"]+counters["refreshed"]):
        raise SystemExit(2)

if __name__=="__main__": main()
