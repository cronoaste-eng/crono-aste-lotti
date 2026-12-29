#!/usr/bin/env python3
"""Pubblica i beni nuovi sulla Pagina Facebook e su Instagram di Crono Aste (un post per bene).

Per ogni bene nuovo: crea la cartolina 4:5 (immagine_social.py), la carica sulla Pagina Facebook
come foto con didascalia e link, poi la pubblica anche su Instagram (account professionale).
Stato (beni gia' trattati, token Instagram rinnovato) nella cache di Actions: cartella state_social,
NON nel repository. Primo avvio senza stato: segna i beni presenti come visti e non pubblica nulla.

Variabili d'ambiente:
  SOCIAL_MODE  dry (default: crea le immagini in out_social/ e stampa le didascalie, non pubblica nulla)
               uno (pubblica davvero SOLO il bene piu' recente: prova)
               send (pubblica davvero i beni nuovi, nei limiti di cadenza)
               storia (prova: pubblica davvero SOLO la Storia del bene piu' recente, senza post)
  SOCIAL_STORIE (default 1: Storie sfalsate, una per esecuzione, dal bene pubblicato in un'esecuzione precedente; 0 = solo post)
  FB_PAGE_TOKEN (segreto), FB_PAGE_ID, INSTAGRAM_TOKEN (segreto), IG_USER_ID
  SOCIAL_MAX_RUN (default 2: beni per esecuzione), SOCIAL_MAX_DAY (default 20: beni al giorno;
                 alzato da 8 il 29 dic 2026 per smaltire l'arretrato Instagram dei post di gruppo)
  SOCIAL_ORE (default 9-19 ore italiane, solo giorni feriali; SOCIAL_FORCE=1 ignora orario e giorno)
"""
import html
import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

import immagine_social

BASE = Path(__file__).parent
LOTTI = BASE / "data" / "lotti.json"
STATO = BASE / "state_social" / "stato.json"
USCITA = BASE / "out_social"
REGISTRO = BASE / "data" / "social_log.json"  # registro permanente dei post (letto dal Gestionale)
MODE = (os.environ.get("SOCIAL_MODE") or "dry").strip().lower()
FORCE = os.environ.get("SOCIAL_FORCE") == "1"
STORIE = os.environ.get("SOCIAL_STORIE", "1") != "0"
STORIA_ORE_MAX = 20  # una Storia non ancora uscita dopo 20 ore dal post si scarta
GRUPPI_ON = os.environ.get("SOCIAL_GRUPPI", "1") == "1"  # Facebook: post di gruppo, Instagram invariato
ORE_GRUPPI = (10, 13, 17)  # al massimo un post di gruppo per ciascuna fascia
MAX_FOTO = 10
GRUPPI = [("\U0001F69A Auto, furgoni e veicoli all'asta", "veicoli", ("Auto", "Furgone", "Veicolo", "Imbarcazione")),
          ("\U0001F3E0 Immobili, terreni e aziende all'asta", "immobili", ("Immobile", "Terreno", "Azienda")),
          ("\U0001FA91 Arredi ed elettrodomestici all'asta", "arredi", ("Arredi",)),
          ("\U0001F6E0 Attrezzature e altri beni all'asta", "altro", ("Attrezzature", "Bene"))]
MAX_RUN = int(os.environ.get("SOCIAL_MAX_RUN") or 2)
MAX_DAY = int(os.environ.get("SOCIAL_MAX_DAY") or 20)
ORE = os.environ.get("SOCIAL_ORE") or "9-19"
FB_TOKEN = os.environ.get("FB_PAGE_TOKEN", "")
FB_PAGE = os.environ.get("FB_PAGE_ID", "")
IG_TOKEN = os.environ.get("INSTAGRAM_TOKEN", "")
IG_USER = os.environ.get("IG_USER_ID") or "17841445610038092"
GRAPH_FB = "https://graph.facebook.com"
GRAPH_IG = "https://graph.instagram.com"
PIATTAFORMA = "https://cronoaste.fallcoaste.it"
SITO_BENI = "https://cronoaste.cloud/beni-in-vendita/?utm_source=facebook&utm_medium=social&utm_campaign=bene_nuovo"
RINNOVO_GIORNI = 30   # il token Instagram dura 60 giorni: lo rinnoviamo dopo 30
MAX_TENTATIVI_IG = 5  # oltre questi tentativi il recupero Instagram si arrende


def carica(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def quando(s):
    m = re.search(r"(\d+)/(\d+)/(\d+)\s+(\d+):(\d+)", s or "")
    return datetime(int(m.group(3)), int(m.group(2)), int(m.group(1)), int(m.group(4)), int(m.group(5))) if m else None


def scadenza(l):
    d = [quando(l.get("termine_carta")), quando(l.get("termine_bonifico")), quando(l.get("termine"))]
    d = [x for x in d if x]
    return min(d) if d else datetime(2100, 1, 1)


def euro(n):
    p = f"{float(n):.2f}".split(".")
    return re.sub(r"\B(?=(\d{3})+(?!\d))", ".", p[0]) + "," + p[1]


def titolo_completo(l):
    """La piattaforma accorcia i titoli lunghi con "...": se serve rileggiamo il titolo intero dalla pagina del bene."""
    t = (l.get("titolo") or "").strip()
    if t.endswith("...") and l.get("url"):
        try:
            r = requests.get(l["url"], headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
            m = re.search(r"<h1[^>]*>(.*?)</h1>", r.text, re.S)
            if r.ok and m:
                intero = html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", m.group(1)))).strip()
                if len(intero) > len(t) - 3:
                    t = intero
        except Exception as e:  # noqa: BLE001
            print("Titolo intero non letto (%s): uso quello breve." % e, file=sys.stderr)
    t = t.rstrip(" .")
    if len(t) > 160:
        taglio = max(t.rfind(x, 60, 160) for x in (", ", "; ", " - ", ". ", ": "))
        if taglio > 0:
            t = t[:taglio].rstrip(" .,;:-")
        else:
            t = t[:157].rsplit(" ", 1)[0].rstrip(" .,;:-") + "..."
    elif (l.get("titolo") or "").strip().endswith("..."):
        t = t.rstrip(" ,;:-")
    return t


REGIONI = {"catania": "Sicilia", "siracusa": "Sicilia", "caltagirone": "Sicilia", "patti": "Sicilia", "enna": "Sicilia",
           "barcellona pozzo di gotto": "Sicilia", "messina": "Sicilia", "palermo": "Sicilia", "cosenza": "Calabria",
           "paola": "Calabria", "castrovillari": "Calabria", "milano": "Lombardia", "teramo": "Abruzzo"}
TEMI = [  # (parole nel titolo, etichetta, hashtag)
    (("furgon", "autocarro furgonato", "fiorino", "dobl"), "Furgone", "#furgoni #furgoniusati"),
    (("autovettura", "autoveicolo", r"auto\b"), "Auto", "#autousate #autoallasta"),
    (("veicolo", "autocarro", "camion", "motociclo", "motoveicolo", "scooter", "rimorchio"), "Veicolo", "#autousate #motousate"),
    (("villa", "appartamento", "immobile", "abitazione", "fabbricato", "quota indivisa", r"local[ei]\b"), "Immobile", "#immobili #casaallasta"),
    (("terreno", "terreni"), "Terreno", "#terreni #terrenoinvendita"),
    (("azienda", "punto vendita", "compendio"), "Azienda", "#aziendainvendita #cessioneazienda"),
    (("imbarcazione",), "Imbarcazione", "#barche #nautica"),
    (("arred", "mobilio", "divano", r"lett[oi]\b", "tavolo", "armadio", "vetrina", "elettrodomestic", "pianoforte", "biliardo", "calcio balilla"), "Arredi", "#arredamento #occasione"),
    (("benna", "bancone", "macchin", "attrezzature", "gruppo elettrogeno", r"gru\b", "frigo", "utensileria"), "Attrezzature", "#attrezzature #macchinari"),
]


def _pos(testo, parole):
    """Posizione della prima parola (a inizio parola) trovata nel testo, o None."""
    p = [m.start() for w in parole for m in [re.search(r"(?<![a-zàèéìòù])" + w, testo)] if m]
    return min(p) if p else None


def tema(l):
    """Vince il tema la cui parola compare per prima nel titolo (poi la categoria): 'arredi ... in villa' = Arredi."""
    for testo in ((l.get("titolo") or "").lower(), (l.get("categoria") or "").lower()):
        best = None
        for parole, nome, tag in TEMI:
            p = _pos(testo, parole)
            if p is not None and (best is None or p < best[0]):
                best = (p, nome, tag)
        if best:
            return best[1], best[2]
    return "Bene", "#occasione"


def giorni_a(l):
    d = scadenza(l)
    return max(0, (d - datetime.now(ZoneInfo("Europe/Rome")).replace(tzinfo=None)).days)


def hashtag(l):
    reg = REGIONI.get((l.get("tribunale") or "").strip().lower())
    tag = ["#asteGiudiziarie", "#venditeGiudiziarie", "#cronoaste"]
    if reg:
        tag.append("#" + reg.replace(" ", ""))
    cit = re.sub(r"[^a-z]", "", (l.get("tribunale") or "").lower())
    if cit:
        tag.append("#" + cit)
    tag.append(tema(l)[1])
    return " ".join(tag)


def pagina_bene(l, fonte):
    """Indirizzo della pagina del bene su cronoaste.cloud; se la pagina non c'e' ancora, la piattaforma."""
    s = carica(LOTTI.parent / "beni" / ("%s.json" % l.get("id")))
    if s and s.get("via") and not s.get("chiusa"):
        return "https://cronoaste.cloud%s?utm_source=%s&utm_medium=social&utm_campaign=bene_nuovo" % (s["via"], fonte)
    return l.get("url") or PIATTAFORMA


def didascalia(l, instagram):
    min_ = l.get("prezzo_minimo")
    prezzo = min_ if min_ is not None else l.get("prezzo")
    etichetta = "Offerta minima" if min_ is not None else "Prezzo base"
    nome, _ = tema(l)
    dep = l.get("termine_carta") or l.get("termine_bonifico") or ""
    ini = (l.get("inizio") or "").split(" ")
    if prezzo is not None and prezzo >= 100:
        gancio = "%s da € %s" % (nome, euro(prezzo))
    else:
        gancio = "%s all'asta" % nome
    if l.get("tribunale"):
        gancio += " - " + l["tribunale"]
    n = giorni_a(l)
    # solo se la scadenza e' futura (una data gia' passata non e' "ultimi giorni")
    futura = scadenza(l) >= datetime.now(ZoneInfo("Europe/Rome")).replace(tzinfo=None)
    scad = ("ULTIMI GIORNI: offerte entro il %s" % dep.split(" ")[0]) if (dep and futura and n <= 7) else ""
    parti = []
    if l.get("tribunale"):
        parti.append("Trib. " + l["tribunale"])
    if l.get("procedura"):
        parti.append("Proc. " + l["procedura"])
    if l.get("lotto"):
        parti.append(l["lotto"])
    testa = " - ".join(parti)
    righe = [gancio] + ([scad] if scad else []) + [""] + ([l["titolo"], ""] if l.get("titolo") else []) + ([testa] if testa else [])
    if prezzo is not None:
        righe.append("%s: € %s" % (etichetta, euro(prezzo)))
    if dep:
        righe.append("Offerte entro %s" % dep)
    if ini[0]:
        righe.append("Asta il %s%s" % (ini[0], (" ore " + ini[1]) if len(ini) > 1 else ""))
    righe.append("")
    if instagram:
        righe.append("Dettagli e offerte: link in bio")
        righe.append(hashtag(l))
    else:
        righe.append("Vedi il bene e partecipa: %s" % pagina_bene(l, "facebook"))
        righe.append("")
        righe.append("Tutti i beni in vendita: %s" % SITO_BENI)
    return "\n".join(righe)


def ora_italia():
    return datetime.now(ZoneInfo("Europe/Rome"))


def dentro_orario(adesso):
    if adesso.weekday() >= 5:
        return False
    a, b = [int(x) for x in ORE.split("-")]
    return a <= adesso.hour < b


def errore_api(r):
    try:
        e = r.json().get("error", {})
        return "%s (codice %s)" % (e.get("message", r.text[:200]), e.get("code"))
    except ValueError:
        return r.text[:200]


def pubblica_facebook(img_path, testo):
    """Carica la foto sulla Pagina (pubblicata). Restituisce l'indirizzo pubblico dell'immagine."""
    with open(img_path, "rb") as f:
        r = requests.post("%s/%s/photos" % (GRAPH_FB, FB_PAGE), data={"caption": testo, "access_token": FB_TOKEN},
                          files={"source": ("bene.jpg", f, "image/jpeg")}, timeout=90)
    if not r.ok:
        raise RuntimeError("Facebook: " + errore_api(r))
    foto_id = r.json().get("id")
    r2 = requests.get("%s/%s" % (GRAPH_FB, foto_id), params={"fields": "images", "access_token": FB_TOKEN}, timeout=30)
    if not r2.ok:
        raise RuntimeError("Facebook (immagine): " + errore_api(r2))
    imgs = r2.json().get("images") or []
    return foto_id, (imgs[0]["source"] if imgs else "")


def pubblica_instagram(url_img, testo, token):
    r = requests.post("%s/%s/media" % (GRAPH_IG, IG_USER),
                      data={"image_url": url_img, "caption": testo, "access_token": token}, timeout=60)
    if not r.ok:
        raise RuntimeError("Instagram (contenitore): " + errore_api(r))
    cid = r.json()["id"]
    for _ in range(12):
        s = requests.get("%s/%s" % (GRAPH_IG, cid), params={"fields": "status_code", "access_token": token}, timeout=30)
        stato = (s.json() or {}).get("status_code") if s.ok else None
        if stato == "FINISHED":
            break
        if stato in ("ERROR", "EXPIRED"):
            raise RuntimeError("Instagram: elaborazione immagine fallita (%s)" % stato)
        time.sleep(5)
    p = requests.post("%s/%s/media_publish" % (GRAPH_IG, IG_USER), data={"creation_id": cid, "access_token": token}, timeout=60)
    if not p.ok:
        raise RuntimeError("Instagram (pubblicazione): " + errore_api(p))
    return p.json().get("id")


def url_foto(foto_id, token):
    r = requests.get("%s/%s" % (GRAPH_FB, foto_id), params={"fields": "images", "access_token": token}, timeout=30)
    if not r.ok:
        raise RuntimeError("Facebook (immagine): " + errore_api(r))
    imgs = r.json().get("images") or []
    return imgs[0]["source"] if imgs else ""


def recupera_instagram(registro, attivi, token_ig, adesso):
    """Un bene uscito su Facebook ma non su Instagram per un errore passeggero di Meta (10 dic: bene 1765491,
    'Media ID is not available') viene riprovato nei run successivi: un bene per esecuzione, solo se e' ancora
    tra i lotti attivi, entro 72 ore dal post Facebook e per un numero limitato di tentativi. Restituisce True
    se il registro e' stato modificato (va risalvato)."""
    if not token_ig:
        return False
    for v in registro:
        if not (v.get("facebook") and not v.get("instagram") and v.get("foto_id")):
            continue
        if v.get("fb_post"):  # uscito in un post di gruppo: Instagram ha la sua coda
            continue
        if (v.get("ig_tentativi") or 0) >= MAX_TENTATIVI_IG:
            continue
        try:
            ore = (adesso - datetime.fromisoformat(v["facebook"])).total_seconds() / 3600
        except (ValueError, TypeError):
            ore = 999
        if ore > 72 or v["id"] not in attivi:
            continue
        l = attivi[v["id"]]
        l["titolo"] = titolo_completo(l)
        try:
            url_img = url_foto(v["foto_id"], FB_TOKEN)
            if not url_img:
                raise RuntimeError("immagine Facebook non trovata")
            post = pubblica_instagram(url_img, didascalia(l, True), token_ig)
            v["instagram"] = adesso.isoformat(timespec="seconds")
            print("Instagram ok (recupero): bene %s (post %s)." % (v["id"], post))
        except Exception as e:  # noqa: BLE001
            v["ig_tentativi"] = (v.get("ig_tentativi") or 0) + 1
            print("ATTENZIONE recupero Instagram, bene %s (tentativo %d): %s" % (v["id"], v["ig_tentativi"], e), file=sys.stderr)
        return True
    return False


def pubblica_storia_facebook(img_path):
    """Storia sulla Pagina: foto caricata senza pubblicarla sul diario, poi trasformata in Storia. Restituisce l'indirizzo dell'immagine."""
    with open(img_path, "rb") as f:
        r = requests.post("%s/%s/photos" % (GRAPH_FB, FB_PAGE), data={"published": "false", "access_token": FB_TOKEN},
                          files={"source": ("storia.jpg", f, "image/jpeg")}, timeout=90)
    if not r.ok:
        raise RuntimeError("Facebook storia (foto): " + errore_api(r))
    foto_id = r.json().get("id")
    r2 = requests.post("%s/%s/photo_stories" % (GRAPH_FB, FB_PAGE), data={"photo_id": foto_id, "access_token": FB_TOKEN}, timeout=60)
    if not r2.ok:
        raise RuntimeError("Facebook storia: " + errore_api(r2))
    r3 = requests.get("%s/%s" % (GRAPH_FB, foto_id), params={"fields": "images", "access_token": FB_TOKEN}, timeout=30)
    imgs = (r3.json().get("images") or []) if r3.ok else []
    return foto_id, (imgs[0]["source"] if imgs else "")


def pubblica_storia_instagram(url_img, token):
    r = requests.post("%s/%s/media" % (GRAPH_IG, IG_USER),
                      data={"image_url": url_img, "media_type": "STORIES", "access_token": token}, timeout=60)
    if not r.ok:
        raise RuntimeError("Instagram storia (contenitore): " + errore_api(r))
    cid = r.json()["id"]
    for _ in range(12):
        s = requests.get("%s/%s" % (GRAPH_IG, cid), params={"fields": "status_code", "access_token": token}, timeout=30)
        stato = (s.json() or {}).get("status_code") if s.ok else None
        if stato == "FINISHED":
            break
        if stato in ("ERROR", "EXPIRED"):
            raise RuntimeError("Instagram storia: elaborazione fallita (%s)" % stato)
        time.sleep(5)
    p = requests.post("%s/%s/media_publish" % (GRAPH_IG, IG_USER), data={"creation_id": cid, "access_token": token}, timeout=60)
    if not p.ok:
        raise RuntimeError("Instagram storia (pubblicazione): " + errore_api(p))
    return p.json().get("id")


def pubblica_storie(l, token_ig):
    """Una Storia su Facebook e una su Instagram per il bene. Un errore qui non ferma i post: si scrive e si va avanti."""
    img = immagine_social.crea_storia(l)
    percorso = USCITA / ("%s_storia.jpg" % l["id"])
    img.save(percorso, quality=92)
    url_img = ""
    try:
        foto_id, url_img = pubblica_storia_facebook(percorso)
        print("Storia Facebook ok: bene %s (foto %s)." % (l["id"], foto_id))
    except Exception as e:  # noqa: BLE001
        print("ATTENZIONE storia Facebook, bene %s: %s" % (l["id"], e), file=sys.stderr)
    try:
        if not (token_ig and url_img):
            raise RuntimeError("manca il token Instagram o l'immagine")
        print("Storia Instagram ok: bene %s (post %s)." % (l["id"], pubblica_storia_instagram(url_img, token_ig)))
    except Exception as e:  # noqa: BLE001
        print("ATTENZIONE storia Instagram, bene %s: %s" % (l["id"], e), file=sys.stderr)


def rinnova_token(stato):
    """Il token Instagram dura 60 giorni: dopo 30 giorni ne chiediamo uno nuovo e lo teniamo nello stato."""
    token = stato.get("ig_token") or IG_TOKEN
    ultimo = stato.get("ig_rinnovato") or ""
    try:
        giorni = (datetime.now() - datetime.fromisoformat(ultimo)).days if ultimo else 999
    except ValueError:
        giorni = 999
    if giorni < RINNOVO_GIORNI or not token:
        return token
    r = requests.get("%s/refresh_access_token" % GRAPH_IG,
                     params={"grant_type": "ig_refresh_token", "access_token": token}, timeout=30)
    if r.ok and r.json().get("access_token"):
        stato["ig_token"] = r.json()["access_token"]
        stato["ig_rinnovato"] = datetime.now().isoformat(timespec="seconds")
        print("Token Instagram rinnovato.")
        return stato["ig_token"]
    print("Rinnovo del token Instagram non riuscito: %s" % errore_api(r), file=sys.stderr)
    return token


def riga_gruppo(n, l):
    min_ = l.get("prezzo_minimo")
    prezzo = min_ if min_ is not None else l.get("prezzo")
    titolo = l["titolo"] if len(l["titolo"]) <= 70 else l["titolo"][:70].rsplit(" ", 1)[0].rstrip(" .,;:-") + "..."
    info = []
    if prezzo is not None:
        info.append("da \u20ac %s" % euro(prezzo))
    dep = l.get("termine_carta") or l.get("termine_bonifico") or ""
    if dep:
        info.append("offerte entro il %s" % dep.split(" ")[0])
    if l.get("tribunale"):
        info.append("Trib. " + l["tribunale"])
    return "%d. %s\n%s\n%s" % (n, titolo, " - ".join(info), pagina_bene(l, "facebook").split("&")[0])


def testo_gruppo(intestazione, beni):
    testa = "%s: %d %s" % (intestazione, len(beni), "nuovo" if len(beni) == 1 else "nuovi")
    return "\n\n".join([testa] + [riga_gruppo(i, l) for i, l in enumerate(beni, 1)] + ["Tutti i beni in vendita: " + SITO_BENI.split("&")[0]])


def scegli_gruppo(coda):
    """Prima il gruppo con la scadenza piu' vicina, a parita' quello con piu' beni."""
    scelte = []
    for intestazione, nome, temi in GRUPPI:
        g = sorted((l for l in coda if tema(l)[0] in temi), key=scadenza)
        if g:
            scelte.append((scadenza(g[0]), -len(g), intestazione, g[:MAX_FOTO]))
    if not scelte:
        return None, []
    s = min(scelte, key=lambda x: x[:2])
    return s[2], s[3]


def carica_foto_nascosta(percorso):
    """Foto caricata sulla Pagina senza comparire nel diario. Restituisce (id, indirizzo)."""
    with open(percorso, "rb") as f:
        r = requests.post("%s/%s/photos" % (GRAPH_FB, FB_PAGE), data={"published": "false", "access_token": FB_TOKEN},
                          files={"source": ("bene.jpg", f, "image/jpeg")}, timeout=90)
    if not r.ok:
        raise RuntimeError("Facebook (foto): " + errore_api(r))
    foto_id = r.json().get("id")
    return foto_id, url_foto(foto_id, FB_TOKEN)


def pubblica_gruppo(attivi, registro, visti, adesso):
    """Un post con piu' foto, se la fascia di oggi e' ancora libera. Restituisce il numero di errori."""
    oggi = adesso.strftime("%Y-%m-%d")
    dovuti = sum(1 for h in ORE_GRUPPI if adesso.hour >= h)
    fatti = len({v.get("fb_post") for v in registro if v.get("fb_post") and str(v.get("facebook")).startswith(oggi)})
    if fatti >= dovuti and not FORCE:
        return 0
    voci = {v["id"]: v for v in registro}
    # in coda: mai usciti su Facebook (esclusi quelli segnati visti al primo avvio, che non hanno una voce)
    coda = [l for i, l in attivi.items()
            if not voci.get(i, {}).get("facebook") and (i in voci or i not in visti)
            and scadenza(l) >= adesso.replace(tzinfo=None)]
    intestazione, beni = scegli_gruppo(coda)
    if not beni:
        return 0
    foto = []
    for l in beni:
        l["titolo"] = titolo_completo(l)
        try:
            percorso = USCITA / ("%s.jpg" % l["id"])
            immagine_social.crea(l).save(percorso, quality=92)
            if MODE == "dry":
                foto.append((l, None))
                continue
            foto.append((l, carica_foto_nascosta(percorso)[0]))
        except Exception as e:  # noqa: BLE001
            print("ATTENZIONE foto del bene %s: %s" % (l["id"], e), file=sys.stderr)
    if not foto:
        return 1
    testo = testo_gruppo(intestazione, [l for l, _ in foto])
    if MODE == "dry":
        print("--- post di gruppo ---\n%s\n" % testo)
        return 0
    dati = {"message": testo, "access_token": FB_TOKEN}
    for i, (_, fid) in enumerate(foto):
        dati["attached_media[%d]" % i] = json.dumps({"media_fbid": fid})
    r = requests.post("%s/%s/feed" % (GRAPH_FB, FB_PAGE), data=dati, timeout=90)
    if not r.ok:
        print("ERRORE Facebook, post di gruppo: %s" % errore_api(r), file=sys.stderr)
        return 1
    post = r.json().get("id")
    for l, fid in foto:
        v = voci.get(l["id"])
        if v is None:
            v = {"id": l["id"], "titolo": l.get("titolo"), "tribunale": l.get("tribunale"), "asta": l.get("inizio"),
                 "instagram": None}
            registro.append(v)
        v.update(facebook=adesso.isoformat(timespec="seconds"), fb_post=post, foto_id=v.get("foto_id") or fid)
    print("Facebook ok: post di gruppo %s con %d beni." % (post, len(foto)))
    return 0


def main():
    d = carica(LOTTI)
    lotti = [l for l in (d or {}).get("lotti", []) if l.get("stato") == "attiva" and l.get("id") and l.get("foto")]
    if not lotti:
        print("Nessun lotto attivo letto: non faccio nulla.")
        return 0
    attivi = {l["id"]: l for l in lotti}
    stato = carica(STATO)
    if stato is None:
        print("Primo avvio: segno come visti %d beni, nessuna pubblicazione." % len(lotti))
        if MODE != "dry":
            STATO.parent.mkdir(exist_ok=True)
            STATO.write_text(json.dumps({"visti": [l["id"] for l in lotti], "giorni": {}}), encoding="utf-8")
        return 0

    adesso = ora_italia()
    oggi = adesso.strftime("%Y-%m-%d")
    if MODE == "send" and not FORCE and not dentro_orario(adesso):
        print("Fuori orario (%s, solo giorni feriali %s): non pubblico." % (adesso.strftime("%a %H:%M"), ORE))
        return 0
    visti = set(stato.get("visti", []))
    # Lo stato in cache non si salva se il run fallisce (24 nov: lotti 31 e 32 ripubblicati).
    # Il registro data/social_log.json invece si salva sempre: un bene gia' uscito su Facebook non si ripubblica.
    registro_prec = carica(REGISTRO) or []
    if MODE in ("uno", "send"):
        if recupera_instagram(registro_prec, attivi, rinnova_token(stato), adesso):
            REGISTRO.parent.mkdir(exist_ok=True)
            REGISTRO.write_text(json.dumps(registro_prec, ensure_ascii=False, indent=1), encoding="utf-8")
    visti |= {str(v.get("id")) for v in registro_prec if v.get("id") and (v.get("instagram") if GRUPPI_ON else v.get("facebook"))}
    nuovi = [l for l in lotti if l["id"] not in visti]
    if MODE in ("uno", "storia"):
        nuovi = sorted(lotti, key=lambda l: quando(l.get("pubblicata")) or datetime(2000, 1, 1), reverse=True)[:1]
    else:
        nuovi.sort(key=scadenza)
    fatti_oggi = max(stato.get("giorni", {}).get(oggi, 0),
                     sum(1 for v in registro_prec if str(v.get("instagram" if GRUPPI_ON else "facebook") or "").startswith(oggi)))
    disponibili = max(0, MAX_DAY - fatti_oggi) if MODE == "send" else MAX_RUN
    da_fare = nuovi[: min(MAX_RUN, disponibili)]
    print("Beni nuovi: %d; oggi gia' pubblicati: %d; questa volta: %d." % (len(nuovi), fatti_oggi, len(da_fare)))
    if not da_fare and not (MODE == "send" and (GRUPPI_ON or (STORIE and stato.get("storie")))):
        return 0
    USCITA.mkdir(exist_ok=True)
    token_ig = rinnova_token(stato) if MODE in ("uno", "send", "storia") else IG_TOKEN
    errori = 0
    nuove_storie = []
    registro = carica(REGISTRO) or []
    for l in da_fare:
        l["titolo"] = titolo_completo(l)
        if MODE == "storia":
            pubblica_storie(l, token_ig)
            continue
        img = immagine_social.crea(l)
        percorso = USCITA / ("%s.jpg" % l["id"])
        img.save(percorso, quality=92)
        if MODE == "dry":
            immagine_social.crea_storia(l).save(USCITA / ("%s_storia.jpg" % l["id"]), quality=92)
            print("--- %s ---\nFacebook:\n%s\nInstagram:\n%s\n" % (l["id"], didascalia(l, False), didascalia(l, True)))
            continue
        if GRUPPI_ON and MODE == "send":
            try:
                if not token_ig:
                    raise RuntimeError("manca il token Instagram")
                foto_id, url_img = carica_foto_nascosta(percorso)
                post = pubblica_instagram(url_img, didascalia(l, True), token_ig)
            except Exception as e:  # noqa: BLE001
                print("ERRORE Instagram, bene %s: %s" % (l["id"], e), file=sys.stderr)
                errori += 1
                falliti = stato.setdefault("ig_err", {})
                falliti[l["id"]] = falliti.get(l["id"], 0) + 1
                if falliti[l["id"]] >= MAX_TENTATIVI_IG:
                    visti.add(l["id"])
                continue
            print("Instagram ok: bene %s (post %s)." % (l["id"], post))
            v = next((x for x in registro if x.get("id") == l["id"]), None)
            if v is None:
                v = {"id": l["id"], "titolo": l.get("titolo"), "tribunale": l.get("tribunale"), "asta": l.get("inizio"),
                     "facebook": None, "foto_id": foto_id}
                registro.append(v)
            v["instagram"] = adesso.isoformat(timespec="seconds")
            visti.add(l["id"])
            stato.setdefault("giorni", {})[oggi] = stato.get("giorni", {}).get(oggi, 0) + 1
            if STORIE:
                nuove_storie.append({"id": l["id"], "quando": v["instagram"]})
            continue
        try:
            foto_id, url_img = pubblica_facebook(percorso, didascalia(l, False))
        except Exception as e:  # noqa: BLE001
            print("ERRORE Facebook, bene %s: %s" % (l["id"], e), file=sys.stderr)
            errori += 1
            break  # nulla pubblicato: riproveremo alla prossima esecuzione
        print("Facebook ok: bene %s (foto %s)." % (l["id"], foto_id))
        voce = {"id": l["id"], "titolo": l.get("titolo"), "tribunale": l.get("tribunale"), "asta": l.get("inizio"),
                "facebook": adesso.isoformat(timespec="seconds"), "instagram": None, "foto_id": foto_id}
        registro.append(voce)
        visti.add(l["id"])  # su Facebook e' uscito: non lo ripubblichiamo mai piu'
        stato.setdefault("giorni", {})[oggi] = stato.get("giorni", {}).get(oggi, 0) + 1
        try:
            if not (token_ig and url_img):
                raise RuntimeError("manca il token Instagram o l'immagine")
            post = pubblica_instagram(url_img, didascalia(l, True), token_ig)
            print("Instagram ok: bene %s (post %s)." % (l["id"], post))
            voce["instagram"] = adesso.isoformat(timespec="seconds")
        except Exception as e:  # noqa: BLE001
            print("ERRORE Instagram, bene %s: %s" % (l["id"], e), file=sys.stderr)
            errori += 1
        if STORIE:
            nuove_storie.append({"id": l["id"], "quando": adesso.isoformat(timespec="seconds")})
    if GRUPPI_ON and MODE in ("send", "dry"):
        errori += pubblica_gruppo({l["id"]: l for l in lotti}, registro, visti, adesso)
    if MODE in ("uno", "send"):
        # Storie sfalsate: a ogni esecuzione esce UNA Storia, di un bene pubblicato in una esecuzione precedente
        attivi = {l["id"]: l for l in lotti}
        coda = []
        for it in stato.get("storie", []):
            try:
                ore = (adesso - datetime.fromisoformat(it["quando"])).total_seconds() / 3600
            except (KeyError, ValueError, TypeError):
                ore = 999
            if ore <= STORIA_ORE_MAX and it.get("id") in attivi:
                coda.append(it)
        if STORIE and coda:
            it = coda.pop(0)
            bene = attivi[it["id"]]
            bene["titolo"] = titolo_completo(bene)
            pubblica_storie(bene, token_ig)
        stato["storie"] = coda + nuove_storie
    if MODE in ("uno", "send", "storia"):
        stato["visti"] = sorted(visti)
        stato["giorni"] = {k: v for k, v in stato.get("giorni", {}).items() if k >= oggi[:8] + "01"}
        STATO.parent.mkdir(exist_ok=True)
        STATO.write_text(json.dumps(stato), encoding="utf-8")
        if MODE in ("uno", "send"):
            REGISTRO.parent.mkdir(exist_ok=True)
            REGISTRO.write_text(json.dumps(registro, ensure_ascii=False, indent=1), encoding="utf-8")
    return 1 if errori else 0


if __name__ == "__main__":
    if MODE in ("uno", "send", "storia") and not (FB_TOKEN and FB_PAGE):
        print("Mancano FB_PAGE_TOKEN e FB_PAGE_ID")
        sys.exit(1)
    sys.exit(main())
