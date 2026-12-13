#!/usr/bin/env python3
"""Invia su Telegram i beni nuovi della vetrina (uno per messaggio, con foto).

Legge data/lotti.json e tiene l'elenco dei beni gia' inviati in data/inviati.json.
Non tocca scraper.py. Se mancano i codici segreti (TELEGRAM_BOT_TOKEN e TELEGRAM_CHAT_ID)
non fa nulla. Al primo avvio con i codici NON invia niente: segna come "gia' visti" i beni
che ci sono gia', cosi' il canale non viene riempito di colpo. Da li' in poi invia solo i nuovi.

Variabile facoltativa TELEGRAM_DRY_RUN=1: stampa i messaggi senza inviarli e senza salvare.
"""
import html
import json
import os
import re
import sys
import time
from datetime import datetime
from zoneinfo import ZoneInfo
from pathlib import Path

import requests

DATA = Path(__file__).parent / "data"
LOTTI = DATA / "lotti.json"
INVIATI = DATA / "inviati.json"
MAX_PER_ESECUZIONE = 2   # al massimo 2 beni nuovi per ogni giro (ogni ora): messaggi scaglionati
MAX_ARRETRATO = 6        # se in coda ci sono piu' di SOGLIA_ARRETRATO beni, fino a 6 per giro (smaltisce in 1-2 giorni)
SOGLIA_ARRETRATO = 10
ORA_DA, ORA_A = 9, 19    # si invia solo lun-ven dalle 9:00 alle 19:00 (ora italiana); fuori orario i beni aspettano
MAX_MEMORIA = 3000       # quanti id ricordare
PIATTAFORMA = "https://cronoaste.fallcoaste.it"


def carica(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def euro(n):
    if n is None:
        return ""
    p = f"{float(n):.2f}".split(".")
    return re.sub(r"\B(?=(\d{3})+(?!\d))", ".", p[0]) + "," + p[1]


def data_ora(s):
    m = re.search(r"(\d+)/(\d+)/(\d+)\s+(\d+):(\d+)", s or "")
    return datetime(int(m.group(3)), int(m.group(2)), int(m.group(1)), int(m.group(4)), int(m.group(5))) if m else None


def scadenza(l):
    """Termine di deposito piu' vicino (carta o bonifico); se manca, l'inizio dell'asta."""
    c = [x for x in (data_ora(l.get("termine_carta")), data_ora(l.get("termine_bonifico"))) if x]
    return min(c) if c else data_ora(l.get("inizio"))


def deposito(l):
    c, b = l.get("termine_carta"), l.get("termine_bonifico")
    if c and b and c != b:
        return f"Offerte con carta entro: {c}\nOfferte con bonifico entro: {b}"
    d = c or b
    return f"Deposito offerte entro: {d}" if d else ""


def pagina_bene(l, fonte):
    """Indirizzo della pagina del bene su cronoaste.cloud; se la pagina non c'e' ancora, la piattaforma."""
    s = carica(DATA / "beni" / ("%s.json" % l.get("id")))
    if s and s.get("via") and not s.get("chiusa"):
        return "https://cronoaste.cloud%s?utm_source=%s&utm_medium=social&utm_campaign=bene_nuovo" % (s["via"], fonte)
    return l.get("url") or PIATTAFORMA


def testo(l):
    e = html.escape
    min_ = l.get("prezzo_minimo")
    prezzo = min_ if min_ is not None else l.get("prezzo")
    etichetta = "Offerta minima" if min_ is not None else "Prezzo base"
    titolo = (l.get("titolo") or "").strip()
    if len(titolo) > 220:
        titolo = titolo[:217] + "..."
    righe = [
        "<b>Nuovo bene in vendita</b>",
        f"Trib. {e(l.get('tribunale') or '-')} - Proc. n. {e(l.get('procedura') or '-')}",
        e(titolo),
        "",
    ]
    if prezzo is not None:
        righe.append(f"<b>{etichetta}: EUR {euro(prezzo)}</b>")
    if l.get("inizio"):
        righe.append(f"Inizio asta: {e(l['inizio'])}")
    dep = deposito(l)
    if dep:
        righe.append(e(dep))
    url = pagina_bene(l, "telegram")
    righe.append(f'<a href="{e(url, quote=True)}">Vedi il bene e partecipa</a>')
    return "\n".join(righe)[:1000]


def invia(token, chat, l, dry):
    t = testo(l)
    if dry:
        print("----\n" + t + "\nFOTO:", l.get("foto"))
        return True
    base = f"https://api.telegram.org/bot{token}/"
    foto = l.get("foto") or ""
    if foto.startswith("https://"):
        r = requests.post(base + "sendPhoto", data={"chat_id": chat, "photo": foto, "caption": t, "parse_mode": "HTML"}, timeout=30)
        if r.ok:
            return True
        print(f"Foto non accettata per {l.get('id')} ({r.status_code}), provo senza foto.", file=sys.stderr)
    r = requests.post(base + "sendMessage", data={"chat_id": chat, "text": t, "parse_mode": "HTML", "disable_web_page_preview": "false"}, timeout=30)
    if not r.ok:
        print(f"Invio non riuscito per {l.get('id')}: {r.status_code} {r.text[:200]}", file=sys.stderr)
    return r.ok


def main():
    dry = os.environ.get("TELEGRAM_DRY_RUN") == "1"
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not dry and not (token and chat):
        print("Telegram: codici non impostati, non faccio nulla.")
        return
    adesso = datetime.now(ZoneInfo("Europe/Rome"))
    ora = adesso.hour
    if not dry and (adesso.weekday() >= 5 or not (ORA_DA <= ora < ORA_A)):
        print(f"Telegram: fuori orario (giorno {adesso.weekday()}, {ora}:xx), i beni nuovi aspettano.")
        return
    dati = carica(LOTTI)
    lotti = [l for l in (dati or {}).get("lotti", []) if l.get("id")]
    if not lotti:
        print("Telegram: nessun lotto letto, non faccio nulla.")
        return
    inviati = carica(INVIATI)
    if inviati is None:
        if dry:
            print("Telegram (prova): primo avvio, segnerei come gia' visti", len(lotti), "beni senza inviare nulla.")
            return
        INVIATI.write_text(json.dumps({"id": [l["id"] for l in lotti]}, indent=1), encoding="utf-8")
        print(f"Telegram: primo avvio, segnati {len(lotti)} beni come gia' visti. Nessun invio.")
        return
    visti = list(inviati.get("id", []))
    nuovi = [l for l in lotti if l["id"] not in set(visti)]
    # Beni col termine di deposito gia' passato: non si annunciano piu' (si segnano come visti, senza invio).
    adesso_n = adesso.replace(tzinfo=None)
    scaduti = [l for l in nuovi if scadenza(l) and scadenza(l) <= adesso_n]
    if scaduti:
        print(f"Telegram: {len(scaduti)} beni con termine gia' passato, non li annuncio.")
        if not dry:
            visti += [l["id"] for l in scaduti]
            INVIATI.write_text(json.dumps({"id": visti[-MAX_MEMORIA:]}, indent=1), encoding="utf-8")
    nuovi = [l for l in nuovi if l not in scaduti]
    # Prima i beni con il termine di deposito piu' vicino (cosi' nessuno esce a ridosso della vendita), poi i piu' vecchi.
    nuovi.sort(key=lambda l: (scadenza(l) or datetime.max, data_ora(l.get("pubblicata")) or datetime.min))
    quanti = MAX_ARRETRATO if len(nuovi) > SOGLIA_ARRETRATO else MAX_PER_ESECUZIONE
    print(f"Telegram: {len(nuovi)} beni nuovi (questa volta fino a {quanti}).")
    mandati = 0
    for l in nuovi[:quanti]:
        try:
            ok = invia(token, chat, l, dry)
        except Exception as ex:  # noqa: BLE001
            print("Errore invio:", ex, file=sys.stderr)
            ok = False
        if not ok:
            break  # mi fermo, riprovo al prossimo giro senza perdere nulla
        visti.append(l["id"])
        mandati += 1
        if not dry:
            INVIATI.write_text(json.dumps({"id": visti[-MAX_MEMORIA:]}, indent=1), encoding="utf-8")
            time.sleep(3)
    print(f"Telegram: inviati {mandati}.")


if __name__ == "__main__":
    main()
