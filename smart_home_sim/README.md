# Simulátor chytré domácnosti

Simulační jádro semestrální práce z předmětu Modelování a simulace (MOSM) a validační prostředí pro diplomovou práci. Simulátor modeluje denní rutinu jednoho obyvatele bytu a generuje časovou řadu změn stavů IoT senzorů a chytrých zařízení ve formátu kompatibilním s Home Assistantem. Výstup slouží jako vstup pro detekci vzorů chování a návrh automatizací pomocí LLM (viz `main.py` v kořeni repozitáře).

Simulace běží jen na standardní knihovně Pythonu 3.10+. Matplotlib je potřeba pouze pro volitelné grafy, pandas a Jupyter jen pro notebook.

## Rychlý start

```bash
cd smart_home_sim

# Běžná simulace 7 dní
python run_sim.py --days 7 --profile worker --seed 42 --output output_regular.csv

# Simulace s vysokým šumem
python run_sim.py --days 7 --noise-level 0.35 --seed 42 --output output_noisy.csv

# Simulace s anomálií (nemoc)
python run_sim.py --days 7 --anomaly sick_day --seed 42 --output output_anomaly.csv

# Tři srovnávací experimenty pro zprávu (CSV + JSON + grafy)
python run_sim.py --experiment exp1 --seed 42 --format both --plot
python run_sim.py --experiment exp2 --seed 42 --format both --plot
python run_sim.py --experiment exp3 --seed 42 --format both --plot
```

## Notebook

Pro experimentování je pohodlnější notebook [simulator.ipynb](simulator.ipynb). Volá stejné funkce jako CLI, takže pro stejný seed dává stejné výsledky.

```bash
cd smart_home_sim
pip install -r requirements.txt
jupyter notebook simulator.ipynb
```

Parametry se mění v jediné buňce **Parametry** (`DAYS`, `PROFILE`, `NOISE_LEVEL`, `ANOMALY`, `SEED`…); proměnná `EXPERIMENT` je přepíše předvolbou `exp1`–`exp3`. Pak stačí spustit notebook znovu. Notebook obsahuje tyto sekce:

- ověření generátoru pseudonáhodných čísel (frekvenční test, sériový test a autokorelace) a ověření normálního rozdělení časů probuzení;
- přehled dnů (časy probuzení, odchodu, návratu a usnutí, počty událostí);
- statistiky událostí podle domény, místnosti a entity;
- log událostí vybraného dne (`SHOW_DAY`) s filtrem na entity (`SHOW_ENTITIES`);
- grafy: fáze dne po dnech, trajektorie systému (fáze dne a lokalizace obyvatele), události podle hodiny, probuzení a usnutí, teplota a osvětlenost během dne;
- přechodovou matici místností pro zvolenou fázi dne;
- srovnání experimentů `exp1`–`exp3` (tabulka metrik, časové osy fází dne a graf vlivu šumu na časy a nepravidelnosti);
- export CSV/JSON do `outputs/`, volitelně i vstupu pro `main.py` (`EXPORT_FOR_PROMPT = True`).

Notebook je v repozitáři uložený bez výstupů; vzniknou po spuštění.

## Parametry CLI

| Parametr         | Výchozí              | Popis                                                                    |
| ---------------- | -------------------- | ------------------------------------------------------------------------ |
| `--days`         | `7`                  | počet simulovaných dní (1–366)                                           |
| `--step-minutes` | `5`                  | diskrétní časový krok simulace v minutách (1–30)                         |
| `--profile`      | `worker`             | profil harmonogramu: `worker`, `home_office`, `student`                  |
| `--noise-level`  | `0.1`                | míra náhodných odchylek 0.0–1.0                                          |
| `--anomaly`      | `none`               | anomální den: `none`, `sick_day`, `party`, `vacation`                    |
| `--anomaly-day`  | náhodný pracovní den | pořadí anomálního dne od 1                                               |
| `--seed`         | náhodný (vypíše se)  | seed generátoru pro reprodukovatelnost                                   |
| `--format`       | `csv`                | výstupní formát: `csv`, `json`, `both`                                   |
| `--output`       | `output`             | cesta k výstupu; přípona `.csv`/`.json` se doplní podle formátu          |
| `--start-date`   | `2026-11-16`         | datum prvního dne (pondělí)                                              |
| `--experiment`   | –                    | předvolba `exp1`, `exp2`, `exp3`; explicitně zadané parametry ji přebijí |
| `--plot`         | vypnuto              | uloží grafy PNG (vyžaduje matplotlib)                                    |

Datum startu je pevné, ne dnešní, aby stejný seed dával stejný log i v jiný den.

## Experimenty

| Experiment | Nastavení                        | Účel                                     |
| ---------- | -------------------------------- | ---------------------------------------- |
| `exp1`     | `worker`, šum 0.05, bez anomálie | referenční čistý týden                   |
| `exp2`     | `worker`, šum 0.8, bez anomálie  | robustnost detekce vůči nepravidelnostem |
| `exp3`     | `worker`, šum 0.10, `sick_day`   | schopnost odhalit jeden anomální den     |

Pro srovnání mezi experimenty použij stejný `--seed`. Se stejným seedem se exp1 a exp2 každý den odchýlí od průměru stejným směrem a liší se jen velikostí odchylky, proto má exp2 šum 0.8: při nižším šumu je rozdíl za týden téměř neviditelný.

## Model

### Stavový automat obyvatele

Den obyvatele se skládá z fází, které jsou stavy konečného automatu a jdou v pevném cyklu `SLEEP → MORNING_ROUTINE → AWAY_WORK → AFTERNOON_HOME → EVENING_LEISURE → NIGHT_ROUTINE → SLEEP`. Model je semi-markovský a má dvě vrstvy.

**Denní plán.** Na začátku každého dne se z normálních rozdělení navzorkují kotevní časy přechodů (probuzení, odchod, návrat, začátek večera, večerní rutina, délka večerní rutiny). Parametry μ a σ závisí na profilu a typu dne, například probuzení pracujícího ve všední den má μ = 6:45 a σ = 15 min. Šum rozšiřuje rozptyl podle vztahu σ_eff = σ · (1 + 2 · noise_level). Navzorkované časy se pak opraví tak, aby šly po sobě a každá fáze dne trvala aspoň 10 minut (ranní rutina 25 minut). Mezi usnutím a probuzením je vynuceno nejméně 5 hodin spánku, takže po večírku se další ráno vstává později.

O víkendu fáze `AWAY_WORK` chybí a časy jsou posunuté. Profil `home_office` pracuje doma a v poledne s pravděpodobností 0.6 odchází na krátkou pochůzku; `student` má pozdější a rozptýlenější časy.

**Pohyb po bytě.** V každém kroku se lokalizace obyvatele (místnost, ve které se nachází) vybírá Markovovým řetězcem s přechodovou maticí závislou na aktuální fázi dne:

P = p_stay · I + (1 − p_stay) · W,

kde W obsahuje znormalizované váhy cílových místností dané fáze dne (ráno převažuje koupelna a kuchyň, večer obývák). Pravděpodobnost setrvání `p_stay` je zadaná pro krok 5 minut a pro jiný krok se přepočítá na p_stay^(krok/5), takže chování nezávisí na diskretizaci. Šum přimíchává do W rovnoměrné rozdělení (náhodný pohyb). Explicitní matici vrací `inhabitant.transition_matrix()`.

### Generování událostí

Událost vzniká jen při skutečné změně stavu entity. Uvnitř kroku dostanou události sekundový posun a drží kauzální pořadí:

- pohyb v místnosti → rozsvícení, je-li pod prahem osvětlenosti; po odchodu zhasnutí a pád pohybového senzoru po 90–150 s;
- odchod: `lock unlocked → front_door open → front_door closed → lock locked`, příchod obdobně;
- kávovar se zapíná jen během ranní rutiny v kuchyni a po 3–6 minutách se sám vypne;
- TV běží ve večerním odpočinku a vypíná se při přechodu do večerní rutiny;
- přechod mezi místnostmi vede přes chodbu (pohyb na `motion_hallway`).

Šum navíc zvyšuje pravděpodobnost zapomenutého světla (zůstane svítit, i když obyvatel odejde z bytu), nočních cest na WC, vynechané kávy, večera bez TV a zapomenuté TV, kterou vypne až časovač.

### Environmentální veličiny

- `sensor.illuminance` (obývák): denní světlo jako sinusovka mezi východem a západem slunce pro 50° s. š. a dané datum, násobená denní oblačností, plus příspěvek rozsvíceného světla. Zapisuje se při změně o víc než 10 % (nejméně 5 lx).
- `sensor.indoor_temperature`: model prvního řádu (Newtonovo ochlazování k venkovní teplotě s denním průběhem) a proporcionální termostat s žádanou teplotou 21,5 °C přes den, 19 °C v noci a 18,5 °C při nepřítomnosti. Ranní větrání teplotu dočasně sníží. Zapisuje se při změně aspoň o 0,15 °C.

### Anomálie

| Anomálie   | Projev                                                                                                                                                                  |
| ---------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `sick_day` | žádný odchod, vstávání o 1,5 h později, víc času v ložnici a koupelně, TV přes den, odpolední káva, častější noční cesty na WC                                          |
| `party`    | 3–5 skupin hostů přichází večer, opakované otevírání dveří při odemčeném zámku, hudba, světla na 100 %, pohyb ve všech místnostech, večerka po odchodu posledních hostů |
| `vacation` | odjezd v 5:50, celý den nikdo doma, termostat v útlumu, návrat kolem 23:00                                                                                              |

## Výstupy

**CSV** (`--format csv`):

```csv
timestamp,entity_id,state,attributes
2026-11-16 07:43:30,lock.smart_lock,unlocked,{}
2026-11-16 07:43:35,binary_sensor.front_door,open,{}
2026-11-16 07:43:39,binary_sensor.front_door,closed,{}
2026-11-16 07:43:50,lock.smart_lock,locked,{}
```

**JSON** (`--format json`) má tvar stavových objektů Home Assistantu (`entity_id`, `state`, `attributes`, `last_changed`, `last_updated`, `context`) a přímo ho načte `load_from_json` v `main.py`. Časy jsou v místním čase simulace, i když nesou příponu `Z`.

**Ground truth** `<output>_states.csv` se zapisuje vždy a obsahuje skutečný průběh fází dne obyvatele. Slouží k vyhodnocení, jak přesně LLM vzory odhalilo.

**Grafy** (`--plot`): `<output>_states.png` (fáze dne po dnech), `<output>_hourly.png` (události podle hodiny dne), `<output>_wake_sleep.png` (čas probuzení a usnutí).

Po dokončení simulace se vypíše souhrn: počet událostí podle domény, místnosti, entity a dne, včetně časů probuzení, odchodu a usnutí.

## Napojení na prompt builder

```bash
cd smart_home_sim
python run_sim.py --experiment exp3 --seed 42 --format json --output ../ha_monitoring_data.json
cd ..
python main.py
```

`main.py` načte JSON jako záložní zdroj (když neexistuje databáze HA). Spojité senzory teploty a osvětlenosti nejsou v `RELEVANT_ENTITIES`, aby nezahlcovaly prompt. Pozor: příkaz přepíše stávající `ha_monitoring_data.json`.

## Struktura

```text
smart_home_sim/
├── README.md
├── requirements.txt     # jen volitelné závislosti (matplotlib, pandas, jupyter)
├── simulator.ipynb      # notebook pro experimentování a podklady do zprávy
├── run_sim.py           # CLI, hlavní smyčka simulace
├── config.py            # profily, časová okna, přechodové matice, parametry prostředí a šumu, experimenty
├── inhabitant.py        # denní plán, časová osa fází dne, Markovův řetězec místností
├── environment.py       # entity bytu, kauzální generování událostí, model světla a teploty
├── exporter.py          # CSV / JSON / ground truth, přehled dnů, souhrnná statistika
├── plot.py              # volitelné grafy (vracejí Figure, CLI je ukládá do PNG)
├── rng_tests.py         # testy generátoru pseudonáhodných čísel a ověření rozdělení
└── tests/test_sim.py    # unittest
```

## Testy

```bash
python -m unittest discover smart_home_sim/tests
```

Testy ověřují reprodukovatelnost (stejný seed dává bajtově shodný CSV i JSON), monotónní časovou osu, zápis jen při změně stavu entity, pořadí operací se zámkem a dveřmi, absenci pohybu při nepřítomnosti, kávovar mimo noc, víkend bez odchodu do práce, chování anomálního dne, stochastičnost přechodových matic, růst rozptylu se šumem a kompatibilitu JSON s `main.py`. Invarianty se kontrolují pro všechny kombinace profilů, anomálií a úrovní šumu.
