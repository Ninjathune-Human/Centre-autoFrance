"""Construit centres.json : All The Places (sites officiels des enseignes) + OpenStreetMap."""
import io, json, math, os, re, sys, time, unicodedata, urllib.parse, urllib.request, zipfile
from datetime import date

BRANDS = [
    ("Norauto", r"norauto"), ("Feu Vert", r"feu ?vert"), ("Speedy", r"speedy"),
    ("Midas", r"midas"), ("Point S", r"point s( |$)"), ("Euromaster", r"euromaster"),
    ("Vulco", r"vulco"), ("Profil Plus", r"profil( ?plus|\+)"), ("Roady", r"roady"),
    ("Carter-Cash", r"carter.?cash"), ("Eurorepar", r"eurorepar"), ("Motrio", r"motrio"),
    ("Top Garage", r"top ?garage"),
]
RES = [re.compile(r) for _, r in BRANDS]
SPIDERS = {"norauto_fr": "Norauto", "feu_vert_fr": "Feu Vert", "speedy_fr_ma": "Speedy", "midas": "Midas",
           "point_s_fr": "Point S", "euromaster_fr": "Euromaster", "motrio": "Motrio", "top_garage_fr": "Top Garage"}
FRANCE = {"FR", "GP", "MQ", "GF", "RE", "YT", "PM", "BL", "MF"}
ATP = "https://data.alltheplaces.xyz"
OVERPASS = ["https://overpass-api.de/api/interpreter",  # serveur principal, puis miroirs mondiaux
            "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
            "https://overpass.private.coffee/api/interpreter"]
GEOCODER = "https://data.geopf.fr/geocodage/search"  # Base Adresse Nationale (IGN), 50 requêtes/s max
DEPTS = "https://raw.githubusercontent.com/gregoiredavid/france-geojson/master/departements-version-simplifiee.geojson"
DOM = {"971": (15.8, 16.6, -61.9, -60.9), "972": (14.3, 14.95, -61.3, -60.75), "973": (2.0, 6.0, -54.7, -51.5),
       "974": (-21.5, -20.8, 55.1, 55.9), "976": (-13.1, -12.6, 44.9, 45.4)}
RX = "Norauto|Feu ?Vert|Speedy|Midas|Point S( |$)|Euromaster|Vulco|Profil( ?Plus|[+])|Roady|Carter.?Cash|Eurorepar|Motrio|Top ?Garage"
HEAD = '[out:json][timeout:180];\narea["ISO3166-1"="FR"][admin_level=2]->.fr;\n'
# Plusieurs petites requêtes plutôt qu'une grosse : si l'une échoue, les autres passent quand même.
QUERIES = {
    "enseignes": HEAD + 'nwr["brand"~"^(Norauto|Feu Vert|Speedy|Midas|Point S|Euromaster|Vulco|Roady|Motrio|Top Garage)$"](area.fr);\nout center tags;',
    "enseignes (variantes)": HEAD + 'nwr["brand"~"^(Carter.?Cash.*|Profil( ?Plus|[+])|Eurorepar.*)$",i](area.fr);\nout center tags;',
    **{f"noms ({shop})": HEAD + f'nwr["shop"="{shop}"]["name"~"{RX}",i](area.fr);\nout center tags;'
       for shop in ("car_repair", "tyres", "car_parts")},
}


def get(url, data=None):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "centres-auto-france (GitHub Actions)"})
    with urllib.request.urlopen(req, timeout=240) as r:
        return r.read()


def norm(s):
    return unicodedata.normalize("NFD", (s or "").lower()).encode("ascii", "ignore").decode()


def brand_of(*values):
    for v in values:
        for i, rx in enumerate(RES):
            if rx.search(norm(v)):
                return i
    return -1


def item(b, lat, lng, t, street):
    return {k: v for k, v in {
        "lat": round(float(lat), 5), "lng": round(float(lng), 5), "b": b,
        "n": t.get("name") or " ".join(x for x in (BRANDS[b][0], t.get("branch")) if x), "s": street,
        "p": t.get("addr:postcode"), "c": t.get("addr:city"),
        "tel": t.get("phone") or t.get("contact:phone"),
        "web": t.get("website") or t.get("contact:website"),
        "mail": t.get("email") or t.get("contact:email"),
        "h": t.get("opening_hours"), "siret": t.get("ref:FR:SIRET"),
    }.items() if v not in (None, "")}


def features(raw):
    """GeoJSON classique ou une entité par ligne."""
    try:
        return json.loads(raw)["features"]
    except ValueError:
        return [json.loads(l) for l in raw.splitlines() if l.strip().startswith("{")]


def geocode(p):
    """Position d'une adresse française via la Base Adresse Nationale, ou None."""
    street = p.get("addr:street_address") or " ".join(x for x in (p.get("addr:housenumber"), p.get("addr:street")) if x)
    q = " ".join(x for x in (street, p.get("addr:postcode"), p.get("addr:city")) if x).strip()
    if len(q) < 5:
        return None
    params = {"q": q[:200], "limit": 1, "index": "address"}
    if re.fullmatch(r"\d{5}", p.get("addr:postcode") or ""):
        params["postcode"] = p["addr:postcode"]
    try:
        f = json.loads(get(GEOCODER + "?" + urllib.parse.urlencode(params)))["features"][0]
        if f["properties"].get("score", 0) < 0.5:
            return None
        lng, lat = f["geometry"]["coordinates"][:2]
        # « housenumber » : position du numéro ; sinon centre de la rue ou de la commune, parfois à plusieurs km
        return lat, lng, f["properties"].get("type") == "housenumber"
    except Exception:
        return None
    finally:
        time.sleep(0.05)


def atp():
    latest = json.loads(get(f"{ATP}/runs/latest.json"))
    raws = {}
    if "groups" in latest:
        for g in latest["groups"]:
            try:
                manifest = json.loads(get(f"{ATP}/runs/latest/{g['name']}.manifest.json"))
            except Exception as e:
                print(f"Manifeste {g['name']} ignoré : {e}")
                continue
            for name, entry in manifest.get("spiders", {}).items():
                if name in SPIDERS:
                    raws[name] = get(entry["geojson_url"]).decode()
    else:
        with zipfile.ZipFile(io.BytesIO(get(latest["output_url"]))) as z:
            for name in SPIDERS:
                try:
                    raws[name] = z.read(f"output/{name}.geojson").decode()
                except KeyError:
                    pass
    out = []
    for name in SPIDERS:
        if name not in raws:
            print(f"All The Places {name} : absent du dernier passage")
            continue
        b = [n for n, _ in BRANDS].index(SPIDERS[name])
        fs, kept, nogeo, located = features(raws[name]), 0, 0, 0
        for f in fs:
            p, g = f.get("properties") or {}, f.get("geometry") or {}
            if p.get("end_date") or p.get("addr:country", "FR") not in FRANCE:
                continue
            if g.get("type") == "Point":
                lat, lng = g["coordinates"][1], g["coordinates"][0]
            else:  # pas de coordonnées : on localise l'adresse
                nogeo += 1
                pos = geocode(p)
                if not pos:
                    continue
                (lat, lng, precise), located = pos, located + 1
            street = p.get("addr:street_address") or " ".join(x for x in (p.get("addr:housenumber"), p.get("addr:street")) if x)
            it = item(b, lat, lng, p, street)
            if g.get("type") != "Point":
                it["geo"] = 1 if precise else 2
            out.append(it)
            kept += 1
        print(f"All The Places {name} : {len(fs)} entités, {kept} gardées, dont {located} localisées par adresse sur {nogeo} sans coordonnées")
    return out


def overpass(label, query):
    for attempt, url in enumerate(OVERPASS * 2):
        try:
            data = json.loads(get(url, urllib.parse.urlencode({"data": query}).encode()))
            if "elements" not in data or (data.get("remark") and not data["elements"]):
                raise RuntimeError(data.get("remark") or "réponse vide")
            print(f"Overpass {label} : {len(data['elements'])} objets ({url.split('/')[2]})")
            return data["elements"]
        except Exception as e:
            print(f"Overpass {label}, {url.split('/')[2]} : {str(e)[:120]}")
            if attempt < len(OVERPASS) * 2 - 1:
                time.sleep(20)
    print(f"Overpass {label} : abandon après {len(OVERPASS) * 2} essais")
    return []


def osm():
    elements, seen = [], set()
    for label, query in QUERIES.items():
        for e in overpass(label, query):
            if (e["type"], e["id"]) not in seen:
                seen.add((e["type"], e["id"]))
                elements.append(e)
    if not elements:
        raise RuntimeError("aucune requête n'a abouti")
    out = []
    for e in elements:
        t = e.get("tags", {})
        lat, lng = e.get("lat", e.get("center", {}).get("lat")), e.get("lon", e.get("center", {}).get("lon"))
        b = brand_of(t.get("brand"), t.get("name"))
        if lat is None or b < 0:
            continue
        street = " ".join(x for x in (t.get("addr:housenumber"), t.get("addr:street")) if x)
        out.append(item(b, lat, lng, t, street))
    return out


def in_ring(x, y, ring):
    inside = False
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def departements():
    """Contours IGN simplifiés des départements métropolitains."""
    out = []
    for f in json.loads(get(DEPTS))["features"]:
        g = f["geometry"]
        polys = g["coordinates"] if g["type"] == "MultiPolygon" else [g["coordinates"]]
        xs = [pt[0] for poly in polys for pt in poly[0]]
        ys = [pt[1] for poly in polys for pt in poly[0]]
        out.append((f["properties"]["code"], polys, (min(xs), max(xs), min(ys), max(ys))))
    return out


def dep_of(it, deps):
    x, y, p = it["lng"], it["lat"], it.get("p", "")
    for code, (y0, y1, x0, x1) in DOM.items():
        if y0 <= y <= y1 and x0 <= x <= x1:
            return code
    for code, polys, (x0, x1, y0, y1) in deps:
        if x0 <= x <= x1 and y0 <= y <= y1 and any(
                in_ring(x, y, poly[0]) and not any(in_ring(x, y, h) for h in poly[1:]) for poly in polys):
            return code
    if re.fullmatch(r"\d{5}", p):  # point sur la côte, hors contour simplifié
        return p[:3] if p.startswith("97") else ("2A" if p < "20200" else "2B") if p.startswith("20") else p[:2]
    if deps:  # ni contour ni code postal : département le plus proche
        return min(deps, key=lambda d: min((pt[0] - x) ** 2 + (pt[1] - y) ** 2 for poly in d[1] for pt in poly[0]))[0]
    return None


def km(a, b):
    r = math.pi / 180
    h = math.sin((b["lat"] - a["lat"]) * r / 2) ** 2 + math.cos(a["lat"] * r) * math.cos(b["lat"] * r) * math.sin((b["lng"] - a["lng"]) * r / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


def main():
    try:
        official = atp()
    except Exception as e:
        print(f"All The Places indisponible : {e}")
        official = []
    try:
        community = osm()
    except Exception as e:
        print(f"OpenStreetMap indisponible : {e}")
        community = []
    # Fusion des deux sources (même enseigne) :
    # 1. un centre officiel localisé par adresse prend le centre OpenStreetMap le plus proche, à moins de
    #    1,5 km si l'adresse avait un numéro, 5 km sinon ; la position OpenStreetMap, plus précise, est gardée ;
    # 2. un centre officiel avec coordonnées absorbe un centre OpenStreetMap à moins de 200 m ;
    # 3. un centre officiel placé seulement au centre de la rue ou de la commune, sans jumeau, est écarté.
    def merge(twin, o):
        if twin.get("geo"):
            twin["lat"], twin["lng"] = o["lat"], o["lng"]
        for k, v in o.items():
            twin.setdefault(k, v)

    rest = list(community)
    for it in sorted((x for x in official if x.get("geo")), key=lambda x: x["geo"]):
        cands = [(km(it, o), o) for o in rest if o["b"] == it["b"]]
        d, o = min(cands, key=lambda c: c[0], default=(None, None))
        if o and d < (1.5 if it["geo"] == 1 else 5):
            merge(it, o)
            rest.remove(o)
            it["geo"] = 0
    added = [0] * len(BRANDS)
    dropped = [x for x in official if x.get("geo") == 2]
    items = [x for x in official if x.get("geo") != 2]
    for o in rest:
        twin = next((it for it in items if it["b"] == o["b"] and not it.get("geo") and km(it, o) < 0.2), None)
        if twin:
            merge(twin, o)
        else:
            items.append(o)
            added[o["b"]] += 1
    if dropped:
        print(f"Centres officiels écartés, adresse trop imprécise et absents d'OpenStreetMap : {len(dropped)}")
    # Si une source a échoué cette semaine, on garde pour l'enseigne concernée les données déjà publiées.
    kept = set()
    if os.environ.get("PAGES_URL"):
        try:
            prev = json.loads(get(os.environ["PAGES_URL"].rstrip("/") + "/centres.json"))["items"]
            for i, (name, _) in enumerate(BRANDS):
                old = [it for it in prev if it["b"] == i]
                new = sum(it["b"] == i for it in items)
                if new < len(old) / 2:
                    items = [it for it in items if it["b"] != i] + [{k: v for k, v in it.items() if k != "d"} for it in old]
                    kept.add(i)
                    print(f"{name} : {new} trouvés cette semaine contre {len(old)} publiés, données publiées conservées")
        except Exception as e:
            print(f"Données déjà publiées illisibles : {str(e)[:120]}")
    if not items:
        sys.exit("Aucune donnée récupérée, centres.json non écrit.")
    try:
        deps = departements()
    except Exception as e:
        print(f"Contours des départements indisponibles : {e}")
        deps = []
    for it in items:
        if d := dep_of(it, deps):
            it["d"] = d
    print(f"Centres sans département : {sum('d' not in it for it in items)}")
    for i, (name, _) in enumerate(BRANDS):
        n = sum(it["b"] == i for it in items)
        print(f"{name:12} {n:5}  " + ("(données publiées conservées)" if i in kept else f"(sites officiels {n - added[i]}, OpenStreetMap {added[i]})"))
    for it in items:
        it.pop("geo", None)
    with open("centres.json", "w", encoding="utf-8") as f:
        json.dump({"maj": date.today().isoformat(), "items": items}, f, ensure_ascii=False, separators=(",", ":"))


if __name__ == "__main__":
    main()
