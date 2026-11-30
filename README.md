# Elbud – Marknadssimulator & Optimal Budgivning på Elmarknaden

## 1. Syfte & Vision

**Elbud** är ett modulärt läro- och analysprojekt byggt för att förstå, simulera och optimera hur elmarknaden fungerar i grunden – från två perspektiv samtidigt:

1. **Den enskilda producentens perspektiv (Mikro):**
   * Hur budar elproducenter idag, och hur *borde* en mindre producent buda för att maximera sin intäkt och minimera sina obalanskostnader?
   * Hur översätter man osäkra väderprognoser (vind/sol), fysiska begränsningar och risk för dyra obalanspriser till en matematiskt **optimal budkurva** inför Day-Ahead?
2. **Marknadens & Börsens perspektiv (Makro / Systemnivå):**
   * Vilka aktörer och kraftslag (vattenkraft, kärnkraft, vind, sol, kraftvärme, reservkraft och priskänslig industri) finns i Sveriges elområden (**SE1–SE4**), och hur ser deras budkurvor ut?
   * Hur samverkar väder, temperatur, magasinsnivåer (vattenvärde), bränslepriser och enskilda fysiska kablar/snitt när börsalgoritmen korsar utbud och efterfrågan?
   * Vilket **spotpris** uppstår i varje elområde, och **vilka kraftverk aktiveras** (får avrop) timme för timme?

---

## 2. Vad vi vill uppnå och lära oss

Projektet är utformat så att ingen del ska vara en obegriplig "svart låda". Varje modul ska gå att inspektera, förstå matematiskt och byta ut:

* **Förstå budgivningens hantverk och matematik:**
  * Hur en riktig budmatris på Day-Ahead är uppbyggd (prissteg mellan -500 och 4 000 EUR/MWh).
  * *Newsvendor-problemet* och stokastisk optimering: varför det ofta är suboptimalt att buda sin medelprognos (P50) när obalanspriserna är asymmetriska.
  * Hur prisberoende budkurvor och fysisk nedstyrning (*curtailment* / *capping*) skyddar mot minuspriser och obalansstraff.
* **Förstå prisbildningen i SE1–SE4 (Fundamental marknadsmodellering):**
  * Hur vattenkraftens alternativkostnad (*vattenvärdet*) prissätter Sverige utifrån magasinsfyllnad och kontinentala bränslepriser.
  * Hur flaskhalsar i stamnätet (Snitt 1–4) och enskilda utlandskablar (t.ex. *SydVästlänken*, *Fenno-Skan*, *Baltic Cable*, *NordBalt*) skapar prisskillnader mellan elområden när kablar slår i taket eller tas ur drift.
* **Hålla dörrarna öppna för framtida applikationer:**
  * Genom att separera **Nättopologi (`grid`)**, **Aktörer (`agents`)** och **Marknadsmotor (`market`)** – och från steg 3 även **Omvärldsdata (`inputs`)** – kan systemet stegvis byggas ut till:
    * Fler marknader: **Intraday** och Svenska kraftnäts **stödtjänster/balansmarknader (FCR, aFRR, mFRR)**.
    * Fler tillgångstyper: **Batterilager (BESS)**, småskalig vattenkraft och hybridparker (Sol + Batteri).
    * **Backtesting & Live Paper Trading:** Testa egna budstrategier mot faktisk historisk och daglig data från Nord Pool, ENTSO-E, Svenska kraftnät och vädertjänster.

---

## 3. Arkitektur & Moduler

```text
elbud/
├── elbud/
│   ├── grid/
│   │   └── cables.py          # Elområden (SE1-SE4) samt enskilda fysiska kablar & snitt
│   ├── agents/
│   │   ├── system.py          # Makro: alla kraftslag och all förbrukning i SE1–SE4 + väderindata
│   │   ├── small_producer.py  # Mikro: en enskild producent och dess budkurva
│   │   └── strategies.py      # Utbytbara Budstrategier (Day-Ahead) & Styrstrategier (Real-Time)
│   └── market/
│       ├── curve.py           # BidBlock: ett pris/volym-steg (en budkurva = en lista av BidBlock)
│       ├── clearing.py        # Börsmotor (LP-baserad marknadsclearing med dualpriser)
│       ├── imbalance.py       # Systemets obalansmarknad & realtids-obalanspriser i SE1–SE4
│       └── settlement.py      # Ekonomisk avräkning & utvärdering av budstrategier
├── demo.py                    # Körbart exempel som visar priser, kabelflöden, obalans & strategitävling
└── pyproject.toml             # Projektinfo och beroenden (numpy, scipy, rich)
```

### Designprinciper
1. **Modularitet:** En producent vet bara hur den själv skapar en budkurva utifrån sin prognos och sina kostnader. Börsmotorn vet bara hur man korsar budkurvor och respekterar kablarnas max-MW.
2. **Transparens:** Alla antaganden (effekt, vattenvärde, temperaturkänslighet, kabelkapacitet) är tydliga och lätta att justera eller ersätta med riktig data/modeller.
3. **Skalbarhet:** Från en enstaka timme på Day-Ahead till rullande dygns- och årssimuleringar.

### Kom igång
```bash
pip install -e .   # installerar elbud samt numpy, scipy och rich (gärna i en virtuell miljö)
python demo.py
```

---

## 4. Referensbibliotek, Modeller & Datakällor (Inspiration & Verktygslåda)

Principen i **Elbud** är att skriva själva kärnan (marknadsmotorn och budoptimeraren) själva så att varje ekvation är begriplig och transparent, men ta inspiration och hjälp av branschens bästa öppna verktyg och datakällor:

### A. Marknads- & Nätmodellering (Systemperspektivet SE1–SE4)
* **[PyPSA](https://pypsa.org/) (Python for Power System Analysis) & PyPSA-Eur:** Referensarkitektur för hur elsystem delas upp i `Bus` (elområde), `Generator` (kraftverk), `StorageUnit` (magasin/batteri), `Load` (förbrukning) och `Link` (kablar/snitt).
* **SINTEF EMPS (Samkjøringsmodellen) & Balmorel:** De klassiska nordiska modellerna för hur **vattenvärde (Water Value)** i SE1/SE2 och Norge beräknas utifrån magasinsfyllnadsgrad, årstid och bränslepriser på kontinenten.

### B. Matematisk Budoptimering (Producentens perspektiv)
* **[CVXPY](https://www.cvxpy.org/) / [Pyomo](https://www.pyomo.org/) + `HiGHS`:** Modelleringsspråk för konvex och linjär/stokastisk optimering över 24 timmar (96 kvartar) och många väder-/prisscenarier.
* **DTU Energy Markets Group (Jalal Kazempour & Pierre Pinson):** Akademisk referens för *Optimal Offering Strategies in Nordic Electricity Markets* – Newsvendor-kvantiler, prisberoende budkurvor på Day-Ahead och bi-level-optimering (*Price Taker* vs. *Price Maker*).

### C. Fysikaliska Tillgångsmodeller (Från väder till MW)
* **[`windpowerlib`](https://windpowerlib.readthedocs.io/):** Innehåller riktiga effektkurvor (Power Curves) för kommersiella vindkraftverk (Vestas, Enercon, Siemens Gamesa) och omvandlar vind vid 10 m till navhöjd och faktisk MW.
* **[`pvlib`](https://pvlib-python.readthedocs.io/):** Branschstandard för solkraftsmodellering utifrån koordinater, solinstrålning, panellutning, temperatur och växelriktar-clipping.

### D. Öppna Svenska & Nordiska Datakällor
* **`entsoe-py` (ENTSO-E Transparency Platform):** Faktiska spotpriser, produktion per kraftslag i SE1–SE4, kabelflöden och UMM:er (avbrott på kablar och reaktorer).
* **eSett Open Data API:** Svenska kraftnäts/eSetts öppna REST-API (ingen API-nyckel krävs) för faktiska **obalanspriser** och volymer i SE1–SE4 per kvart/timme.
* **Open-Meteo Ensemble API:** Gratis historiska väderdata samt **ensemble-prognoser** (50 väderscenarier från ECMWF/ICON) för att räkna ut sanna osäkerhetsfördelningar (P10–P90).

---

## 5. Färdplan (Steg för steg)

- [x] **Steg 1 – Day-Ahead Grundmotor:** Elområden (SE1–SE4), fysiska kablar (med stöd för avbrott/flaskhalsar), svenska kraftslag, enskild producent med optimal kvantilkurva och LP-baserad marknadsclearing.
- [x] **Steg 2 – Obalansavräkning & Utvärdering av Budstrategier:** Simulera vad som händer under leveranstimmen när faktisk produktion avviker från prognosen och jämför intäkter mellan naiv och optimal budgivning.
- [ ] **Steg 3 – Riktig Data & Kalibrering:** Hämta faktiska väderdata, produktionsdata per kraftslag, överföringskapaciteter och priser för att kalibrera och validera regionmodellen.
- [ ] **Steg 4 – Interaktiv Visualisering:** Grafiskt gränssnitt för att se Merit Order-kurvor, flöden på kablarna och den lilla producentens budkurva i realtid.
- [ ] **Steg 5 – Nya Tillgångar & Marknader:** Batterier (BESS), Intraday-justeringar och stödtjänster (FCR/mFRR).
