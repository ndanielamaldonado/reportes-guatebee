"""Actualiza data.json con los resultados de Guatebee directamente desde la API de Meta (Graph API).

Se ejecuta con GitHub Actions. Necesita el secreto META_ACCESS_TOKEN: un token de usuario del sistema
(Business Manager) con permisos ads_read, read_insights, pages_read_engagement, pages_show_list,
instagram_basic e instagram_manage_insights.

Protecciones:
- Si el token no funciona, el script termina con error y NO toca data.json (la acción falla y GitHub avisa por correo).
- Si un mes falla o vuelve todo en cero cuando antes tenía datos, se conserva la versión anterior de ese mes.
- Solo se reconstruyen el mes en curso, el anterior y los que estén incompletos o vacíos; los meses cerrados se conservan.
"""
import calendar
import datetime as dt
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

ACCOUNT_ID = "798050121603811"
START_MONTH = (2026, 8)
TZ = dt.timezone(dt.timedelta(hours=-6))  # America/Guatemala, sin horario de verano
IG_ACCOUNT = "17841405733522791"
FB_PAGE = "1711394962462292"
GRAPH = "https://graph.facebook.com/" + os.environ.get("META_GRAPH_VERSION", "v23.0")
MESES = ["Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto",
         "Septiembre", "Octubre", "Noviembre", "Diciembre"]
CONV = "onsite_conversion.messaging_conversation_started_7d"
DATA_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data.json")
TOKEN = os.environ.get("META_ACCESS_TOKEN", "")
PAGE_TOKEN = None


class MetaError(RuntimeError):
    pass


def graph(path, token=None, **params):
    params["access_token"] = token or TOKEN
    url = f"{GRAPH}/{path}?" + urllib.parse.urlencode(params)
    for intento in range(3):
        try:
            with urllib.request.urlopen(url, timeout=120) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            try:
                err = json.load(e).get("error", {})
            except Exception:
                err = {"message": str(e)}
            # 4/17/32/613 = límites de uso: espera y reintenta
            if err.get("code") in (4, 17, 32, 613) and intento < 2:
                time.sleep(30 * (intento + 1))
                continue
            raise MetaError(f"{path}: {err.get('message', e)} (código {err.get('code')})")
        except urllib.error.URLError as e:
            if intento < 2:
                time.sleep(10)
                continue
            raise MetaError(f"{path}: {e}")


def graph_all(path, token=None, max_pages=50, stop=None, **params):
    """Recorre la paginación de Graph y devuelve todas las filas de 'data'."""
    rows, body = [], graph(path, token=token, **params)
    for _ in range(max_pages):
        page = body.get("data", [])
        rows.extend(page)
        if stop and page and stop(page[-1]):
            break
        nxt = body.get("paging", {}).get("next")
        if not nxt:
            break
        with urllib.request.urlopen(nxt, timeout=120) as r:
            body = json.load(r)
    return rows


def ts(d):
    """Medianoche de Guatemala del día d, en segundos Unix."""
    return int(dt.datetime(d.year, d.month, d.day, tzinfo=TZ).timestamp())


def act(row, kind):
    for a in row.get("actions") or []:
        if a.get("action_type") == kind:
            return n(a.get("value"))
    return None


def month_range(y, m, until):
    start = dt.date(y, m, 1)
    last = dt.date(y, m, calendar.monthrange(y, m)[1])
    end = min(last, until)
    partial = end < last or end >= dt.datetime.now(TZ).date()  # el día de hoy aún no termina
    return start, end, partial


# ---------------------------------------------------------------- Pauta (Meta Ads)

def ads_insights(df, dt_, fields, **kw):
    return graph_all(f"act_{ACCOUNT_ID}/insights", fields=",".join(fields),
                     time_range=json.dumps({"since": df, "until": dt_}), limit=500, **kw)


def build_month(y, m, until):
    start, end, partial = month_range(y, m, until)
    df, dt_ = start.isoformat(), end.isoformat()

    t = (ads_insights(df, dt_, ["spend", "impressions", "reach", "clicks", "inline_link_clicks",
                                "frequency", "actions"]) or [{}])[0]
    spend, imp, clk = n(t.get("spend")), n(t.get("impressions")), n(t.get("clicks"))
    totals = {
        "spend": round(spend, 2), "impressions": int(imp), "reach": int(n(t.get("reach"))), "clicks": int(clk),
        "link_clicks": int(n(t.get("inline_link_clicks"))), "ctr": round(clk / imp, 4) if imp else 0.0,
        "cpc": round(spend / clk, 4) if clk else 0.0, "cpm": round(spend / imp * 1000, 4) if imp else 0.0,
        "frequency": round(n(t.get("frequency")), 4), "leads": int(act(t, "lead") or 0),
        "conversations": int(act(t, CONV) or 0), "engagement": int(act(t, "post_engagement") or 0),
    }

    camps = []
    for r in ads_insights(df, dt_, ["campaign_name", "objective", "spend", "impressions", "reach", "clicks",
                                    "actions"], level="campaign"):
        if n(r.get("spend")) < 0.05:
            continue
        imp_c, clk_c, conv = n(r.get("impressions")), n(r.get("clicks")), act(r, CONV)
        camps.append({
            "name": r.get("campaign_name"), "objective": r.get("objective"),
            "spend": round(n(r.get("spend")), 2), "impressions": int(imp_c), "reach": int(n(r.get("reach"))),
            "clicks": int(clk_c), "ctr": round(clk_c / imp_c, 4) if imp_c else 0.0,
            "conversations": int(conv) if conv is not None else None,
            "engagement": int(act(r, "post_engagement") or 0),
        })

    daily = []
    for r in ads_insights(df, dt_, ["spend", "impressions", "clicks", "actions"], time_increment=1):
        daily.append({"date": r.get("date_start"), "spend": round(n(r.get("spend")), 2),
                      "impressions": int(n(r.get("impressions"))), "clicks": int(n(r.get("clicks"))),
                      "conversations": int(act(r, CONV) or 0)})
    daily.sort(key=lambda d: d["date"])

    rows = [r for r in ads_insights(df, dt_, ["ad_id", "ad_name", "campaign_name", "spend", "impressions",
                                              "clicks", "actions"], level="ad") if n(r.get("spend")) >= 0.05]
    creatives = {}
    ids = [r["ad_id"] for r in rows if r.get("ad_id")]
    for i in range(0, len(ids), 50):
        try:
            rows_c = graph_all(f"act_{ACCOUNT_ID}/ads", limit=50,
                               filtering=json.dumps([{"field": "id", "operator": "IN", "value": ids[i:i + 50]}]),
                               fields="id,creative{object_type,thumbnail_url,instagram_permalink_url,video_id}")
            for v in rows_c:
                creatives[v["id"]] = v.get("creative") or {}
        except MetaError as e:
            print(f"Creativos {y}-{m:02d}: {e}", file=sys.stderr)
    ads = []
    for r in rows:
        c = creatives.get(r.get("ad_id"), {})
        imp_a, clk_a, conv = n(r.get("impressions")), n(r.get("clicks")), act(r, CONV)
        video = (c.get("object_type") or "").upper() == "VIDEO" or bool(c.get("video_id"))
        ads.append({
            "name": r.get("ad_name"), "campaign": r.get("campaign_name"),
            "spend": round(n(r.get("spend")), 2), "impressions": int(imp_a), "clicks": int(clk_a),
            "ctr": round(clk_a / imp_a, 4) if imp_a else 0.0,
            "conversations": int(conv) if conv is not None else None,
            "format": "video" if video else "imagen",
            "permalink": c.get("instagram_permalink_url"), "thumbnail": c.get("thumbnail_url"),
        })
    ads.sort(key=lambda a: -a["spend"])
    if len(ads) > 10:
        rest = ads[9:]
        imp = sum(a["impressions"] for a in rest)
        clk = sum(a["clicks"] for a in rest)
        camps_rest = {a["campaign"] for a in rest}
        ads = ads[:9] + [{
            "name": f"Otros {len(rest)} anuncios", "campaign": camps_rest.pop() if len(camps_rest) == 1 else "Varias campañas",
            "spend": round(sum(a["spend"] for a in rest), 2), "impressions": imp, "clicks": clk,
            "ctr": clk / imp if imp else 0, "conversations": sum(a["conversations"] or 0 for a in rest),
            "format": None, "permalink": None, "thumbnail": None,
        }]

    return {
        "label": f"{MESES[m-1]} {y}", "partial": partial, "through": dt_ if partial else None,
        "totals": totals, "campaigns": camps, "ads": ads, "daily": daily,
    }


def n(v):
    try:
        return float(v) if v is not None else 0.0
    except (TypeError, ValueError):
        return 0.0


def money(v):
    return f"${v:,.2f}"


def pct(v):
    return f"{v*100:.1f}%"



def cpc(t):
    return t["spend"] / t["conversations"] if t.get("conversations") else None


def insights(cur, prev):
    t = cur["totals"]
    c = cpc(t)
    wins, watch, nxt = [], [], []
    en_curso = f" (en curso, datos al {int(cur['through'][8:])})" if cur["partial"] else ""
    summary = f"{cur['label']}{en_curso}: {t['conversations']:,} conversaciones iniciadas con {money(t['spend'])} de inversión"
    if c is not None:
        summary += f", a {money(c)} por conversación"
    pc = cpc(prev["totals"]) if prev else None
    if c is not None and pc:
        ch = (c - pc) / pc
        summary += f" ({'mejor' if ch < 0 else 'peor'} que {prev['label'].split()[0].lower()}: {money(pc)})."
        if ch <= -0.05:
            wins.append(f"El costo por conversación bajó {abs(ch)*100:.0f}%: de {money(pc)} a {money(c)}.")
        elif ch >= 0.10:
            watch.append(f"El costo por conversación subió {ch*100:.0f}%: de {money(pc)} a {money(c)}.")
    else:
        summary += "."

    ranked = [x for x in cur["campaigns"] if (x.get("conversations") or 0) >= 5]
    ranked.sort(key=lambda x: x["spend"] / x["conversations"])
    if ranked:
        b = ranked[0]
        wins.append(f"“{b['name']}” es la campaña más eficiente: {money(b['spend']/b['conversations'])} por conversación ({b['conversations']} conversaciones).")
    good_ads = [a for a in cur["ads"] if a.get("permalink") and (a.get("conversations") or 0) >= 5]
    good_ads.sort(key=lambda a: a["spend"] / a["conversations"])
    if good_ads:
        a = good_ads[0]
        wins.append(f"El mejor anuncio es “{a['name']}”: {a['conversations']} conversaciones a {money(a['spend']/a['conversations'])} cada una.")

    worst = None
    if c:
        for x in sorted(cur["campaigns"], key=lambda x: -x["spend"]):
            conv = x.get("conversations") or 0
            cost = x["spend"] / conv if conv else None
            if x["spend"] >= 5 and (cost is None or cost >= 1.5 * c):
                worst = x
                watch.append(
                    f"“{x['name']}” gastó {money(x['spend'])} y generó {conv} conversaciones"
                    + (f" ({money(cost)} cada una, {cost/c:.1f} veces el promedio)." if cost else ".")
                )
                break
    if prev and prev["totals"]["ctr"] and t["ctr"]:
        d = (t["ctr"] - prev["totals"]["ctr"]) / prev["totals"]["ctr"]
        if d <= -0.10:
            watch.append(f"El CTR bajó de {pct(prev['totals']['ctr'])} a {pct(t['ctr'])}.")
        elif d >= 0.10:
            wins.append(f"El CTR subió de {pct(prev['totals']['ctr'])} a {pct(t['ctr'])}.")
    if t["frequency"] >= 2.5:
        watch.append(f"La frecuencia está en {t['frequency']:.1f}: la audiencia ve los mismos anuncios varias veces.")

    if worst and ranked and ranked[0]["name"] != worst["name"]:
        nxt.append(f"Mover presupuesto de “{worst['name']}” a “{ranked[0]['name']}”, o pausar sus anuncios de bajo rendimiento.")
    elif ranked:
        nxt.append(f"Escalar el presupuesto de “{ranked[0]['name']}” mientras mantenga el costo por conversación.")
    if t["frequency"] >= 2.5 or any("CTR bajó" in w for w in watch):
        nxt.append("Renovar creativos para bajar la frecuencia y recuperar el CTR.")
    if good_ads:
        nxt.append(f"Hacer nuevas piezas con el estilo de “{good_ads[0]['name']}”.")

    return {"summary": summary, "wins": wins[:3], "watch": watch[:3], "next": nxt[:3]}


# ---------------------------------------------------------------- Orgánico (Instagram)

IG_DAY_METRICS = ["reach", "views", "total_interactions", "likes", "comments", "saves", "shares", "profile_links_taps"]


def ig_day(d):
    """Totales de Instagram de un día (hora de Guatemala)."""
    nxt = d + dt.timedelta(days=1)
    metrics = IG_DAY_METRICS
    for intento in range(2):
        try:
            body = graph(f"{IG_ACCOUNT}/insights", metric=",".join(metrics), metric_type="total_value",
                         period="day", since=ts(d), until=ts(nxt))
            break
        except MetaError:
            if intento:
                raise
            metrics = IG_DAY_METRICS[:-1]  # algunas cuentas no devuelven profile_links_taps
    out = {k: 0 for k in IG_DAY_METRICS}
    for row in body.get("data", []):
        out[row.get("name")] = int(n((row.get("total_value") or {}).get("value")))
    return out


def ig_media(since):
    """Publicaciones del perfil desde 'since' (fecha), más recientes primero."""
    rows = graph_all(f"{IG_ACCOUNT}/media", limit=50,
                     fields="id,timestamp,media_type,media_product_type,caption,permalink,media_url,thumbnail_url,"
                            "like_count,comments_count",
                     stop=lambda r: (r.get("timestamp") or "")[:10] < since.isoformat())
    out = []
    for r in rows:
        if (r.get("timestamp") or "")[:10] < since.isoformat():
            continue
        ins = {}
        for metrics in ("reach,views,saved,shares,total_interactions", "reach,saved,shares,total_interactions"):
            try:
                body = graph(f"{r['id']}/insights", metric=metrics)
                ins = {x["name"]: int(n((x.get("values") or [{}])[0].get("value"))) for x in body.get("data", [])}
                break
            except MetaError:
                continue
        r["_ins"] = ins
        out.append(r)
    return out


def build_ig_month(y, m, until, new_followers, media):
    start, end, partial = month_range(y, m, until)
    dt_ = end.isoformat()

    daily, tot = [], {k: 0 for k in IG_DAY_METRICS}
    d = start
    while d <= end:
        v = ig_day(d)
        for k in tot:
            tot[k] += v[k]
        ds = d.isoformat()
        daily.append({"date": ds, "reach": v["reach"], "views": v["views"],
                      "interactions": v["total_interactions"], "new_followers": new_followers.get(ds)})
        d += dt.timedelta(days=1)
    nf_days = [x["new_followers"] for x in daily if x["new_followers"] is not None]
    reach_days = [x["reach"] for x in daily]

    posts = []
    for r in media:
        tsd = (r.get("timestamp") or "")[:10]
        if not tsd.startswith(f"{y}-{m:02d}") or (r.get("media_product_type") or "").upper() in ("AD", "STORY"):
            continue
        ins = r.get("_ins", {})
        cap = (r.get("caption") or "").strip().split("\n")[0]
        reach = ins.get("reach", 0)
        eng = ins.get("total_interactions", 0)
        mtype = (r.get("media_type") or "").upper()
        posts.append({
            "date": tsd, "type": {"VIDEO": "reel", "REEL": "reel", "CAROUSEL_ALBUM": "carrusel"}.get(mtype, "imagen"),
            "caption": short(cap, 110), "permalink": r.get("permalink"),
            "image": r.get("thumbnail_url") or (r.get("media_url") if mtype != "VIDEO" else None),
            "reach": reach, "views": ins.get("views", 0), "engagement": eng,
            "likes": int(n(r.get("like_count"))), "comments": int(n(r.get("comments_count"))),
            "saves": ins.get("saved", 0), "shares": ins.get("shares", 0),
            "eng_rate": eng / reach if reach else 0,
        })
    posts.sort(key=lambda p: -p["reach"])
    pr = sum(p["reach"] for p in posts)
    totals = {
        "reach_avg": round(sum(reach_days) / len(reach_days)) if reach_days else 0,
        "reach_peak": max(reach_days) if reach_days else 0,
        "views": tot["views"], "interactions": tot["total_interactions"],
        "likes": tot["likes"], "comments": tot["comments"], "saves": tot["saves"], "shares": tot["shares"],
        "profile_taps": tot["profile_links_taps"],
        "new_followers": sum(nf_days) if nf_days else None, "new_followers_days": len(nf_days),
        "posts": len(posts), "post_eng_rate": (sum(p["engagement"] for p in posts) / pr) if pr else None,
    }
    return {"label": f"{MESES[m-1]} {y}", "partial": partial, "through": dt_ if partial else None,
            "days": len(daily), "totals": totals, "daily": daily, "posts": posts}


def short(txt, k):
    txt = (txt or "").rstrip("…")
    if len(txt) <= k:
        return txt
    return txt[:k].rsplit(" ", 1)[0].rstrip(",.;:") + "…"


def ig_insights(cur, prev):
    t = cur["totals"]
    wins, watch, nxt = [], [], []
    en_curso = f" (en curso, datos al {int(cur['through'][8:])})" if cur["partial"] else ""
    summary = (f"{cur['label']}{en_curso}: {t['posts']} publicaciones, alcance promedio de {t['reach_avg']:,} cuentas "
               f"al día y {t['interactions']:,} interacciones")
    if t["new_followers"] is not None and t["new_followers_days"] >= cur["days"] - 2:
        summary += f"; {t['new_followers']:,} seguidores nuevos"
    summary += "."
    if prev:
        p = prev["totals"]
        if p["reach_avg"]:
            ch = (t["reach_avg"] - p["reach_avg"]) / p["reach_avg"]
            if ch >= 0.10:
                wins.append(f"El alcance promedio diario subió {ch*100:.0f}% (de {p['reach_avg']:,} a {t['reach_avg']:,} cuentas).")
            elif ch <= -0.10:
                watch.append(f"El alcance promedio diario bajó {abs(ch)*100:.0f}% (de {p['reach_avg']:,} a {t['reach_avg']:,} cuentas).")
        pi = p["interactions"] / max(prev["days"], 1)
        ci = t["interactions"] / max(cur["days"], 1)
        if pi and (ci - pi) / pi >= 0.15:
            wins.append(f"Las interacciones por día subieron de {pi:.1f} a {ci:.1f}.")
        elif pi and (ci - pi) / pi <= -0.15:
            watch.append(f"Las interacciones por día bajaron de {pi:.1f} a {ci:.1f}.")
    peak = max(cur["daily"], key=lambda x: x["reach"]) if cur["daily"] else None
    if peak and t["reach_avg"] and peak["reach"] >= 2.5 * t["reach_avg"]:
        watch.append(f"El pico de alcance fue el {int(peak['date'][8:])} ({peak['reach']:,} cuentas). Si coincide con más pauta, parte de ese alcance viene de los anuncios.")
    if cur["posts"]:
        best = max(cur["posts"], key=lambda x: x["engagement"])
        wins.append(f"La publicación con más interacción: “{short(best['caption'], 60)}” ({best['engagement']} interacciones, {best['reach']:,} de alcance).")
        sv = sorted(cur["posts"], key=lambda x: -(x["saves"] + x["shares"]))[0]
        if sv["saves"] + sv["shares"] >= 5:
            nxt.append(f"Hacer más contenido como “{short(sv['caption'], 50)}”: fue la más guardada y compartida ({sv['saves']} guardados, {sv['shares']} compartidos).")
    if t["post_eng_rate"] is not None and t["post_eng_rate"] < 0.02:
        watch.append(f"La tasa de interacción por publicación es de {t['post_eng_rate']*100:.1f}%: la gente ve el contenido pero interactúa poco.")
        nxt.append("Agregar preguntas, encuestas o llamados a guardar/compartir en los textos para subir la interacción.")
    if t["posts"] and cur["days"] and t["posts"] / cur["days"] * 7 < 3:
        nxt.append(f"Subir la frecuencia de publicación: van {t['posts']} publicaciones en {cur['days']} días.")
    if not any("reel" == p_["type"] for p_ in cur["posts"]):
        nxt.append("Probar reels: este mes todas las publicaciones fueron imágenes, y los reels suelen alcanzar a más gente nueva.")
    return {"summary": summary, "wins": wins[:3], "watch": watch[:3], "next": nxt[:3]}


# ---------------------------------------------------------------- Orgánico (Facebook)

# Meta ha ido renombrando métricas de página; se prueba cada nombre en orden.
FB_METRICS = {
    "followers": ["page_follows"],
    "new_followers": ["page_daily_follows_unique"],
    "unfollows": ["page_daily_unfollows_unique"],
    "reach": ["page_impressions_unique", "page_total_media_view_unique"],
    "engagements": ["page_post_engagements"],
    "page_views": ["page_views_total"],
}


def page_token():
    global PAGE_TOKEN
    if PAGE_TOKEN is None:
        try:
            PAGE_TOKEN = graph(FB_PAGE, fields="access_token").get("access_token") or TOKEN
        except MetaError as e:
            print(f"Token de página: {e}", file=sys.stderr)
            PAGE_TOKEN = TOKEN
    return PAGE_TOKEN


def fb_series(names, start, end):
    """Serie diaria {fecha: valor} de una métrica de página."""
    for name in names:
        try:
            body = graph(f"{FB_PAGE}/insights", token=page_token(), metric=name, period="day",
                         since=ts(start), until=ts(end + dt.timedelta(days=1)))
        except MetaError as e:
            print(f"Facebook métrica {name}: {e}", file=sys.stderr)
            continue
        out = {}
        for row in body.get("data", []):
            for v in row.get("values", []):
                # end_time marca el final del día: el valor corresponde al día anterior
                day = (dt.datetime.fromisoformat(v["end_time"].replace("+0000", "+00:00")).astimezone(TZ)
                       - dt.timedelta(hours=1)).date().isoformat()
                out[day] = int(n(v.get("value"))) if not isinstance(v.get("value"), dict) else 0
        if out:
            return out
    return None


def build_fb_month(y, m, until):
    start, end, partial = month_range(y, m, until)
    dt_ = end.isoformat()
    series = {k: fb_series(v, start, end) for k, v in FB_METRICS.items()}
    if all(s is None for s in series.values()):
        raise MetaError("ninguna métrica de la página respondió")
    daily, d = [], start
    while d <= end:
        ds = d.isoformat()
        daily.append({k: (series[k] or {}).get(ds, 0) for k in FB_METRICS} | {"date": ds})
        d += dt.timedelta(days=1)
    daily = [{"date": x["date"], **{k: x[k] for k in FB_METRICS}} for x in daily]

    posts = []
    rows = graph_all(f"{FB_PAGE}/posts", token=page_token(), since=ts(start), until=ts(end + dt.timedelta(days=1)),
                     limit=50, fields="id,created_time,message,permalink_url,full_picture,shares,"
                                      "reactions.summary(total_count).limit(0),comments.summary(total_count).limit(0)")
    for r in rows:
        tsd = (r.get("created_time") or "")[:10]
        if not tsd.startswith(f"{y}-{m:02d}"):
            continue
        ins = {}
        for metrics in ("post_impressions_unique,post_clicks", "post_total_media_view_unique,post_clicks", "post_clicks"):
            try:
                body = graph(f"{r['id']}/insights", token=page_token(), metric=metrics)
                ins = {x["name"]: int(n((x.get("values") or [{}])[0].get("value"))) for x in body.get("data", [])}
                break
            except MetaError:
                continue
        reach = ins.get("post_impressions_unique", ins.get("post_total_media_view_unique", 0))
        reactions = int(n(((r.get("reactions") or {}).get("summary") or {}).get("total_count")))
        comments = int(n(((r.get("comments") or {}).get("summary") or {}).get("total_count")))
        shares = int(n((r.get("shares") or {}).get("count")))
        clicks = ins.get("post_clicks", 0)
        eng = reactions + comments + shares + clicks
        cap = (r.get("message") or "").strip().replace("\n", " ")
        posts.append({"date": tsd, "type": "post", "caption": short(cap, 110),
                      "permalink": r.get("permalink_url"), "image": r.get("full_picture"), "reach": reach,
                      "engagement": eng, "reactions": reactions, "comments": comments, "clicks": clicks,
                      "eng_rate": eng / reach if reach else 0})
    posts.sort(key=lambda p: -p["reach"])
    reach_days = [x["reach"] for x in daily]
    pr = sum(p["reach"] for p in posts)
    fol = [x["followers"] for x in daily if x["followers"]]
    totals = {
        "followers": fol[-1] if fol else None, "followers_start": fol[0] if fol else None,
        "new_followers": sum(x["new_followers"] for x in daily), "unfollows": sum(x["unfollows"] for x in daily),
        "reach_avg": round(sum(reach_days) / len(reach_days)) if reach_days else 0,
        "reach_peak": max(reach_days) if reach_days else 0,
        "engagements": sum(x["engagements"] for x in daily), "page_views": sum(x["page_views"] for x in daily),
        "posts": len(posts), "post_clicks": sum(p["clicks"] for p in posts),
        "post_reach_avg": round(pr / len(posts)) if posts else 0,
        "post_eng_rate": (sum(p["engagement"] for p in posts) / pr) if pr else None,
    }
    return {"label": f"{MESES[m-1]} {y}", "partial": partial, "through": dt_ if partial else None,
            "days": len(daily), "totals": totals, "daily": daily, "posts": posts}


def fb_insights(cur, prev):
    t = cur["totals"]
    wins, watch, nxt = [], [], []
    en_curso = f" (en curso, datos al {int(cur['through'][8:])})" if cur["partial"] else ""
    net = t["new_followers"] - t["unfollows"]
    summary = (f"{cur['label']}{en_curso}: la página ganó {net:+,} seguidores netos ({t['new_followers']} nuevos, "
               f"{t['unfollows']} dejaron de seguir), con {t['posts']} publicaciones y un alcance promedio de "
               f"{t['reach_avg']:,} personas al día.")
    if prev:
        p = prev["totals"]
        rn = t["new_followers"] / max(cur["days"], 1)
        rp = p["new_followers"] / max(prev["days"], 1)
        if rp and (rn - rp) / rp >= 0.15:
            wins.append(f"Los seguidores nuevos por día subieron de {rp:.1f} a {rn:.1f}.")
        elif rp and (rn - rp) / rp <= -0.15:
            watch.append(f"Los seguidores nuevos por día bajaron de {rp:.1f} a {rn:.1f}.")
        if p["post_reach_avg"]:
            ch = (t["post_reach_avg"] - p["post_reach_avg"]) / p["post_reach_avg"]
            if ch >= 0.10:
                wins.append(f"Cada publicación alcanzó en promedio {t['post_reach_avg']:,} personas ({ch*100:.0f}% más que el mes anterior).")
            elif ch <= -0.10:
                watch.append(f"El alcance promedio por publicación bajó {abs(ch)*100:.0f}%: de {p['post_reach_avg']:,} a {t['post_reach_avg']:,} personas.")
    if cur["posts"]:
        best = max(cur["posts"], key=lambda x: (x["engagement"] + x["clicks"], x["reach"]))
        wins.append(f"La publicación que más movió: “{short(best['caption'], 60)}” ({best['reach']:,} de alcance, {best['clicks']} clics).")
    if t["post_eng_rate"] is not None and t["post_eng_rate"] < 0.01:
        watch.append(f"Las publicaciones tienen poca interacción ({t['post_eng_rate']*100:.1f}% del alcance). La interacción de la página viene sobre todo de los anuncios.")
        nxt.append("Probar publicaciones con pregunta directa, encuestas o videos cortos para generar comentarios.")
    peak = max(cur["daily"], key=lambda x: x["reach"]) if cur["daily"] else None
    if peak and t["reach_avg"] and peak["reach"] >= 2 * t["reach_avg"]:
        watch.append(f"El pico de alcance fue el {int(peak['date'][8:])} ({peak['reach']:,} personas); el alcance de la página incluye lo que traen los anuncios.")
    recs = [x for x in cur["posts"] if "recuerdo" in (x["caption"] or "").lower() or "invitados" in (x["caption"] or "").lower()]
    if recs and max(recs, key=lambda x: x["clicks"])["clicks"] >= 10:
        r = max(recs, key=lambda x: x["clicks"])
        nxt.append(f"Repetir contenido de recuerdos para eventos: “{short(r['caption'], 45)}” generó {r['clicks']} clics.")
    if t["posts"] and cur["days"] and t["posts"] / cur["days"] * 7 < 3:
        nxt.append(f"Publicar más seguido: van {t['posts']} publicaciones en {cur['days']} días.")
    return {"summary": summary, "wins": wins[:3], "watch": watch[:3], "next": nxt[:3]}


# ---------------------------------------------------------------- Armado y protecciones

def is_empty(entry, kind):
    """True si un mes quedó vacío (todo en cero), como pasó cuando Windsor dejó de responder."""
    if not entry:
        return True
    t = entry.get("totals", {})
    if kind == "paid":
        return not (t.get("impressions") or t.get("spend"))
    if kind == "ig":
        return not (t.get("reach_avg") or t.get("views") or t.get("interactions"))
    return not (t.get("reach_avg") or t.get("followers") or t.get("engagements"))


def needs_rebuild(k, old, kind, recent):
    e = old.get(k)
    return k in recent or e is None or e.get("partial") or is_empty(e, kind)


def rebuild(keys, old, kind, recent, build, make_insights, label):
    """Reconstruye los meses que hacen falta; si algo falla o sale vacío, conserva el anterior."""
    months, prev = {}, None
    for y, m in keys:
        k = f"{y}-{m:02d}"
        e = old.get(k)
        if needs_rebuild(k, old, kind, recent):
            try:
                new = build(y, m)
                if is_empty(new, kind) and e and not is_empty(e, kind):
                    print(f"{label} {k}: la API devolvió todo en cero; se conserva el dato anterior.", file=sys.stderr)
                else:
                    new["insights"] = make_insights(new, prev)
                    e = new
            except Exception as ex:
                print(f"{label} {k}: {ex}", file=sys.stderr)
        if e is None:
            continue
        months[k] = e
        prev = e
    return months


def update_organic(data, keys, recent, now, until):
    org = data.get("organic") or {}
    igd = org.get("instagram") or {}
    history = {k: v for k, v in igd.get("follower_history", {}).items() if v}
    new_f = igd.get("new_followers", {})
    try:
        info = graph(IG_ACCOUNT, fields="username,followers_count,media_count")
        if info.get("followers_count"):
            igd["username"] = info.get("username")
            igd["followers"] = int(n(info.get("followers_count")))
            igd["media_count"] = int(n(info.get("media_count")))
            igd["as_of"] = now.isoformat()
            history[now.isoformat()] = igd["followers"]
        since = max(until - dt.timedelta(days=29), dt.date(*START_MONTH, 1))
        body = graph(f"{IG_ACCOUNT}/insights", metric="follower_count", period="day",
                     since=ts(since), until=ts(until))
        for row in body.get("data", []):
            for v in row.get("values", []):
                day = (dt.datetime.fromisoformat(v["end_time"].replace("+0000", "+00:00")).astimezone(TZ)
                       - dt.timedelta(hours=1)).date().isoformat()
                new_f[day] = int(n(v.get("value")))
    except Exception as e:
        print(f"Instagram (perfil/seguidores): {e}", file=sys.stderr)
    igd["follower_history"], igd["new_followers"] = history, new_f

    ig_keys = [f"{y}-{m:02d}" for y, m in keys]
    pending = [k for k in ig_keys if needs_rebuild(k, org.get("months", {}), "ig", recent)]
    media = []
    if pending:
        try:
            media = ig_media(dt.date.fromisoformat(min(pending) + "-01"))
        except Exception as e:
            print(f"Instagram (publicaciones): {e}", file=sys.stderr)

    months = rebuild(keys, org.get("months", {}), "ig", recent,
                     lambda y, m: build_ig_month(y, m, until, new_f, media), ig_insights, "Instagram")
    fb_months = rebuild(keys, org.get("fb_months", {}), "fb", recent,
                        lambda y, m: build_fb_month(y, m, until), fb_insights, "Facebook")
    fbd = org.get("facebook") or {}
    for e in fb_months.values():
        if e["totals"].get("followers"):
            fbd["followers"] = e["totals"]["followers"]
            fbd["as_of"] = e["daily"][-1]["date"] if e["daily"] else None
    data["organic"] = {"instagram": igd, "months": months, "facebook": fbd, "fb_months": fb_months}


def main():
    if not TOKEN:
        sys.exit("Falta el secreto META_ACCESS_TOKEN.")
    try:
        graph("me", fields="id")
        graph(f"act_{ACCOUNT_ID}", fields="name")
    except MetaError as e:
        # No se toca data.json: el reporte sigue mostrando los últimos datos buenos.
        sys.exit(f"El token de Meta no funciona, no se actualizó nada: {e}")
    global IG_ACCOUNT
    try:  # usa la cuenta de Instagram vinculada a la página, si Meta la informa
        linked = graph(FB_PAGE, token=page_token(), fields="instagram_business_account").get("instagram_business_account")
        if linked and linked.get("id"):
            IG_ACCOUNT = linked["id"]
    except MetaError as e:
        print(f"Instagram vinculado a la página: {e}", file=sys.stderr)

    now_dt = dt.datetime.now(TZ)
    now = now_dt.date()
    until = now  # incluye el día en curso (parcial) para que cada corrida traiga datos nuevos
    try:
        data = json.load(open(DATA_PATH, encoding="utf-8"))
    except FileNotFoundError:
        data = {"account": {"name": "Guatebee", "currency": "USD", "platform": "Meta Ads"}, "months": {}}

    y, m = START_MONTH
    keys = []
    while (y, m) <= (until.year, until.month):
        keys.append((y, m))
        m += 1
        if m == 13:
            y, m = y + 1, 1
    recent = {f"{y}-{m:02d}" for y, m in keys[-2:]}  # mes en curso y el anterior

    data["months"] = rebuild(keys, data.get("months", {}), "paid", recent,
                             lambda y, m: build_month(y, m, until), insights, "Pauta")
    update_organic(data, keys, recent, now, until)
    data["source"] = "la API de Meta"
    data["updated"] = now.isoformat()
    data["updated_time"] = now_dt.strftime("%H:%M")
    with open(DATA_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    print("Meses en el reporte:", ", ".join(data["months"]))


if __name__ == "__main__":
    main()
