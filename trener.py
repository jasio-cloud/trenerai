# -*- coding: utf-8 -*-
"""
Trener AI v2 — planowanie dnia, diety i treningu pod tydzień bez pracy.

Założenia, które ten plik realizuje:
  * tydzień: trening Pon/Wt/Czw/Pt rano, Śr/Sob/Nd wolne (rower zone 2),
  * cykl zakupów trwa 3 dni, budżet 30 zł na dzień (90 zł na cykl),
  * gotowanie codziennie, krótkie — do 20 minut, bez garnka na zapas,
  * jedno gotowanie = jedna "baza" na 3 obiady, reszta posiłków to składanki do 12 minut,
  * lodówka jest stanem trwałym, więc nie kupujemy drugi raz tego samego,
  * makra liczone są ze składników (data/makro.json) — to jedyne źródło prawdy,
  * pingi lecą na telefon przez ntfy.sh, odpalane cronem GitHub Actions (komputer może być wyłączony).

CLI:
  py trener.py dzis | plan | nowyplan | zakupy | kupione | gotowanie | trening
  py trener.py lodowka | waga 81.4 | kroki 6420 [--ping] | budzik 23:33
  py trener.py eksport | tick | auto | test
"""
import os, re, sys, json, math, random, datetime, urllib.request, urllib.error

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

BASE = os.path.dirname(os.path.abspath(__file__))


def _profil():
    """Ktory profil obslugujemy: domyslny (Krystian) czy ktos inny, np. siostra.

    Jeden silnik, osobne dane: config-<profil>.json, state-<profil>/, docs/dane-<profil>.json
    i opcjonalnie data-<profil>/ z nadpisanymi plikami (program treningowy, rozklad dnia).
    Profil wskazujesz flaga --profil siostra albo zmienna TRENER_PROFIL (wygodniej w cronie)."""
    argv = sys.argv[1:]
    for i, a in enumerate(argv):
        if a.startswith("--profil="):
            return a.split("=", 1)[1].strip().lower()
        if a == "--profil" and i + 1 < len(argv):
            return argv[i + 1].strip().lower()
    return (os.environ.get("TRENER_PROFIL") or "").strip().lower()


PROFIL = _profil()
if PROFIL:   # flaga nie moze trafic do parsera komend
    _czysty, _pomin = [], False
    for _a in sys.argv:
        if _pomin:
            _pomin = False
            continue
        if _a == "--profil":
            _pomin = True
            continue
        if _a.startswith("--profil="):
            continue
        _czysty.append(_a)
    sys.argv = _czysty

_SUF = ("-" + PROFIL) if PROFIL else ""
DATA = os.path.join(BASE, "data")
DATA_PROFIL = os.path.join(BASE, "data" + _SUF) if PROFIL else None
STATE = os.path.join(BASE, "state" + _SUF)
DOCS = os.path.join(BASE, "docs")
for _d in (STATE, DOCS):
    os.makedirs(_d, exist_ok=True)


def dane_plik(nazwa):
    """Plik z data/, chyba ze profil ma wlasna wersje w data-<profil>/.

    Dzieki temu drugi profil dzieli produkty, makro i przepisy (ten sam sklep i te
    same ceny), ale ma swoj program treningowy i swoj rozklad dnia."""
    if DATA_PROFIL:
        wlasny = os.path.join(DATA_PROFIL, nazwa)
        if os.path.exists(wlasny):
            return wlasny
    return os.path.join(DATA, nazwa)


# ---------------------------------------------------------------- wczytywanie

def load(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        if default is None:
            raise
        return default
    except json.JSONDecodeError as e:
        # 30.11.2026: w state/plany/2026-11-23.json wylądował ZACOMMITOWANY konflikt
        # gita (znaczniki <<<<<<< w środku JSON-a) i od 23.11 każdy eksport panelu
        # padał na gołym "Expecting property name". Przez tydzień telefon pokazywał
        # stare ciężary, a nikt nie wiedział dlaczego. Teraz błąd mówi wprost, co jest.
        try:
            with open(path, encoding="utf-8", errors="replace") as _f:
                tresc = _f.read()
        except OSError:
            tresc = ""
        if "<<<<<<<" in tresc or ">>>>>>>" in tresc:
            raise ValueError(
                "%s ma w srodku NIEROZWIAZANY KONFLIKT GITA (znaczniki <<<<<<<). "
                "Usun jedna z wersji i zostaw poprawny JSON." % path) from e
        raise


def save(path, obj):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)


def _load_dotenv():
    p = os.path.join(BASE, ".env")
    if not os.path.exists(p):
        return
    with open(p, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()

CFG = load(os.path.join(BASE, "config%s.json" % _SUF))
PROD = load(dane_plik("produkty.json"))
MAKRO = load(dane_plik("makro.json"))
BAZY = load(dane_plik("bases.json"))["bazy"]
QUICK = load(dane_plik("quick.json"))["posilki"]
# Produkty, ktorych nie jesz (config.nie_lubi) — dania z nimi w ogole nie wchodza do planu
_NIE_LUBI = set(CFG.get("nie_lubi", []))
BAZY = [b for b in BAZY if not _NIE_LUBI & {k for k, _ in b["produkty"]}]
QUICK = [q for q in QUICK if not _NIE_LUBI & {k for k, _ in q["produkty"]}]
DNI = load(dane_plik("dni.json"))
TRENINGI = load(os.path.join(DATA, "workouts.json"))
KROKI = load(os.path.join(DATA, "kroki.json"))
SUPLE = load(os.path.join(DATA, "suple.json"))
PROGRAM = load(dane_plik("program.json"))
SLOWA = load(os.path.join(DATA, "slowa.json"))
CIEZARY_START = load(dane_plik("ciezary_start.json"))
PLAN_ROKU = CFG.get("plan_roku", {})
import dziennik

BAZA_BY_ID = {b["id"]: b for b in BAZY}
QUICK_BY_ID = {q["id"]: q for q in QUICK}
# Cel kaloryczny = wartosc bazowa z config.json plus korekta wyliczona z trendu wagi.
# Dzieki temu config zostaje punktem odniesienia, a system i tak dostraja sie do tego,
# co realnie pokazuje waga (patrz dziennik.przelicz_kalorie).
CEL = dict(CFG["makra"])
CEL["kcal"] += dziennik.korekta_kcal()
SLOTY = ("sniadanie", "drugi", "obiad", "kolacja")

PLAN_PATH = os.path.join(STATE, "plan.json")
PODMIANY_PATH = os.path.join(STATE, "podmiany.json")
TRYB_PATH = os.path.join(STATE, "tryb.json")


_STARTUJE = False


def tryb():
    """Czy plan jest prowadzony. Wstrzymany = zero pingow i zero ksiegowania zakupow.

    Pauza moze miec termin powrotu (wznow_o, "RRRR-MM-DDTGG:MM"). Pierwsze wywolanie
    po tym terminie — cron, eksport, cokolwiek — samo robi start od zera."""
    global _STARTUJE
    t = load(TRYB_PATH, {"aktywny": True})
    w = t.get("wznow_o")
    if not t.get("aktywny", True) and w and not _STARTUJE and teraz().strftime("%Y-%m-%dT%H:%M") >= w:
        _STARTUJE = True
        try:
            wynik = start_od_zera()
            print("Zaplanowany start planu (%s): %s" % (w, wynik))
        finally:
            _STARTUJE = False
        t = load(TRYB_PATH, {"aktywny": True})
    return t


def wstrzymaj(powod=""):
    t = {"aktywny": False, "od": dzis().isoformat(), "powod": powod}
    save(TRYB_PATH, t)
    return t


# pliki, ktore opisuja BIEZACY cykl i przy starcie od zera maja zniknac
# zaplanowane.json CELOWO tu nie ma: to jedyny zapis pingow, ktore juz czekaja w ntfy,
# a ntfy nie pozwala ich cofnac. Restart kasowal ten zapis, system zapominal o kolejce
# i planowal te same pingi drugi raz — po restarcie 11.09 caly dzien 12.09 przyszedl podwojnie.
_STAN_CYKLU = ("plan.json", "fridge.json", "podmiany.json", "zdarzenia.json",
               "przetworzone.json", "kcal_korekta.json")


def start_od_zera():
    """Restart planu: czysty cykl, pusta lodowka, zero zaleglosci.

    Wszystko trafia najpierw do state/archiwum/<data-godzina>/, wiec nic nie ginie.
    Zostaje historia wagi, krokow i ciezarow — po przerwie trend i ostatnie ciezary
    nadal sa przydatne, a przy wadze liczy sie wlasnie ciaglosc pomiarow.

    Jesli start nie wypada w dniu gotowania, obiady do najblizszego gotowania
    ustawiamy jako gotowce — garnka jeszcze nie ma, wiec nie ma z czego jesc.
    """
    import shutil, glob
    znacznik = teraz().strftime("%Y-%m-%d_%H%M")
    arch = os.path.join(STATE, "archiwum", znacznik)
    os.makedirs(arch, exist_ok=True)
    for sciezka in glob.glob(os.path.join(STATE, "*.json")):
        shutil.copy2(sciezka, arch)
    for nazwa in _STAN_CYKLU:
        p = os.path.join(STATE, nazwa)
        if os.path.exists(p):
            os.remove(p)
    for p in glob.glob(os.path.join(STATE, "wyslane-*.json")) + glob.glob(os.path.join(STATE, "zakupy-*.json")):
        os.remove(p)
    save(TRYB_PATH, {"aktywny": True, "od": dzis().isoformat(), "start": teraz().isoformat(timespec="seconds")})
    global CEL
    CEL = dict(CFG["makra"])
    d = dzis()
    bez_garnka = []
    while typ_dnia(d) != DZIEN_GOTOWANIA:
        w = bez_gotowania(d, loguj=False)
        if w:
            bez_garnka.append((d.isoformat(), w["na"]))
        d += datetime.timedelta(days=1)
    return {"archiwum": arch, "pierwsze_gotowanie": d.isoformat(), "bez_garnka": bez_garnka}
FRIDGE_PATH = os.path.join(STATE, "fridge.json")
HIST_PATH = os.path.join(STATE, "historia.json")

# ile dni realnie wytrzyma produkt od dnia zakupu
TRWALOSC = {"swieze": 4, "chlodnia": 12, "trwale": 200}


# -------------------------------------------------------------------- czas

def teraz():
    """Lokalny czas w Polsce — także gdy skrypt leci na runnerze GitHuba w UTC."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.datetime.now(ZoneInfo(CFG.get("strefa", "Europe/Warsaw")))
    except Exception:
        return datetime.datetime.now()


def dzis():
    return teraz().date()


def parse_date(s):
    return datetime.date.fromisoformat(s)


# ------------------------------------------------------------------ grafik

GRAFIK_PATH = os.path.join(STATE, "grafik.json")


def _kotwice():
    """Historia grafiku: [{od, kotwica}]. Kazda zamiana dyzuru dopisuje wpis od
    danego dnia, wiec dni sprzed zamiany dalej licza sie po staremu — inaczej
    przewijanie dni wstecz pokazywaloby nieprawdziwe typy dni."""
    wpisy = load(GRAFIK_PATH, [])
    k = CFG.get("grafik", {}).get("kotwica")
    return ([{"od": "2000-01-01", "kotwica": k}] if k else []) + sorted(wpisy, key=lambda w: w["od"])


def _kotwica(d):
    k = CFG["grafik"]["kotwica"]
    for w in _kotwice():
        if w["od"] <= d.isoformat():
            k = w["kotwica"]
    return parse_date(k)


def ustaw_typ_dnia(d, typ):
    """'Dzis jestem w pracy' — reszta cyklu wynika z tego sama: po zmianie
    przychodzi dzien powrotu, potem wolne. Wystarczy przestawic kotwice."""
    typ = int(typ)
    wpisy = [w for w in load(GRAFIK_PATH, []) if w["od"] != d.isoformat()]
    wpisy.append({"od": d.isoformat(), "kotwica": (d - datetime.timedelta(days=typ)).isoformat(), "typ": typ})
    save(GRAFIK_PATH, sorted(wpisy, key=lambda w: w["od"]))
    _prognozy.clear()


def _typ_z_tygodnia(d):
    g = CFG.get("grafik") or {}
    if g.get("tryb") != "tydzien":
        return None
    return 0 if d.weekday() in g.get("dni_treningowe", []) else 1


def typ_dnia(d=None):
    """Typ dnia: 0 = trening, 1 = wolne (grafik tygodniowy). Stary tryb 24/48 zostaje
    w kodzie na wypadek powrotu do zmian — wtedy liczy sie kotwica i reszta z dzielenia."""
    d = d or dzis()
    t = _typ_z_tygodnia(d)
    if t is not None:
        w = load(SPECJALNE_PATH, {}).get(d.isoformat(), {}).get("typ")
        return int(w) if w is not None else t
    """0 = zmiana 24h, 1 = dzień po zmianie, 2 = dzień wolny."""
    d = d or dzis()
    return (d - _kotwica(d)).days % CFG["grafik"]["cykl_dni"]


DZIEN_GOTOWANIA = 1  # typ dnia, w którym robisz zakupy i gotujesz


def _start_cyklu_tydzien(d):
    c = CFG.get("cykl") or {}
    if not c.get("start"):
        return None
    baza = parse_date(c["start"])
    n = c.get("dni", 3)
    return baza + datetime.timedelta(days=((d - baza).days // n) * n)


def start_cyklu(d=None):
    d = d or dzis()
    sc = _start_cyklu_tydzien(d)
    if sc is not None:
        return sc
    """Data ostatniego dnia gotowania — czyli początek okna, które to gotowanie obsługuje.

    Okno celowo NIE zaczyna się w dniu zmiany. Gotujesz po zmianie, więc jedzenie
    z tego garnka jesz: dziś wieczorem, jutro (wolne) i pojutrze (następna zmiana).
    Gdyby okno startowało w dniu zmiany, lista zakupów obejmowałaby dzień, który
    już minął, i kupowałbyś jedzenie, które zjadłeś dwa dni wcześniej.
    """
    d = d or dzis()
    cofnij = (typ_dnia(d) - DZIEN_GOTOWANIA) % CFG["grafik"]["cykl_dni"]
    return d - datetime.timedelta(days=cofnij)


def nr_cyklu(d=None):
    """Kolejny numer gotowania, liczony od pierwszego dnia gotowania po kotwicy."""
    d = d or dzis()
    c = CFG.get("cykl") or {}
    if c.get("start"):
        # grafik tygodniowy: cykle licza sie od stalej daty, a nie od kotwicy 24/48
        return (d - parse_date(c["start"])).days // c.get("dni", 3) + 1
    kotwica = _kotwica(d) + datetime.timedelta(days=DZIEN_GOTOWANIA)
    return (start_cyklu(d) - kotwica).days // CFG["grafik"]["cykl_dni"]


def _start_planu():
    return parse_date(PLAN_ROKU["start"]) if PLAN_ROKU.get("start") else None


def tydzien_planu(d=None):
    """Tydzien planu 1..52 liczony od startu; 0 przed startem."""
    d = d or dzis()
    st = _start_planu()
    if not st or d < st:
        return 0
    return (d - st).days // 7 + 1


def dzien_planu(d=None):
    d = d or dzis()
    st = _start_planu()
    return (d - st).days + 1 if st and d >= st else 0


def faza_dnia(d=None):
    """Faza roku dla danego dnia: makra, widelki tempa wagi, zakres porcji, kroki.

    Kazda faza ma inny kierunek: na rekompozycji i formie waga spada, na budowie
    rosnie. Dlatego i cel, i korekta kalorii biora sie z fazy, a nie z jednej
    stalej liczby w configu."""
    d = d or dzis()
    if not PLAN_ROKU:
        return {"id": "-", "nazwa": "Plan", "makra": CFG["makra"], "tempo_kg_tydz": [-0.7, -0.3],
                "porcje": [0.8, 1.3], "kroki": 8000, "cel": ""}
    t = tydzien_planu(d)
    if t == 0:
        f = {"id": "przedstart", "nazwa": "Przed startem", "tempo_kg_tydz": [-0.3, 0.3],
             "porcje": [0.8, 1.3], "kroki": 6000, "od_tyg": 0, "do_tyg": 0}
        f.update(PLAN_ROKU.get("przedstart", {}))
        return f
    for f in PLAN_ROKU["fazy"]:
        if f["od_tyg"] <= t <= f["do_tyg"]:
            return f
    return PLAN_ROKU["fazy"][-1]


def start_fazy(d=None):
    f = faza_dnia(d)
    st = _start_planu()
    if not st or f["id"] == "przedstart":
        return None
    return st + datetime.timedelta(days=(f["od_tyg"] - 1) * 7)


def _zakres_porcji(d):
    lo, hi = faza_dnia(d).get("porcje", [0.8, 1.3])
    out, p = [], lo
    while p <= hi + 1e-9:
        out.append(round(p, 1))
        p += 0.1
    return tuple(out)


def kalorie_fazy(d=None, zastosuj=False):
    """Trend wagi wzgledem widelek BIEZACEJ fazy — liczony tylko z pomiarow tej fazy."""
    f = faza_dnia(d)
    return dziennik.przelicz_kalorie(f["makra"]["kcal"], zastosuj=zastosuj,
                                     tempo=f.get("tempo_kg_tydz", [-0.7, -0.3]),
                                     faza=f["id"], od=start_fazy(d))


def opis_typu(t):
    return DNI["typy"][str(t)]


# ------------------------------------------------------------------- makra

def gramy(klucz, ilosc):
    """Ile to gramow (dla plynow: ml). 3 jaja -> 165, 2 kromki -> 70."""
    return ilosc * PROD[klucz].get("g", 1)


def makra_skladnika(klucz, ilosc):
    """Makro jednego skladnika w tej ilosci, z makro.json podanego na 100 g/ml.

    Liczymy przez gramy, a nie przez sztuki, bo tak robi etykieta i Fitatu —
    dzieki temu kazda liczbe da sie sprawdzic z opakowaniem.
    """
    m = MAKRO.get(klucz)
    g = gramy(klucz, ilosc)
    if not m:
        return {"g": g, "kcal": 0.0, "bialko": 0.0, "tluszcz": 0.0, "wegle": 0.0}
    f = g / 100.0
    return {"g": g, "kcal": m[0] * f, "bialko": m[1] * f, "tluszcz": m[2] * f, "wegle": m[3] * f}


def makra_produktow(produkty, dzielnik=1.0):
    t = {"kcal": 0.0, "bialko": 0.0, "tluszcz": 0.0, "wegle": 0.0}
    for klucz, ilosc in produkty:
        s = makra_skladnika(klucz, ilosc / dzielnik)
        for k in t:
            t[k] += s[k]
    # sumujemy na nieobcietych liczbach i dopiero wynik zaokraglamy — inaczej
    # przy 8 skladnikach blad zaokraglen potrafi urosnac do kilkunastu kcal
    return {k: int(round(v)) for k, v in t.items()}


_ODMIANA = {  # jednostka: (1, 2-4, 5+)
    "szt": ("szt.", "szt.", "szt."), "butelka": ("butelka", "butelki", "butelek"), "kromka": ("kromka", "kromki", "kromek"),
    "plaster": ("plaster", "plastry", "plastrów"), "lyzka": ("łyżka", "łyżki", "łyżek"),
    "zabek": ("ząbek", "ząbki", "ząbków"), "kostka": ("kostka", "kostki", "kostek"),
    "opak": ("opak.", "opak.", "opak."), "kubek": ("kubek", "kubki", "kubków"), "porcja": ("porcja", "porcje", "porcji"),
}


def fmt_ilosc(klucz, ilosc):
    """'3 szt. (165 g)', '2 kromki (70 g)', '200 g', '15 ml'.

    Gramy sa zawsze. Sztuki dopisujemy tylko wtedy, gdy wychodzi ich cala liczba —
    '0,3 ogorka' nic nie mowi, '90 g ogorka' juz tak.
    """
    p = PROD[klucz]
    g = gramy(klucz, ilosc)
    baza = p.get("baza", "g")
    zaokr = int(round(g / 5.0) * 5) if g >= 50 else int(round(g))
    if p["jedn"] in ("g", "ml"):
        return "%d %s" % (zaokr, baza)
    if abs(ilosc - round(ilosc)) < 0.01 and ilosc >= 1:
        n = int(round(ilosc))
        formy = _ODMIANA.get(p["jedn"], (p["jedn"],) * 3)
        forma = formy[0] if n == 1 else formy[1] if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else formy[2]
        return "%d %s (%d %s)" % (n, forma, zaokr, baza)
    return "%d %s" % (zaokr, baza)


def _lyzki(n, formy):
    txt = ("%g" % n).replace(".", ",")
    if n == 1:
        return "1 " + formy[0]
    return "%s %s" % (txt, formy[1] if (n != int(n) or 2 <= n <= 4) else formy[2])


def _ilosc_w_kroku(k, q):
    """Ilosc wpisana prosto w krok przepisu: '15 ml (1 łyżka)', '500 g — całe opakowanie'."""
    p = PROD[k]
    # "1 szt. (55 g)" w nawiasie po nazwie dawalo podwojne nawiasy — w kroku piszemy "1 szt., 55 g"
    t = re.sub(r" \(([\d,.]+ (?:g|ml))\)$", r", \1", fmt_ilosc(k, q))
    if k in ("olej", "oliwa"):
        if q < 12:
            n = max(0.5, round(q / 5.0 * 2) / 2)
            t += ", ok. %s" % _lyzki(n, ("łyżeczka", "łyżeczki", "łyżeczek"))
        else:
            n = max(1, round(q / 15.0 * 2) / 2)
            t += ", ok. %s" % _lyzki(n, ("łyżka", "łyżki", "łyżek"))
    elif p["jedn"] in ("g", "ml") and p.get("opak"):
        if abs(q - p["opak"]) < 0.5:
            t += " — całe opakowanie"
        elif abs(q * 2 - p["opak"]) < 1:
            t += " — pół opakowania"
    return t


def wypelnij_kroki(kroki, produkty):
    """{klucz} w kroku -> konkretna ilosc. Dla laika 'dodaj olej' nic nie mowi,
    'dodaj olej (15 ml, ok. 1 łyżka)' juz tak."""
    ilosci = {}
    for k, q in produkty:
        ilosci[k] = ilosci.get(k, 0) + q
    def podstaw(m):
        k = m.group(1)
        if k in ilosci:
            return _ilosc_w_kroku(k, ilosci[k])
        return PROD[k]["nazwa"].lower() if k in PROD else m.group(0)
    return [re.sub(r"\{([a-z_]+)\}", podstaw, x) for x in kroki]


def rozpiska(pid, porcja=1.0):
    """Skladniki posilku z gramatura i makro kazdego z nich — do panelu i pingow."""
    out = []
    for k, q in produkty_posilku(pid, porcja):
        if k == "przyprawy":
            continue
        s = makra_skladnika(k, q)
        out.append({"nazwa": PROD[k]["nazwa"], "ile": fmt_ilosc(k, q), "g": round(s["g"]),
                    "kcal": round(s["kcal"]), "bialko": round(s["bialko"], 1),
                    "tluszcz": round(s["tluszcz"], 1), "wegle": round(s["wegle"], 1)})
    return out


def makra_posilku(pid, porcja=1.0):
    """Działa i dla szybkiego posiłku, i dla porcji bazy."""
    return makra_produktow(produkty_posilku(pid, porcja))


# Skladniki liczone w sztukach, ktorych nie da sie sensownie przepolowic.
CALE_SZTUKI = {"skyr", "jaja", "tortilla", "parowki_wolowe", "serek_wiejski", "banan", "jablko",
               "chleb", "ser_zolty", "czosnek", "bulion",
               # opakowania jednorazowe: otwarty kubek czy butelka nie przetrwa do jutra,
               # wiec zawsze calosc — reszte porcji dopasowuja inne skladniki
               "skyr", "skyr_waniliowy", "skyr_pitny", "napoj_proteinowy", "serek_wiejski"}


def _zaokraglij(klucz, q):
    """Ilosc po przeskalowaniu porcji musi byc do odmierzenia w kuchni."""
    if PROD[klucz]["jedn"] in ("g", "ml"):
        return max(5, round(q / 5.0) * 5) if q >= 20 else max(1, round(q))
    if klucz in CALE_SZTUKI:
        return max(1, int(round(q)))
    return max(0.5, round(q * 2) / 2.0)


def produkty_posilku(pid, porcja=1.0):
    """Skladniki posilku. porcja != 1 skaluje posilek i zaokragla do odmierzalnych ilosci."""
    if porcja == 0:
        return []   # posilek pominiety — zastapiony czyms spoza planu
    if pid in QUICK_BY_ID:
        sklad = [(k, q) for k, q in QUICK_BY_ID[pid]["produkty"]]
        if abs(porcja - 1.0) < 1e-9:
            return sklad
        return [(k, q if k == "przyprawy" else _zaokraglij(k, q * porcja)) for k, q in sklad]
    if pid not in BAZA_BY_ID:
        # danie wypadlo z bazy (np. przestalo Ci smakowac), a siedzi jeszcze w archiwalnym
        # planie albo w podmianach — panel ma to przezyc, a nie sypac wyjatkiem
        return []
    b = BAZA_BY_ID[pid]
    # obiad z garnka zawsze 1/3 garnka — gotujesz jeden garnek, nie trzy rozne porcje
    return [(k, q / b["porcje"]) for k, q in b["produkty"]]


NABIAL = {"twarog", "skyr", "skyr_waniliowy", "skyr_pitny", "jogurt_grecki", "mleko",
           "serek_wiejski", "napoj_proteinowy", "smietana"}
SLODKIE = {"miod", "dzem_niskoslodzony"}

PORCJE = (0.8, 0.9, 1.0, 1.1, 1.2, 1.3)

# Dobitka bialkowa: skyr dokladany do drugiego posilku tylko wtedy, gdy dzien go
# potrzebuje. Powod jest strukturalny, nie kosmetyczny — w puli dan, ktore da sie
# zjesc z pudelka na zmianie, brakuje chudego bialka, a obiad z garnka dokłada ~30 g
# tluszczu. Samo skalowanie porcji zostawialo dzien zmiany z ~20 g dziury w bialku.
DOBITKA_PRODUKT = "skyr"
# w KUBKACH (1 kubek = 150 g): dobitka ma byc tym, co realnie wyjmujesz z lodowki,
# a nie gramatura do odwazenia — inaczej wpis w Fitatu rozjezdza sie z panelem
DOBITKI = (0, 1, 2)

# Dodatek weglowy do pierwszego posilku. Biblioteka dan jest ulozona pod redukcje
# (duzo bialka i tluszczu), wiec w fazach z wyzszymi kaloriami samo skalowanie
# porcji dobijalo kalorie TLUSZCZEM: +40 g tluszczu i -120 g wegli wzgledem celu.
# Banan i kromki z miodem to czyste weglowodany, ktore nie wymagaja gotowania
# i mieszcza sie w boxie — optymalizator dobiera je tylko wtedy, gdy dzien ich potrzebuje.
DODATKI_W = (
    (),
    (("banan", 1),),
    (("chleb", 2), ("miod", 1)),
    (("banan", 1), ("chleb", 2), ("miod", 1)),
    (("banan", 2), ("chleb", 2), ("miod", 1)),
    # na budowie (2 850 kcal) dwie kromki nie wystarczaja
    (("chleb", 4), ("miod", 2)),
    (("banan", 2), ("chleb", 4), ("miod", 2)),
)
_cache_makr = {}


def _makra_porcji(pid, porcja):
    klucz = (pid, porcja)
    if klucz not in _cache_makr:
        _cache_makr[klucz] = makra_posilku(pid, porcja)
    return _cache_makr[klucz]


def dopasuj_porcje(dzien, cel=None, dodatkowe=None, zamrozone=None, porcje=PORCJE, wolne_dodatki=False):
    """Dobiera wielkosc porcji posilkow, zeby CALY dzien trafial w cel makro.

    Sam wybor dan zbliza dzien do celu, ale zostawia np. 15 g bialka dziury.
    Tu przeszukujemy wszystkie kombinacje 80-130% porcji dla posilkow nie z garnka
    (216 kombinacji na dzien) i liczymy makro PO zaokragleniu gramatur — wiec
    to, co widzisz w przepisie, dokladnie odpowiada temu, co wychodzi w sumie.
    """
    zamrozone = zamrozone or {}
    sloty = [s for s in SLOTY if dzien[s] in QUICK_BY_ID and s not in zamrozone]
    stale = {"kcal": 0, "bialko": 0, "tluszcz": 0, "wegle": 0}
    for s in SLOTY:
        if s not in sloty:
            for k, v in makra_posilku(dzien[s], zamrozone.get(s, 1.0)).items():
                stale[k] += v
    for x in (dodatkowe or []):
        for k in stale:
            stale[k] += x[k]
    najlepsze, najmniejszy, dobitka, dodatek = {s: 1.0 for s in sloty}, None, 0, ()
    import itertools
    c = cel or CEL
    ck, cb, ct, cw = c["kcal"], c["bialko"], c["tluszcz"], c["wegle"]
    # Skyr (bialko) x dodatek weglowy — wszystkie pary liczone z gory jako krotki.
    # Petla leci kilkaset tysiecy razy na plan, wiec bez slownikow w srodku.
    # Dodatki proponujemy tylko z tego, co realnie jest w lodowce — inaczej plan kaze
    # dolozyc kubek skyru, ktorego nie ma, i dzien z miejsca nie trafia w makro.
    # wolne_dodatki=True przy planowaniu CYKLU: lodowka jest wtedy jeszcze przed zakupami,
    # a dobitka i tak trafia na liste zakupow. Bez tego pierwszy dzien po restarcie
    # mial ~20 g dziury w bialku, bo nie bylo z czego dobic.
    stan_ = wczytaj_lodowke()["stan"]
    def jest(k, ile):
        return wolne_dodatki or stan_.get(k, {}).get("ilosc", 0) >= ile - 0.001
    warianty = []
    for g in DOBITKI:
        if g and not jest(DOBITKA_PRODUKT, g):
            continue
        for dod in DODATKI_W:
            if any(not jest(k, q) for k, q in dod):
                continue
            m = makra_produktow([(DOBITKA_PRODUKT, g)] + list(dod))
            # lekkie kary: przy remisie wolimy dzien bez dokladek
            kara = 0.05 * gramy(DOBITKA_PRODUKT, g) + 0.08 * sum(gramy(k, q) for k, q in dod)
            warianty.append((g, dod, m["kcal"], m["bialko"], m["tluszcz"], m["wegle"], kara))
    # Ulubione sniadania sa duze (omlet ~1080 kcal). Na redukcji przy 2200 kcal
    # nawet 80% porcji rozsadzalo dzien o 300-400 kcal, wiec one moga zejsc do polowy.
    ul = set(_ulubione())
    siatka = {s: tuple(sorted(set(porcje) | {0.5, 0.6, 0.7})) if dzien[s] in ul else tuple(porcje)
              for s in sloty}
    # ...ale tylko gdy dzien naprawde tego wymaga: zmniejszanie ulubionego kosztuje
    # prawie 3x wiecej niz reszty, zeby nie dostawac pol omleta przy 2600 kcal
    wagi_p = [120 if dzien[s] in ul else 15 for s in sloty]
    tab = {(s, p): _makra_porcji(dzien[s], p) for s in sloty for p in siatka[s]}
    for kombinacja in itertools.product(*(siatka[s] for s in sloty)):
        k0, b0, t0, w0 = stale["kcal"], stale["bialko"], stale["tluszcz"], stale["wegle"]
        for s, p in zip(sloty, kombinacja):
            m = tab[(s, p)]
            k0 += m["kcal"]; b0 += m["bialko"]; t0 += m["tluszcz"]; w0 += m["wegle"]
        # przy remisie wolimy przepis bez zmian
        kara_p = sum(w * abs(p - 1.0) for w, p in zip(wagi_p, kombinacja))
        for g, dod, dk, db, dt, dw, kara in warianty:
            # te same wagi co _blad_dnia: kcal 1, bialko 6, tluszcz 3, wegle 1
            bb = b0 + db
            blad = (abs(k0 + dk - ck) + (6.0 * (cb - bb) if bb < cb else 1.0 * (bb - cb)) + 3.0 * abs(t0 + dt - ct)
                    + abs(w0 + dw - cw) + kara_p + kara)
            if najmniejszy is None or blad < najmniejszy:
                najmniejszy, najlepsze, dobitka, dodatek = blad, dict(zip(sloty, kombinacja)), g, dod
    najlepsze.update(zamrozone)
    najlepsze["_dobitka"] = dobitka
    najlepsze["_dodatek_w"] = [list(x) for x in dodatek]
    return najlepsze


def nazwa_posilku(pid):
    if pid in QUICK_BY_ID:
        return QUICK_BY_ID[pid]["nazwa"]
    if pid in BAZA_BY_ID:
        return BAZA_BY_ID[pid]["nazwa"]
    return "(danie usunięte z bazy)"


def makra_dnia(dzien):
    t = {"kcal": 0, "bialko": 0, "tluszcz": 0, "wegle": 0}
    porcje = dzien.get("porcje", {})
    for slot in SLOTY:
        m = makra_posilku(dzien[slot], porcje.get(slot, 1.0))
        for k in t:
            t[k] += m[k]
    if dzien.get("dobitka"):
        for k, v in makra_produktow([(DOBITKA_PRODUKT, dzien["dobitka"])]).items():
            t[k] += v
    if dzien.get("dodatek_w"):
        for k, v in makra_produktow([tuple(x) for x in dzien["dodatek_w"]]).items():
            t[k] += v
    for x in dzien.get("poza_planem", []):
        for k in t:
            t[k] += x[k]
    return t


# ------------------------------------------------------------------ planer

# Koszt wchodzi do oceny planu: 1 zl = 20 punktow bledu, czyli tyle co 20 kcal
# albo ~3 g bialka obok celu. Planer nie poswieci makr dla grosza, ale z dwoch
# podobnych zestawow wybierze tanszy.
KOSZT_WAGA = 20
_koszty = {}


def waga_kosztu(d):
    """Okres oszczedzania (config.oszczedzanie): koszt liczy sie mocniej niz zwykle."""
    o = CFG.get("oszczedzanie")
    if o and d.isoformat() <= o["do"]:
        return o["waga"]
    return KOSZT_WAGA


def _koszt_posilku(pid):
    """Ile zlotych kosztuje zuzycie na jedna porcje (czesc opakowania, nie cale)."""
    if pid not in _koszty:
        # produkt, ktorego w Twoim sklepie nie ma, liczy sie jak 15 zl drozej — planer go omija,
        # chyba ze danie naprawde nie ma zamiennika
        # config.odlozone: produkty, ktorych w tym cyklu NIE kupujemy (brak kasy na pelna
        # szafke od razu). Licza sie jak 40 zl drozej, wiec planer uklada menu bez nich.
        odlozone = set(CFG.get("odlozone") or [])
        _koszty[pid] = (sum(q / PROD[k]["opak"] * PROD[k]["cena"]
                            for k, q in produkty_posilku(pid) if k != "przyprawy")
                        + 15 * sum(1 for k, _ in produkty_posilku(pid) if PROD[k].get("dostepnosc", {}).get(CFG.get("sklep", "Dino")) is False)
                        + 40 * sum(1 for k, _ in produkty_posilku(pid) if k in odlozone))
    return _koszty[pid]


def _ulubione():
    """Ulubione sniadania. Flaga w quick.json jest wspolna dla wszystkich profili,
    wiec config moze ja nadpisac (config.ulubione.dania) — siostra nie ma dziedziczyc
    omleta marchewkowego tylko dlatego, ze Krystian go lubi."""
    wlasne = (CFG.get("ulubione") or {}).get("dania")
    if wlasne is not None:
        return [pid for pid in wlasne if pid in QUICK_BY_ID]
    return [q["id"] for q in QUICK if q.get("ulubione")]


def dzien_ulubionego(d):
    """Jak czesto wraca ulubione sniadanie (config.ulubione.co_ile_dni, domyslnie 2).

    Bylo 3 dni na 4 i zrobilo sie z tego menu z dwoch pozycji. Trener dal dziewiec
    wariantow pierwszego posilku, wiec ulubione wraca co drugi dzien, a w pozostale
    dni wchodzi reszta puli."""
    ile = int((CFG.get("ulubione") or {}).get("co_ile_dni", 2) or 2)
    return ile <= 1 or d.toordinal() % ile == 0


def ulubione_na(d):
    """Ktore z ulubionych danego dnia. Kolejne dni z ulubionym przeskakuja miedzy
    nimi (omlet, tortilla, omlet...), a dzien odmiany nie psuje naprzemiennosci."""
    ul = _ulubione()
    n = d.toordinal()
    return ul[(n - n // 4) % len(ul)]


def slot_ulubionego(d):
    """W dniu po zmianie 'sniadanie' to maly posilek przed snem po nocce —
    pierwszym prawdziwym posilkiem jest posilek po treningu i tam idzie ulubione."""
    return "sniadanie"


def wymaga_boxa(d, slot):
    """Czy posilek musi wytrzymac w pojemniku. Na swiezo jesz tylko to, co konczy
    blok kuchni: posilek po treningu w dniu po zmianie i sniadanie w dzien wolny.
    Reszta jest robiona wczesniej i czeka w lodowce."""
    # wszystko robisz rano w bloku kuchni; na swiezo jesz tylko sniadanie tuz po nim
    return slot != "sniadanie"


def _pule(d):
    """Kandydaci na kazdy slot danego dnia. Maly posilek po nocce (8:15) nie wchodzi
    do bloku kuchni, wiec musi byc bez gotowania — do 5 minut."""
    t = typ_dnia(d)
    out = {}
    for slot in ("sniadanie", "drugi", "kolacja"):
        box = wymaga_boxa(d, slot)
        limit = CFG.get("kuchnia", {}).get("max_min_posilek", 99)
        out[slot] = [q["id"] for q in QUICK
                     if slot in q["sloty"] and (q["box"] or not box) and q["czas_min"] <= limit
                     ]
    return out


_PROD_POSILKU = {}


def _produkty_dict(pid, porcja=1.0):
    klucz = (pid, porcja)
    if klucz not in _PROD_POSILKU:
        out = {}
        for k, q in produkty_posilku(pid, porcja):
            if k != "przyprawy":
                out[k] = out.get(k, 0) + q
        _PROD_POSILKU[klucz] = out
    return _PROD_POSILKU[klucz]


def kara_odlozonych(potrzeba, stan_lod):
    """Produkty z config.odlozone, ktorych nie masz — kazdy to 120 pkt bledu.

    Nie zakazujemy ich twardo (czasem dzien naprawde ich potrzebuje), ale planer
    ma ukladac pierwsze cykle z tego, co juz kupiles, zamiast wymagac calej szafki naraz."""
    odlozone = CFG.get("odlozone") or []
    return 600.0 * sum(1 for k in odlozone
                       if potrzeba.get(k, 0) > stan_lod.get(k, {}).get("ilosc", 0) + 0.001)


def koszt_portfela(potrzeba, stan_lod):
    """(koszt zuzycia tego, czego nie ma w lodowce; ile zl do kosza; realny rachunek).

    Trzecia liczba to to, co faktycznie zaplacisz w kasie: cale opakowania, takze
    trwalych produktow. Na tym pilnujemy budzetu (config.budzet.dziennie_zl).

    Kupujesz cale opakowania. Jesli z kostki twarogu 250 g zuzyjesz 100 g, reszta
    krotko trwalych produktow przepada — planer ma tego unikac i dobierac dania tak,
    zeby otwarte opakowania schodzily do konca. Produkty z chlodni liczymy w polowie,
    bo czesc zejdzie w nastepnym cyklu."""
    koszt = zmarn = zakup = 0.0
    for k, q in potrzeba.items():
        p = PROD[k]
        brak = q - stan_lod.get(k, {}).get("ilosc", 0)
        if brak <= 0.001:
            continue
        koszt += brak / p["opak"] * p["cena"]
        opak = math.ceil(brak / p["opak"] - 1e-9)
        zakup += opak * p["cena"]
        if p["trw"] == "trwale":
            continue
        reszta = opak * p["opak"] - brak
        zmarn += reszta / p["opak"] * p["cena"] * (1.0 if p["trw"] == "swieze" else 0.5)
    return koszt, zmarn, zakup


# Bialko ZWIERZECE — trener liczy tylko takie: "jak masz 30 g bialka, to ma byc
# w posilku ze zrodla zwierzecego" (bialko z makaronu, maki i pieczywa sie nie liczy).
ZWIERZECE = {"jaja", "twarog", "skyr", "skyr_waniliowy", "skyr_pitny", "napoj_proteinowy",
             "jogurt_grecki", "serek_wiejski", "ser", "ser_zolty", "cheddar_topiony",
             "mozzarella", "mozzarella_light", "feta", "smietana", "mleko", "maslo",
             "szynka", "poledwica", "wedlina_wolowa", "mielone_wolowe", "wolowina_gulasz",
             "parowki_wolowe", "kabanosy", "odzywka_wpc"}
_BIALKO_ZW = {}


def bialko_zwierzece(pid, porcja=1.0):
    """Ile gramow bialka zwierzecego ma posilek — regula trenera: min. 30 g na posilek."""
    if pid not in _BIALKO_ZW:
        suma = 0.0
        for k, q in produkty_posilku(pid, 1.0):
            m = MAKRO.get(k)
            if m and k in ZWIERZECE:
                suma += m[1] * gramy(k, q) / 100.0
        _BIALKO_ZW[pid] = suma
    return _BIALKO_ZW[pid] * porcja


_BAZY_BIALKA = {}


def baza_bialka(pid):
    """Glowne zrodlo bialka w daniu — po to, zeby nie wyszedl dzien z trzema twarogami.

    Liczymy, ktory produkt wnosi najwiecej bialka w porcji; dania z tym samym
    zrodlem traktujemy jako jedna rodzine (jajka, twarog, skyr, mieso...)."""
    if pid not in _BAZY_BIALKA:
        najlepszy, ile = None, 0.0
        for k, q in produkty_posilku(pid, 1.0):
            m = MAKRO.get(k)
            if not m:
                continue
            # makro.json: [kcal, bialko, tluszcz, wegle] na 100 g
            b = m[1] * gramy(k, q) / 100.0
            if b > ile:
                najlepszy, ile = k, b
        _BAZY_BIALKA[pid] = najlepszy or "?"
    return _BAZY_BIALKA[pid]


def budzet_cyklu():
    """Ile zlotych na caly cykl zakupow. Jestes bez pracy, wiec to twardy limit,
    nie sugestia: 30 zl na dzien x dlugosc cyklu."""
    b = CFG.get("budzet") or {}
    dz = b.get("dziennie_zl")
    return dz * CFG.get("cykl", {}).get("dni", 3) if dz else None


def kara_rachunku(zakup):
    """Ile boli to, co dzis REALNIE zaplacisz w kasie (cale opakowania).

    Limit 30 zl/dzien dotyczy jedzenia, ale przy pustej szafce pierwszy zakup to
    jeszcze olej, maka, przyprawy, miod — jednorazowo wychodzilo 250 zl, czego nie
    masz z czego zaplacic. Dlatego osobno pilnujemy samego rachunku:
    kazda zlotowka kosztuje troche, a zlotowka ponad limit pierwszego zakupu — duzo."""
    b = CFG.get("budzet") or {}
    kara = float(b.get("waga_rachunku", 0) or 0) * zakup
    lim = b.get("jednorazowo_zl")
    if lim:
        kara += float(b.get("kara_za_zl_ponad", 12)) * max(0.0, zakup - lim)
    return kara


def kara_budzetu(koszt_jedzenia):
    """Zl ponad budzet boli 100 pkt za zlotowke — piec razy mocniej niz zwykly koszt.

    Liczymy to, co w cyklu naprawde ZJESZ (plus to, co sie zmarnuje), a nie caly
    rachunek: paczka masla czy maki starcza na kilka cykli i jej cena rozklada sie
    na kolejne dni. Dzieki temu limit 30 zl/dzien dotyczy jedzenia, a nie jednorazowego
    zatowarowania szafki po restarcie."""
    lim = budzet_cyklu()
    return 100.0 * max(0.0, koszt_jedzenia - lim) if lim else 0.0


def _wybierz_baze(historia, d=None):
    """Baza, której dawno nie było — żeby nie jeść bolognese trzeci cykl z rzędu."""
    ostatnie = historia.get("bazy", [])
    def klucz(b):
        return ostatnie.index(b["id"]) if b["id"] in ostatnie else -1
    # na start tylko sprawdzone obiady (config.obiady.dozwolone) — jestes wybredny,
    # wiec nowe dania wchodza dopiero, gdy sam o nie poprosisz
    dozw = CFG.get("obiady", {}).get("dozwolone")
    kandydaci = sorted([b for b in BAZY if not dozw or b["id"] in dozw], key=klucz)[:4]
    # z czterech najdawniej jedzonych — jedno z dwoch najtanszych
    kandydaci = sorted(kandydaci, key=lambda b: _koszt_posilku(b["id"]))[:2]
    if d is not None and waga_kosztu(d) != KOSZT_WAGA:
        return kandydaci[0]   # okres oszczedzania: najtansza, bez losowania
    return random.choice(kandydaci)


def _kara_bialka(b, cel_b):
    return 6.0 * (cel_b - b) if b < cel_b else 1.0 * (b - cel_b)


def _blad_dnia(m, cel=None):
    cel = cel or CEL
    return (abs(m["kcal"] - cel["kcal"]) * 1.0
            # brak bialka boli 3x bardziej niz nadwyzka: 20 g ponad cel nic nie psuje,
            # 20 g ponizej to slabsza regeneracja — a ulubione sniadania maja go duzo
            + _kara_bialka(m["bialko"], cel["bialko"])
            + abs(m["tluszcz"] - cel["tluszcz"]) * 3.0
            + abs(m["wegle"] - cel["wegle"]) * 1.0)


SPECJALNE_PATH = os.path.join(STATE, "specjalne.json")
LZEJSZY_KCAL = 300


def lzejszy(d):
    return bool(load(SPECJALNE_PATH, {}).get(d.isoformat(), {}).get("lzejszy"))


def ustaw_lzejszy(d, wlaczony=True):
    sp = load(SPECJALNE_PATH, {})
    sp.setdefault(d.isoformat(), {})["lzejszy"] = bool(wlaczony)
    granica = (d - datetime.timedelta(days=30)).isoformat()
    save(SPECJALNE_PATH, {k: v for k, v in sp.items() if k >= granica})


def cel_dnia(d):
    """Cel na konkretny dzien. W dniu lzejszym (choroba, zmeczenie) deficyt jest
    mniejszy o 300 kcal — przy gorszej formie organizm lepiej sie regeneruje,
    a jeden taki dzien nie cofa redukcji."""
    f = faza_dnia(d)
    c = dict(f.get("makra") or CFG["makra"])
    c["kcal"] += dziennik.korekta_kcal(f["id"])
    if lzejszy(d):
        c["kcal"] += LZEJSZY_KCAL
        c["wegle"] += LZEJSZY_KCAL // 4
    return c


def poza_planem(d):
    """To, co zjadles spoza planu tego dnia. Jak podasz tylko kalorie i bialko,
    reszte kalorii dzielimy szacunkowo 35% tluszcz / 65% weglowodany."""
    ds = d.isoformat()
    out = []
    for z in dziennik.zdarzenia():
        if z.get("typ") != "poza_planem" or z.get("data") != ds:
            continue
        kcal = float(z.get("kcal") or 0)
        b = float(z.get("bialko") or 0)
        reszta = max(0.0, kcal - 4 * b)
        t = z.get("tluszcz")
        w = z.get("wegle")
        szac = t in (None, "") or w in (None, "")
        t = float(t) if t not in (None, "") else reszta * 0.35 / 9
        w = float(w) if w not in (None, "") else reszta * 0.65 / 4
        out.append({"nazwa": z.get("nazwa") or "spoza planu", "kcal": int(round(kcal)),
                    "bialko": int(round(b)), "tluszcz": int(round(t)), "wegle": int(round(w)),
                    "szacunek": szac,
                    "zamiast": z.get("zamiast") if z.get("zamiast") in SLOTY else None})
    return out


PLANY_DIR = os.path.join(STATE, "plany")


def _archiwizuj_plan(plan):
    """Kazdy cykl zostaje na dysku — dzieki temu dni wstecz pokazuja to, co bylo
    NAPRAWDE zaplanowane, a nie odtworzenie, ktore dzis wyszloby inaczej."""
    os.makedirs(PLANY_DIR, exist_ok=True)
    save(os.path.join(PLANY_DIR, "%s.json" % plan["od"]), plan)


def generuj_plan(d=None, force=False, zapisz=True):
    """Układa cały 3-dniowy cykl: jedna baza na obiady + składanki na resztę.

    zapisz=False liczy plan bez zadnych skutkow ubocznych (prognoza przyszlych
    cykli w panelu). Bez tego samo podejrzenie dnia za tydzien nadpisywalo
    biezacy plan i przesuwalo rotacje dan.
    """
    d = d or dzis()
    start = start_cyklu(d)
    stary = load(PLAN_PATH, {})
    if not force and stary.get("od") == start.isoformat():
        if zapisz and not os.path.exists(os.path.join(PLANY_DIR, "%s.json" % stary["od"])):
            _archiwizuj_plan(stary)
        return stary

    historia = load(HIST_PATH, {"bazy": [], "waga": [], "treningi": []})
    random.seed(nr_cyklu(d) * 7919)
    baza = _wybierz_baze(historia, start)
    makra_bazy = makra_posilku(baza["id"])

    daty = [start + datetime.timedelta(days=i) for i in range(3)]
    cele = [cel_dnia(dd) for dd in daty]
    pule = [_pule(dd) for dd in daty]
    # Ulubione tylko tam, gdzie wypada ich dzien — i wtedy bez konkurencji. Box nie
    # ma znaczenia: sniadanie w dniu zmiany jesz w domu, przed wyjsciem.
    # Przy oszczedzaniu liczy sie to, co wyjmiesz z portfela w sklepie: kazdy produkt,
    # ktorego nie ma w lodowce, to cale opakowanie (sloik miodu, paczka orzechow).
    stan_lod = wczytaj_lodowke()["stan"]
    waga_k = waga_kosztu(start)
    baza_dict = {k: q * 3 for k, q in _produkty_dict(baza["id"]).items()}
    ul = _ulubione()
    for i, dd in enumerate(daty):
        for s_ in pule[i]:
            pule[i][s_] = [p for p in pule[i][s_] if p not in ul]
        if ul and dzien_ulubionego(dd):
            s_ul = slot_ulubionego(dd)
            fav = ulubione_na(dd)
            if wymaga_boxa(dd, s_ul) and not QUICK_BY_ID[fav]["box"]:
                fav = next((u for u in ul if QUICK_BY_ID[u]["box"]), None)
            if fav:
                pule[i][s_ul] = [fav]

    import heapq
    czolowka = []   # najlepsi kandydaci PRZED dopasowaniem porcji
    for nr in range(20000):
        kandydat = []
        for i in range(3):
            kandydat.append({
                "sniadanie": random.choice(pule[i]["sniadanie"]),
                "drugi": random.choice(pule[i]["drugi"]),
                "kolacja": random.choice(pule[i]["kolacja"]),
            })
        wynik = 0.0
        uzyte = []
        ul_uzyte = []
        klucze_produktow = []
        for i, dzien in enumerate(kandydat):
            m = dict(makra_bazy)
            for slot in ("sniadanie", "drugi", "kolacja"):
                mm = makra_posilku(dzien[slot])
                for k in m:
                    m[k] += mm[k]
                if dzien[slot] in ul:
                    ul_uzyte.append(dzien[slot])
                else:
                    uzyte.append(dzien[slot])
                klucze_produktow += [k for k, _ in QUICK_BY_ID[dzien[slot]]["produkty"]]
            wynik += _blad_dnia(m, cele[i])
        # kara za powtarzanie tego samego posiłku w cyklu
        wynik += 450 * (len(uzyte) - len(set(uzyte)))
        # premia za wspólne produkty — mniej pozycji na liście i mniej marnowania
        wynik -= 8 * (len(klucze_produktow) - len(set(klucze_produktow)))
        kary = 450 * (len(uzyte) - len(set(uzyte))) - 8 * (len(klucze_produktow) - len(set(klucze_produktow)))
        # ulubione na zmiane: to samo dwa razy w cyklu tylko, gdy makra naprawde tego chca
        kary += 150 * (len(ul_uzyte) - len(set(ul_uzyte)))
        # deser nizej, portfel osobno (w drugiej rundzie liczony dokladnie, po porcjach)
        potrzeba = dict(baza_dict)
        for dz in kandydat:
            for s_ in ("sniadanie", "drugi", "kolacja"):
                for k, q in _produkty_dict(dz[s_]).items():
                    potrzeba[k] = potrzeba.get(k, 0) + q
        koszt_, zmarn_, zakup_ = koszt_portfela(potrzeba, stan_lod)
        portfel = (waga_k * (koszt_ + zmarn_) + kara_budzetu(koszt_ + zmarn_)
                   + kara_rachunku(zakup_) + kara_odlozonych(potrzeba, stan_lod))
        # limity dzienne: laktoza i cukry proste w jednym dniu (po biegunce 19.09)
        lim = CFG.get("limity") or {}
        if lim:
            for dz in kandydat:
                nab = cuk = 0.0
                for s_ in ("sniadanie", "drugi", "kolacja"):
                    for k, q in _produkty_dict(dz[s_]).items():
                        g = gramy(k, q)
                        if k in NABIAL:
                            nab += g
                        elif k in SLODKIE:
                            cuk += g
                kary += 2.0 * max(0, nab - lim.get("nabial_g", 9999))
                kary += 6.0 * max(0, cuk - lim.get("cukry_dodane_g", 9999))
        # regula trenera: kazdy posilek ma miec min. 30 g bialka zwierzecego.
        # Brakujacy gram kosztuje 8 pkt — mniej niz dziura w bilansie dnia, ale tyle,
        # zeby planer nie wstawial trzech weglowodanowych posilkow obok jednego miesnego.
        min_zw = (CFG.get("zasady_liczbowe") or {}).get("bialko_zwierzece_posilek_g", 30)
        for dz in kandydat:
            kary += 8.0 * sum(max(0.0, min_zw - bialko_zwierzece(dz[s_]))
                              for s_ in ("sniadanie", "drugi", "kolacja"))
            kary += 8.0 * max(0.0, min_zw - bialko_zwierzece(baza["id"]))
        # to samo zrodlo bialka najwyzej dwa razy dziennie — inaczej wychodzil dzien
        # z twarogiem na sniadanie, twarogiem na drugi i twarozkiem na kolacje
        for dz in kandydat:
            rodziny = {}
            for s_ in ("sniadanie", "drugi", "kolacja"):
                b = baza_bialka(dz[s_])
                rodziny[b] = rodziny.get(b, 0) + 1
            kary += 220 * sum(max(0, n - 2) for n in rodziny.values())
        # deser bialkowy najwyzej raz dziennie — to ma byc cos slodkiego w planie, nie trzy kremy dziennie
        kary += 500 * sum(max(0, sum(1 for s_ in ("sniadanie", "drugi", "kolacja")
                                     if QUICK_BY_ID[dz[s_]].get("deser")) - 1) for dz in kandydat)
        wynik += kary - (450 * (len(uzyte) - len(set(uzyte))) - 8 * (len(klucze_produktow) - len(set(klucze_produktow))))
        wynik += portfel
        wpis = (-wynik, nr, kandydat, kary)
        if len(czolowka) < 80:
            heapq.heappush(czolowka, wpis)
        elif wpis > czolowka[0]:
            heapq.heapreplace(czolowka, wpis)

    # Druga runda: 80 najlepszych zestawow oceniamy PO dopasowaniu porcji.
    # Sam wybor dan nie wie, ze skyr da sie zwiekszyc, a ser zmniejszyc — bez tej
    # rundy dzien zmiany potrafil zostac z 22 g dziury w bialku mimo dopasowania.
    najlepszy, najlepszy_wynik = None, float("inf")
    for _, _, kandydat, kary in czolowka:
        wynik = kary
        potrzeba = dict(baza_dict)
        for i_, dzien in enumerate(kandydat):
            pelny = dict(dzien, obiad=baza["id"])
            porcje = dopasuj_porcje(pelny, cele[i_], porcje=_zakres_porcji(daty[i_]), wolne_dodatki=True)
            pelny["dobitka"] = porcje.pop("_dobitka", 0)
            pelny["dodatek_w"] = porcje.pop("_dodatek_w", [])
            pelny["porcje"] = porcje
            wynik += _blad_dnia(makra_dnia(pelny), cele[i_])
            for s_ in ("sniadanie", "drugi", "kolacja"):
                for k, q in _produkty_dict(dzien[s_], porcje.get(s_, 1.0)).items():
                    potrzeba[k] = potrzeba.get(k, 0) + q
            for k, q in pelny["dodatek_w"] + ([[DOBITKA_PRODUKT, pelny["dobitka"]]] if pelny["dobitka"] else []):
                potrzeba[k] = potrzeba.get(k, 0) + q
        koszt_, zmarn_, zakup_ = koszt_portfela(potrzeba, stan_lod)
        wynik += (waga_k * (koszt_ + zmarn_) + kara_budzetu(koszt_ + zmarn_)
                  + kara_rachunku(zakup_) + kara_odlozonych(potrzeba, stan_lod))
        if wynik < najlepszy_wynik:
            najlepszy_wynik, najlepszy = wynik, kandydat

    dni = []
    for i, dd in enumerate(daty):
        dzien = dict(najlepszy[i])
        dzien["obiad"] = baza["id"]
        dzien["data"] = dd.isoformat()
        dzien["typ"] = typ_dnia(dd)
        dzien["makra"] = makra_dnia(dzien)
        dni.append(dzien)

    plan = {
        "cykl": nr_cyklu(d),
        "od": start.isoformat(),
        "do": daty[-1].isoformat(),
        "baza": baza["id"],
        "dni": dni,
        "wygenerowano": teraz().isoformat(timespec="seconds"),
    }
    if not zapisz:
        plan["prognoza"] = True
        return plan
    save(PLAN_PATH, plan)
    _archiwizuj_plan(plan)

    historia["bazy"] = ([baza["id"]] + historia.get("bazy", []))[:6]
    save(HIST_PATH, historia)
    return plan


def podmiany(d=None):
    """Reczne zmiany posilkow na dany dzien - nadpisuja wylosowany plan."""
    d = d or dzis()
    return load(PODMIANY_PATH, {}).get(d.isoformat(), {})


def _zastosuj_podmiany(dzien, d):
    """Plan jest propozycja, nie wyrokiem. Jesli cos podmieniles, to ma zostac."""
    zmiany = podmiany(d)
    dzien = dict(dzien)
    for slot, pid in zmiany.items():
        if slot in SLOTY:
            dzien[slot] = pid
    if zmiany:
        dzien["podmienione"] = list(zmiany)
    # porcje liczone zawsze od nowa na ostatecznym zestawie dan: po podmianie
    # posilku reszta dnia sama sie dostraja, zeby suma dalej trafiala w cel
    cel = cel_dnia(d)
    dodatkowe = poza_planem(d)
    porcje = dopasuj_porcje(dzien, cel, porcje=_zakres_porcji(d))
    if dodatkowe:
        # Posilki juz odhaczone zostaja takie, jakie byly — zjedzonego nie da sie odjac.
        # Reszte dnia dopasowujemy szerzej (od 50% porcji), zeby zmiescic to, co wpadlo.
        odh = dziennik.odhaczenia(d)
        klucze = {e["slot"]: e["czas"] + "|" + e["tytul"]
                  for e in DNI["plan"][str(typ_dnia(d))] if e.get("slot")}
        zamrozone = {s: porcje[s] for s in porcje if s in klucze and odh.get(klucze[s])}
        # "zamiast obiadu" — ten posilek wypada z dnia calkowicie. Zwykle tak to wyglada:
        # kebab zastepuje posilek, a nie dochodzi do niego. Samo zmniejszanie reszty
        # dnia (do 50%) pokrywalo tylko ~180 kcal z 900.
        zamrozone.update({x["zamiast"]: 0.0 for x in dodatkowe if x.get("zamiast")})
        porcje = dopasuj_porcje(dzien, cel, dodatkowe, zamrozone,
                                porcje=(0.5, 0.6, 0.7, 0.8, 0.9, 1.0, 1.1, 1.2, 1.3))
    dzien["poza_planem"] = dodatkowe
    dzien["lzejszy"] = lzejszy(d)
    dzien["cel"] = cel
    dzien["dobitka"] = porcje.pop("_dobitka", 0)
    dzien["dodatek_w"] = porcje.pop("_dodatek_w", [])
    dzien["porcje"] = porcje
    dzien["makra"] = makra_dnia(dzien)
    dzien["nadwyzka"] = max(0, dzien["makra"]["kcal"] - cel["kcal"]) if dodatkowe else 0
    return dzien


_prognozy = {}


def plan_cyklu(d):
    """Plan cyklu dla dowolnego dnia — bez nadpisywania biezacego planu.

    Biezacy cykl: normalnie (tu wolno zapisac). Wczesniejszy: z archiwum albo
    None, jesli powstal przed archiwizacja. Pozniejszy: prognoza liczona w pamieci.
    """
    start = start_cyklu(d)
    teraz_start = start_cyklu(dzis())
    if start == teraz_start:
        return generuj_plan(d)
    arch = os.path.join(PLANY_DIR, "%s.json" % start.isoformat())
    if os.path.exists(arch):
        return load(arch)
    if start > teraz_start:
        if start not in _prognozy:
            _prognozy[start] = generuj_plan(d, zapisz=False)
        return _prognozy[start]
    return None


def plan_dnia(d=None):
    d = d or dzis()
    plan = plan_cyklu(d)
    if plan is None:
        return None, None
    for dzien in plan["dni"]:
        if dzien["data"] == d.isoformat():
            return plan, _zastosuj_podmiany(dzien, d)
    plan = generuj_plan(d, force=True)
    for dzien in plan["dni"]:
        if dzien["data"] == d.isoformat():
            return plan, _zastosuj_podmiany(dzien, d)
    return plan, plan["dni"][0]


def _zapisz_podmiane(slot, pid, d=None, loguj=True):
    d = d or dzis()
    w = load(PODMIANY_PATH, {})
    w.setdefault(d.isoformat(), {})[slot] = pid
    # trzymamy tylko biezacy tydzien, zeby plik nie puchl w nieskonczonosc
    granica = (d - datetime.timedelta(days=7)).isoformat()
    w = {k: v for k, v in w.items() if k >= granica}
    save(PODMIANY_PATH, w)
    if loguj:
        dziennik.dodaj_zdarzenie("podmiana", d, slot=slot, na=pid)


def zakres_powt(cwiczenie):
    """Zakres powtorzen dla cwiczenia, brany z sesji GLOWNEJ - to ona wyznacza postep."""
    for sesja in PROGRAM["sesje_glowne"] + [PROGRAM["sesja_krotka"]]:
        for c in sesja["cwiczenia"]:
            if c["nazwa"].lower() == cwiczenie.lower():
                return c["powt"]
    return None


def alternatywy_slotu(slot, d=None, ile=4):
    """Czym mozna podmienic dany posilek - posortowane po podobienstwie makr.

    Panel dostaje gotowa liste, zeby podmiana byla natychmiastowa, a nie dopiero
    po przetworzeniu zdarzenia przez crona.
    """
    d = d or dzis()
    _, dzien = plan_dnia(d)
    obecny = dzien[slot]
    cel = makra_posilku(obecny)
    box_only = wymaga_boxa(d, slot)
    if slot == "obiad":
        kand = [q["id"] for q in QUICK if q.get("bez_gotowania") and (q["box"] if box_only else True)]
        dozw = CFG.get("obiady", {}).get("dozwolone")
        kand += [b["id"] for b in BAZY if not dozw or b["id"] in dozw]
    else:
        kand = [q["id"] for q in QUICK
                if slot in q.get("sloty", []) and (q["box"] if box_only else True)]
    uzyte = {dzien[x] for x in SLOTY}
    kand = [k for k in kand if k != obecny and k not in uzyte]
    kand.sort(key=lambda pid: (abs(makra_posilku(pid)["kcal"] - cel["kcal"])
                               + 8 * abs(makra_posilku(pid)["bialko"] - cel["bialko"])))
    out = []
    for pid in kand[:ile]:
        m = makra_posilku(pid)
        q = QUICK_BY_ID.get(pid)
        out.append({"id": pid, "nazwa": nazwa_posilku(pid), "kcal": m["kcal"],
                    "bialko": m["bialko"],
                    "czas": q["czas_min"] if q else BAZA_BY_ID[pid]["czas_min"],
                    "bez_gotowania": bool(q and q.get("bez_gotowania"))})
    return out


def przetworz_zdarzenia():
    """Stosuje to, co przyszlo z telefonu. Panel tylko DOPISUJE zdarzenia -
    nie zna regul progresji ani makr, wiec cala logika zostaje po tej stronie."""
    i, nowe = dziennik.nieprzetworzone()
    zrobione = []
    for z in nowe:
        t = z.get("typ")
        try:
            data = parse_date(z["data"])
        except Exception:
            data = dzis()
        if t == "tryb":
            if z.get("akcja") == "pauza":
                wstrzymaj(z.get("powod", "z panelu"))
                zrobione.append("plan wstrzymany")
            elif z.get("akcja") == "start":
                w = start_od_zera()
                zrobione.append("start od zera, pierwsze gotowanie %s" % w["pierwsze_gotowanie"])
                # start czysci log zdarzen i wskaznik — reszte starego logu pomijamy celowo
                return zrobione
            continue
        if t == "grafik" and z.get("typ_dnia") is not None:
            ustaw_typ_dnia(data, z["typ_dnia"])
            zrobione.append("grafik: %s to %s" % (data, opis_typu(int(z["typ_dnia"]))["nazwa"]))
            continue
        if t == "pomiary":
            w = dziennik.zapisz_pomiary(data, **{k: z.get(k) for k in dziennik.POMIARY_POLA})
            zrobione.append("pomiary %s" % w)
            continue
        if t == "minimum":
            ustaw_minimum(data, z.get("wlaczony", True))
            zrobione.append("minimum dnia %s" % data)
            continue
        if t == "lzejszy":
            ustaw_lzejszy(data, z.get("wlaczony", True))
            zrobione.append("dzien lzejszy %s: %s" % (data, "tak" if z.get("wlaczony", True) else "nie"))
            continue
        if t == "niekupione" and z.get("klucz"):
            zrobione.append(oznacz_niekupione(z["klucz"]))
            continue
        if t == "seria":
            w = dziennik.zapisz_serie(z["cwiczenie"], z["ciezar"], z["powt"],
                                      zakres_powt(z["cwiczenie"]), data, loguj=False,
                                      krok=krok_cwiczenia(z["cwiczenie"]))
            zrobione.append("seria %s %.1f kg -> %.1f kg" % (z["cwiczenie"], float(z["ciezar"]), w["nastepny"]))
        elif t == "waga":
            dziennik.zapisz_wage(z["kg"], data)
            zrobione.append("waga %.1f kg" % float(z["kg"]))
        elif (t == "podmiana" and z.get("slot") == "obiad"
              and QUICK_BY_ID.get(z.get("na"), {}).get("bez_gotowania")):
            # "nie gotuje" z panelu idzie ta sama sciezka co z CLI — w dniu gotowania
            # obejmuje caly cykl, bo garnka nie bedzie ani dzis, ani jutro
            w = bez_gotowania(data, wybrany=z["na"], loguj=False)
            zrobione.append("bez gotowania: %s (+%d dni)" % (nazwa_posilku(z["na"]), len(w["dalsze_dni"]) if w else 0))
        elif t == "podmiana" and z.get("na"):
            _zapisz_podmiane(z["slot"], z["na"], data, loguj=False)
            zrobione.append("podmiana %s -> %s" % (z["slot"], nazwa_posilku(z["na"])))
    if nowe:
        dziennik.oznacz_przetworzone(len(nowe))
    return zrobione


def zamien_posilek(slot, d=None):
    """Podmienia jeden posilek na inny o zblizonych makrach.

    Nie losujemy czegokolwiek: szukamy dania najblizszego kalorycznie i bialkowo temu,
    ktore wypada, zeby podmiana nie rozwalila calego dnia. W dniu zmiany bierzemy
    wylacznie to, co da sie zjesc na zimno z boxa.
    """
    d = d or dzis()
    _, dzien = plan_dnia(d)
    obecny = dzien[slot]
    cel = makra_posilku(obecny)
    box_only = typ_dnia(d) == 0

    if slot == "obiad":
        kandydaci = [q["id"] for q in QUICK if q.get("bez_gotowania") and (q["box"] if box_only else True)]
        kandydaci += [b["id"] for b in BAZY if b["id"] != obecny]
    else:
        kandydaci = [q["id"] for q in QUICK
                     if slot in q.get("sloty", []) and (q["box"] if box_only else True)]
    uzyte = {dzien[s] for s in SLOTY}
    kandydaci = [k for k in kandydaci if k != obecny and k not in uzyte]
    if not kandydaci:
        return None

    def blad(pid):
        m = makra_posilku(pid)
        return abs(m["kcal"] - cel["kcal"]) + 8 * abs(m["bialko"] - cel["bialko"])

    kandydaci.sort(key=blad)
    wybrany = kandydaci[0]
    _zapisz_podmiane(slot, wybrany, d)
    return {"z": nazwa_posilku(obecny), "na": nazwa_posilku(wybrany), "id": wybrany,
            "makra_stare": cel, "makra_nowe": makra_posilku(wybrany)}


def _najlepszy_gotowiec(d, cel):
    box_only = True   # obiad zawsze czeka w pojemniku — robisz go w bloku kuchni
    kandydaci = [q["id"] for q in QUICK if q.get("bez_gotowania") and (q["box"] if box_only else True)]
    if not kandydaci:
        return None
    kandydaci.sort(key=lambda pid: (abs(makra_posilku(pid)["kcal"] - cel["kcal"])
                                    + 8 * abs(makra_posilku(pid)["bialko"] - cel["bialko"])))
    return kandydaci[0]


def bez_gotowania(d=None, wybrany=None, loguj=True):
    """Dzis nie gotujesz - podmieniamy obiad na gotowca o tych samych makrach.

    Sedno: nie chodzi o to, zeby zjesc cokolwiek, tylko zeby dzien nadal sie zgadzal.
    Dlatego wybieramy pozycje najblizsza kaloriom i bialku porcji, ktora mialbys ugotowac.

    W DNIU GOTOWANIA podmieniamy obiady na caly cykl, a nie tylko na dzis: garnek
    mial wystarczyc na 3 dni, wiec jak go nie ugotujesz, jutro i pojutrze tez nie
    bedzie z czego jesc. Wczesniej system dalej kazal jesc z nieistniejacego garnka.
    """
    d = d or dzis()
    _, dzien = plan_dnia(d)
    cel = makra_posilku(dzien["obiad"])
    wybrany = wybrany or _najlepszy_gotowiec(d, cel)
    if not wybrany:
        return None
    _zapisz_podmiane("obiad", wybrany, d, loguj=loguj)
    dalsze = []
    if typ_dnia(d) == DZIEN_GOTOWANIA:
        for i in (1, 2):
            dd = d + datetime.timedelta(days=i)
            g = _najlepszy_gotowiec(dd, cel)
            if g:
                _zapisz_podmiane("obiad", g, dd, loguj=loguj)
                dalsze.append((dd.isoformat(), nazwa_posilku(g)))
    m = makra_posilku(wybrany)
    return {"na": nazwa_posilku(wybrany), "id": wybrany, "makra": m, "zamiast": cel,
            "roznica_kcal": m["kcal"] - cel["kcal"], "roznica_b": m["bialko"] - cel["bialko"],
            "czas": QUICK_BY_ID[wybrany]["czas_min"], "dalsze_dni": dalsze,
            "produkty": [(PROD[k]["nazwa"], q, PROD[k]["jedn"]) for k, q in QUICK_BY_ID[wybrany]["produkty"]]}


# ----------------------------------------------------------------- lodówka

def wczytaj_lodowke():
    fr = load(FRIDGE_PATH, {"stan": {}, "log": []})
    dzisiaj = dzis().isoformat()
    przeterminowane = [k for k, v in fr["stan"].items() if v.get("do", "9999") < dzisiaj]
    for k in przeterminowane:
        fr["log"].append({"data": dzisiaj, "co": "wyrzucone", "produkt": k,
                          "ilosc": fr["stan"][k]["ilosc"]})
        del fr["stan"][k]
    if przeterminowane:
        save(FRIDGE_PATH, fr)
    return fr


def w_lodowce(klucz):
    return wczytaj_lodowke()["stan"].get(klucz, {}).get("ilosc", 0)


def dodaj_do_lodowki(klucz, ilosc, data=None):
    fr = wczytaj_lodowke()
    data = data or dzis()
    dni = TRWALOSC.get(PROD[klucz]["trw"], 7)
    do = (data + datetime.timedelta(days=dni)).isoformat()
    poz = fr["stan"].setdefault(klucz, {"ilosc": 0, "do": do})
    poz["ilosc"] = round(poz["ilosc"] + ilosc, 2)
    poz["do"] = min(poz["do"], do) if poz.get("do") else do
    save(FRIDGE_PATH, fr)


def zdejmij_z_lodowki(klucz, ilosc):
    fr = wczytaj_lodowke()
    if klucz in fr["stan"]:
        fr["stan"][klucz]["ilosc"] = round(fr["stan"][klucz]["ilosc"] - ilosc, 2)
        if fr["stan"][klucz]["ilosc"] <= 0.001:
            del fr["stan"][klucz]
        save(FRIDGE_PATH, fr)


# ------------------------------------------------------------------ zakupy

def potrzebne_na_cykl(plan):
    """Sumuje wszystkie składniki z 3 dni planu."""
    suma = {}
    for surowy in plan["dni"]:
        # kupujemy pod OSTATECZNE porcje dnia (po podmianach i dopasowaniu), nie wzorcowe
        dzien = _zastosuj_podmiany(surowy, parse_date(surowy["data"]))
        for slot in SLOTY:
            for k, q in produkty_posilku(dzien[slot], dzien["porcje"].get(slot, 1.0)):
                suma[k] = suma.get(k, 0) + q
        if dzien.get("dobitka"):
            suma[DOBITKA_PRODUKT] = suma.get(DOBITKA_PRODUKT, 0) + dzien["dobitka"]
        for k, q in dzien.get("dodatek_w", []):
            suma[k] = suma.get(k, 0) + q
    return {k: round(v, 2) for k, v in sorted(suma.items())}


def _sciezka_zakupow(plan):
    return os.path.join(STATE, "zakupy-%s.json" % plan["od"])


def lista_zakupow(plan=None):
    """Kupujemy tylko brakującą różnicę, zaokrągloną w górę do całych opakowań.

    Po zaksięgowaniu cyklu lista jest ZAMROŻONA (czytana z migawki), bo inaczej
    po zakupach przeliczyłaby się na nowo od już opróżnionej lodówki i pokazała
    drugą listę na to samo. Migawka to jest ta lista, z którą faktycznie idziesz do sklepu.
    """
    plan = plan or generuj_plan()
    migawka = load(_sciezka_zakupow(plan), None) if os.path.exists(_sciezka_zakupow(plan)) else None
    if migawka:
        return migawka
    potrzeba = potrzebne_na_cykl(plan)
    stan = wczytaj_lodowke()["stan"]
    kup, mam, koszt = [], [], 0.0
    for klucz, ile in potrzeba.items():
        p = PROD[klucz]
        w_domu = stan.get(klucz, {}).get("ilosc", 0)
        if p.get("zapas"):
            # trzymasz to w domu i kupujesz gdzie indziej (np. odzywka) — nie na liste do sklepu
            w_domu = max(w_domu, ile)
        brakuje = max(0.0, ile - w_domu)
        if brakuje <= 0.001:
            mam.append({"klucz": klucz, "nazwa": p["nazwa"], "potrzeba": ile,
                        "w_domu": w_domu, "jedn": p["jedn"]})
            continue
        opakowan = int(math.ceil(brakuje / p["opak"] - 1e-9))
        cena = round(opakowan * p["cena"], 2)
        koszt += cena
        kup.append({
            "klucz": klucz, "nazwa": p["nazwa"], "kat": p["kat"], "trw": p["trw"],
            "sklep": p.get("sklep", CFG.get("sklep", "Dino")),
            "opakowan": opakowan, "opak": p["opak"], "jedn": p["jedn"],
            "brakuje": round(brakuje, 1), "dokupisz": opakowan * p["opak"],
            "cena": cena,
        })
    kolejnosc = {"mieso": 0, "nabial": 1, "warzywa": 2, "pieczywo": 3, "spizarnia": 4}
    glowny = CFG.get("sklep", "Dino")
    kup.sort(key=lambda x: (x["sklep"] != glowny, x["sklep"], kolejnosc.get(x["kat"], 9), x["nazwa"]))
    sklepy = {}
    for x in kup:
        sklepy[x["sklep"]] = round(sklepy.get(x["sklep"], 0) + x["cena"], 2)
    # Podzial listy: co jest zakupem SZAFKI (kupujesz raz, starczy na tygodnie),
    # a co jedzeniem na te 3 dni. Przy pustej kuchni caly rachunek wyglada strasznie,
    # a polowa to olej, maka i przyprawy, ktorych drugi raz nie kupisz.
    for poz in kup:
        pr = PROD[poz["klucz"]]
        zuzyta_czesc = min(poz["brakuje"], poz["dokupisz"]) / (poz["dokupisz"] or 1)
        poz["szafka"] = bool(pr["trw"] == "trwale" and zuzyta_czesc < 0.5)
    zjesz = sum(min(p["brakuje"], p["dokupisz"]) / PROD[p["klucz"]]["opak"] * PROD[p["klucz"]]["cena"] for p in kup)
    szafka = round(sum(p["cena"] for p in kup if p["szafka"]), 2)
    return {"kup": kup, "mam": mam, "koszt": round(koszt, 2), "sklepy": sklepy,
            "budzet": budzet_cyklu(), "zjesz": round(zjesz, 2),
            "zapas": round(koszt - zjesz, 2), "szafka": szafka,
            "na_dni": round(koszt - szafka, 2), "zrobione": False}


def oznacz_niekupione(klucz):
    """Z listy zakupow czegos nie kupiles — zdejmujemy to z lodowki.

    Zakupy ksieguja sie same rano w dniu zakupow w zalozeniu, ze kupiles cala liste. Bez tej
    poprawki lodowka 'miala' produkt, ktorego nie ma, a nastepna lista go pomijala.
    """
    plan = generuj_plan()
    z = load(_sciezka_zakupow(plan), {})
    poz = next((p for p in z.get("kup", []) if p["klucz"] == klucz), None)
    if not poz or poz.get("niekupione"):
        return "niekupione: %s — brak na liscie albo juz odznaczone" % klucz
    zdejmij_z_lodowki(klucz, poz["dokupisz"])
    poz["niekupione"] = True
    save(_sciezka_zakupow(plan), z)
    return "niekupione: %s (%s)" % (PROD[klucz]["nazwa"], fmt_ilosc(klucz, poz["dokupisz"]))


def zaksieguj_cykl(force=False):
    """Rozliczenie całego cyklu jedną operacją, wykonywane w dniu zakupów.

    Dokłada do lodówki kupione OPAKOWANIA i od razu zdejmuje wszystko, co ten
    cykl zje. To, co zostaje (końcówki opakowań), przechodzi na następny cykl —
    i dlatego następna lista zakupów sama się skraca. Liczone raz na cykl.
    """
    plan = generuj_plan()
    znacznik = "cykl:" + plan["od"]
    fr = wczytaj_lodowke()
    if not force and any(w.get("co") == znacznik for w in fr["log"]):
        return None
    if force and os.path.exists(_sciezka_zakupow(plan)):
        os.remove(_sciezka_zakupow(plan))
    z = lista_zakupow(plan)
    z["zrobione"] = True
    save(_sciezka_zakupow(plan), z)   # zamrażamy listę, z którą idziesz do sklepu
    for poz in z["kup"]:
        dodaj_do_lodowki(poz["klucz"], poz["dokupisz"])
    for klucz, ile in potrzebne_na_cykl(plan).items():
        zdejmij_z_lodowki(klucz, ile)
    fr = wczytaj_lodowke()
    fr["log"].append({"data": dzis().isoformat(), "co": znacznik,
                      "pozycji": len(z["kup"]), "koszt": z["koszt"]})
    save(FRIDGE_PATH, fr)
    return z


def auto_rozlicz():
    """Wywoływane przez crona: w dniu gotowania, po zakupach, samo księguje cykl.

    Dzięki temu lodówka jest aktualna nawet gdy komputer w ogóle nie jest włączany.
    Jeśli w sklepie coś poszło inaczej, poprawiasz ręcznie: py trener.py kupione --force
    """
    n = teraz()
    if not tryb().get("aktywny", True):
        return None
    if n.date() != start_cyklu(n.date()):
        return None
    godzina_zakupow = CFG["gotowanie"]["godzina_zakupow"]
    if n.strftime("%H:%M") < godzina_zakupow:
        return None

    # KOLEJNOSC MA ZNACZENIE. Najpierw korygujemy kalorie wedlug tego, co pokazala
    # waga, potem przeliczamy plan na nowy cel, a dopiero na koncu ksiegujemy zakupy.
    # Odwrotnie kupilbys jedzenie pod nieaktualne zapotrzebowanie.
    k = kalorie_fazy(n.date(), zastosuj=True)
    if k.get("zmiana"):
        CEL["kcal"] = k["kcal_po"]
        generuj_plan(force=True)
        tresc = k["ocena"] + "\n" + ("Nowy cel: %d kcal dziennie." % k["kcal_po"])
        wyslij_ping("⚖️ Korekta kalorii", tresc, priorytet=4)
    return zaksieguj_cykl()


# ------------------------------------------------------------------- kroki

def ocena_krokow(kroki, d=None, godzina=None):
    """Ile kroków, ile trzeba i co realnie z tym zrobić o tej porze dnia.

    Cel zależy od typu dnia. Po godzinie granicznej system przestaje wysyłać
    na spacer — o 22:00 nadrabianie kroków kosztuje sen, a sen na redukcji
    jest wart więcej niż dwa tysiące kroków.
    """
    d = d or dzis()
    kroki = int(kroki)
    t = str(typ_dnia(d))
    cel = cel_krokow(d)["cel"]
    brakuje = max(0, cel - kroki)
    godzina = godzina or teraz().strftime("%H:%M")
    pozno = godzina >= KROKI["godzina_pozno"]

    if kroki >= cel * KROKI["progi"]["blisko"]:
        status = "ok" if kroki >= cel else "blisko"
        sugestia = random.choice(KROKI["pochwaly"])
    else:
        status = "malo"
        if pozno:
            sugestia = random.choice(KROKI["sugestie_pozno"])
        else:
            sugestia = next(x["tekst"] for x in KROKI["sugestie"][t] if brakuje <= x["do"])

    return {"kroki": kroki, "cel": cel, "brakuje": brakuje, "status": status,
            "sugestia": sugestia, "komentarz": KROKI["cele"][t]["komentarz"],
            "procent": min(100, int(round(kroki / cel * 100)))}


def cel_krokow(d=None):
    """Cel krokow na dzien. Proporcje miedzy typami dni zostaja z kroki.json
    (dzien wolny najwiecej, po zmianie najmniej), a poziom ustawia faza roku:
    faza podaje srednia na cykl, np. 6 000 przed startem i 11 000 w Formie."""
    d = d or dzis()
    baza = KROKI["cele"][str(typ_dnia(d))]
    srednia = sum(c["cel"] for c in KROKI["cele"].values()) / float(len(KROKI["cele"]))
    skala = faza_dnia(d).get("kroki", srednia) / srednia
    return dict(baza, cel=int(round(baza["cel"] * skala / 500.0)) * 500)


def _fmt_tempo(x):
    return ("%+.1f" % x).replace(".", ",").replace("-", "\u2212")


def nawyki_dnia(d=None):
    """Nawyki z dni.json, ale z liczbami biezacej fazy — na budowie nie ma
    "celu redukcji", a kroki w Formie to inna liczba niz na starcie."""
    d = d or dzis()
    f = faza_dnia(d)
    lo, hi = f.get("tempo_kg_tydz", [-0.7, -0.3])
    kroki = "{:,}".format(int(f.get("kroki", 8000))).replace(",", " ")
    out = []
    for n in DNI["nawyki"]:
        n = dict(n)
        if n["id"] == "kroki":
            n["nazwa"] = "Średnio %s kroków dziennie" % kroki
        elif n["id"] == "bialko":
            n["nazwa"] = "Trafić w białko: %d g" % cel_dnia(d)["bialko"]
            n["opis"] = ("Białko i kalorie to dwie liczby, które naprawdę decydują o sylwetce. "
                         "Na redukcji chroni mięśnie, na budowie daje z czego je zrobić.")
        elif n["id"] == "waga":
            n["opis"] = ("Codziennie 5 minut po pobudce: po toalecie, przed jedzeniem i piciem. Liczy się "
                         "średnia z 7 dni. Kierunek w fazie „%s”: %s do %s kg na tydzień."
                         % (f.get("nazwa", ""), _fmt_tempo(lo), _fmt_tempo(hi)))
        out.append(n)
    return out


def zapisz_kroki(ile, d=None, ping=False):
    """Przyjmuje liczbę kroków z iPhone'a (Skrót -> GitHub) i odsyła podpowiedź."""
    d = d or dzis()
    h = load(HIST_PATH, {"bazy": [], "waga": [], "treningi": [], "kroki": []})
    h.setdefault("kroki", [])
    h["kroki"] = [k for k in h["kroki"] if k["data"] != d.isoformat()]
    o = ocena_krokow(ile, d)
    h["kroki"].append({"data": d.isoformat(), "kroki": o["kroki"],
                       "cel": o["cel"], "status": o["status"]})
    h["kroki"].sort(key=lambda k: k["data"])
    h["kroki"] = h["kroki"][-60:]
    save(HIST_PATH, h)

    if ping:
        ikona = {"ok": "✅", "blisko": "🟢", "malo": "🚶"}[o["status"]]
        tytul = "%s Kroki: %s / %s" % (ikona, f"{o['kroki']:,}".replace(",", " "),
                                       f"{o['cel']:,}".replace(",", " "))
        wyslij_ping(tytul, o["sugestia"], priorytet=3 if o["status"] == "malo" else 2)
    return o


def kroki_dzis(d=None):
    d = d or dzis()
    h = load(HIST_PATH, {})
    for k in reversed(h.get("kroki", [])):
        if k["data"] == d.isoformat():
            return ocena_krokow(k["kroki"], d)
    return None


# ----------------------------------------------------------------- trening

SPECJALNE_MIN = "minimum"


def minimum(d):
    return bool(load(SPECJALNE_PATH, {}).get(d.isoformat(), {}).get(SPECJALNE_MIN))


def ustaw_minimum(d, wlaczony=True):
    sp = load(SPECJALNE_PATH, {})
    sp.setdefault(d.isoformat(), {})[SPECJALNE_MIN] = bool(wlaczony)
    save(SPECJALNE_PATH, sp)


def blok_treningowy(d=None):
    t = tydzien_planu(d)
    for b in PROGRAM["bloki"]:
        if b["od_tygodnia"] <= t <= b["do_tygodnia"]:
            return b
    return PROGRAM["bloki"][-1] if t > 0 else PROGRAM["bloki"][0]


def _sesja(szablon, blok, ile):
    """Sesja z szablonu: pierwsze `ile` cwiczen (ulozone od najwazniejszego),
    liczba serii z bloku, a przy kazdym cwiczeniu propozycja ciezaru z dziennika."""
    cw = []
    bonus = int((CFG.get("trening") or {}).get("bonus_serii", 0) or 0)
    for c in szablon["cwiczenia"][:ile]:
        c = dict(c)
        c.setdefault("serie", blok["serie"])
        # serie z data/program.json sa przepisane 1:1 z arkusza trenera i wygrywaja z blokiem.
        # bonus_serii dokłada serie robocza do kazdego cwiczenia, jesli uznasz, ze objetosc za mala
        if bonus:
            c["serie"] = int(c["serie"]) + bonus
        prop = dziennik.propozycja(c["nazwa"])
        if prop:
            c["propozycja"] = prop
        cw.append(c)
    # brzuch na koniec kazdej sesji: 2 cwiczenia, ktorych jeszcze nie bylo
    for c in (PROGRAM.get("brzuch", {}).get("cwiczenia", []) if PROGRAM.get("brzuch_zawsze", True) else []):
        if sum(1 for x in cw if x.get("brzuch")) >= 2:
            break
        if any(x["nazwa"] == c["nazwa"] for x in cw):
            continue
        cw.append(dict(c, serie=2, brzuch=True))
    czas = 8 + sum(int(c["serie"]) for c in cw) * 2
    return {"id": szablon["id"], "nazwa": szablon["nazwa"], "czas_min": czas,
            "blok": blok["nazwa"], "blok_opis": blok["opis"], "zapas": blok["zapas"],
            "rozgrzewka": PROGRAM["rozgrzewka"], "cwiczenia": cw,
            "finisz": "Każda seria kończy się z zapasem: %s. %s" % (blok["zapas"], blok["opis"])}


def start_cwiczenia(nazwa):
    return CIEZARY_START.get(nazwa)


def krok_cwiczenia(nazwa):
    st = start_cwiczenia(nazwa)
    return st.get("krok") if st else None


def _kg(x):
    return ("%g" % float(x)).replace(".", ",")


def podpowiedz_ciezaru(nazwa):
    """Ile brac dzis: z dziennika (ostatni raz + progres), a przy pierwszym razie
    ciezar startowy. Przy cwiczeniach z masa ciala liczymy powtorzenia."""
    p, st = dziennik.propozycja(nazwa), start_cwiczenia(nazwa)
    if st and st.get("jedn") == "masa ciała":
        if p and p.get("powt"):
            return "masa ciała (ostatnio %s powt. — dziś o jedno więcej)" % ", ".join(str(x) for x in p["powt"])
        return "masa ciała"
    jedn = (" " + st["jedn"]) if st else ""
    if p:
        opis = "%s kg%s (ostatnio %s kg × %s)" % (_kg(p["ciezar"]), jedn, _kg(p["poprzedni"]),
                                                 ", ".join(str(x) for x in p["powt"]))
        if p.get("korekta"):
            opis += " — korekta: %s" % p["korekta"]
        return opis
    if st:
        return "%s kg%s — na start" % (_kg(st["kg"]), jedn)
    return "ciężar dobierz sam i zapisz w panelu"


def _nr_sesji(d):
    """Ktora z kolei sesja splitu: liczymy dni treningowe (po zmianie i wolne) od startu planu,
    wiec Push, Pull i Nogi ida po kolei niezaleznie od tego, jak ulozy sie grafik."""
    st = _start_planu() or d
    n, dd = 0, st
    while dd < d:
        if typ_dnia(dd) == 0:
            n += 1
        dd += datetime.timedelta(days=1)
    return n


def _sesja_dnia(d, sesje):
    """Ktora sesja dzis. W arkuszu trenera sesje sa przypisane do dni tygodnia
    (Gora 1 poniedzialek, Dol 1 wtorek, Gora 2 czwartek, Dol 2 piatek), wiec opuszczony
    trening nie przesuwa calej rotacji — w poniedzialek zawsze wchodzi Gora 1.
    Bez mapy (albo w innym trybie grafiku) wracamy do licznika sesji."""
    mapa = PROGRAM.get("split_tygodnia") or {}
    sid = mapa.get(str(d.weekday()))
    if sid:
        for s in sesje:
            if s["id"] == sid:
                return s
    return sesje[_nr_sesji(d) % len(sesje)]


def trening_dnia(d=None):
    d = d or dzis()
    if _start_planu() and tydzien_planu(d) == 0:
        return {"rodzaj": "przedstart", "trening": PROGRAM["przedstart"]}
    if lzejszy(d):
        return {"rodzaj": "lzejszy", "trening": {
            "nazwa": "Dzień lżejszy — bez treningu",
            "zasada": ("Dziś odpuszczasz trening i jesz ok. 300 kcal więcej niż zwykle. Przy gorszej "
                       "formie organizm lepiej się regeneruje na mniejszym deficycie, a jeden dzień "
                       "przerwy nie cofa formy."),
            "mikro": ["Spokojny spacer 15–20 min, jeśli masz siłę", "Dużo wody",
                      "Sen o zaplanowanej godzinie"]}}
    t = typ_dnia(d)
    if t != 0:
        return {"rodzaj": "wolne", "trening": PROGRAM["wolne"]}
    if minimum(d):
        m = dict(PROGRAM["minimum"])
        m.update({"rozgrzewka": [], "finisz": m["opis"]})
        return {"rodzaj": "minimum", "trening": m}
    blok = blok_treningowy(d)
    if t == 1:
        sesje = PROGRAM["sesje_glowne"]
        # po zmianie ta sama sesja co zwykle — serie laczone skracaja ja o polowe
        return {"rodzaj": "krotki", "trening": _sesja(_sesja_dnia(d, sesje), blok, 99)}
    sesje = PROGRAM["sesje_glowne"]
    return {"rodzaj": "glowny", "trening": _sesja(_sesja_dnia(d, sesje), blok, 99)}


# ------------------------------------------------------------------ budzik

def _na_minuty(hhmm):
    h, m = hhmm.split(":")
    return int(h) * 60 + int(m)


def budzik_dla(czas_zdarzenia, d=None):
    """Na którą godzinę ma być budzik i ile to snu, licząc od chwili położenia się.

    Reguła: jeśli kładziesz się PRZED dzisiejszą pobudką (czyli po nocnej zmianie,
    rano), budzik jest jeszcze na dziś. Jeśli kładziesz się wieczorem — budzik
    jest na pobudkę dnia następnego, która w cyklu 24/48 za każdym razem jest inna.
    """
    d = d or dzis()
    dzis_pobudka = DNI["typy"][str(typ_dnia(d))]["pobudka"]
    if _na_minuty(czas_zdarzenia) < _na_minuty(dzis_pobudka):
        godzina, dzien_docelowy, jutro_li = dzis_pobudka, d, False
    else:
        jutro = d + datetime.timedelta(days=1)
        godzina, dzien_docelowy, jutro_li = DNI["typy"][str(typ_dnia(jutro))]["pobudka"], jutro, True
    minut = (_na_minuty(godzina) - _na_minuty(czas_zdarzenia)) % (24 * 60)
    return {"godzina": godzina, "minut": minut, "jutro": jutro_li,
            "ile": "%d h %02d min" % (minut // 60, minut % 60),
            "typ_docelowy": DNI["typy"][str(typ_dnia(dzien_docelowy))]["nazwa"]}


# ----------------------------------------------------------- kalkulator snu

def kalkulator_snu(o_ktorej=None, d=None):
    """Na którą ustawić budzik, gdy kładziesz się o nietypowej porze.

    Sen chodzi cyklami po ok. 90 minut i budzenie w środku cyklu daje uczucie
    rozbicia nawet po długim spaniu. Liczymy więc wielokrotności cyklu od chwili
    ZAŚNIĘCIA, nie położenia się — stąd doliczany czas zasypiania.

    Najważniejsze: kalkulator zna grafik. Jeśli budzisz się w dzień zmiany,
    05:30 jest nienegocjowalne i wtedy nie proponujemy sześciu cykli, tylko
    mówimy wprost, ile snu z tego wyjdzie i czy nie kłaść się od razu.
    """
    d = d or dzis()
    cfg = CFG["sen"]
    n = teraz()
    if o_ktorej:
        hh, mm = o_ktorej.split(":")
        polozenie = int(hh) * 60 + int(mm)
    else:
        polozenie = n.hour * 60 + n.minute

    # po dobie służby zasypia się od razu, w normalny wieczór trwa to dłużej
    zmeczony = typ_dnia(d) == 1
    zasypianie = cfg["zasypianie_zmeczony_min"] if zmeczony else cfg["zasypianie_min"]
    zasniecie = polozenie + zasypianie

    # dzień, na który wypada pobudka: jeśli kładziesz się nad ranem, to jeszcze dziś
    doba = 24 * 60
    def dzien_pobudki(minuta):
        return d if minuta < doba else d + datetime.timedelta(days=1)

    opcje = []
    for cykli in range(3, 7):
        m = zasniecie + cykli * cfg["cykl_min"]
        dp = dzien_pobudki(m)
        opcje.append({
            "cykli": cykli,
            "godzina": "%02d:%02d" % ((m % doba) // 60, m % 60),
            "snu_min": m - polozenie,
            "snu": "%d h %02d min" % ((m - polozenie) // 60, (m - polozenie) % 60),
            "jutro": dp != d,
            "typ_dnia": typ_dnia(dp),
        })

    # twarde ograniczenie: jeśli budzisz się w dzień zmiany, pobudka jest ustalona
    dzien_docelowy = dzien_pobudki(zasniecie + 4 * cfg["cykl_min"])
    typ_doc = typ_dnia(dzien_docelowy)
    pobudka_plan = DNI["typy"][str(typ_doc)]["pobudka"]
    sztywna = typ_doc == 0

    # na sluzbie nocna przerwa to drzemki z planu, a nie sen - nie doradzamy tu cykli
    na_sluzbie = typ_dnia(d) == 0 and (polozenie >= _na_minuty("21:00") or polozenie < _na_minuty("06:00"))

    wynik = {"na_sluzbie": na_sluzbie, "polozenie": "%02d:%02d" % (polozenie // 60 % 24, polozenie % 60),
             "zasypianie": zasypianie, "opcje": opcje,
             "typ_docelowy": DNI["typy"][str(typ_doc)]["nazwa"],
             "pobudka_planowa": pobudka_plan, "sztywna": sztywna}

    if na_sluzbie:
        wynik["zalecenie"] = "-"
        wynik["snu_zalecane"] = "-"
        wynik["cykli_zalecane"] = 0
        wynik["uwagi"] = []
        wynik["ocena"] = ("Jesteś na służbie. Tu nie planujemy snu cyklami, tylko trzymamy się czterech "
                          "drzemek z planu: 23:00, 00:40, 02:20 i 04:00, każda po 1 h 20. "
                          "Kalkulator przyda się dopiero w domu.")
        return wynik

    # Sztywna pobudka ma sens tylko, gdy naprawde kladziesz sie teraz. Gdy do niej
    # zostalo wiecej niz 11 h, wpisana godzina nie jest pora snu (np. popoludnie)
    # i podawanie "14 h snu" byloby bzdura - wtedy wracamy do liczenia cyklami.
    if sztywna:
        pm = _na_minuty(pobudka_plan)
        if pm < polozenie % doba:
            pm += doba
        snu = pm - polozenie % doba
        if snu > 11 * 60:
            sztywna = False
            wynik["sztywna"] = False
            wynik["za_daleko"] = "%d h %02d min" % (snu // 60, snu % 60)

    if sztywna:
        pelnych = max(0, (snu - zasypianie) // cfg["cykl_min"])
        wynik["zalecenie"] = pobudka_plan
        wynik["snu_zalecane"] = "%d h %02d min" % (snu // 60, snu % 60)
        wynik["cykli_zalecane"] = int(pelnych)
        if pelnych >= 5:
            wynik["ocena"] = "Spokojnie zdążysz się wyspać."
        elif pelnych == 4:
            wynik["ocena"] = "Cztery pełne cykle — akceptowalnie jak na dzień przed zmianą."
        elif pelnych == 3:
            wynik["ocena"] = "Trzy cykle. Da się przeżyć, ale na służbie będzie ciężko — kładź się teraz, bez zwłoki."
        else:
            wynik["ocena"] = ("Mniej niż trzy cykle. Dziś już nie nadrobisz — prześpij, ile się da, "
                              "i licz na drzemki na służbie.")
    else:
        cel = [o for o in opcje if o["cykli"] in cfg["cykle_dobre"]]
        wybor = cel[-1] if cel else opcje[-1]
        wynik["zalecenie"] = wybor["godzina"]
        wynik["snu_zalecane"] = wybor["snu"]
        wynik["cykli_zalecane"] = wybor["cykli"]
        wynik["ocena"] = "Bez sztywnej pobudki — bierz sześć cykli, jeśli możesz, pięć jeśli nie."

    # Sam cykl snu to za mało. Późna pobudka potrafi rozwalić plan dnia albo noc
    # przed zmianą, i to jest ważniejsze niż trafienie w równą wielokrotność.
    uwagi = []
    if wynik.get("za_daleko"):
        uwagi.append("Do najbliższej sztywnej pobudki (%s) zostało %s, czyli więcej niż noc. "
                     "Zakładam, że nie kładziesz się właśnie teraz — poniżej masz zwykłe cykle."
                     % (pobudka_plan, wynik["za_daleko"]))
    # Porownanie z planowa pobudka ma sens tylko dla realnej porannej pobudki.
    # Przy roznicy ponad 8 h porownujemy pory z roznych czesci doby i wychodza bzdury.
    if wynik["zalecenie"] != "-" and not wynik.get("za_daleko"):
        dzien_b = dzien_pobudki(zasniecie + wynik["cykli_zalecane"] * cfg["cykl_min"])
        typ_b = typ_dnia(dzien_b)
        plan_pobudka = DNI["typy"][str(typ_b)]["pobudka"]
        spoznienie = _na_minuty(wynik["zalecenie"]) - _na_minuty(plan_pobudka)
        if 60 < spoznienie <= 8 * 60:
            trening = next((e["czas"] for e in DNI["plan"][str(typ_b)] if "TRENING" in e["tytul"]), None)
            u = "Plan tego dnia zakłada pobudkę %s" % plan_pobudka
            if trening:
                u += " i trening o %s" % trening
            u += ", więc budząc się o %s przesuwasz wszystko o %d h %02d min." % (
                wynik["zalecenie"], spoznienie // 60, spoznienie % 60)
            uwagi.append(u)
            if typ_dnia(dzien_b + datetime.timedelta(days=1)) == 0:
                uwagi.append("Nazajutrz ZMIANA z pobudką %s. Po tak późnym wstaniu nie zaśniesz o 22:00 — "
                             "licz się z krótką nocą przed służbą." % DNI["typy"]["0"]["pobudka"])
    wynik["uwagi"] = uwagi
    return wynik


# ------------------------------------------------------------------ agenda

def _godzina_kuchni(d):
    e = next((x for x in DNI["plan"][str(typ_dnia(d))] if x.get("akcja") == "kuchnia"), None)
    return e["czas"] if e else None


def blok_dla(d, slot):
    """Kiedy przygotowujesz posilek: (dzien bloku, godzina) albo None, gdy robisz go na miejscu."""
    bd = d
    g = _godzina_kuchni(bd)
    return (bd, g) if g else None


def posilki_bloku(d):
    """Co robisz w bloku kuchni danego dnia: dzis w dniu po zmianie posilki do wieczora,
    w dzien wolny posilki na dzis i wszystkie pojemniki na jutrzejsza zmiane."""
    t = typ_dnia(d)
    dni_ = []
    dni_ = [(d, ("sniadanie", "drugi", "obiad", "kolacja"))]
    out = []
    for dd, sloty in dni_:
        _, dz = plan_dnia(dd)
        if not dz:
            continue
        szablon = {e["slot"]: e for e in DNI["plan"][str(typ_dnia(dd))] if e.get("slot")}
        for sl in sloty:
            pid = dz[sl]
            por = dz.get("porcje", {}).get(sl, 1.0)
            if por == 0 or pid not in QUICK_BY_ID:
                continue
            kiedy = "dziś" if dd == d else "jutro"
            out.append({"data": dd, "slot": sl, "pid": pid, "porcja": por,
                        "na_teraz": dd == d and not wymaga_boxa(dd, sl),
                        "etykieta": "%s %s — %s" % (kiedy, szablon[sl]["czas"], szablon[sl]["tytul"].lower()),
                        "dodatek_w": dz.get("dodatek_w", []) if sl == "sniadanie" else [],
                        "dobitka": dz.get("dobitka", 0) if sl == "drugi" else 0})
    return out


def _pauza_garnka(kroki):
    for i, k in enumerate(kroki):
        m = re.search(r"(gotuj|duś|piecz)[^.]*?(\d+) minut", k, re.I)
        if m and int(m.group(2)) >= 15:
            return i
    return len(kroki) - 1


def plan_kuchni(d):
    """Jedna godzina w kuchni: wszystkie posilki naraz, w kolejnosci, ktora oszczedza czas —
    najpierw to, co dlugo sie gotuje, potem woda na makaron i jajka, a w czasie gotowania
    reszta. Te same dania robisz raz na kilka posilkow, czyste produkty przed brudzacymi."""
    wpisy = posilki_bloku(d)
    b = None
    if typ_dnia(d) == DZIEN_GOTOWANIA:
        _, dz = plan_dnia(d)
        if dz and dz["obiad"] in BAZA_BY_ID:
            b = BAZA_BY_ID[dz["obiad"]]
    if not wpisy and not b:
        return None
    grupy = {}
    for w in wpisy:
        grupy.setdefault(w["pid"], []).append(w)
    ranga = {"pieczywo": 0, "warzywa": 0, "spizarnia": 1, "nabial": 2, "mieso": 3}
    def brud(pid):
        return max([ranga.get(PROD[k]["kat"], 1) for k, _ in QUICK_BY_ID[pid]["produkty"] if k != "przyprawy"] or [0])
    kolejnosc = sorted(grupy, key=lambda pid: (all(w["na_teraz"] for w in grupy[pid]), brud(pid), QUICK_BY_ID[pid]["czas_min"]))

    razem, woda, bloki, piec = {}, [], [], False
    jajka = []
    for pid in kolejnosc:
        ws = grupy[pid]
        prod = {}
        for w in ws:
            for k, q in produkty_posilku(pid, w["porcja"]):
                prod[k] = prod.get(k, 0) + q
        for w in ws:
            for k, q in w["dodatek_w"] + ([[DOBITKA_PRODUKT, w["dobitka"]]] if w["dobitka"] else []):
                razem[k] = razem.get(k, 0) + q
        for k, q in prod.items():
            razem[k] = razem.get(k, 0) + q
        wlasne = []
        for k in wypelnij_kroki(QUICK_BY_ID[pid]["kroki"], list(prod.items())):
            if re.search(r"piekarnik", k, re.I) and re.search(r"włącz|nagrzej", k, re.I):
                piec = True
                wlasne.append(re.sub(r"^Włącz piekarnik[^.]*\.\s*", "", k) or "Piekarnik już się grzeje.")
            elif k.startswith("Jajka na twardo"):
                jajka.append((nazwa_posilku(pid), prod.get("jaja", 0)))
                wlasne.append("Weź %s ugotowanych jajek z garnka z zimną wodą." % fmt_ilosc("jaja", prod.get("jaja", 0)).split(" (")[0])
            elif re.search(r"zagotuj", k, re.I):
                woda.append("%s: %s" % (nazwa_posilku(pid), k))
            else:
                wlasne.append(k)
        wlasne = [x for x in wlasne if x]
        naglowek = "▸ " + nazwa_posilku(pid)
        if len(ws) > 1:
            suma = sum(w["porcja"] for w in ws)
            naglowek += " — od razu na %d posiłki (ilości są już zsumowane)" % len(ws)
            wlasne.append("Gotowe danie zważ i podziel: " + "; ".join(
                "%d%% do pojemnika „%s”" % (round(w["porcja"] / suma * 100), w["etykieta"]) for w in ws) + ".")
        elif ws[0]["na_teraz"]:
            wlasne.append("To zjadasz od razu, na koniec bloku.")
        else:
            wlasne.append("Przełóż do pojemnika „%s”." % ws[0]["etykieta"])
        bloki.append([naglowek] + wlasne)

    kroki = []
    if b:
        for k, q in b["produkty"]:
            if k != "przyprawy":
                razem[k] = razem.get(k, 0) + q
    kroki.append("Wyjmij wszystko na blat, zanim zaczniesz: " + ", ".join(
        "%s %s" % (PROD[k]["nazwa"].split(" (")[0].lower(), fmt_ilosc(k, q)) for k, q in sorted(razem.items())) + ".")
    etykiety = [w["etykieta"] for w in wpisy if not w["na_teraz"]]
    if etykiety:
        n_ = len(set(etykiety))
        kroki.append("Przygotuj %d %s i opisz je karteczką: %s." % (
            n_, "pojemnik" if n_ == 1 else ("pojemniki" if 2 <= n_ <= 4 else "pojemników"), "; ".join(dict.fromkeys(etykiety))))
    bk = []
    if b:
        bk = wypelnij_kroki(b["kroki"], b["produkty"])
        if any(re.search(r"piekarnik", x, re.I) for x in bk):
            piec = False
    if piec:
        kroki.append("Włącz piekarnik na 200°C, grzanie góra-dół — nagrzewa się ok. 10 minut, w tym czasie robisz resztę.")
    ip = _pauza_garnka(bk) if b else -1
    if b:
        kroki.append("▸ Garnek: %s — zaczynasz od niego, bo najdłużej się gotuje." % b["nazwa"])
        kroki += bk[:ip + 1]
    if woda or jajka:
        kroki.append("▸ Woda — postaw ją od razu, zanim zaczniesz resztę:")
        if jajka:
            n = sum(x[1] for x in jajka)
            kroki.append("Jajka na twardo dla %s — razem %s: w małym garnku zagotuj wodę, łyżką włóż jajka, gotuj 9 minut na średnim ogniu, "
                         "odlej wrzątek i zalej zimną wodą. Obierzesz je przy daniach." % (
                             ", ".join("%s (%s)" % (a, fmt_ilosc("jaja", q).split(" (")[0]) for a, q in jajka),
                             fmt_ilosc("jaja", n).split(" (")[0]))
        kroki += woda
    if b and bloki:
        kroki.append("▸ Kiedy garnek się gotuje, robisz resztę — od najczystszych produktów do tych, po których myjesz nóż i deskę:")
    for bl in bloki:
        kroki += bl
    if b:
        kroki.append("▸ Wróć do garnka: " + b["nazwa"])
        kroki += bk[ip + 1:]
    for w in wpisy:
        dod = w["dodatek_w"] + ([[DOBITKA_PRODUKT, w["dobitka"]]] if w["dobitka"] else [])
        if dod:
            kroki.append("Do „%s” dołóż: %s." % (w["etykieta"], ", ".join(
                "%s %s" % (PROD[k]["nazwa"].split(" (")[0].lower(), fmt_ilosc(k, q)) for k, q in dod)))
    kroki.append("▸ Na koniec: ciepłe pojemniki wystudź 20–30 minut bez pokrywki, potem wszystkie do lodówki na jedną półkę. "
                 "Naczynia do zlewu, przetrzyj blat — 5 minut teraz oszczędza 20 jutro.")
    czas = (b["czas_pracy"] if b else 0) + sum(QUICK_BY_ID[p]["czas_min"] + 3 * (len(grupy[p]) - 1) for p in grupy)
    posilki = [nazwa_posilku(p) + (" ×%d" % len(grupy[p]) if len(grupy[p]) > 1 else "") for p in grupy]
    if b:
        posilki.insert(0, "garnek: " + b["nazwa"])
    return {"kroki": kroki, "czas": czas, "posilki": posilki}


def _dodaj_kosciol(d, zdarzenia):
    """Msza w kazda niedziele. Wolne: 12:00. Po zmianie: 18:00 — gotowanie idzie
    godzine wczesniej, a obiad i kolacja po powrocie. Gdy niedziela wypada na
    sluzbie, msza w sobote wieczorem (liczy sie jako niedzielna)."""
    k = CFG.get("kosciol")
    if not k:
        return zdarzenia
    t = typ_dnia(d)
    godz, opis = None, ""
    if d.weekday() == 6:
        godz = k["niedziela_wolne"]
    elif False:
        godz = k["niedziela_po_zmianie"]
        for e in zdarzenia:
            if e.get("akcja") == "gotowanie":
                e["czas"] = "15:30"
                e["opis"] = (e.get("opis") or "") + " Dziś godzinę wcześniej — o 18:00 msza."
            elif e.get("slot") == "obiad":
                e["czas"] = "19:15"
                e["opis"] = "Po mszy, prosto z garnka. Reszta ostudzona idzie do lodówki."
            elif e.get("slot") == "kolacja":
                e["czas"] = "21:00"
    elif k.get("sobota_wigilijna") and d.weekday() == 5 and typ_dnia(d + datetime.timedelta(days=1)) == 0:
        godz = k["sobota_wigilijna"]
        opis = ("Jutro niedziela na służbie, więc idziesz dziś — msza w sobotę wieczorem "
                "liczy się jako niedzielna. ")
        # droga do kosciola i z powrotem zastepuje wieczorny spacer
        zdarzenia = [e for e in zdarzenia if e["tytul"] != "Spacer"]
    if not godz:
        return zdarzenia
    ile = int(k.get("wyjscie_min", 30))
    hh, mm = (int(x) for x in godz.split(":"))
    wyjscie = (datetime.datetime(2000, 1, 1, hh, mm) - datetime.timedelta(minutes=ile)).strftime("%H:%M")
    zdarzenia.append({"czas": wyjscie, "tytul": "Msza święta o %s" % godz, "ikona": "⛪", "ping": True,
                      "opis": opis + "Za %d minut msza — czas się zbierać. Telefon wycisz już teraz." % ile})
    return zdarzenia


def agenda(d=None):
    """Plan dnia A-Z. Doklejamy nocne punkty ze zmiany, która trwa jeszcze nad ranem."""
    d = d or dzis()
    t = typ_dnia(d)
    zdarzenia = [dict(e) for e in DNI["plan"][str(t)] if not e.get("nastepny_dzien")]
    if t == 1:
        zdarzenia += [dict(e) for e in DNI["plan"]["0"] if e.get("nastepny_dzien")]
    if _start_planu() and tydzien_planu(d) == 0:
        for e in zdarzenia:
            if str(e.get("akcja") or "").startswith("trening"):
                e.update({"tytul": "Przed startem — bez treningu", "ping": False, "akcja": None, "ikona": "🩹",
                          "opis": "Plan treningowy rusza %s. Dziś tylko regeneracja." % PLAN_ROKU.get("start")})
    elif minimum(d):
        for e in zdarzenia:
            if str(e.get("akcja") or "").startswith("trening"):
                e.update({"tytul": "Minimum dnia — 10 minut", "ikona": "🔥",
                          "opis": "Nigdy zero. Trzy ćwiczenia po dwie serie i masz dzień zaliczony."})
    if lzejszy(d):
        for e in zdarzenia:
            if str(e.get("akcja") or "").startswith("trening"):
                e.update({"tytul": "Bez treningu — dzień lżejszy", "ping": False, "akcja": None,
                          "ikona": "🛌", "opis": "Dziś odpoczywasz. Jeśli masz siłę, zrób spokojny spacer."})
    if t == DZIEN_GOTOWANIA:
        # obiad podmieniony na cos bez garnka (np. tosty) — nie ma czego gotowac
        pod = podmiany(d).get("obiad")
        if pod in QUICK_BY_ID and QUICK_BY_ID[pod].get("bez_gotowania"):
            zdarzenia = [e for e in zdarzenia if e.get("akcja") != "gotowanie"]
    zdarzenia = _dodaj_kosciol(d, zdarzenia)
    _, dzien = plan_dnia(d)
    for e in zdarzenia:
        if e.get("akcja") == "kuchnia":
            kp = plan_kuchni(d)
            if kp:
                e.update({"kroki": kp["kroki"], "jak": "kuchnia", "czas_min": kp["czas"],
                          "opis": "Przygotujesz: %s. Potem do jutra tylko sięgasz do lodówki." % ", ".join(kp["posilki"])})
            else:
                e.update({"ping": False, "tytul": "Dziś bez kuchni", "opis": "Nic nie trzeba gotować."})
        if e.get("akcja") == "budzik":
            e["budzik"] = budzik_dla(e["czas"], d)
        if e.get("slot") and dzien:
            pid = dzien[e["slot"]]
            porcja = dzien.get("porcje", {}).get(e["slot"], 1.0)
            e["posilek"] = nazwa_posilku(pid)
            e["posilek_id"] = pid
            e["porcja"] = porcja
            e["makra"] = makra_posilku(pid, porcja)
            e["skladniki"] = rozpiska(pid, porcja)
            if porcja == 0:
                zamiast = next((x["nazwa"] for x in dzien.get("poza_planem", [])
                                if x.get("zamiast") == e["slot"]), "coś spoza planu")
                e["posilek"] = "%s — pominięte, zamiast tego: %s" % (e["posilek"], zamiast)
                e["pominiety"] = True
            # Kazdy posilek dostaje instrukcje, nie tylko garnek. Obiad z garnka
            # ma dwa rozne warianty: w dniu gotowania caly przepis, w pozostale dni
            # tylko odgrzanie — bo wtedy stoi juz gotowy w lodowce.
            if pid in QUICK_BY_ID:
                q = QUICK_BY_ID[pid]
                e["jak"], e["czas_min"] = "przepis", q["czas_min"]
                e["kroki"] = wypelnij_kroki(q["kroki"], produkty_posilku(pid, porcja)) + [
                    "Wszystkie ilości w krokach są już przeliczone na Twoją porcję na dziś — nic nie musisz dzielić."]
                bl = blok_dla(d, e["slot"])
                if bl and wymaga_boxa(d, e["slot"]):
                    kiedy = "dziś" if bl[0] == d else "wczoraj"
                    e["kroki"].insert(0, "📦 To zrobiłeś w bloku kuchni (%s o %s) — teraz tylko wyjmij pojemnik z lodówki. "
                                         "Przepis niżej, gdybyś robił na świeżo." % (kiedy, bl[1]))
            elif pid not in BAZA_BY_ID:
                # danie wyrzucone z bazy, a wisi jeszcze w archiwalnym planie
                e["jak"], e["czas_min"], e["kroki"] = "brak", 0, [
                    "To danie zostało usunięte z bazy — plan na ten dzień jest już nieaktualny."]
            else:
                b = BAZA_BY_ID[pid]
                if typ_dnia(d) == DZIEN_GOTOWANIA:
                    e["jak"], e["czas_min"] = "gotowanie", b["czas_min"]
                    e["kroki"] = (["To przepis na cały garnek — %d porcje, obiady na 3 dni. Ilości w krokach są na cały garnek." % b["porcje"]]
                                  + wypelnij_kroki(b["kroki"], b["produkty"]))
                else:
                    e["jak"], e["czas_min"] = "odgrzewanie", 4
                    e["kroki"] = ["Wyjmij jeden pojemnik z lodówki — to cała porcja na dziś, odważona w dniu gotowania.",
                                  "Odgrzej: %s." % b["odgrzewanie"],
                                  "Przechowywanie: %s." % b["przechowywanie"]]
            if e["slot"] == "sniadanie" and dzien.get("dodatek_w") and porcja != 0:
                # Dodatek weglowy idzie do pierwszego posilku — po treningu albo na start
                # zmiany. Wiersze oznaczone, zeby w panelu bylo widac, co doszlo do przepisu.
                for k, v in makra_produktow([tuple(x) for x in dzien["dodatek_w"]]).items():
                    e["makra"][k] += v
                opis = []
                for k, q in dzien["dodatek_w"]:
                    s_ = makra_skladnika(k, q)
                    wiersz = next((x for x in e["skladniki"] if x["nazwa"] == PROD[k]["nazwa"]), None)
                    if wiersz:
                        razem = wiersz["g"] / float(PROD[k]["g"]) + q
                        wiersz["ile"] = "%s, w tym +%s" % (fmt_ilosc(k, razem), fmt_ilosc(k, q).split(" (")[0])
                        wiersz["g"] += round(s_["g"])
                        for m_ in ("kcal", "bialko", "tluszcz", "wegle"):
                            wiersz[m_] = round(wiersz[m_] + s_[m_], 1 if m_ != "kcal" else None)
                        wiersz["dodatek"] = True
                    else:
                        e["skladniki"].append({"nazwa": PROD[k]["nazwa"], "ile": "+ " + fmt_ilosc(k, q),
                                               "g": round(s_["g"]), "kcal": round(s_["kcal"]),
                                               "bialko": round(s_["bialko"], 1), "tluszcz": round(s_["tluszcz"], 1),
                                               "wegle": round(s_["wegle"], 1), "dodatek": True})
                    opis.append("%s %s" % (PROD[k]["nazwa"].split(" (")[0].lower(), fmt_ilosc(k, q).split(" (")[0]))
                e["kroki"] = list(e.get("kroki", [])) + [
                    "Do tego dodatek węglowy: %s. Zjedz obok — to paliwo na trening i regenerację, "
                    "bez niego dzień nie dobija węglowodanów." % ", ".join(opis)]
            if e["slot"] == "drugi" and dzien.get("dobitka"):
                n = dzien["dobitka"]
                s = makra_skladnika(DOBITKA_PRODUKT, n)
                e["dobitka"] = {"nazwa": PROD[DOBITKA_PRODUKT]["nazwa"], "ile": fmt_ilosc(DOBITKA_PRODUKT, n),
                                "g": round(s["g"]), "n": n,
                                "kcal": round(s["kcal"]), "bialko": round(s["bialko"], 1),
                                "tluszcz": round(s["tluszcz"], 1), "wegle": round(s["wegle"], 1)}
                for k in e["makra"]:
                    e["makra"][k] += int(round(s[k]))
                # Jesli posilek juz ma ten produkt (skyr z bananem), dobitka wchodzi do tego
                # samego wiersza. Nikt nie odmierza skyru dwa razy do jednej miski.
                wiersz = next((x for x in e["skladniki"] if x["nazwa"] == e["dobitka"]["nazwa"]), None)
                if wiersz:
                    razem = wiersz["g"] / PROD[DOBITKA_PRODUKT]["g"] + n
                    wiersz["g"] += round(s["g"])
                    wiersz["ile"] = "%s, w tym %s dobitki" % (fmt_ilosc(DOBITKA_PRODUKT, razem),
                                                            fmt_ilosc(DOBITKA_PRODUKT, n).split(" (")[0])
                    for k in ("kcal", "bialko", "tluszcz", "wegle"):
                        wiersz[k] = round(wiersz[k] + e["dobitka"][k], 1 if k != "kcal" else None)
                    del e["dobitka"]
    zdarzenia.sort(key=lambda e: e["czas"])
    return zdarzenia


# --------------------------------------------------------------- pingi ntfy

def wyslij_ping(tytul, tresc, tagi=None, priorytet=3, kiedy=None, klucz=None, akcje=None, klik=None):
    topic = os.environ.get(CFG["ntfy"]["topic_env"], "").strip()
    if not topic:
        print("[ntfy] brak NTFY_TOPIC — pomijam wysyłkę")
        return False
    payload = {
        "topic": topic,
        "title": tytul,
        "message": tresc,
        "priority": priorytet,
        "tags": tagi or [],
    }
    if klik or CFG.get("panel_url"):
        payload["click"] = klik or CFG["panel_url"]
    if akcje:
        payload["actions"] = akcje
    if kiedy is not None:
        # ntfy przyjmuje wiadomosc teraz i dostarcza ja o podanej sekundzie
        payload["delay"] = str(int(kiedy))
    if klucz:
        # Staly identyfikator pingu: gdyby ten sam punkt planu mimo wszystko poszedl
        # dwa razy, druga wiadomosc ZASTAPI pierwsza na telefonie zamiast dojsc obok.
        import hashlib
        payload["sequence_id"] = "p" + hashlib.md5(klucz.encode("utf-8")).hexdigest()[:24]
    req = urllib.request.Request(
        CFG["ntfy"]["server"],
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return r.status < 300
    except urllib.error.URLError as e:
        print("[ntfy] błąd wysyłki:", e)
        return False


def _akcje_pinga(e):
    """Przycisk pod powiadomieniem. Waga otwiera panel od razu na polu wagi —
    im mniej stukania, tym wieksza szansa, ze wynik w ogole trafi do systemu."""
    if e.get("akcja") == "waga" and CFG.get("panel_url"):
        url = CFG["panel_url"] + "#waga"
        return {"akcje": [{"action": "view", "label": "⚖️ Wpisz wagę", "url": url, "clear": True}], "klik": url}
    return {}


def slowo_dnia(d=None):
    """Codziennie inny tekst: pula = ogolne + typ dnia + faza, stala kolejnosc,
    rotacja po dacie — ten sam tekst wraca dopiero po przejsciu calej puli."""
    import hashlib
    d = d or dzis()
    klucz = lambda t: hashlib.md5(t.encode("utf-8")).hexdigest()
    # Co trzeci dzien tekst pod typ dnia i faze, w pozostale — z puli ogolnej.
    # Pule sa rozdzielone celowo: wspolna pula zmieniala sklad z typem dnia, wiec
    # rotacja przeskakiwala i ten sam tekst wypadal dwa dni z rzedu.
    n = d.toordinal()
    kontekst = sorted(SLOWA["typ"].get(str(typ_dnia(d)), []) + SLOWA["faza"].get(faza_dnia(d)["id"], []), key=klucz)
    if kontekst and n % 3 == 0:
        return kontekst[(n // 3) % len(kontekst)]
    ogolne = sorted(SLOWA["ogolne"], key=klucz)
    return ogolne[(n - n // 3 - 1) % len(ogolne)]


def tluszcz_z_obwodow(talia, szyja, wzrost):
    """Szacunek tkanki tluszczowej metoda obwodow (wzor US Navy dla mezczyzn).
    Blad rzedu 3-4 punktow procentowych, ale TREND z tej samej tasmy jest wiarygodny."""
    import math
    if not talia or not szyja or talia <= szyja:
        return None
    return round(495 / (1.0324 - 0.19077 * math.log10(talia - szyja) + 0.15456 * math.log10(wzrost)) - 450, 1)


def pomiary_nalezne(d=None):
    d = d or dzis()
    pom = dziennik.pomiary()
    return not pom or (d - parse_date(pom[-1]["data"])).days >= 13


def analiza_postepu():
    """Wszystkie wskazniki sylwetki w jednym miejscu — do panelu i podsumowan."""
    wzrost = CFG["user"]["wzrost_cm"]
    wiersze = []
    for p in dziennik.pomiary():
        w = dict(p)
        w["tluszcz"] = tluszcz_z_obwodow(p.get("talia"), p.get("szyja"), wzrost)
        w["talia_do_wzrostu"] = round(p["talia"] / wzrost, 3) if p.get("talia") else None
        w["barki_do_talii"] = round(p["barki"] / p["talia"], 3) if p.get("barki") and p.get("talia") else None
        wiersze.append(w)
    sila = {}
    for z in dziennik.zdarzenia():
        if z.get("typ") != "seria" or not z.get("powt"):
            continue
        ciezar = float(z.get("ciezar") or 0)
        # cwiczenia z masa ciala (pompki, podciaganie) — liczymy powtorzenia, nie kilogramy
        wynik = round(ciezar * (1 + max(z["powt"]) / 30.0), 1) if ciezar > 0 else max(z["powt"])
        miara = "kg (szac. max)" if ciezar > 0 else "powt."
        x = sila.setdefault(z["cwiczenie"], {"pierwszy": wynik, "najlepszy": wynik, "ostatni": wynik,
                                             "sesji": 0, "miara": miara, "od": z["data"]})
        x["ostatni"] = wynik
        x["najlepszy"] = max(x["najlepszy"], wynik)
        x["sesji"] += 1
    wagi = sorted(load(HIST_PATH, {}).get("waga", []), key=lambda w: w["data"])
    ost7 = [w["kg"] for w in wagi if (dzis() - parse_date(w["data"])).days < 7]
    return {"pomiary": wiersze, "sila": sila, "cele": CFG.get("pomiary_cele", {}),
            "srednia_7d": round(sum(ost7) / len(ost7), 1) if ost7 else None,
            "pomiary_nalezne": pomiary_nalezne(), "wzrost": wzrost}


def dzien_zaliczony(d):
    """Dzien zaliczony = odhaczone co najmniej 60% punktow z pingiem. Nie 100% —
    ma sie dac zaliczyc zwykly, nieidealny dzien."""
    punkty = [e for e in DNI["plan"][str(typ_dnia(d))] if e.get("ping") and not e.get("nastepny_dzien")]
    if not punkty:
        return False
    odh = dziennik.odhaczenia(d)
    zrobione = sum(1 for e in punkty if odh.get(e["czas"] + "|" + e["tytul"]))
    return zrobione >= max(1, round(0.6 * len(punkty)))


def seria_dni(d=None):
    """Ile dni z rzedu zaliczonych. Dzisiejszy dzien liczy sie, jak juz jest zaliczony,
    a jeszcze niezaliczony nie przerywa serii — dzien trwa."""
    d = d or dzis()
    st = _start_planu() or (d - datetime.timedelta(days=400))
    dd = d if dzien_zaliczony(d) else d - datetime.timedelta(days=1)
    n = 0
    while dd >= st and dzien_zaliczony(dd):
        n += 1
        dd -= datetime.timedelta(days=1)
    return n


ODZNAKI_PATH = os.path.join(STATE, "odznaki.json")


def _definicje_odznak():
    a = analiza_postepu()
    zd = dziennik.zdarzenia()
    dni_treningu = len({z["data"] for z in zd if z.get("typ") == "seria"})
    wagi = load(HIST_PATH, {}).get("waga", [])
    pom = [p for p in a["pomiary"] if p.get("talia")]
    talia_spadek = (pom[0]["talia"] - min(p["talia"] for p in pom)) if pom else 0
    waga_spadek = (wagi[0]["kg"] - min(w["kg"] for w in wagi)) if wagi else 0

    def max_ciezar(fragment):
        return max([c["ciezar"] for n, c in dziennik.ciezary().items() if fragment in n.lower()] or [0])

    def max_powt(fragment):
        return max([max(z["powt"]) for z in zd if z.get("typ") == "seria" and z.get("powt")
                    and fragment in z["cwiczenie"].lower()] or [0])

    seria = seria_dni()
    dzien = dzien_planu()
    return [
        ("pierwszy_trening", "Pierwszy trening", "Zapisany pierwszy trening. Najtrudniejszy za tobą.", dni_treningu >= 1),
        ("treningi_10", "10 treningów", "Dziesięć zapisanych sesji.", dni_treningu >= 10),
        ("treningi_25", "25 treningów", "To już nawyk, nie zryw.", dni_treningu >= 25),
        ("treningi_50", "50 treningów", "Pół setki. Mało kto dochodzi do tego miejsca.", dni_treningu >= 50),
        ("treningi_100", "100 treningów", "Setka. Sylwetka to widzi.", dni_treningu >= 100),
        ("wazenie_1", "Pierwsze ważenie", "System wie, od czego zaczynasz.", len(wagi) >= 1),
        ("wazenie_10", "10 ważeń", "Z dziesięciu ważeń trend jest już wiarygodny.", len(wagi) >= 10),
        ("pomiary_1", "Pierwsze pomiary", "Talia, barki, szyja — punkt zero zapisany.", len(pom) >= 1),
        ("talia_2", "Talia −2 cm", "Pierwsze centymetry w dół.", talia_spadek >= 2),
        ("talia_5", "Talia −5 cm", "To już widać w spodniach.", talia_spadek >= 5),
        ("talia_8", "Talia −8 cm", "Zmiana, którą widzą inni.", talia_spadek >= 8),
        ("waga_3", "−3 kg", "Trzy kilogramy mniej od startu.", waga_spadek >= 3),
        ("waga_6", "−6 kg", "Sześć kilogramów mniej od startu.", waga_spadek >= 6),
        ("wioslo_40", "Wiosłowanie 40 kg", "Plecy zaczynają robić szerokość.", max_ciezar("wiosłowanie sztangą") >= 40),
        ("wioslo_50", "Wiosłowanie 50 kg", "Poziom, którego nie ma większość ludzi na siłowni.", max_ciezar("wiosłowanie sztangą") >= 50),
                ("pompki_20", "20 pompek", "Dwadzieścia w jednej serii.", max_powt("pompki") >= 20),
        ("seria_7", "Tydzień bez przerwy", "Siedem dni zaliczonych z rzędu.", seria >= 7),
        ("seria_14", "Dwa tygodnie", "Czternaście dni z rzędu.", seria >= 14),
        ("seria_30", "Miesiąc bez przerwy", "Trzydzieści dni z rzędu. To już twój styl życia.", seria >= 30),
        ("dzien_30", "Miesiąc w planie", "30 dni od startu.", dzien >= 30),
        ("dzien_100", "100 dni", "Sto dni od startu.", dzien >= 100),
        ("dzien_polowa", "Połowa drogi", "Połowa drogi do wakacji.", dzien >= 141),
    ]


def odznaki(zapisz=False):
    """Lista odznak ze stanem. Zdobyta raz zostaje na zawsze — nawet gdy seria sie przerwie."""
    zdobyte = load(ODZNAKI_PATH, {})
    nowe = []
    lista = []
    for oid, nazwa, opis, warunek in _definicje_odznak():
        if warunek and oid not in zdobyte:
            zdobyte[oid] = dzis().isoformat()
            nowe.append({"id": oid, "nazwa": nazwa, "opis": opis})
        lista.append({"id": oid, "nazwa": nazwa, "opis": opis, "zdobyta": zdobyte.get(oid)})
    if nowe and zapisz:
        save(ODZNAKI_PATH, zdobyte)
    return lista, nowe


def tresc_pinga(e, d):
    czesci = []
    if e["tytul"].startswith("Pobudka"):
        czesci.append("💬 " + slowo_dnia(d))
    if e.get("posilek"):
        m = e["makra"]
        czesci.append("%s  (%d kcal, B %d, T %d, W %d)"
                      % (e["posilek"], m["kcal"], m["bialko"], m["tluszcz"], m["wegle"]))
        # gramatury od razu w powiadomieniu — zeby nie trzeba bylo otwierac panelu przy wadze
        sklad = ["%s %s" % (x["nazwa"].split(" (")[0].split(" / ")[0], x["ile"]) for x in e.get("skladniki", [])]
        if e.get("dobitka"):
            sklad.append("+ %s %s" % (e["dobitka"]["nazwa"], e["dobitka"]["ile"]))
        if sklad:
            czesci.append("\n".join("• " + x for x in sklad))
    if e.get("opis"):
        czesci.append(e["opis"])
    if e.get("akcja") == "gotowanie":
        b = BAZA_BY_ID[generuj_plan(d)["baza"]]
        czesci.insert(0, "Dziś gotujesz: %s — %d min, %s." % (b["nazwa"], b["czas_min"], b["naczynia"]))
    if e.get("akcja") == "kuchnia":
        kp = plan_kuchni(d)
        if kp:
            czesci.insert(0, "Godzina w kuchni (ok. %d min): %s. Plan krok po kroku w panelu."
                          % (kp["czas"], ", ".join(kp["posilki"])))
    if e.get("akcja") == "podsumowanie":
        czesci.insert(0, tekst_podsumowania(podsumowanie_cyklu(d)))
    if e.get("akcja") == "waga" and PLAN_ROKU.get("final"):
        final = parse_date(PLAN_ROKU["final"])
        if d == _start_planu():
            czesci.insert(0, "📸 Dziś zdjęcie startowe: przód, bok i tył, w samych spodenkach, w tym samym "
                             "miejscu i świetle. Schowaj je w osobnym albumie — porównasz je %s."
                             % final.strftime("%d.%m.%Y"))
        elif d == final:
            czesci.insert(0, "📸 Dzień porównania! Zrób zdjęcia dokładnie tak jak na starcie i połóż je "
                             "obok tych z %s. To jest Twój zaliczony rok." % _start_planu().strftime("%d.%m.%Y"))
    if e.get("akcja") == "waga" and pomiary_nalezne(d):
        czesci.append("📏 Dziś też pomiary taśmą: talia na wysokości pępka, szyja, barki w najszerszym "
                      "miejscu, klatka, ramię, udo. Wpisz je w panelu w zakładce Trening.")
    if e.get("akcja") == "waga":
        wagi = load(HIST_PATH, {}).get("waga", [])
        if not wagi:
            czesci.insert(0, "Jeszcze ani jednego wazenia w systemie. Bez 3 pomiarow korekta "
                             "kalorii w ogole nie ruszy — dzis jest dobry dzien na pierwszy.")
        else:
            dni = (d - parse_date(wagi[-1]["data"])).days
            if dni >= 3:
                czesci.insert(0, "Ostatnie wazenie %d dni temu. Bez regularnych pomiarow system "
                                 "nie wie, czy deficyt dziala — zwaz sie dzis." % dni)
    if e.get("akcja") == "suple_wieczor":
        czesci.insert(0, "Teraz: " + ", ".join("%s (%s)" % (x["nazwa"], x["ile"]) for x in SUPLE.get("wieczor", [])))
    if e.get("akcja") == "suple":
        czesci.insert(0, "Teraz: " + ", ".join("%s (%s)" % (x["nazwa"], x["ile"])
                                               for x in SUPLE.get("rano", SUPLE["lista"])))
    if e.get("akcja") == "zakupy":
        # ping planowany jest z wyprzedzeniem (jeszcze w dniu zmiany), wiec lista
        # musi byc dla cyklu z dnia zakupow, a nie dla biezacego
        z = lista_zakupow(plan_cyklu(d) or generuj_plan())
        sklepy = {}
        for x in z["kup"]:
            sk = x.get("sklep", CFG.get("sklep", "Dino"))
            n_, c_ = sklepy.get(sk, (0, 0.0))
            sklepy[sk] = (n_ + 1, c_ + x["cena"])
        opis_sklepow = " · ".join("%s: %d poz., ok. %.0f zł" % (k, v[0], v[1]) for k, v in sklepy.items())
        czesci.insert(0, "%s. %d rzeczy już masz w lodówce." % (opis_sklepow, len(z["mam"])))
        if any(k != CFG.get("sklep", "Dino") for k in sklepy):
            czesci.insert(1, "Część listy kupujesz w innym sklepie — sprawdź podział w panelu.")
    if e.get("akcja") == "budzik":
        b = budzik_dla(e["czas"], d)
        tekst = "Ustaw budzik na %s — to %s snu." % (b["godzina"], b["ile"])
        if b["jutro"]:
            tekst += " Jutro: %s." % b["typ_docelowy"]
        czesci.insert(0, tekst)
    if e.get("akcja") in ("trening_krotki", "trening_glowny"):
        t = trening_dnia(d)["trening"]
        czesci.insert(0, "%s — %d min." % (t["nazwa"], t["czas_min"]))
        # ciezary od razu w powiadomieniu — przy sztandze nie otwierasz panelu
        linie = ["%s: %s · %s×%s" % (c["nazwa"], podpowiedz_ciezaru(c["nazwa"]), c.get("serie", ""), c["powt"])
                 for c in t.get("cwiczenia", [])]
        if linie:
            czesci.insert(1, "\n".join("• " + x for x in linie))
    return "\n".join(czesci)


ZAPLANOWANE_PATH = os.path.join(STATE, "zaplanowane.json")
HORYZONT_H = 8


def _klucz_punktu(e):
    return e["czas"] + "|" + e["tytul"]


def zaplanuj_pingi(dni_naprzod=1, sucho=False, od=None):
    """Wysyla pingi Z GORY, z terminem dostarczenia zamiast sprawdzania 'co teraz'.

    Powod: cron GitHuba na darmowym planie nie chodzi co 10 minut, tylko realnie
    raz na okolo dwie godziny (24 przebiegi w 45 godzin). Przy sprawdzaniu okienkiem
    prawie kazdy punkt planu przepadal. ntfy potrafi natomiast przyjac wiadomosc
    teraz i dostarczyc ja o zadanej godzinie co do minuty - wiec punktualnosc
    przestaje zalezec od tego, kiedy GitHub raczy odpalic zadanie.

    Planujemy tez dzien nastepny, bo poranne pingi (pobudka 05:30) wypadaja
    zanim cron zdazy sie tego dnia obudzic.
    """
    n = teraz()
    zapl = load(ZAPLANOWANE_PATH, {})
    nowe = []
    for przesuniecie in range(dni_naprzod + 1):
        d = n.date() + datetime.timedelta(days=przesuniecie)
        ds = d.isoformat()
        juz = set(zapl.get(ds, []))
        for e in agenda(d):
            if not e.get("ping"):
                continue
            klucz = _klucz_punktu(e)
            if klucz in juz:
                continue
            hh, mm = e["czas"].split(":")
            termin = n.replace(year=d.year, month=d.month, day=d.day,
                               hour=int(hh), minute=int(mm), second=0, microsecond=0)
            # minutowy zapas: ntfy odrzuca terminy z przeszlosci
            if (termin - n).total_seconds() < 60:
                continue
            if od is not None and termin < od:
                continue
            # Planujemy tylko 8 h naprzod. ntfy NIE umie anulowac zaplanowanej
            # wiadomosci (sprawdzone: DELETE nie powstrzymuje dostarczenia), wiec im
            # dalej planujemy, tym dluzej po pauzie albo podmianie przychodza nieaktualne
            # pingi. 8 h pokrywa najdluzsza zmierzona przerwe crona (5 h 48 min).
            if (termin - n).total_seconds() > HORYZONT_H * 3600:
                continue
            tytul = "%s %s" % (e.get("ikona", "\u2022"), e["tytul"])
            if sucho:
                print("[SUCHY BIEG] %s %s -> %s" % (ds, e["czas"], tytul))
            elif not wyslij_ping(tytul, tresc_pinga(e, d), priorytet=4 if e.get("akcja") else 3,
                                 kiedy=termin.timestamp(), klucz=ds + "|" + klucz,
                                 **_akcje_pinga(e)):
                continue
            zapl.setdefault(ds, []).append(klucz)
            nowe.append("%s %s %s" % (ds, e["czas"], e["tytul"]))
    if nowe and not sucho:
        # trzymamy tylko ostatnie kilka dni, zeby plik nie puchl
        granica = (n.date() - datetime.timedelta(days=3)).isoformat()
        zapl = {k: v for k, v in zapl.items() if k >= granica}
        save(ZAPLANOWANE_PATH, zapl)
    return nowe


def tick(okno_min=25, sucho=False):
    """Odpalane cronem co 10 min. Okno 25 min z zapasem, bo cron GitHuba potrafi się spóźnić;
    przed dublami chroni plik state/wyslane-DATA.json, a nie wąskie okno."""
    # Najwazniejsze dzieje sie tutaj: planujemy przyszle pingi z gory. Ponizsza
    # petla to juz tylko siatka bezpieczenstwa na punkty, ktore minely, zanim
    # cokolwiek zdazylo je zaplanowac (np. tuz po wdrozeniu zmiany w planie).
    t = tryb()
    if not t.get("aktywny", True):
        if t.get("wznow_o"):
            # Pauza z terminem powrotu: pingi po starcie planujemy juz teraz. Cron chodzi
            # co kilka godzin i moglby nie trafic w okno miedzy startem a pierwszym pingiem.
            od = datetime.datetime.strptime(t["wznow_o"], "%Y-%m-%dT%H:%M").replace(tzinfo=teraz().tzinfo)
            for x in zaplanuj_pingi(sucho=sucho, od=od):
                print("zaplanowano (po starcie):", x)
        print("Plan wstrzymany od %s — pingi tylko po zaplanowanym starcie." % t.get("od"))
        return []
    zaplanowane = zaplanuj_pingi(sucho=sucho)
    for x in zaplanowane:
        print("zaplanowano:", x)
    _, nowe_odznaki = odznaki(zapisz=not sucho)
    for o in nowe_odznaki:
        print("odznaka:", o["nazwa"])
        if not sucho:
            wyslij_ping("🏅 Nowa odznaka: " + o["nazwa"], o["opis"], priorytet=3, klucz="odznaka|" + o["id"])

    n = teraz()
    d = n.date()
    wyslane_path = os.path.join(STATE, "wyslane-%s.json" % d.isoformat())
    wyslane = load(wyslane_path, [])
    # Punkty zaplanowane juz w ntfy przyjda same o czasie. Bez tego sprawdzenia
    # siatka bezpieczenstwa wysylala je drugi raz, gdy cron trafil w 25 minut po
    # terminie — w 4 dni wyszlo 11 dubli, w tym drzemka o 02:20 w srodku nocy.
    juz_zaplanowane = set(load(ZAPLANOWANE_PATH, {}).get(d.isoformat(), []))
    poszlo = []
    for e in agenda(d):
        if not e.get("ping"):
            continue
        klucz = e["czas"] + "|" + e["tytul"]
        if klucz in wyslane or klucz in juz_zaplanowane:
            continue
        hh, mm = e["czas"].split(":")
        moment = n.replace(hour=int(hh), minute=int(mm), second=0, microsecond=0)
        minelo = (n - moment).total_seconds() / 60.0
        if 0 <= minelo <= okno_min:
            tytul = "%s %s" % (e.get("ikona", "•"), e["tytul"])
            tresc = tresc_pinga(e, d)
            if sucho:
                print("[SUCHY BIEG]", tytul, "|", tresc.replace("\n", " / "))
                poszlo.append(klucz)
            elif wyslij_ping(tytul, tresc, tagi=[], priorytet=4 if e.get("akcja") else 3,
                             klucz=d.isoformat() + "|" + klucz, **_akcje_pinga(e)):
                wyslane.append(klucz)
                poszlo.append(klucz)
    if poszlo and not sucho:
        save(wyslane_path, wyslane)
    return poszlo


def podsumowanie_cyklu(d=None):
    """Co realnie wyszlo z ostatnich trzech dni - liczby, nie wrazenia."""
    d = d or dzis()
    start = start_cyklu(d)
    koniec = start + datetime.timedelta(days=2)
    plan = generuj_plan(d)
    t = dziennik.trend_wagi()
    h = load(HIST_PATH, {})
    kroki = [k for k in h.get("kroki", []) if start.isoformat() <= k["data"] <= koniec.isoformat()]
    srednie_kroki = int(sum(k["kroki"] for k in kroki) / len(kroki)) if kroki else None
    zrobione = sum(1 for v in dziennik.odhaczenia(d).values() if v)
    return {
        "od": start.isoformat(), "do": koniec.isoformat(),
        "baza": BAZA_BY_ID[plan["baza"]]["nazwa"],
        "treningi": dziennik.treningi_zrobione(start, koniec),
        "treningi_plan": 2,
        "kroki_srednio": srednie_kroki,
        "waga": t,
        "kalorie": kalorie_fazy(),
        "odhaczone_dzis": zrobione,
    }


def tekst_podsumowania(p):
    w = []
    w.append("Cykl %s → %s. Gotowałeś: %s." % (p["od"], p["do"], p["baza"]))
    w.append("Treningi: %d z %d." % (p["treningi"], p["treningi_plan"]))
    if p["kroki_srednio"]:
        w.append("Kroki średnio: %s dziennie." % f"{p['kroki_srednio']:,}".replace(",", " "))
    if p["waga"]:
        w.append("Waga: %.1f kg, tempo %+.2f kg/tydz." % (p["waga"]["waga_teraz"], p["waga"]["kg_tydzien"]))
    w.append(p["kalorie"]["ocena"])
    return "\n".join(w)


# ------------------------------------------------------------------ eksport

OKNO_WSTECZ, OKNO_NAPRZOD = 7, 6


def dni_panelu(d):
    """Tydzien wstecz i prawie tydzien naprzod — do przewijania dni w panelu.

    Dla dni minionych dokladamy to, co sie faktycznie wydarzylo: odhaczenia,
    wage, kroki i serie. Dla przyszlych — plan albo prognoze.
    """
    h = load(HIST_PATH, {})
    wagi = {w["data"]: w["kg"] for w in h.get("waga", [])}
    kroki = {k["data"]: k for k in h.get("kroki", [])}
    serie = {}
    for z in dziennik.zdarzenia():
        if z.get("typ") == "seria":
            serie.setdefault(z["data"], []).append(z)
    out = []
    for i in range(-OKNO_WSTECZ, OKNO_NAPRZOD + 1):
        dd = d + datetime.timedelta(days=i)
        ds = dd.isoformat()
        plan, dzien = plan_dnia(dd)
        if dzien is None:
            zrodlo = "brak"
        elif i == 0:
            zrodlo = "dzis"
        elif plan.get("prognoza"):
            zrodlo = "prognoza"
        else:
            zrodlo = "zapis" if i < 0 else "plan"
        info = opis_typu(typ_dnia(dd))
        out.append({
            "data": ds, "przesuniecie": i, "typ": typ_dnia(dd), "zrodlo": zrodlo,
            "nazwa_typu": info["nazwa"], "emoji": info["emoji"], "opis_typu": info["opis"],
            "agenda": agenda(dd), "makra": dzien["makra"] if dzien else None,
            "dobitka": dzien.get("dobitka", 0) if dzien else 0,
            "dodatek_w": dzien.get("dodatek_w", []) if dzien else [],
            "poza_planem": dzien.get("poza_planem", []) if dzien else [],
            "lzejszy": lzejszy(dd), "cel": cel_dnia(dd), "slowo": slowo_dnia(dd),
            "faza": faza_dnia(dd)["nazwa"], "tydzien": tydzien_planu(dd),
            "nadwyzka": dzien.get("nadwyzka", 0) if dzien else 0,
            "odhaczone": dziennik.odhaczenia(dd), "waga": wagi.get(ds),
            "kroki": kroki.get(ds), "serie": serie.get(ds, []),
            "trening": trening_dnia(dd),
        })
    return out


def eksport():
    """Zrzuca wszystko, czego potrzebuje panel WWW, do jednego pliku."""
    d = dzis()
    plan = generuj_plan(d)
    baza = dict(BAZA_BY_ID[plan["baza"]])
    baza["kroki"] = wypelnij_kroki(baza["kroki"], baza["produkty"])
    pierwszy = parse_date(plan["od"])
    pod = podmiany(pierwszy).get("obiad")
    bez_garnka = None
    if pod in QUICK_BY_ID and QUICK_BY_ID[pod].get("bez_gotowania"):
        bez_garnka = []
        for i in range(3):
            dd = pierwszy + datetime.timedelta(days=i)
            _, dz_ = plan_dnia(dd)
            bez_garnka.append({"data": dd.isoformat(), "obiad": nazwa_posilku(dz_["obiad"]) if dz_ else ""})
    dane = {
        "wygenerowano": teraz().isoformat(timespec="seconds"),
        "dzis": d.isoformat(),
        "typ_dzis": typ_dnia(d),
        "typy": DNI["typy"],
        "cel": CEL,
        "user": CFG["user"],
        "plan": plan,
        "baza": baza,
        "bez_garnka": bez_garnka,
        "agenda": agenda(d),
        "zakupy": lista_zakupow(plan),
        "lodowka": wczytaj_lodowke()["stan"],
        "trening": trening_dnia(d),
        "nawyki": nawyki_dnia(d),
        "posilki": {p["id"]: p for p in QUICK},
        "produkty": {k: v for k, v in PROD.items() if not k.startswith("_")},
        "panel_wersja": CFG.get("panel_wersja", 1),
        "grafik": _kotwice(),
        "plan_roku": {
            "start": PLAN_ROKU.get("start"), "final": PLAN_ROKU.get("final"),
            "final_nazwa": PLAN_ROKU.get("final_nazwa"),
            "tydzien": tydzien_planu(d), "dzien": dzien_planu(d),
            "dni_do_finalu": (parse_date(PLAN_ROKU["final"]) - d).days if PLAN_ROKU.get("final") else None,
            "faza": {k: faza_dnia(d).get(k) for k in ("id", "nazwa", "cel", "kroki", "od_tyg", "do_tyg", "tempo_kg_tydz")},
            "blok": blok_treningowy(d)["nazwa"] if tydzien_planu(d) else None,
            "fazy": [{k: f.get(k) for k in ("id", "nazwa", "od_tyg", "do_tyg", "cel")} for f in PLAN_ROKU.get("fazy", [])],
        },
        "slowo": slowo_dnia(d),
        "analiza": analiza_postepu(),
        "seria": seria_dni(d),
        "odznaki": odznaki()[0],
        "minimum": minimum(d),
        "dni": dni_panelu(d),
        "tryb": tryb(),
        "postep": {
            "waga": load(HIST_PATH, {}).get("waga", [])[-60:],
            "serie": [z for z in dziennik.zdarzenia() if z.get("typ") == "seria"][-200:],
        },
        "zakupy_zamrozone": load(_sciezka_zakupow(plan), {}),
        "repo": CFG.get("repo", ""),
        "galaz": CFG.get("galaz", "main"),
        "suple": SUPLE,
        "alternatywy": {s: alternatywy_slotu(s, d) for s in SLOTY},
        # osobno, bo w trybie "dzis nie gotuje" liczy sie brak garnka, a nie
        # najblizsze makro - inaczej lista podpowiadalaby dania na 95 minut
        "gotowce": [a for a in alternatywy_slotu("obiad", d, ile=99) if a["bez_gotowania"]],
        "treningi_baza": TRENINGI,
        "odhaczone": dziennik.odhaczenia(d),
        "podmiany": podmiany(d),
        "ciezary": dziennik.ciezary(),
        # Dopisane 30.11.2026: korekt NIE BYLO w eksporcie, wiec panel na
        # telefonie liczyl ciezar sam z historii i ignorowal kazda korekte
        # (lokiec 23.11, kolana 25.11, dom 30.11). Jasio widzial stare liczby.
        "korekty": dziennik.korekty(),
        "ciezary_start": {k: v for k, v in CIEZARY_START.items() if not k.startswith("_")},
        "kalorie": kalorie_fazy(),
        "cel_bazowy": faza_dnia()["makra"]["kcal"],
        "sen": CFG["sen"],
        # skrot potrzebny kalkulatorowi snu w panelu: pobudka i godzina treningu per typ dnia
        "pobudki": {t: {"nazwa": DNI["typy"][t]["nazwa"], "pobudka": DNI["typy"][t]["pobudka"],
                        "trening": next((e["czas"] for e in DNI["plan"][t] if "TRENING" in e["tytul"]), None)}
                    for t in ("0", "1", "2")},
        "historia": load(HIST_PATH, {"bazy": [], "waga": [], "treningi": [], "kroki": []}),
        "kroki": kroki_dzis(d),
        "kroki_cel": cel_krokow(d),
    }
    for dzien in dane["plan"]["dni"]:
        dzien["nazwy"] = {s: nazwa_posilku(dzien[s]) for s in SLOTY}

    # Cron leci co 10 minut. Gdyby zapisywał plik zawsze, sam znacznik czasu
    # generowałby commit przy każdym uruchomieniu — 144 dziennie i repo nie do
    # czytania. Zapisujemy tylko, gdy zmieniła się TREŚĆ.
    sciezka = os.path.join(DOCS, "dane%s.json" % _SUF)
    stare = load(sciezka, None) if os.path.exists(sciezka) else None
    if stare is not None:
        a = dict(stare); b = dict(dane)
        a.pop("wygenerowano", None); b.pop("wygenerowano", None)
        if json.dumps(a, sort_keys=True, ensure_ascii=False) == json.dumps(b, sort_keys=True, ensure_ascii=False):
            return stare
    save(sciezka, dane)
    return dane


# ---------------------------------------------------------------- wypisanie

def _kreska(t=""):
    print("\n" + t)
    print("─" * 58)


def pokaz_dzis(d=None):
    d = d or dzis()
    t = typ_dnia(d)
    info = opis_typu(t)
    _kreska("%s  %s — %s" % (info["emoji"], d.strftime("%A %d.%m"), info["nazwa"]))
    print(info["opis"])
    _, dzien = plan_dnia(d)
    m = dzien["makra"]
    print("\nMakra dnia: %d kcal  •  B %d g  •  T %d g  •  W %d g   (cel: %d / %d / %d / %d)"
          % (m["kcal"], m["bialko"], m["tluszcz"], m["wegle"],
             CEL["kcal"], CEL["bialko"], CEL["tluszcz"], CEL["wegle"]))
    _kreska("PLAN DNIA")
    for e in agenda(d):
        linia = "%s  %s %s" % (e["czas"], e.get("ikona", "•"), e["tytul"])
        if e.get("posilek"):
            mm = e["makra"]
            linia += " → %s  [%d kcal, B %d, T %d, W %d]" % (e["posilek"], mm["kcal"], mm["bialko"], mm["tluszcz"], mm["wegle"])
        print(linia)
        for x in e.get("skladniki", []):
            print("          %-22s %-32s %4d kcal  B %4.1f" % (x["ile"], x["nazwa"][:32], x["kcal"], x["bialko"]))
        if e.get("dobitka"):
            x = e["dobitka"]
            print("        + %-22s %-32s %4d kcal  B %4.1f   (dobitka białka)" % (x["ile"], x["nazwa"][:32], x["kcal"], x["bialko"]))
        if e.get("opis"):
            print("        " + e["opis"])


def pokaz_plan():
    plan = generuj_plan()
    b = BAZA_BY_ID[plan["baza"]]
    _kreska("CYKL %d:  %s → %s" % (plan["cykl"], plan["od"], plan["do"]))
    print("Gotujesz raz: %s (%d porcje, %d min, %s)" % (b["nazwa"], b["porcje"], b["czas_min"], b["naczynia"]))
    for dzien in plan["dni"]:
        info = opis_typu(dzien["typ"])
        m = dzien["makra"]
        print("\n%s %s — %s   [%d kcal, B %d]" % (info["emoji"], dzien["data"], info["nazwa"], m["kcal"], m["bialko"]))
        for slot in SLOTY:
            print("   %-11s %s" % (slot + ":", nazwa_posilku(dzien[slot])))


def pokaz_zakupy():
    z = lista_zakupow()
    _kreska("ZAKUPY NA 3 DNI — ok. %.2f zł" % z["koszt"])
    ost = None
    for poz in z["kup"]:
        if poz["kat"] != ost:
            ost = poz["kat"]
            print("\n  " + {"mieso": "MIĘSO", "nabial": "NABIAŁ I JAJA", "warzywa": "WARZYWA I OWOCE",
                            "pieczywo": "PIECZYWO I MAKARONY", "spizarnia": "SPIŻARNIA"}.get(ost, ost.upper()))
        print("   □ %-34s %d × %g %s   %5.2f zł"
              % (poz["nazwa"], poz["opakowan"], poz["opak"], poz["jedn"], poz["cena"]))
    print("\n   RAZEM %.2f zł" % z["koszt"])
    if z.get("szafka"):
        print("   w tym szafka (kupujesz raz): %.2f zł" % z["szafka"])
    _limit = (CFG.get("budzet") or {}).get("dziennie_zl")
    print("   jedzenie zużyte w tych 3 dniach: %.2f zł (%.1f zł/dzień%s)"
          % (z["zjesz"], z["zjesz"] / 3.0, ", limit %s zł/dzień" % _limit if _limit else ""))
    zostanie = z["koszt"] - z.get("szafka", 0) - z["zjesz"]
    if zostanie > 0.5:
        print("   zostanie w lodówce na kolejne dni: %.2f zł" % zostanie)
    if z["mam"]:
        _kreska("JUŻ MASZ — NIE KUPUJ")
        for poz in z["mam"]:
            print("   ✓ %-34s w domu %g %s" % (poz["nazwa"], poz["w_domu"], poz["jedn"]))


def pokaz_gotowanie():
    plan = generuj_plan()
    b = BAZA_BY_ID[plan["baza"]]
    _kreska("GOTOWANIE: %s" % b["nazwa"])
    print("%d porcje • %d min łącznie, w tym %d min realnej roboty • %s"
          % (b["porcje"], b["czas_min"], b["czas_pracy"], b["naczynia"]))
    m = makra_posilku(b["id"])
    print("Jedna porcja: %d kcal, B %d g, T %d g, W %d g" % (m["kcal"], m["bialko"], m["tluszcz"], m["wegle"]))
    print("\nSKŁADNIKI NA CAŁY GARNEK")
    for k, q in b["produkty"]:
        print("   • %-32s %s" % (PROD[k]["nazwa"], fmt_ilosc(k, q)))
    print("\nKROK PO KROKU")
    # kroki bazy maja placeholdery {klucz} — w terminalu tez musza byc konkretne ilosci
    for i, krok in enumerate(wypelnij_kroki(b['kroki'], b['produkty']), 1):
        print("   %d. %s" % (i, krok))
    print("\nPrzechowywanie: %s" % b["przechowywanie"])
    print("Odgrzewanie:    %s" % b["odgrzewanie"])


def pokaz_trening(d=None):
    t = trening_dnia(d)
    w = t["trening"]
    # dzien wolny, przedstart i dzien lzejszy nie maja rozpiski — maja zasade i mikro-rozruch
    if "cwiczenia" not in w:
        _kreska(w["nazwa"])
        print(w.get("zasada", ""))
        if w.get("mikro"):
            print("\nNa dzis:")
            for x in w["mikro"]:
                print("   • " + x)
        return
    _kreska("%s — %d min" % (w["nazwa"], w["czas_min"]) if w.get("czas_min") else w["nazwa"])
    for r in w["rozgrzewka"]:
        print("   ▸ " + r)
    print()
    for c in w["cwiczenia"]:
        # gdy arkusz rozpisuje serie osobno ("2x8-10 + 1x12-15"), nie dopisujemy przed tym liczby serii
        opis = c["powt"] if "×" in str(c["powt"]) else "%s × %s" % (c["serie"], c["powt"])
        print("   %-42s %-18s (przerwa %s)" % (c["nazwa"], opis, c["przerwa"]))
        print("        dziś: %s" % podpowiedz_ciezaru(c["nazwa"]))
        if c.get("seria_laczona"):
            print("        seria łączona z: %s — przerwa dopiero po obu" % c["seria_laczona"])
        if c.get("serie_wstepne"):
            print("        rozgrzewka: %s — dopiero potem serie robocze" % c["serie_wstepne"])
        print("        " + c["wskazowka"])
    print("\n" + w["finisz"])


def pokaz_lodowke():
    fr = wczytaj_lodowke()
    _kreska("LODÓWKA I SPIŻARNIA")
    if not fr["stan"]:
        print("   (pusto — po pierwszych zakupach odpal: py trener.py kupione)")
        return
    for k, v in sorted(fr["stan"].items(), key=lambda x: PROD[x[0]]["kat"]):
        print("   %-34s %8g %-8s  do %s" % (PROD[k]["nazwa"], v["ilosc"], PROD[k]["jedn"], v.get("do", "?")))


def zapisz_wage(kg):
    h = load(HIST_PATH, {"bazy": [], "waga": [], "treningi": []})
    h["waga"] = [w for w in h.get("waga", []) if w["data"] != dzis().isoformat()]
    h["waga"].append({"data": dzis().isoformat(), "kg": float(kg)})
    h["waga"].sort(key=lambda w: w["data"])
    save(HIST_PATH, h)
    wagi = h["waga"]
    print("Zapisane: %.1f kg" % float(kg))
    if len(wagi) >= 2:
        delta = wagi[-1]["kg"] - wagi[0]["kg"]
        dni = (parse_date(wagi[-1]["data"]) - parse_date(wagi[0]["data"])).days or 1
        print("Od %s: %+.1f kg w %d dni (%+.2f kg/tydzień). Cel redukcji: -0,4 do -0,7 kg/tydzień."
              % (wagi[0]["data"], delta, dni, delta / dni * 7))


# --------------------------------------------------------------------- CLI

# cel na dzis: faza planu roku + korekta tej fazy (nadpisuje wstepna wartosc z configu)
CEL = cel_dnia(dzis())


def main():
    cmd = (sys.argv[1] if len(sys.argv) > 1 else "dzis").lower()
    arg = sys.argv[2] if len(sys.argv) > 2 else None
    if cmd == "dzis":
        pokaz_dzis()
    elif cmd == "plan":
        pokaz_plan()
    elif cmd == "nowyplan":
        generuj_plan(force=True)
        pokaz_plan()
    elif cmd == "zakupy":
        pokaz_zakupy()
    elif cmd == "kupione":
        z = zaksieguj_cykl(force=(arg == "--force"))
        if z is None:
            print("Ten cykl był już rozliczony. Aby policzyć od nowa: py trener.py kupione --force")
        else:
            print("Zaksięgowano zakupy (%d pozycji, %.2f zł) i zużycie na 3 dni." % (len(z["kup"]), z["koszt"]))
        pokaz_lodowke()
    elif cmd == "gotowanie":
        pokaz_gotowanie()
    elif cmd == "trening":
        pokaz_trening()
    elif cmd == "lodowka":
        pokaz_lodowke()
    elif cmd == "auto":
        z = auto_rozlicz()
        print("Zaksięgowano cykl (%.2f zł)." % z["koszt"] if z else "Nic do zaksięgowania.")
    elif cmd == "zamien":
        slot = (arg or "").lower()
        if slot not in SLOTY:
            print("Użycie: py trener.py zamien sniadanie|drugi|obiad|kolacja")
        else:
            z = zamien_posilek(slot)
            if not z:
                print("Brak sensownego zamiennika na ten slot.")
            else:
                print(slot.upper())
                print("  było: %s (%d kcal, B %d)"
                      % (z["z"], z["makra_stare"]["kcal"], z["makra_stare"]["bialko"]))
                print("  jest: %s (%d kcal, B %d)"
                      % (z["na"], z["makra_nowe"]["kcal"], z["makra_nowe"]["bialko"]))
    elif cmd == "niegotuje":
        g = bez_gotowania()
        if not g:
            print("Brak gotowca pasującego na dziś.")
        else:
            _kreska("DZIŚ BEZ GOTOWANIA")
            print("Zamiast obiadu: %s  (%d min roboty)" % (g["na"], g["czas"]))
            for dd, nazwa in g.get("dalsze_dni", []):
                print("  i %s: %s  — garnka nie bedzie, wiec podmieniam caly cykl" % (dd, nazwa))
            print("Makra: %d kcal, B %d  →  planowane było %d kcal, B %d  (różnica %+d kcal, %+d g białka)"
                  % (g["makra"]["kcal"], g["makra"]["bialko"], g["zamiast"]["kcal"],
                     g["zamiast"]["bialko"], g["roznica_kcal"], g["roznica_b"]))
            print()
            print("DOKUP:")
            for nazwa, ile, jedn in g["produkty"]:
                print("   □ %-34s %g %s" % (nazwa, ile, jedn))
    elif cmd == "serie":
        if len(sys.argv) < 5:
            print('Użycie: py trener.py serie "Wyciskanie sztangi leżąc" 60 8 8 7')
        else:
            cw, ciezar, powt = sys.argv[2], sys.argv[3], sys.argv[4:]
            w = dziennik.zapisz_serie(cw, ciezar, powt, zakres_powt(cw), krok=krok_cwiczenia(cw))
            print("%s: %s kg × %s" % (cw, ciezar, ", ".join(powt)))
            print(w["komentarz"])
    elif cmd == "zrobione":
        if not arg:
            print("Użycie: py trener.py zrobione \"13:30|Obiad\"")
        else:
            dziennik.odhacz(arg)
            print("Odhaczone: %s" % arg)
    elif cmd == "faza":
        f = faza_dnia()
        print("Tydzien %d planu, dzien %d — faza: %s (%s)" % (tydzien_planu(), dzien_planu(), f["nazwa"], f["id"]))
        print("Cel: %s" % cel_dnia(dzis()))
        print("Slowo na dzis: %s" % slowo_dnia())
    elif cmd == "pomiary":
        wartosci = dict(a.split("=", 1) for a in sys.argv[2:] if "=" in a)
        print(dziennik.zapisz_pomiary(**wartosci))
    elif cmd == "odznaki":
        for o in odznaki()[0]:
            print("  %s %s" % ("🏅" if o["zdobyta"] else "  ", o["nazwa"]))
    elif cmd == "grafik":
        if arg not in ("0", "1", "2"):
            print("Uzycie: py trener.py grafik 0|1|2   (0 = dzis zmiana, 1 = wracam z pracy, 2 = wolne)")
        else:
            ustaw_typ_dnia(dzis(), arg)
            for i in range(4):
                dd = dzis() + datetime.timedelta(days=i)
                print("   %s  %s" % (dd, opis_typu(typ_dnia(dd))["nazwa"]))
    elif cmd == "lzejszy":
        ustaw_lzejszy(dzis(), arg != "nie")
        print("Dzien lzejszy: %s" % ("tak" if arg != "nie" else "nie"))
    elif cmd == "pauza":
        t_ = wstrzymaj(arg or "")
        print("Plan wstrzymany od %s. Pingi i ksiegowanie zakupow stoja." % t_["od"])
        print("Uwaga: pingi zaplanowane juz w ntfy (do %d h naprzod) i tak przyjda." % HORYZONT_H)
    elif cmd == "start":
        w = start_od_zera()
        print("Start od zera. Archiwum: %s" % w["archiwum"])
        print("Pierwsze gotowanie: %s" % w["pierwsze_gotowanie"])
        for dd, nazwa in w["bez_garnka"]:
            print("   %s obiad bez garnka: %s" % (dd, nazwa))
    elif cmd == "zaplanuj":
        nowe = zaplanuj_pingi(sucho=(arg == "sucho"))
        print("Zaplanowano %d pingow." % len(nowe) if nowe else "Wszystko juz zaplanowane.")
        for x in nowe:
            print("   " + x)
    elif cmd == "przetworz":
        z = przetworz_zdarzenia()
        print("Zastosowano %d zdarzeń z telefonu." % len(z) if z else "Nic nowego z telefonu.")
        for x in z:
            print("   • " + x)
    elif cmd == "podsumowanie":
        p = podsumowanie_cyklu()
        _kreska("PODSUMOWANIE CYKLU")
        print(tekst_podsumowania(p))
    elif cmd == "kalorie":
        w = kalorie_fazy(zastosuj=("--zastosuj" in sys.argv))
        _kreska("KALORIE")
        print("Teraz: %d kcal (baza %d %+d)" % (w["kcal_teraz"], CFG["makra"]["kcal"], w["korekta_teraz"]))
        print(w["ocena"])
        if w.get("zmiana"):
            print("Po zmianie: %d kcal. Dodaj --zastosuj, żeby zapisać." % w["kcal_po"])
    elif cmd == "kroki":
        if not arg:
            o = kroki_dzis()
            if o:
                print("Dziś: %d / %d kroków (%d%%). %s" % (o["kroki"], o["cel"], o["procent"], o["sugestia"]))
            else:
                print("Brak zapisu kroków na dziś. Użycie: py trener.py kroki 6420")
        else:
            # W pauzie kroki dalej sie zapisuja (historia jest przydatna), ale bez pinga —
            # nikt po zabiegu nie potrzebuje wieczornego "za malo krokow".
            o = zapisz_kroki(arg, ping=("--ping" in sys.argv) and tryb().get("aktywny", True))
            print("%d / %d kroków (%d%%)" % (o["kroki"], o["cel"], o["procent"]))
            print(o["komentarz"])
            print("→ " + o["sugestia"])
    elif cmd == "budzik":
        w = kalkulator_snu(arg)
        _kreska("KŁADZIESZ SIĘ O %s" % w["polozenie"])
        print("Zasypianie liczone na %d min. Pobudka wypada w dzień: %s." % (w["zasypianie"], w["typ_docelowy"]))
        if w.get("na_sluzbie"):
            print()
            print(w["ocena"])
        elif w["sztywna"]:
            print()
            print("Jutro ZMIANA — pobudka %s jest sztywna, nie ma co wybierać." % w["pobudka_planowa"])
            print("Budzik: %s  →  %s snu, %d pełnych cykli." % (w["zalecenie"], w["snu_zalecane"], w["cykli_zalecane"]))
            print(w["ocena"])
        else:
            print()
            for o in w["opcje"]:
                znak = "◀ TO" if o["godzina"] == w["zalecenie"] else "  "
                print("   %s  %d cykle  →  %s snu   %s" % (o["godzina"], o["cykli"], o["snu"], znak))
            print()
            print(w["ocena"])
        for u in w.get("uwagi", []):
            print()
            print("UWAGA: " + u)
        print()
        print("Cykl to średnio 90 min, indywidualnie 80–110. Traktuj to jako przybliżenie.")
    elif cmd == "waga":
        if not arg:
            print("Użycie: py trener.py waga 81.4")
        else:
            zapisz_wage(arg.replace(",", "."))
    elif cmd == "eksport":
        d = eksport()
        print("Zapisano docs/dane%s.json (%d dni planu, %d pozycji zakupów)."
              % (_SUF, len(d["plan"]["dni"]), len(d["zakupy"]["kup"])))
    elif cmd == "tick":
        poszlo = tick(sucho=(arg == "sucho"))
        print("Wysłano: %s" % (", ".join(poszlo) if poszlo else "nic (nie ma nic na teraz)"))
    elif cmd == "wdrozenie":
        # Odpalane po każdym pushu. Potwierdza, że cala droga
        # GitHub -> ntfy -> telefon jest drozna, i mowi, co przyjdzie nastepne.
        n = teraz()
        nast = [e for e in agenda() if e.get("ping") and e["czas"] > n.strftime("%H:%M")]
        info = opis_typu(typ_dnia())
        if nast:
            tresc = "Dzis: %s. Nastepny ping o %s - %s." % (info["nazwa"], nast[0]["czas"], nast[0]["tytul"])
        else:
            tresc = "Dzis: %s. Na dzis to juz wszystko, kolejne pingi jutro." % info["nazwa"]
        wyslij_ping("✅ Trener AI zaktualizowany", tresc, priorytet=3)
        print(tresc)
    elif cmd == "test":
        ok = wyslij_ping("🔔 Trener AI działa",
                         "Jeśli to widzisz na telefonie, powiadomienia są ustawione poprawnie.",
                         priorytet=4)
        print("Wysłane." if ok else "Nie wysłano — sprawdź NTFY_TOPIC.")
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
