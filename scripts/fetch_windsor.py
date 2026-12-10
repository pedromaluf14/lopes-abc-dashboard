"""Busca os dados de Meta Ads da conta Lopes ABC no Windsor.ai e grava em metrics.json.

Roda no GitHub Actions (ver .github/workflows/atualizar-dados.yml).
A chave da API vem do secret WINDSOR_API_KEY — nunca coloque a chave no código.

Formato de saída (lido pelo index.html):
{
  "updatedAt": "...",
  "campaigns": {
    "<nome da campanha>": {
      "campaign": "...",
      "daily": [{"d","spend","impr","clicks","leads","reach"}, ...],   # desde 01/01/2026
      "breakdown": {"last7": {...}, "month": {...}}                     # leads por gênero/idade/plataforma/dispositivo
    }
  }
}
O index.html liga cada produto (PRODUCTS) à sua campanha pelo nome exato.
"""
import glob
import hashlib
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta, timezone

ACCOUNT_ID = "854204220059560"  # Lopes ABC (Meta Ads)
# Lead = "Leads (formulário)" do Gerenciador de Anúncios (formulário instantâneo/Messenger
# dentro do Facebook/Instagram). NÃO inclui leads do pixel do site, para bater com o Meta.
LEAD_FIELD = "actions_onsite_conversion_lead_grouped"
START_DATE = "2026-01-01"       # início do acompanhamento de verba
# Black November: gasto por conjunto desde BN_FROM. A página (index.html, BN_PRODUCTS)
# decide o que é Black November: "black" ou "BN" no nome, ou campanha de produto exclusivo da promoção.
BN_FROM = "2026-11-01"
BN_TO = "2026-12-31"  # promoção acabou em 10/12, mas quem tem saldo BN segue até acabar a verba
BN_MARK = "black"
TZ = timezone(timedelta(hours=-3))  # America/Sao_Paulo
OUT = os.path.join(os.path.dirname(__file__), "..", "metrics.json")
ADS_DIR = os.path.join(os.path.dirname(__file__), "..", "assets", "ads")
TOP_ADS_PER_CAMPAIGN = 6  # anúncios guardados por campanha (o painel mostra os 6 melhores do filtro)


class WindsorError(Exception):
    pass


def windsor(api_key, fields, date_from, date_to):
    params = urllib.parse.urlencode({
        "api_key": api_key,
        "date_from": date_from,
        "date_to": date_to,
        "fields": ",".join(fields),
        "select_accounts": ACCOUNT_ID,
    })
    url = f"https://connectors.windsor.ai/facebook?{params}"
    try:
        with urllib.request.urlopen(url, timeout=300) as resp:
            payload = json.load(resp)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:800]
        raise WindsorError(f"HTTP {e.code}: {body}")
    except Exception as e:  # rede, timeout, JSON inválido
        raise WindsorError(f"{type(e).__name__}: {e}"[:800])
    rows = payload.get("data", payload) if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        raise WindsorError(f"resposta inesperada: {str(payload)[:500]}")
    return rows


def n(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def save_thumb(url, key):
    """Baixa a miniatura do anúncio para assets/ads (o link do Meta expira em poucos dias)."""
    if not url:
        return None
    name = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
    existing = glob.glob(os.path.join(ADS_DIR, name + ".*"))
    if existing:
        return "assets/ads/" + os.path.basename(existing[0])
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (painel)"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip()
            data = resp.read()
    except Exception as e:
        print(f"::warning::miniatura não baixada ({key}): {type(e).__name__}")
        return None
    ext = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/avif": "avif",
           "image/gif": "gif"}.get(ctype)
    if not ext:
        path = urllib.parse.urlparse(url).path.lower()
        ext = next((e for e in ("jpg", "jpeg", "png", "webp", "avif", "gif") if path.endswith("." + e)), "jpg")
    os.makedirs(ADS_DIR, exist_ok=True)
    fn = f"{name}.{ext}"
    with open(os.path.join(ADS_DIR, fn), "wb") as f:
        f.write(data)
    return "assets/ads/" + fn


def main() -> int:
    api_key = (os.environ.get("WINDSOR_API_KEY") or "").strip()
    if not api_key:
        print("::error::WINDSOR_API_KEY não definido")
        return 1

    today = datetime.now(TZ).date()
    # "Últimos 7 dias" igual ao Meta: 7 dias completos, de ontem para trás (sem hoje)
    last7_from = (today - timedelta(days=7)).isoformat()
    last7_to = (today - timedelta(days=1)).isoformat()
    month_from = today.replace(day=1).isoformat()
    today_s = today.isoformat()

    try:
        daily_rows = windsor(api_key,
            ["date", "campaign", "spend", "impressions", "link_clicks", LEAD_FIELD, "reach"],
            START_DATE, today_s)
        bd = {}
        # Alcance não pode ser somado dia a dia (a mesma pessoa conta 1x no período),
        # então busca o alcance já consolidado pelo Meta para cada período.
        reach = {}
        periods = (("last7", last7_from, last7_to), ("month", month_from, today_s))
        for key, frm, to in periods:
            acc_rows = windsor(api_key, ["account_name", "reach"], frm, to)
            camp_rows = windsor(api_key, ["campaign", "reach"], frm, to)
            reach[key] = {
                "account": int(sum(n(r.get("reach")) for r in acc_rows)),
                "campaigns": {r["campaign"]: int(n(r.get("reach"))) for r in camp_rows if r.get("campaign")},
            }
        for key, frm, to in periods:
            bd[key] = (
                windsor(api_key, ["campaign", "gender", "age", LEAD_FIELD], frm, to),
                windsor(api_key, ["campaign", "publisher_platform", "device_platform", LEAD_FIELD], frm, to),
            )
        # anúncios dos últimos 7 dias (mesmo período do "Últimos 7 dias" do Meta)
        ad_rows = windsor(api_key, ["campaign", "ad_id", "ad_name", "thumbnail_url",
                                    "ad_preview_shareable_link", "instagram_permalink_url", "spend", LEAD_FIELD],
                          last7_from, last7_to)
        # gasto por conjunto desde o início da Black November (para separar a verba da promoção)
        bn_rows = windsor(api_key, ["date", "campaign", "adset_name", "spend", LEAD_FIELD],
                          BN_FROM, min(today_s, BN_TO))
    except WindsorError as e:
        print(f"::error::ERRO Windsor {e}")
        return 1

    if not daily_rows:
        # Não sobrescreve dados bons com um retorno vazio (falha temporária da API).
        print("Windsor retornou 0 linhas; mantendo metrics.json anterior")
        return 0

    # ---- série diária por campanha ----
    daily = defaultdict(lambda: defaultdict(lambda: {"spend": 0.0, "impr": 0, "clicks": 0, "leads": 0, "reach": 0}))
    for r in daily_rows:
        c, d = r.get("campaign"), r.get("date")
        if not c or not d:
            continue
        x = daily[c][d]
        x["spend"] += n(r.get("spend"))
        x["impr"] += int(n(r.get("impressions")))
        x["clicks"] += int(n(r.get("link_clicks")))
        x["leads"] += int(n(r.get(LEAD_FIELD)))
        x["reach"] += int(n(r.get("reach")))

    campaigns = {}
    for c, days in daily.items():
        campaigns[c] = {
            "campaign": c,
            "daily": [
                {"d": d, "spend": round(v["spend"], 2), "impr": v["impr"], "clicks": v["clicks"],
                 "leads": v["leads"], "reach": v["reach"]}
                for d, v in sorted(days.items())
            ],
            "breakdown": {},
        }

    # ---- leads por gênero / idade / plataforma / dispositivo ----
    for key, (ga_rows, pd_rows) in bd.items():
        acc = defaultdict(lambda: {"gender": defaultdict(int), "age": defaultdict(int),
                                   "platform": defaultdict(int), "device": defaultdict(int)})
        for r in ga_rows:
            c = r.get("campaign")
            if not c:
                continue
            leads = int(n(r.get(LEAD_FIELD)))
            acc[c]["gender"][r.get("gender") or "unknown"] += leads
            acc[c]["age"][r.get("age") or "unknown"] += leads
        for r in pd_rows:
            c = r.get("campaign")
            if not c:
                continue
            leads = int(n(r.get(LEAD_FIELD)))
            acc[c]["platform"][r.get("publisher_platform") or "unknown"] += leads
            acc[c]["device"][r.get("device_platform") or "unknown"] += leads
        for c, dims in acc.items():
            if c in campaigns:
                campaigns[c]["breakdown"][key] = {dim: dict(v) for dim, v in dims.items()}

    # ---- anúncios que mais trouxeram leads, por campanha (mesmo anúncio em vários conjuntos = somado) ----
    ads = {}
    for r in ad_rows:
        c, name = r.get("campaign"), r.get("ad_name")
        if not c or not name:
            continue
        a = ads.setdefault((c, name), {"campaign": c, "name": name, "leads": 0, "spend": 0.0,
                                       "_best": -1, "link": None, "ig": None, "_thumb": None, "_id": None})
        sp, ld = n(r.get("spend")), int(n(r.get(LEAD_FIELD)))
        a["leads"] += ld
        a["spend"] += sp
        if sp > a["_best"]:  # link e miniatura do conjunto que mais gastou
            a["_best"] = sp
            a["link"] = r.get("ad_preview_shareable_link") or a["link"]
            a["ig"] = r.get("instagram_permalink_url") or a["ig"]  # post do Instagram: o painel toca o vídeo
            a["_thumb"] = r.get("thumbnail_url") or a["_thumb"]
            a["_id"] = r.get("ad_id")
    by_camp = defaultdict(list)
    for a in ads.values():
        if a["leads"] > 0:
            by_camp[a["campaign"]].append(a)
    top_ads, keep_files = {}, set()
    for c, lst in by_camp.items():
        lst.sort(key=lambda a: (-a["leads"], a["spend"]))
        top_ads[c] = []
        for a in lst[:TOP_ADS_PER_CAMPAIGN]:
            thumb = save_thumb(a["_thumb"], a["_id"] or (a["campaign"] + a["name"]))
            if thumb:
                keep_files.add(os.path.basename(thumb))
            top_ads[c].append({"name": a["name"], "leads": a["leads"], "spend": round(a["spend"], 2),
                               "link": a["link"], "ig": a["ig"], "thumb": thumb})
    # apaga miniaturas que saíram do ranking
    for f in glob.glob(os.path.join(ADS_DIR, "*")):
        if os.path.basename(f) not in keep_files and not f.endswith(".gitkeep"):
            os.remove(f)

    # ---- Black November: só linhas de campanha/conjunto marcados ----
    bn = {}
    for r in bn_rows:
        c, a, d = r.get("campaign") or "", r.get("adset_name") or "", r.get("date")
        if not d:
            continue  # guarda todos os conjuntos do período; a página decide o que é Black November
        x = bn.setdefault((d, c, a), {"d": d, "c": c, "a": a, "spend": 0.0, "leads": 0})
        x["spend"] += n(r.get("spend"))
        x["leads"] += int(n(r.get(LEAD_FIELD)))
    black_november = {"from": BN_FROM, "to": BN_TO,
                      "rows": [dict(v, spend=round(v["spend"], 2)) for v in sorted(bn.values(), key=lambda v: (v["d"], v["c"], v["a"]))]}

    out = {
        "updatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "account": "Lopes ABC",
        "campaigns": campaigns,
        "reach": reach,
        "adsPeriod": [last7_from, last7_to],
        "topAds": top_ads,
        "blackNovember": black_november,
    }
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    print(f"{len(daily_rows)} linhas diárias, {len(campaigns)} campanhas gravadas em metrics.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
