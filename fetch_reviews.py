"""
TENGODETODO - Opiniones de Mercado Libre por SKU.
Corre en GitHub Actions 3 veces por dia. Genera docs/reviews.json (lo lee la tienda)
y docs/report.json (SKUs sin vincular). No escribe nada en Mercado Libre ni en Tiendanube.
"""
import base64, hashlib, json, os, re, sys, time, unicodedata
from datetime import datetime, timezone
import requests

API = "https://api.mercadolibre.com"
STORE = os.environ.get("STORE_URL", "https://www.tengodetodo.ar")
S = requests.Session()
S.headers["User-Agent"] = "tdt-resenas/1.0"


def log(*a):
    print(*a, flush=True)


def get(url, token=None, params=None, tries=4):
    h = {"Authorization": f"Bearer {token}"} if token else {}
    for i in range(tries):
        r = S.get(url, headers=h, params=params, timeout=30)
        if r.status_code == 429 or r.status_code >= 500:
            time.sleep(2 * (i + 1)); continue
        return r
    return r


# ---------- 1. Token de Mercado Libre (propio del robot, se renueva solo) ----------
TOKEN_FILE = "state/token.enc"


def _fernet():
    from cryptography.fernet import Fernet
    key = hashlib.sha256(("tdt-resenas:" + os.environ["ML_CLIENT_SECRET"]).encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def _save_refresh(rt):
    os.makedirs("state", exist_ok=True)
    open(TOKEN_FILE, "wb").write(_fernet().encrypt(rt.encode()))


def _load_refresh():
    if os.path.exists(TOKEN_FILE):
        return _fernet().decrypt(open(TOKEN_FILE, "rb").read()).decode()
    return None


def _oauth(data):
    data.update({"client_id": os.environ["ML_CLIENT_ID"], "client_secret": os.environ["ML_CLIENT_SECRET"]})
    r = S.post(f"{API}/oauth/token", data=data, headers={"accept": "application/json"}, timeout=30)
    if r.status_code != 200:
        sys.exit(f"Mercado Libre rechazó la conexión: {r.status_code} {r.text[:300]}")
    d = r.json()
    if d.get("refresh_token"):
        _save_refresh(d["refresh_token"])
    return d["access_token"]


def refresh_token():
    rt = _load_refresh()
    if rt:
        return _oauth({"grant_type": "refresh_token", "refresh_token": rt})
    code = os.environ.get("ML_AUTH_CODE", "").strip()
    if not code:
        sys.exit("Falta conectar el robot con Mercado Libre (secreto ML_AUTH_CODE).")
    log("Primera conexión: canjeando el código de autorización")
    return _oauth({"grant_type": "authorization_code", "code": code, "redirect_uri": os.environ["ML_REDIRECT_URI"]})


# ---------- 2. Publicaciones y SKUs ----------
def norm_sku(s):
    return re.sub(r"\s+", "", str(s or "")).upper()


def skus_of(obj):
    out = set()
    if obj.get("seller_custom_field"):
        out.add(obj["seller_custom_field"])
    for a in obj.get("attributes") or []:
        if a.get("id") == "SELLER_SKU" and a.get("value_name"):
            out.add(a["value_name"])
    return {norm_sku(x) for x in out if norm_sku(x)}


def all_items(token, uid):
    ids, scroll = [], None
    while True:
        p = {"search_type": "scan", "limit": 100}
        if scroll: p["scroll_id"] = scroll
        r = get(f"{API}/users/{uid}/items/search", token, p).json()
        res = r.get("results") or []
        if not res: break
        ids += res; scroll = r.get("scroll_id")
        if not scroll: break
    return ids


def item_details(token, ids):
    out = []
    for i in range(0, len(ids), 20):
        r = get(f"{API}/items", token, {"ids": ",".join(ids[i:i+20]), "include_attributes": "all",
                "attributes": "id,title,status,seller_custom_field,attributes,variations,catalog_product_id"})
        for x in r.json():
            if x.get("code") == 200: out.append(x["body"])
    return out


# ---------- 3. Opiniones ----------
def item_reviews(token, item_id):
    revs, off = [], 0
    while True:
        r = get(f"{API}/reviews/item/{item_id}", token, {"limit": 100, "offset": off})
        if r.status_code != 200: break
        d = r.json(); page = d.get("reviews") or []
        revs += page
        total = (d.get("paging") or {}).get("total", 0)
        off += len(page)
        if not page or off >= total: break
    return revs


def clean(t):
    t = unicodedata.normalize("NFKC", str(t or "")).strip()
    return re.sub(r"\s+", " ", t)


class Registry:
    """Guarda cada reseña una sola vez; las duplicadas (mismo id o mismo texto/estrellas/fecha/comprador) se unifican."""
    def __init__(self):
        self.by_id, self.by_sig, self.data, self.n = {}, {}, {}, 0

    def add(self, r):
        rate = r.get("rate")
        if not isinstance(rate, (int, float)) or not 1 <= rate <= 5:
            return None
        rid = str(r.get("id") or "")
        text = clean(r.get("content"))
        sig = (text.lower(), int(rate), str(r.get("date_created", ""))[:10], r.get("reviewer_id")) if text else None
        if rid and rid in self.by_id: return self.by_id[rid]
        if sig and sig in self.by_sig:
            key = self.by_sig[sig]
        else:
            self.n += 1; key = format(self.n, "x")
            self.data[key] = [int(rate), str(r.get("date_created", ""))[:7], clean(r.get("title"))[:120], text[:600]]
            if sig: self.by_sig[sig] = key
        if rid: self.by_id[rid] = key
        return key


# ---------- 4. SKUs de la tienda (para el reporte) ----------
def store_skus():
    try:
        xml = S.get(f"{STORE}/sitemap.xml", timeout=30).text
        locs = re.findall(r"<loc>([^<]+)</loc>", xml)
        sub = [u for u in locs if u.endswith(".xml")]
        for u in sub:
            locs += re.findall(r"<loc>([^<]+)</loc>", S.get(u, timeout=30).text)
        prods = sorted({u for u in locs if "/productos/" in u})
        found = {}
        for u in prods:
            h = S.get(u, timeout=30).text
            for s in re.findall(r'(?:&quot;|")sku(?:&quot;|")\s*:\s*(?:&quot;|")([^"&]+)', h):
                found.setdefault(norm_sku(s), u)
            time.sleep(0.2)
        return found
    except Exception as e:
        log("No se pudieron leer los SKUs de la tienda:", e); return {}


def main():
    token = refresh_token()
    uid = get(f"{API}/users/me", token).json()["id"]
    ids = all_items(token, uid); log("Publicaciones:", len(ids))
    items = item_details(token, ids)
    reg, by_sku, cache = Registry(), {}, {}
    for it in items:
        skus = skus_of(it)
        for v in it.get("variations") or []:
            skus |= skus_of(v)
        if not skus: continue
        if it["id"] not in cache:
            cache[it["id"]] = [k for k in (reg.add(r) for r in item_reviews(token, it["id"])) if k]
        for sk in skus:
            by_sku.setdefault(sk, set()).update(cache[it["id"]])
    data = {sk: sorted(v, key=lambda k: int(k, 16)) for sk, v in by_sku.items() if v}
    used = {k for v in data.values() for k in v}
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    json.dump({"updated": now, "source": "mercadolibre",
               "r": {k: reg.data[k] for k in sorted(used, key=lambda k: int(k, 16))}, "s": data},
              open("docs/reviews.json", "w"), ensure_ascii=False, separators=(",", ":"))
    tn = store_skus()
    report = {"updated": now,
              "tienda_sin_opiniones_en_ml": sorted(s for s in tn if s not in data),
              "ml_con_opiniones_sin_producto_en_tienda": sorted(s for s in data if tn and s not in tn),
              "totales": {"skus_ml": len(by_sku), "skus_con_opiniones": len(data), "opiniones_unicas": len(used), "skus_tienda": len(tn)}}
    json.dump(report, open("docs/report.json", "w"), ensure_ascii=False, indent=1)
    log(json.dumps(report["totales"]))


if __name__ == "__main__":
    main()
