# -*- coding: utf-8 -*-
"""
Dziennik: co się faktycznie wydarzyło i co z tego wynika.

Cały system do tej pory zakładał, że plan jest wykonywany. Ten moduł zamyka pętlę:
zapisuje odhaczone punkty, przepracowane ciężary i wagę, a potem WYCIĄGA Z TEGO WNIOSKI —
podnosi ciężary, gdy seria wyszła, i koryguje kalorie, gdy waga stoi w miejscu.

Nie importuje trener.py (żeby nie robić importu w kółko) — dostaje dane w argumentach
albo czyta własne pliki.
"""
import os, json, io, datetime, re

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
STATE = os.path.join(BASE, "state")
os.makedirs(STATE, exist_ok=True)

ZDARZENIA_PATH = os.path.join(STATE, "zdarzenia.json")
CIEZARY_PATH = os.path.join(STATE, "ciezary.json")
HIST_PATH = os.path.join(STATE, "historia.json")
KOREKTY_PATH = os.path.join(STATE, "korekty.json")


def _dzis():
    """Data w Polsce, nie na serwerze. Runner GitHuba chodzi w UTC, wiec miedzy
    polnoca a 2:00 date.today() zwracalo WCZORAJ i wpisy ladowaly w zlym dniu."""
    try:
        from zoneinfo import ZoneInfo
        return datetime.datetime.now(ZoneInfo("Europe/Warsaw")).date()
    except Exception:
        return datetime.date.today()


def _load(p, dom):
    try:
        with io.open(p, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return dom


def _save(p, o):
    with io.open(p, "w", encoding="utf-8") as f:
        json.dump(o, f, ensure_ascii=False, indent=2)


# ------------------------------------------------------------ log zdarzeń

def zdarzenia():
    return _load(ZDARZENIA_PATH, [])


def dodaj_zdarzenie(typ, data=None, **dane):
    """Dopisuje fakt. Log jest tylko dopisywany — nic się nie nadpisuje wstecz,
    dzięki czemu panel i cron mogą pisać do niego niezależnie."""
    z = zdarzenia()
    wpis = {"data": (data or _dzis()).isoformat(), "typ": typ}
    wpis.update(dane)
    z.append(wpis)
    _save(ZDARZENIA_PATH, z[-500:])
    return wpis


def odhacz(punkt, zrobione=True, data=None):
    return dodaj_zdarzenie("punkt", data, punkt=punkt, zrobione=bool(zrobione))


def odhaczenia(data):
    """Ostatni stan każdego punktu danego dnia: {'13:30|Obiad': True}."""
    ds = data.isoformat() if hasattr(data, "isoformat") else str(data)
    out = {}
    for z in zdarzenia():
        if z["typ"] == "punkt" and z["data"] == ds:
            out[z["punkt"]] = z["zrobione"]
    return out


# ------------------------------------------------- dziennik treningowy

DOLNE_PARTIE = ("przysiad", "martwy", "wykrok", "wspi", "rumu")


def _dolna_partia(nazwa):
    n = nazwa.lower()
    return any(k in n for k in DOLNE_PARTIE)


def _zakres(powt):
    """'6-8' -> (6, 8). 'max', '45-60 s', '10 na nogę' -> None (nie progresujemy z tego)."""
    m = re.fullmatch(r"\s*(\d+)\s*-\s*(\d+)\s*", str(powt))
    return (int(m.group(1)), int(m.group(2))) if m else None


def ciezary():
    return _load(CIEZARY_PATH, {})


def korekty():
    return _load(KOREKTY_PATH, {})


def ustaw_korekte(cwiczenie, kg, powod, data=None):
    """Ciezar narzucony z zewnatrz (bol stawu, zly dobor ciezaru, powrot po przerwie).
    Obowiazuje do pierwszej serii zapisanej PO dniu korekty — potem decyduje juz wynik."""
    k = korekty()
    k[cwiczenie] = {"kg": float(kg), "od": (data or _dzis()).isoformat(), "powod": powod}
    _save(KOREKTY_PATH, k)
    return k[cwiczenie]


def propozycja(cwiczenie):
    """Ile brać dziś: ostatni ciężar plus ewentualna podwyżka wyliczona po poprzedniej sesji.
    Korekta z korekty.json wygrywa z wyliczeniem, dopoki nie zapiszesz serii po jej dacie."""
    c = ciezary().get(cwiczenie)
    if not c:
        return None
    ciezar = c.get("nastepny", c["ciezar"])
    kor = korekty().get(cwiczenie)
    powod = None
    if kor and kor["od"] >= c.get("data", ""):
        ciezar, powod = kor["kg"], kor.get("powod")
    return {"ciezar": ciezar, "poprzedni": c["ciezar"],
            "powt": c.get("powt", []), "data": c.get("data"),
            "korekta": powod,
            "podwyzka": ciezar - c["ciezar"]}


def zapisz_serie(cwiczenie, ciezar, powtorzenia, powt_cel=None, data=None, loguj=True, krok=None):
    """Zapisuje przerobioną serię i od razu decyduje, co robić następnym razem.

    Progresja liniowa: jeśli KAŻDA seria trafiła w górny koniec zakresu, ciężar rośnie
    (góra +2,5 kg, dół +5 kg — dolne partie są silniejsze i mniejszy skok jest niemierzalny).
    Jeśli dwa razy z rzędu nie wyrobiłeś dolnego końca zakresu, schodzimy o 10%: na redukcji
    to normalne i lepiej cofnąć się o krok niż miesiącami mielić ciężar, którego nie udźwigniesz.
    """
    ciezar = float(ciezar)
    powtorzenia = [int(p) for p in powtorzenia]
    wszystkie = ciezary()
    stare = wszystkie.get(cwiczenie, {})
    zakres = _zakres(powt_cel) if powt_cel else None

    if krok is None:
        krok = 5.0 if _dolna_partia(cwiczenie) else 2.5
    krok = float(krok)
    nieudane = stare.get("nieudane", 0)
    # 30.11.2026: licznik porazek przechodzil przez ZMIANE CIEZARU. Jasio robil
    # 02.11 hantle 20 kg x 6/5/4 (porazka nr 1), potem 30.11 juz 17 kg x 10/9/8
    # i system uznal to za "drugi raz ponizej zakresu", choc to inny ciezar
    # i wyrazna poprawa - chcial zbic od razu do 15 kg. Inny ciezar = nowa proba.
    if stare.get("ciezar") is not None and float(stare["ciezar"]) != ciezar:
        nieudane = 0
    nastepny, komentarz = ciezar, "Zapisane."

    if zakres:
        dol, gora = zakres
        if powtorzenia and min(powtorzenia) >= gora:
            nastepny = ciezar + krok
            nieudane = 0
            if krok:
                komentarz = ("Wszystkie serie na górnym końcu zakresu — następnym razem %.1f kg."
                             % nastepny)
            else:
                # masa ciala: nie dokladamy kilogramow, tylko przechodzimy na trudniejsza wersje
                komentarz = ("Wszystkie serie na górnym końcu zakresu. Następnym razem weź "
                             "trudniejszą wersję ćwiczenia.")
        elif (len(powtorzenia) >= 3
              and sum(1 for p in powtorzenia if p < dol) == 1
              and powtorzenia[-1] < dol):
            # Zmierzone 30.11.2026 na 13 wpisach: w 9 ostatnia seria jest nizsza od
            # najlepszej, ostatnio o 4 powtorzenia. Stara regula patrzyla na
            # min(powtorzenia), wiec 8/8/8/4 przy planie 6-8 liczylo sie jako
            # "ponizej zakresu" i drugi taki trening zbijal ciezar o 10% - mimo
            # trzech serii na GORNYM koncu. Jedna padnieta seria koncowa nie jest
            # sygnalem o ciezarze, tylko o zmeczeniu, wiec kary nie ma.
            nieudane = 0
            komentarz = ("Trzy serie w zakresie, ostatnia padla (%d) — to zmęczenie, "
                         "nie za duży ciężar. Zostajemy przy %.1f kg."
                         % (powtorzenia[-1], ciezar))
        elif powtorzenia and min(powtorzenia) < dol:
            nieudane += 1
            if nieudane >= 2:
                nastepny = round(ciezar * 0.9 / 2.5) * 2.5
                nieudane = 0
                komentarz = ("Drugi raz poniżej zakresu — schodzimy do %.1f kg i budujemy od nowa. "
                             "Na deficycie to normalne, nie cofnięcie się w rozwoju." % nastepny)
            else:
                komentarz = ("Poniżej zakresu, ale zostajemy przy %.1f kg. Jak powtórzy się "
                             "następnym razem, zejdziemy z ciężaru." % ciezar)
        else:
            komentarz = "W zakresie — zostajemy przy %.1f kg do czasu trafienia w górny koniec." % ciezar

    wszystkie[cwiczenie] = {"ciezar": ciezar, "powt": powtorzenia, "nastepny": nastepny,
                            "nieudane": nieudane,
                            "data": (data or _dzis()).isoformat()}
    _save(CIEZARY_PATH, wszystkie)
    # loguj=False gdy zdarzenie juz jest w logu (przyszlo z panelu) - inaczej
    # kazda seria zapisana z telefonu dublowalaby sie w historii
    if loguj:
        dodaj_zdarzenie("seria", data, cwiczenie=cwiczenie, ciezar=ciezar, powt=powtorzenia)
    # korekta obowiazywala do nastepnego treningu — wlasnie sie odbyl, wiec ja zdejmujemy
    kor = korekty()
    if cwiczenie in kor and (data or _dzis()).isoformat() > kor[cwiczenie]["od"]:
        del kor[cwiczenie]
        _save(KOREKTY_PATH, kor)
    return {"nastepny": nastepny, "komentarz": komentarz, "krok": krok}


def treningi_zrobione(od, do):
    """Ile sesji faktycznie odbytych w przedziale dat (liczone po dniach, nie po seriach)."""
    dni = {z["data"] for z in zdarzenia()
           if z["typ"] == "seria" and od.isoformat() <= z["data"] <= do.isoformat()}
    return len(dni)


# ------------------------------------------- korekta kalorii z trendu wagi

def trend_wagi(dni=21, od=None):
    """Kilogramy na tydzień, liczone regresją z ostatnich tygodni.

    Pojedynczy pomiar nic nie znaczy — waga potrafi skoczyć o kilogram po słonym posiłku
    albo po nocce. Dlatego patrzymy na kierunek, a nie na ostatnią liczbę.
    """
    h = _load(HIST_PATH, {})
    wagi = sorted(h.get("waga", []), key=lambda w: w["data"])
    if od:
        # tylko pomiary z biezacej fazy — tempo z redukcji nie moze sterowac kaloriami na budowie
        wagi = [w for w in wagi if w["data"] >= od.isoformat()]
    if len(wagi) < 3:
        return None
    dzis = _dzis()
    ost = [w for w in wagi
           if (dzis - datetime.date.fromisoformat(w["data"])).days <= dni]
    if len(ost) < 3:
        ost = wagi[-3:]
    x0 = datetime.date.fromisoformat(ost[0]["data"])
    xs = [(datetime.date.fromisoformat(w["data"]) - x0).days for w in ost]
    ys = [float(w["kg"]) for w in ost]
    n = len(xs)
    sx, sy = sum(xs), sum(ys)
    sxx = sum(x * x for x in xs)
    sxy = sum(x * y for x, y in zip(xs, ys))
    mian = n * sxx - sx * sx
    if mian == 0:
        return None
    nachylenie = (n * sxy - sx * sy) / mian          # kg na dzień
    return {"kg_tydzien": round(nachylenie * 7, 2), "pomiarow": n,
            "od": ost[0]["data"], "do": ost[-1]["data"],
            "waga_teraz": ys[-1]}


def korekta_kcal(faza=None):
    """O ile skorygować kalorie względem wartości bazowej fazy.

    Korekta nalezy do fazy, w ktorej powstala: po przejsciu z redukcji na budowe
    startujemy od czystej wartosci fazy, a nie od kalorii scietych na redukcji."""
    k = _load(os.path.join(STATE, "kcal_korekta.json"), {"kcal": 0})
    if faza is not None and k.get("faza") not in (None, faza):
        return 0
    return int(k.get("kcal", 0))


def przelicz_kalorie(cel_bazowy, zastosuj=False, tempo=(-0.7, -0.3), faza=None, od=None):
    """Porównuje realne tempo chudnięcia z zamierzonym i proponuje korektę.

    Widełki -0,4 do -0,7 kg/tydz. to kompromis: wolniej znaczy, że deficytu praktycznie
    nie ma, szybciej — że tracisz razem z tłuszczem mięśnie, co przy Twoim celu jest
    stratą, a nie sukcesem.
    """
    t = trend_wagi(od=od)
    korekta = korekta_kcal(faza)
    wynik = {"trend": t, "korekta_teraz": korekta,
             "kcal_teraz": cel_bazowy + korekta, "zmiana": 0}
    # Za krotki odcinek to szum: po nocce, slonym posilku albo biegunce waga skacze o kilogram
    # w dwa dni i "tempo" wychodzi -2 kg/tydz. Liczymy dopiero z 10 dni i 5 wazen.
    if t:
        rozpietosc = (datetime.date.fromisoformat(t["do"]) - datetime.date.fromisoformat(t["od"])).days
        if rozpietosc < 10 or t.get("pomiarow", 0) < 5:
            t = None
    if not t:
        wynik["trend"] = None
        wynik["ocena"] = ("Za mało danych, żeby ruszać kalorie. Liczę trend dopiero z co najmniej "
                          "10 dni i 5 ważeń — do tego czasu trzymamy cel fazy.")
        return wynik
    # najwyzej jedna korekta na tydzien — cialo potrzebuje czasu, zeby pokazac efekt
    ost = _load(os.path.join(STATE, "kcal_korekta.json"), {})
    if ost.get("data") and (_dzis() - datetime.date.fromisoformat(ost["data"])).days < 7 and korekta:
        wynik["ocena"] = ("Ostatnia korekta była %s — następna najwcześniej po tygodniu." % ost["data"])
        return wynik

    # Widelki zaleza od fazy: na redukcji waga ma spadac, na budowie rosnac. Stala
    # logika "scinaj, gdy nie chudniesz" na budowie zabieralaby jedzenie na miesnie.
    lo, hi = tempo
    real = t["kg_tydzien"]
    if real > hi:
        zmiana = -150
        ocena = ("Tempo %+.2f kg/tydz. jest powyżej widełek tej fazy (%+.1f do %+.1f). Ścinam 150 kcal."
                 % (real, lo, hi))
    elif real < lo:
        zmiana = 150
        ocena = ("Tempo %+.2f kg/tydz. jest poniżej widełek tej fazy (%+.1f do %+.1f). Dokładam 150 kcal."
                 % (real, lo, hi))
    else:
        zmiana = 0
        ocena = "Tempo %+.2f kg/tydz. mieści się w widełkach tej fazy. Nic nie ruszam." % real
    tempo = real

    # korekta w sumie najwyzej +-450 kcal od celu fazy — reszta to sprawa zmiany fazy, nie automatu
    zmiana = max(-450 - korekta, min(450 - korekta, zmiana))
    nowe = max(1800, cel_bazowy + korekta + zmiana)
    zmiana = nowe - (cel_bazowy + korekta)
    if nowe == 1800 and zmiana == 0:
        ocena += " Niżej nie zejdę — 1800 kcal to podłoga, poniżej której nie da się zjeść białka."
    wynik.update({"zmiana": zmiana, "kcal_po": nowe, "ocena": ocena})

    if zastosuj and zmiana:
        _save(os.path.join(STATE, "kcal_korekta.json"),
              {"kcal": korekta + zmiana, "data": _dzis().isoformat(), "faza": faza,
               "powod": ocena})
        dodaj_zdarzenie("kalorie", kcal=nowe, zmiana=zmiana, tempo=tempo)
    return wynik


# --------------------------------------------- przetwarzanie zdarzen z panelu

WSKAZNIK_PATH = os.path.join(STATE, "przetworzone.json")


def nieprzetworzone():
    """Zdarzenia, ktore doszly z telefonu i czekaja na zastosowanie."""
    i = _load(WSKAZNIK_PATH, {"do": 0})["do"]
    return i, zdarzenia()[i:]


def oznacz_przetworzone(ile):
    i = _load(WSKAZNIK_PATH, {"do": 0})["do"]
    _save(WSKAZNIK_PATH, {"do": i + ile,
                          "kiedy": datetime.datetime.now().isoformat(timespec="seconds")})


def zapisz_wage(kg, data=None):
    h = _load(HIST_PATH, {})
    ds = (data or _dzis()).isoformat()
    h.setdefault("waga", [])
    h["waga"] = [w for w in h["waga"] if w["data"] != ds]
    h["waga"].append({"data": ds, "kg": float(kg)})
    h["waga"].sort(key=lambda w: w["data"])
    _save(HIST_PATH, h)


# ------------------------------------------------------------ pomiary tasma

POMIARY_POLA = ("talia", "szyja", "barki", "klatka", "ramie", "udo")


def zapisz_pomiary(data=None, **cm):
    """Obwody w cm. Talia na wysokosci pepka, szyja pod krtania, barki w najszerzym
    miejscu, ramie napiete, udo w polowie. Te liczby mowia o sylwetce wiecej niz waga."""
    h = _load(HIST_PATH, {})
    ds = (data or _dzis()).isoformat()
    wpis = {"data": ds}
    for k in POMIARY_POLA:
        if cm.get(k) not in (None, "", 0):
            wpis[k] = round(float(cm[k]), 1)
    h.setdefault("pomiary", [])
    h["pomiary"] = [p for p in h["pomiary"] if p["data"] != ds] + [wpis]
    h["pomiary"].sort(key=lambda p: p["data"])
    _save(HIST_PATH, h)
    return wpis


def pomiary():
    return sorted(_load(HIST_PATH, {}).get("pomiary", []), key=lambda p: p["data"])
