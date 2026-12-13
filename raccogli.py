#!/usr/bin/env python3
"""Raccoglie i dati delle pagine dei beni: un file <id>.json per bene + indice.json.

Uso: python3 raccogli.py CARTELLA_USCITA [--lotti file.json] [--max-eta ORE]
Solo libreria standard, cosi' puo' girare nel workflow accanto allo scraper.
"""
import datetime, html, json, pathlib, re, sys, time, unicodedata, urllib.request

LOTTI = 'https://raw.githubusercontent.com/cronoaste-eng/crono-aste-lotti/main/data/lotti.json'
PIATTAFORMA = 'https://cronoaste.fallcoaste.it/'
CDN = r'https://d3h8bn4njg0vla\.cloudfront\.net/'


def scarica(url):
    r = urllib.request.Request(url, headers={'User-Agent': 'CronoAste-Sito/1.0'})
    return urllib.request.urlopen(r, timeout=30).read().decode('utf-8', 'replace')


def righe(pagina):
    t = re.sub(r'(?s)<(script|style).*?</\1>', '', pagina)
    t = html.unescape(re.sub(r'<[^>]+>', '\n', t))
    return [x.strip() for x in t.split('\n') if x.strip()]


def descrizione(r):
    if 'Descrizione del bene' not in r:
        return ''
    i = r.index('Descrizione del bene') + 1
    while i < len(r) and (r[i] == 'Codice' or r[i].startswith('lotto:')):
        i += 1
    fine = next((k for k in range(i, len(r)) if r[k] in ('Continua a leggere', 'Per partecipare alla vendita')), i)
    return '\n'.join(r[i:fine])


def valore(r, etichetta):
    for i, x in enumerate(r):
        if x == etichetta and i + 1 < len(r):
            return r[i + 1]
    return ''


def stacca(s):
    """La piattaforma a volte incolla due frasi ("944.Il", "66Il"): le separa."""
    s = re.sub(r'(?<=[\.;:])\s*(?=[a-h]\)\s)', '\n', s)
    s = re.sub(r'(?:(?<=\d\d\.)|(?<=[a-z]{2}\.))(?=[A-Z][a-z ])', '\n', s)
    return re.sub(r'(?<=\d)(?=(?:Il|La|Lo|Trattasi|Terreno)\b)', '\n', s)


def senza_email(s):
    return re.sub(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}', '(vedi avviso)', s)


def corto(s, n=110):
    p = re.split(r'(?:(?<=[a-zà-ù]{3})|(?<=\)))(?<!civ)(?<!loc)(?<!str)(?<!art)(?<!num)(?<!mod)(?<!cod)(?<!mat)(?<!ser)\.(?=\s|$)|\n|,\s*(?=censit|alimentazione|targat|[Tt]g\b)', s.strip())[0].strip().rstrip('.:;,')
    return p if len(p) <= n else p[:n].rsplit(' ', 1)[0] + '…'


def slug(s, n=60):
    s = unicodedata.normalize('NFKD', s).encode('ascii', 'ignore').decode().lower()
    s = re.sub(r'[^a-z0-9]+', '-', s).strip('-')
    return (s if len(s) <= n else s[:n].rsplit('-', 1)[0]) or 'bene'


def foto_del_bene(grezza):
    """Solo la galleria di questo bene: sotto ci sono le "Vendite simili" con foto di altri."""
    h = grezza.split('id="similar-acutions"')[0]
    cdn = '(' + CDN + r'[^"\s]+\.(?:jpe?g|png|webp))'
    trovate = (re.findall(r'(?i)<figure class="item[^"]*"\s+data-src="' + cdn + '"', h)
               or re.findall(r'(?i)<img class="img-responsive owl-lazy"\s+data-src="' + cdn + '"', h))
    return list(dict.fromkeys(trovate))


def documenti(grezza):
    """Link ai documenti della scheda (stesso file sulla piattaforma, niente copie)."""
    docs, visti = [], set()
    for m in re.finditer(r'(?s)<p[^>]*>([^<]{3,60}?):\s*</p>\s*<a\b[^>]*?href="(' + CDN + r'[^"\s]+)"[^>]*>(.*?)</a>', grezza):
        nome, link, file = m.group(1).strip(), m.group(2), re.sub(r'<[^>]+>|\s+', ' ', m.group(3)).strip()
        if link not in visti:
            visti.add(link)
            docs.append([html.unescape(nome), link, html.unescape(file)])
    return docs


def quando(t):
    m = re.match(r'(\d+)/(\d+)/(\d+)\s+(\d+):(\d+)', t or '')
    return datetime.datetime(*(int(m.group(k)) for k in (3, 2, 1, 4, 5))) if m else None


def termine(l):
    return l.get('termine_carta') or l.get('termine_bonifico') or l.get('termine') or ''


def scheda(l):
    """Legge la pagina della vendita sulla piattaforma."""
    grezza = scarica(l['url'])
    r = righe(grezza)
    testo = senza_email(stacca(descrizione(r)))
    titolo = corto(testo or senza_email(stacca(l.get('titolo') or '')))
    minimo = l.get('prezzo_minimo')
    visita = ''
    if 'Termine visita:' in r:
        k = r.index('Termine visita:')
        visita = ' '.join(r[k + 1:k + 3])
    coda = grezza.split('id="similar-acutions"')
    return {
        'id': l['id'], 'via': '/beni/%s-%s/' % (slug(titolo), l['id']), 'titolo': titolo,
        'titolo_breve': corto(testo or titolo, 55), 'testo': testo,
        'tribunale': l.get('tribunale') or valore(r, 'Tribunale:'), 'procedura': l.get('procedura') or valore(r, 'Procedura n.:'),
        'rito': valore(r, 'Tipo procedura:'),
        'lotto': l.get('lotto') or 'Lotto unico', 'tipo': l.get('tipo') or '', 'url': l['url'],
        'prezzo': minimo if minimo is not None else l.get('prezzo'),
        'prezzo_nome': 'Offerta minima' if minimo is not None else 'Prezzo base',
        'prezzo_base': (l.get('prezzo_base') or l.get('prezzo')) if minimo is not None else None,
        'scade': termine(l), 'inizio': l.get('inizio') or '',
        'cauzione': valore(r, 'Cauzione minima:').replace(',00 %', '%').replace(' prezzo offerto', ' del prezzo offerto'),
        'rilancio': valore(r, 'Rilancio minimo:'), 'sopralluogo': visita,
        'foto': foto_del_bene(grezza), 'documenti': [[senza_email(n), u, senza_email(f)] for n, u, f in documenti(grezza)],
        'proposte': re.findall(r'data-auction-id="(\d+)"', coda[1]) if len(coda) > 1 else [],
        'tipi': l.get('beni_tipologie') or [], 'genere': l.get('genere') or '',
        'letto': datetime.datetime.now().isoformat(timespec='seconds'),
    }


def simili(s, schede, quante=4):
    """Prima quelle proposte dalla piattaforma, poi stesso tipo di bene."""
    ora, tipi = datetime.datetime.now(), set(s['tipi'])
    def buona(x):
        return (x['id'] != s['id'] and quando(x['scade']) and quando(x['scade']) > ora
                and (x['id'] in s['proposte'] or tipi & set(x['tipi']) or x['genere'] == s['genere']))
    def ordine(x):
        return (s['proposte'].index(x['id']) if x['id'] in s['proposte'] else 999, not tipi & set(x['tipi']),
                x['genere'] != s['genere'], x['tribunale'] != s['tribunale'], quando(x['scade']))
    return [{'via': x['via'], 'titolo': x['titolo'], 'prezzo': x['prezzo'], 'foto': x.get('mini') or (x['foto'] or [''])[0],
             'tribunale': x['tribunale'], 'scade': x['scade']}
            for x in sorted(filter(buona, schede), key=ordine)[:quante]]


def main():
    args = sys.argv[1:]
    uscita = pathlib.Path(args[0])
    uscita.mkdir(parents=True, exist_ok=True)
    opz = dict(zip(args[1::2], args[2::2]))
    grezzo = pathlib.Path(opz['--lotti']).read_text() if '--lotti' in opz else scarica(LOTTI)
    attivi = [x for x in json.loads(grezzo)['lotti']
              if x.get('stato') == 'attiva' and str(x.get('url', '')).startswith(PIATTAFORMA) and re.fullmatch(r'\d{5,10}', str(x['id']))]
    if not attivi:
        sys.exit('Nessun bene attivo: non tocco i file esistenti.')
    # Se l'elenco si e' dimezzato di colpo e' un guasto a monte: non svuoto le pagine.
    indice = uscita / 'indice.json'
    if indice.exists() and len(attivi) < len(json.loads(indice.read_text())) / 2:
        sys.exit('Troppi beni spariti in un colpo: non tocco i file esistenti.')
    max_eta = datetime.timedelta(hours=float(opz.get('--max-eta', 24)))
    riletture = int(opz.get('--riletture', 40))  # pagine vecchie rilette a ogni giro
    vecchie = {l['id']: json.loads((uscita / (l['id'] + '.json')).read_text()) for l in attivi if (uscita / (l['id'] + '.json')).exists()}
    scadute = sorted((v for v in vecchie.values() if not v.get('chiusa')
                      and datetime.datetime.now() - datetime.datetime.fromisoformat(v['letto']) >= max_eta), key=lambda v: v['letto'])
    da_rinfrescare = {v['id'] for v in scadute[:riletture]}
    # 'rito' aggiunto il 13 dic: le pagine che non l'hanno ancora si rileggono, 80 a giro per stare nei tempi
    da_rinfrescare |= set([v['id'] for v in vecchie.values() if not v.get('chiusa') and 'rito' not in v][:80])
    schede, errori = [], []
    for l in attivi:
        vecchia = vecchie.get(l['id'])
        prezzo = l.get('prezzo_minimo') if l.get('prezzo_minimo') is not None else l.get('prezzo')
        cambiata = not vecchia or vecchia.get('chiusa') or vecchia.get('scade') != termine(l) or vecchia.get('prezzo') != prezzo
        if cambiata or l['id'] in da_rinfrescare:
            try:
                vecchia = scheda(l)
            except Exception as e:  # un bene illeggibile non ferma gli altri
                errori.append((l['id'], type(e).__name__))
                if not vecchia or vecchia.get('chiusa'):
                    continue
            time.sleep(0.3)
        vecchia['mini'] = l.get('foto') or ''  # miniatura leggera per le "Vendite simili"
        schede.append(vecchia)
    for s in schede:
        s['simili'] = simili(s, schede)
        (uscita / (s['id'] + '.json')).write_text(json.dumps(s, ensure_ascii=False, separators=(',', ':')))
    # Vendite non piu' attive: resta solo il minimo, senza foto, testo e documenti.
    ids = {s['id'] for s in schede} | {l['id'] for l in attivi}
    for f in uscita.glob('*.json'):
        if f.stem != 'indice' and f.stem not in ids:
            v = json.loads(f.read_text())
            if not v.get('chiusa'):
                f.write_text(json.dumps({'id': v['id'], 'via': v['via'], 'tribunale': v.get('tribunale', ''), 'chiusa': True},
                                        ensure_ascii=False, separators=(',', ':')))
    (uscita / 'indice.json').write_text(json.dumps([{'via': s['via'], 'letto': s['letto'][:10]} for s in schede], separators=(',', ':')))
    print('beni attivi %d, pagine %d, errori %d %s' % (len(attivi), len(schede), len(errori), errori[:5]))


if __name__ == '__main__':
    main()
