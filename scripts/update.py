"""Actualiza data.json con los resultados de las campañas de Meta Ads de Guatebee (API de Meta).

Se ejecuta con GitHub Actions. Necesita el secreto META_ACCESS_TOKEN: un token de usuario del sistema
(Business Manager) con el permiso ads_read.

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
START_MONTH = (2026, 1)
TZ = dt.timezone(dt.timedelta(hours=-6))  # America/Guatemala, sin horario de verano
GRAPH = "https://graph.facebook.com/" + os.environ.get("META_GRAPH_VERSION", "v23.0")
MESES = ["Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto",
         "Septiembre", "Octubre", "Noviembre", "Diciembre"]
CONV = "onsite_conversion.messaging_conversation_started_7d"
DATA_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data.json")
TOKEN = os.environ.get("META_ACCESS_TOKEN", "")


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


# ---------------------------------------------------------------- Armado y protecciones

def is_empty(entry, kind):
    """True si un mes quedó vacío (todo en cero), como pasó cuando Windsor dejó de responder."""
    if not entry:
        return True
    t = entry.get("totals", {})
    if kind == "paid":
        return not (t.get("impressions") or t.get("spend"))
    return True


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


def main():
    if not TOKEN:
        sys.exit("Falta el secreto META_ACCESS_TOKEN.")
    try:
        graph("me", fields="id")
        graph(f"act_{ACCOUNT_ID}", fields="name")
    except MetaError as e:
        # No se toca data.json: el reporte sigue mostrando los últimos datos buenos.
        sys.exit(f"El token de Meta no funciona, no se actualizó nada: {e}")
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
    data.pop("organic", None)
    data["source"] = "la API de Meta"
    data["updated"] = now.isoformat()
    data["updated_time"] = now_dt.strftime("%H:%M")
    with open(DATA_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    print("Meses en el reporte:", ", ".join(data["months"]))


if __name__ == "__main__":
    main()
