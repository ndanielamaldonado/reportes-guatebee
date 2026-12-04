"""Diagnóstico de acceso a la API de Meta (no escribe nada). Se corre a mano desde Actions."""
import datetime as dt
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import update as u  # noqa: E402


def show(label, fn):
    try:
        r = fn()
        s = json.dumps(r, ensure_ascii=False)
        print(f"OK  {label}: {s[:600]}")
        return r
    except Exception as e:
        print(f"ERR {label}: {e}")
        return None


show("versión", lambda: u.GRAPH)
show("me", lambda: u.graph("me", fields="id,name"))
show("permisos", lambda: [p["permission"] for p in u.graph("me/permissions").get("data", []) if p.get("status") == "granted"])
show("páginas del usuario", lambda: u.graph("me/accounts", fields="id,name,instagram_business_account"))
show("página (token usuario)", lambda: u.graph(u.FB_PAGE, fields="id,name,instagram_business_account"))
pt = u.page_token()
print("token de página distinto al de usuario:", pt != u.TOKEN)
pg = show("página (token página)", lambda: u.graph(u.FB_PAGE, token=pt, fields="id,name,instagram_business_account,followers_count"))
ig_id = ((pg or {}).get("instagram_business_account") or {}).get("id")
print("IG configurado:", u.IG_ACCOUNT, "| IG según la página:", ig_id)
for igx in {u.IG_ACCOUNT, ig_id} - {None}:
    show(f"IG {igx} perfil", lambda: u.graph(igx, fields="username,followers_count,media_count"))
    show(f"IG {igx} perfil (token página)", lambda: u.graph(igx, token=pt, fields="username,followers_count"))

end = dt.datetime.now(u.TZ).date()
start = end - dt.timedelta(days=3)
for metric in ["page_follows", "page_daily_follows_unique", "page_daily_unfollows_unique", "page_daily_follows",
               "page_impressions_unique", "page_total_media_view_unique", "page_media_view",
               "page_post_engagements", "page_views_total", "page_fans", "page_fan_adds_unique"]:
    def f(metric=metric):
        b = u.graph(f"{u.FB_PAGE}/insights", token=pt, metric=metric, period="day", since=u.ts(start), until=u.ts(end))
        return [(r.get("name"), r.get("period"), [v.get("value") for v in r.get("values", [])]) for r in b.get("data", [])]
    show(f"FB {metric}", f)
show("FB posts", lambda: [p.get("created_time") for p in u.graph(f"{u.FB_PAGE}/posts", token=pt, limit=3, fields="id,created_time").get("data", [])])
show("anuncios con creativo", lambda: u.graph(f"act_{u.ACCOUNT_ID}/ads", limit=2,
                                               fields="id,name,creative{object_type,thumbnail_url,instagram_permalink_url,video_id}"))
