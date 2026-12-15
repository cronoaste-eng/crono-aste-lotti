#!/usr/bin/env python3
"""Legge i lotti pubblici dalla piattaforma vendite Crono Aste.

Scrive due file:
  data/lotti.json     vendite attive (sostituito a ogni lettura)
  data/archivio.json  vendite concluse (si accumula: un lotto già archiviato non viene mai perso)

Per ogni lotto legge anche la pagina del bene (una sola volta, poi il dato resta salvato) per
prendere "Prezzo base", "Prezzo minimo", i conteggi delle offerte (solo numeri) e "Termine presentazione offerte" (con carta / con bonifico).

Viene eseguito da GitHub Actions (vedi .github/workflows/aggiorna.yml).
Se una lettura fallisce, il file corrispondente resta com'è.
"""
import json
import re
import sys
import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from pathlib import Path

import requests
from bs4 import BeautifulSoup

BASE = "https://cronoaste.fallcoaste.it"
SEARCH = BASE + "/ricerca.html?filter=stato%7C{stato}&page={page}"
# stato 1 = vendite attive; 2 = concluse con offerte; 3 = concluse senza offerte
STATI = {1: "attiva", 2: "conclusa", 3: "conclusa"}
ESITO = {2: "con offerte", 3: "senza offerte"}
DATA = Path(__file__).parent / "data"
MAX_PAGES = 60
MAX_DETTAGLI = 80  # pagine dei beni lette al massimo in una esecuzione
RILETTURA_ORE = 2  # lotti attivi: pagina riletta se l'ultima lettura e' piu vecchia (offerte al prezzo base non cambiano la scheda)
MAX_RILETTURE = 50  # rletture di aggiornamento al massimo per esecuzione, dalla piu vecchia
HEADERS = {"User-Agent": "CronoAste-Vetrina/1.0 (+https://cronoaste.cloud)"}
CHIAVI_DETTAGLIO = ("prezzo_minimo", "termine_carta", "termine_bonifico", "pubblicata", "lotto", "dett",
                     "prezzo_base", "offerte", "offerenti", "rilanci", "stato_asta", "stato_asta_il", "avviso_gara",
                     "genere", "categoria", "beni_tipologie", "pvp_pubblicata", "canali_controllati_il", "valore_stima",
                     "tipo_evento", "data_evento", "nota_evento", "storico_letto")
NUOVI_CAMPI = ("prezzo_base", "offerte", "rilanci", "stato_asta", "stato_asta_il", "avviso_gara",
               "genere", "categoria", "beni_tipologie", "pvp_pubblicata", "canali_controllati_il", "cloud_pubblicata", "valore_stima",
               "tipo_evento", "data_evento", "nota_evento")
DATA_ORA = r"(\d{2}/\d{2}/\d{4})\s*(\d{1,2}:\d{2})"


def text(node):
    return re.sub(r"\s+", " ", node.get_text(" ", strip=True)) if node else ""


def parse_cards(html, stato):
    soup = BeautifulSoup(html, "html.parser")
    lotti = []
    for art in soup.select("article.auction"):
        link = art.select_one(".name_type a[href]")
        if not link:
            continue
        nome = art.select_one(".name_type")
        titolo = text(link.select_one("h3")) or link.get("title", "")

        # Tribunale e procedura: il testo cambia leggermente tra i due layout.
        m = re.search(r"Tribunale\s+(?:ordinario\s+)?di\s+(.+?)\s*[-–]?\s*Procedura\s*n\.?\s*(\S+)", text(nome), re.I)
        tribunale = m.group(1).strip(" -") if m else ""
        procedura = m.group(2).strip() if m else ""

        tipo_el = art.select_one(".tipo_asta") or nome.select_one("p[title]")
        prezzo_txt = text(art.select_one(".price-element"))
        try:
            prezzo = float(prezzo_txt.replace(".", "").replace(",", "."))
        except ValueError:
            prezzo = None
        img = art.select_one("img")
        visite = re.search(r"\d+", text(art.select_one(".n-vis")))
        lotti.append(
            {
                "id": art.get("data-auction-id", ""),
                "titolo": titolo,
                "tribunale": tribunale,
                "procedura": procedura,
                "tipo": text(tipo_el),
                "prezzo": prezzo,
                "etichetta": text(art.select_one(".price-block .label-desc")).rstrip(" :€").strip(),
                "inizio": art.get("data-auction-data-inizio", ""),
                "termine": art.get("data-auction-data-termine", ""),
                "stato": STATI[stato],
                "esito": ESITO.get(stato, ""),
                "foto": img.get("src", "") if img else "",
                "visite": int(visite.group()) if visite else 0,
                "url": link["href"],
            }
        )
    return lotti


def parse_offerte(html):
    """Dallo script della pagina: solo CONTEGGI (mai nomi, user_id o importi delle singole offerte)."""
    out = {"offerte": None, "offerenti": None, "rilanci": None}
    m = re.search(r"Offerte\s*:\s*makeObservable\(", html)
    if not m:
        return out
    try:
        dati, _ = json.JSONDecoder().raw_decode(html, m.end())
        elenco = dati.get("offerte") or []
        out["offerte"] = len(elenco)
        out["offerenti"] = len({o.get("user_id") for o in elenco if o.get("user_id")})
        if dati.get("count_rilanci") is not None:
            out["rilanci"] = int(dati["count_rilanci"])
    except (ValueError, TypeError, AttributeError):
        pass
    return out


def parse_stato_asta(html):
    """Testo esatto di "Stato asta" (es. "Gara chiusa", "Gara annullata"); la data, se la pagina la riporta."""
    out = {"stato_asta": None, "stato_asta_il": None, "avviso_gara": None}
    soup = BeautifulSoup(html, "html.parser")
    for box in soup.select("div.alert.alert-warning.text-center"):  # banner sopra "Fasi della gara"
        if re.match(r"Gara\b", text(box)):
            out["avviso_gara"] = text(box)
            break
    h2 = soup.select_one("td.status-block h2.auction-state")
    if h2:
        righe = [text(h2)] + [text(e) for e in h2.find_next_siblings() if text(e)]  # es. "Gara chiusa" + "Aggiudicazione revocata"
        out["stato_asta"] = " - ".join(r for r in righe if r) or None
    else:
        m = re.search(r'statoAsta\s*:\s*makeObservable\(\{"messaggio":"([^"]+)"', html)
        if m:
            out["stato_asta"] = m.group(1)
    if out["stato_asta"]:
        blocco = soup.select_one("td.status-block")
        d = re.search(DATA_ORA, text(blocco)) if blocco else None
        if d:
            out["stato_asta_il"] = f"{d.group(1)} {d.group(2)}"
    return out


VALORE = re.compile(
    r"Valore\s+(?P<tipo>del\s+lotto|totale|complessivo|di\s+stima|stimato|di)\s*:?\s*€\s*(?P<n>\d{1,3}(?:\.\d{3})*(?:,\d{1,2})?|\d+(?:[.,]\d{1,2})?)",
    re.I,
)

def numero(s):
    if "," in s:
        return float(s.replace(".", "").replace(",", "."))
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", s):
        return float(s.replace(".", ""))
    return float(s)

def parse_valore_stima(soup):
    """Valore di stima dalla descrizione del lotto, solo se il testo e' chiaro: un solo valore, oppure il totale indicato."""
    tab = None
    for th in soup.find_all("th"):
        if text(th).rstrip(": ") == "Genere":
            tab = th.find_parent("table")
            break
    if tab is None:
        return None
    descr = []
    for th in tab.find_all("th"):
        if text(th).startswith("Descrizione"):
            td = th.find_next_sibling("td")
            if td and text(td) not in descr:
                descr.append(text(td))
    trovati = [m for d in descr for m in VALORE.finditer(d)]
    valori = []
    for m in trovati:
        v = numero(m.group("n"))
        if (re.sub(r"\s+", " ", m.group("tipo").lower()), v) not in valori:
            valori.append((re.sub(r"\s+", " ", m.group("tipo").lower()), v))
    if len({v for _, v in valori}) == 1:
        return valori[0][1]
    totali = {v for t, v in valori if t in ("del lotto", "totale", "complessivo")}
    return totali.pop() if len(totali) == 1 and len(valori) > 1 else None


def ora_italia():
    return datetime.now(ZoneInfo("Europe/Rome")).strftime("%d/%m/%Y %H:%M")


def parse_classificazione(html):
    """Genere e Categoria del lotto, Tipologia dei beni, data di pubblicazione su PVP (solo testi, nessun dato personale)."""
    out = {"genere": None, "categoria": None, "beni_tipologie": None, "pvp_pubblicata": None}
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style"]):
        tag.decompose()
    tip, nel_bene = [], False
    for th in soup.find_all("th"):
        k = text(th).rstrip(": ")
        td = th.find_next_sibling("td")
        v = text(td) if td else ""
        if not v:
            continue
        if k == "Genere" and out["genere"] is None:
            out["genere"] = v
        elif k == "Categoria" and out["categoria"] is None:
            out["categoria"] = v
        elif k == "ID Bene":
            nel_bene = True
        elif k == "Tipologia" and nel_bene:  # solo la Tipologia che segue "ID Bene" (non quella del gestore)
            nel_bene = False
            if v not in tip:
                tip.append(v)
    out["beni_tipologie"] = tip or None
    t = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    m = re.search(r"ID inserzione PVP\s*:?\s*\d+.{0,300}?Data pubblicazione\s*:?\s*" + DATA_ORA, t, re.I)
    if m:
        out["pvp_pubblicata"] = f"{m.group(1)} {m.group(2)}"
    return out


def parse_evento(html):
    """Ultimo evento dello 'Storico Eventi' della pagina del bene: tipologia, data, nota (solo testo, mai dati di offerenti)."""
    soup = BeautifulSoup(html, "html.parser")
    eventi = {}
    for td in soup.find_all("td", id=re.compile(r"^pvpVars_eventi_(idEvento|tipologia|dataPubblicazione|nota)_\d+$")):
        m = re.match(r"^pvpVars_eventi_([A-Za-z]+)_(\d+)$", td.get("id", ""))
        eventi.setdefault(int(m.group(2)), {})[m.group(1)] = re.sub(r"\s+", " ", td.get_text(" ", strip=True))
    out = {"tipo_evento": None, "data_evento": None, "nota_evento": None, "storico_letto": True}
    if eventi:
        e = eventi[max(eventi, key=lambda i: ((eventi[i].get("dataPubblicazione") or ""), i))]
        out["tipo_evento"] = e.get("tipologia") or None
        out["data_evento"] = e.get("dataPubblicazione") or None
        out["nota_evento"] = (e.get("nota") or None)
    return out


def parse_dettagli(html):
    """Dalla pagina di un bene: prezzo minimo e termine di presentazione delle offerte."""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style"]):
        tag.decompose()
    t = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    out = {"prezzo_minimo": None, "termine_carta": "", "termine_bonifico": "", "pubblicata": "", "lotto": "",
           "prezzo_base": None}
    out.update(parse_offerte(html))
    out.update(parse_stato_asta(html))
    out.update(parse_evento(html))
    out.update(parse_classificazione(html))
    soup_v = BeautifulSoup(html, "html.parser")
    for tag in soup_v(["script", "style"]):
        tag.decompose()
    out["valore_stima"] = parse_valore_stima(soup_v)
    out["canali_controllati_il"] = ora_italia()

    m = re.search(r"Prezzo base\s*:?\s*€\s*(\d[\d.]*,\d{2})", t, re.I)
    if m:
        out["prezzo_base"] = float(m.group(1).replace(".", "").replace(",", "."))

    m = re.search(r"Prezzo minimo\s*€?\s*:?\s*€?\s*(\d[\d.]*,\d{2})", t, re.I)
    if m:
        out["prezzo_minimo"] = float(m.group(1).replace(".", "").replace(",", "."))

    m = re.search(r"Codice\s+lotto\s*:?\s*(LOTTO\s+UNICO|\d+[A-Za-z]?)", t, re.I)
    if m:
        v = m.group(1).strip()
        out["lotto"] = "Lotto unico" if v.upper().startswith("LOTTO") else "Lotto " + v

    m = re.search(r"Data pubblicazione\s*:?\s*" + DATA_ORA, t, re.I)
    if m:
        out["pubblicata"] = f"{m.group(1)} {m.group(2)}"

    m = re.search(
        r"Termine presentazione offerte\s*:?(.*?)(?:Termine visita|Data vendita|Termine vendita|ID inserzione|$)",
        t,
        re.I,
    )
    if m:
        seg = m.group(1)
        c = re.search(r"con\s+Carta\s*:?\s*" + DATA_ORA, seg, re.I)
        b = re.search(r"con\s+Bonifico\s*:?\s*" + DATA_ORA, seg, re.I)
        if c:
            out["termine_carta"] = f"{c.group(1)} {c.group(2)}"
        if b:
            out["termine_bonifico"] = f"{b.group(1)} {b.group(2)}"
        if not c and not b:  # una sola data senza etichetta
            d = re.search(DATA_ORA, seg)
            if d:
                out["termine_carta"] = out["termine_bonifico"] = f"{d.group(1)} {d.group(2)}"
    return out


def applica_stato(l):
    """Sospesa se la pagina lo dice; l'esito (con/senza offerte) deriva dal numero di offerte pervenute."""
    if re.search(r"sospes", " ".join(filter(None, [l.get("avviso_gara"), l.get("stato_asta")])), re.I):
        l["stato"] = "sospesa"
    n = l.get("offerte")
    if n is not None and l.get("stato") == "conclusa":
        l["esito"] = "con offerte" if n > 0 else "senza offerte"
    elif n and l.get("stato") == "sospesa":
        l["esito"] = "con offerte"
    elif n and re.match(r"Gara chiusa", l.get("stato_asta") or "", re.I):
        l["esito"] = "con offerte"  # aggiudicata in anticipo: la scheda e' ancora tra le attive


def segna_cloud(lotti, cache, storico, nuovi_ok):
    """Quando il lotto e' comparso su cronoaste.cloud: dato gia' salvato, altrimenti storico, altrimenti ora (solo se nuovo)."""
    for l in lotti:
        vecchio = cache.get(l["id"])
        if vecchio and vecchio.get("cloud_pubblicata"):
            l["cloud_pubblicata"] = vecchio["cloud_pubblicata"]
        elif vecchio or not nuovi_ok:
            l["cloud_pubblicata"] = storico.get(l["id"])
        else:
            l["cloud_pubblicata"] = ora_italia()
    return lotti


LETTURE = {}  # id lotto -> ora (UTC) dell'ultima lettura della pagina; salvato in data/letture.json (file a parte: lotti.json non cambia a ogni giro)


def da_rileggere(id_):
    """Lotto attivo con pagina letta da piu di RILETTURA_ORE ore (o mai con orario): le offerte potrebbero essere cambiate."""
    try:
        t = datetime.fromisoformat(LETTURE.get(str(id_)))
        return (datetime.now(timezone.utc) - t).total_seconds() > RILETTURA_ORE * 3600
    except (TypeError, ValueError):
        return True


def arricchisci(lotti, cache, budget):
    """Aggiunge i dettagli ai lotti: li riusa se già letti, altrimenti apre la pagina del bene."""
    # lotti attivi gia' letti ma da aggiornare: i piu vecchi per primi, in numero limitato
    scaduti = sorted(
        (l for l in lotti if l.get("stato") == "attiva" and cache.get(l["id"]) and da_rileggere(l["id"])),
        key=lambda l: LETTURE.get(str(l["id"])) or "")
    forza = {l["id"] for l in scaduti[:MAX_RILETTURE]}
    for l in lotti:
        vecchio = cache.get(l["id"])
        # riletto se mancano i conteggi o se il lotto e' cambiato (nuova offerta, chiusura)
        if (
            vecchio
            and l["id"] not in forza
            and vecchio.get("dett")
            and "pubblicata" in vecchio
            and "lotto" in vecchio
            and "offerte" in vecchio
            and "stato_asta" in vecchio
            and "avviso_gara" in vecchio
            and "canali_controllati_il" in vecchio
            and "valore_stima" in vecchio
            and vecchio.get("storico_letto")
            and not (vecchio.get("offerte") is None and vecchio.get("prezzo_base") is None)
            and vecchio.get("stato") == l["stato"]
            and vecchio.get("prezzo") == l["prezzo"]
        ):
            for k in CHIAVI_DETTAGLIO:
                if k in vecchio:
                    l[k] = vecchio[k]
            continue
        if budget[0] <= 0:
            for k in CHIAVI_DETTAGLIO:  # niente da leggere ora: tengo i dati gia' salvati
                if vecchio and k in vecchio:
                    l[k] = vecchio[k]
            continue
        budget[0] -= 1
        try:
            r = requests.get(l["url"], headers=HEADERS, timeout=30)
            r.raise_for_status()
            l.update(parse_dettagli(r.text))
            l["dett"] = True
            LETTURE[str(l["id"])] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        except Exception as e:  # noqa: BLE001
            print(f"Dettagli non letti per {l['id']}: {e}", file=sys.stderr)
        time.sleep(1)  # gentile con il server
    for l in lotti:
        applica_stato(l)
    return lotti


def scarica(url):
    """GET con 3 tentativi: riprova se il sito risponde con errore passeggero (5xx) o non risponde."""
    ultimo = None
    for tentativo in range(3):
        try:
            r = requests.get(url, headers=HEADERS, timeout=30)
            if r.status_code < 500:
                r.raise_for_status()
                return r
            ultimo = requests.HTTPError("%s Server Error per %s" % (r.status_code, url))
        except (requests.ConnectionError, requests.Timeout) as e:
            ultimo = e
        if tentativo < 2:
            time.sleep(5 * (tentativo + 1) * 2)  # attese di 10 e 20 secondi
    raise ultimo


def leggi(stato):
    """Scorre tutte le pagine di uno stato e restituisce i lotti trovati."""
    tutti, visti = [], set()
    for page in range(1, MAX_PAGES + 1):
        r = scarica(SEARCH.format(stato=stato, page=page))
        nuovi = [l for l in parse_cards(r.text, stato) if l["id"] and l["id"] not in visti]
        if not nuovi:
            break
        visti.update(l["id"] for l in nuovi)
        tutti.extend(nuovi)
        time.sleep(1)  # gentile con il server
    return tutti


def carica(path):
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("lotti", [])
    except (OSError, ValueError):
        return []


def pulisci(lotti):
    """Tiene solo link e foto https (difesa se i dati venissero alterati)."""
    for l in lotti:
        for k in ("url", "foto"):
            v = l.get(k) or ""
            if v and not re.match(r"^https://[^\s\"'<>]+$", v):
                l[k] = ""
    return lotti


CAMPI_RISERVATI = ("visite", "offerenti")  # non vanno in lotti.json/archivio.json; le sole visite vanno in data/visite.json, gli offerenti restano riservati (li legge il Gestionale dal Worker con chiave)


def salva_visite(lotti):
    """Numero di visite di ogni lotto, in un file a parte (data/visite.json): e' l'unico dato 'riservato' ora pubblico.
    Gli offerenti restano riservati. File separato per non far cambiare lotti.json a ogni lettura."""
    path = DATA / "visite.json"
    try:
        vecchio = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (ValueError, OSError):
        vecchio = {}
    nuovo = dict(vecchio)
    for l in lotti:
        v = l.get("visite")
        if l.get("id") and isinstance(v, int) and v > 0:
            nuovo[str(l["id"])] = v
    if nuovo != vecchio:
        DATA.mkdir(exist_ok=True)
        path.write_text(json.dumps(nuovo, sort_keys=True, separators=(",", ":")), encoding="utf-8")


def salva(path, lotti):
    lotti = pulisci(lotti)
    salva_visite(lotti)
    for l in lotti:
        for k in CAMPI_RISERVATI:
            l.pop(k, None)
    for l in lotti:  # dato non disponibile = null
        for k in NUOVI_CAMPI:
            l.setdefault(k, None)
    if carica(path) == lotti:
        print(f"{path.name}: nessuna novità.")
        return
    DATA.mkdir(exist_ok=True)
    path.write_text(
        json.dumps(
            {"aggiornato": datetime.now(timezone.utc).isoformat(timespec="seconds"), "lotti": lotti},
            ensure_ascii=False,
            indent=1,
        ),
        encoding="utf-8",
    )
    print(f"{path.name}: scritti {len(lotti)} lotti.")


# Lotti che si vogliono sicuramente in archivio anche se non sono mai passati dalle liste "concluse"
# (es. gara sospesa mentre era attiva). Si archiviano una sola volta, poi restano.
RECUPERO_ID = ("1686285",)
ATTIVA = re.compile(r"non avviata|gara aperta|attesa|iscrizion", re.I)


def lotto_da_pagina(id_):
    """Ricostruisce la scheda di un lotto dalla sola pagina del bene (quando non e' in nessuna lista)."""
    r = scarica(f"{BASE}/vendita/x-{id_}.html")
    soup = BeautifulSoup(r.text, "html.parser")
    canon = soup.select_one("link[rel=canonical]")
    url = canon.get("href", "") if canon else r.url
    og = soup.select_one('meta[property="og:image"]')
    t = text(soup.select_one("title"))
    for tag in soup(["script", "style"]):
        tag.decompose()
    tt = text(soup)
    m = re.search(r"Tribunale\s*:\s*(.{2,60}?)\s+Referente", tt)
    proc = re.search(r"Procedura\s*n\.?\s*:?\s*(\d+/\d{4})", tt, re.I)
    tipo = re.search(r"Tipo vendita\s*:\s*(.+?)\s+Prezzo base", tt)
    ini = re.search(r"Data vendita\s*:\s*" + DATA_ORA, tt)
    ter = re.search(r"Termine vendita\s*:\s*" + DATA_ORA, tt)
    d = parse_dettagli(r.text)
    l = {
        "id": str(id_),
        "titolo": (t[:100].rstrip() + "...") if len(t) > 100 else t,
        "tribunale": m.group(1).strip(" -") if m else "",
        "procedura": proc.group(1).strip() if proc else "",
        "tipo": tipo.group(1).strip() if tipo else "",
        "prezzo": d.get("prezzo_base"),
        "etichetta": "Prezzo base",
        "inizio": f"{ini.group(1)} {ini.group(2)}" if ini else "",
        "termine": f"{ter.group(1)} {ter.group(2)}" if ter else "",
        "stato": "conclusa",
        "esito": "",
        "foto": og.get("content", "") if og else "",
        "url": url,
    }
    l.update(d)
    l["dett"] = True
    applica_stato(l)
    return l


def recupera_scomparsi(prec, attive_ids, concluse_ids, archivio, cache, storico):
    """Lotti che erano nell'elenco attive e ora non sono ne' tra le attive ne' tra le concluse (es. gara sospesa):
    legge la loro pagina e li porta in archivio con il loro stato. Restituisce (lotti, errori)."""
    da_fare = [i for i in prec if i not in attive_ids and i not in concluse_ids and i not in archivio]
    da_fare += [i for i in RECUPERO_ID if i not in archivio and i not in da_fare and i not in attive_ids and i not in concluse_ids]
    trovati, errori = [], 0
    for i in da_fare:
        try:
            if i in prec:
                l = dict(prec[i])
                r = scarica(l["url"])
                l.update(parse_dettagli(r.text))
                l["dett"] = True
                l["stato"] = "conclusa"
                l["esito"] = ""
                applica_stato(l)
            else:
                l = lotto_da_pagina(i)
        except requests.HTTPError as e:
            if i in prec and e.response is not None and e.response.status_code < 500:
                l = dict(prec[i])  # pagina non piu' raggiungibile: si tiene quello che si sapeva
                l["stato"] = "conclusa"
                l["esito"] = ""
                applica_stato(l)
            else:
                print(f"Recupero lotto {i} non riuscito: {e}", file=sys.stderr)
                errori += 1
                continue
        except Exception as e:  # noqa: BLE001
            print(f"Recupero lotto {i} non riuscito: {e}", file=sys.stderr)
            errori += 1
            continue
        if l["stato"] != "sospesa" and ATTIVA.search(l.get("stato_asta") or ""):
            print(f"Lotto {i} non in lista ma ancora attivo ({l.get('stato_asta')}): non archiviato.", file=sys.stderr)
            continue
        segna_cloud([l], cache, storico, False)
        print(f"Lotto {i} ({l.get('lotto')}, {l.get('stato')}, {l.get('stato_asta')}) portato in archivio.")
        trovati.append(l)
        time.sleep(1)
    return trovati, errori


def main():
    errori = 0
    budget = [MAX_DETTAGLI]
    # dettagli già letti in passato (lotti attivi + archivio), per non rileggere le stesse pagine
    cache = {l["id"]: l for l in carica(DATA / "archivio.json")}
    cache.update({l["id"]: l for l in carica(DATA / "lotti.json")})
    try:  # prima comparsa su cronoaste.cloud ricostruita dalla cronologia (solo per i lotti gia' presenti prima)
        storico = json.loads((DATA / "cloud_storico.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        storico = {}

    try:
        LETTURE.update(json.loads((DATA / "letture.json").read_text(encoding="utf-8")))
    except (OSError, ValueError):
        pass
    prec = {l["id"]: l for l in carica(DATA / "lotti.json")}  # elenco attive della lettura precedente

    # 1) vendite attive: lette ora, salvate dopo aver controllato i lotti scomparsi
    attive_pronte = None
    try:
        attive = leggi(1)
        if attive and len(prec) >= 10 and len(attive) < len(prec) * 0.5:
            print(f"Lettura sospetta ({len(attive)} contro {len(prec)}): lascio lotti.json com'è.", file=sys.stderr)
            errori += 1
        elif attive:
            attive_pronte = arricchisci(segna_cloud(attive, cache, storico, True), cache, budget)
        else:
            print("Nessun lotto attivo letto: lascio lotti.json com'è.", file=sys.stderr)
            errori += 1
    except Exception as e:  # noqa: BLE001
        print("Errore vendite attive:", e, file=sys.stderr)
        errori += 1

    # 2) vendite concluse: si accumulano nell'archivio
    recupero_fallito = False
    try:
        concluse = leggi(2) + leggi(3)
        if concluse:
            concluse = arricchisci(segna_cloud(concluse, cache, storico, False), cache, budget)
            archivio = {l["id"]: l for l in carica(DATA / "archivio.json")}
            for l in concluse:
                archivio[l["id"]] = l
            # lotti spariti dalle attive senza comparire tra le concluse (es. gara sospesa): non vanno persi
            if attive_pronte is not None:
                trovati, err = recupera_scomparsi(
                    prec, {l["id"] for l in attive_pronte}, {l["id"] for l in concluse}, archivio, cache, storico)
                for l in trovati:
                    archivio[l["id"]] = l
                if err:
                    errori += err
                    recupero_fallito = True  # riprova alla prossima lettura: lotti.json resta quello di prima
            # dalla più recente alla più vecchia (data di termine gg/mm/aaaa hh:mm)
            def chiave(l):
                g = re.match(r"(\d+)/(\d+)/(\d+)\s+(\d+):(\d+)", l.get("termine", ""))
                return tuple(int(x) for x in (g.group(3), g.group(2), g.group(1), g.group(4), g.group(5))) if g else (0,)
            salva(DATA / "archivio.json", sorted(archivio.values(), key=chiave, reverse=True))
        else:
            print("Nessuna vendita conclusa letta: lascio archivio.json com'è.", file=sys.stderr)
    except Exception as e:  # noqa: BLE001
        print("Errore archivio:", e, file=sys.stderr)
        errori += 1
        if attive_pronte is not None and set(prec) - {l["id"] for l in attive_pronte}:
            recupero_fallito = True  # lotti spariti non ancora controllati: tengo la lista precedente e riprovo

    if attive_pronte is not None and not recupero_fallito:
        salva(DATA / "lotti.json", attive_pronte)
        ids = {str(l["id"]) for l in attive_pronte}
        (DATA / "letture.json").write_text(
            json.dumps({k: v for k, v in LETTURE.items() if k in ids}, sort_keys=True, separators=(",", ":")), encoding="utf-8")

    sys.exit(1 if errori else 0)


if __name__ == "__main__":
    main()
