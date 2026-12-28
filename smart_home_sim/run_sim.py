"""CLI entry point stochastického simulátoru chytré domácnosti.

Příklad:
    python run_sim.py --days 7 --profile worker --seed 42 --format both --output output_regular.csv
"""

from __future__ import annotations

import argparse
import random
import sys
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from config import ANOMALIES, EXPERIMENTS, PROFILES, State
from environment import Event, Home
from exporter import sorted_events, summarize, write_csv, write_json, write_states_csv
from inhabitant import DAY_S, DayPlan, Inhabitant, Timeline, build_timeline, pick_anomaly_day

DEFAULTS: dict[str, object] = {
    "days": 7,
    "step_minutes": 5,
    "profile": "worker",
    "noise_level": 0.1,
    "anomaly": "none",
    "anomaly_day": None,
    "seed": None,
    "format": "csv",
    "output": "output",
    "start_date": "2026-11-16",
}


@dataclass
class SimConfig:
    """Parametry jednoho běhu simulace."""

    days: int = 7
    step_minutes: int = 5
    profile: str = "worker"
    noise_level: float = 0.1
    anomaly: str = "none"
    anomaly_day: int | None = None  # 1 = první simulovaný den; None = náhodný pracovní den
    seed: int = 0
    start_date: date = date(2026, 11, 16)


@dataclass
class SimResult:
    """Výsledek simulace: události, plány dnů, časová osa fází a trajektorie obyvatele."""

    config: SimConfig
    events: list[Event]
    plans: list[DayPlan]
    timeline: Timeline
    start: datetime
    end_s: int
    anomaly_day_index: int | None
    # Trajektorie lokalizace obyvatele: (čas změny, místnost); None = mimo domov.
    rooms: list[tuple[int, str | None]] = field(default_factory=list)


def simulate(cfg: SimConfig) -> SimResult:
    """Spustí simulaci. Veškerá náhodnost jde z jednoho RNG inicializovaného seedem."""
    rng = random.Random(cfg.seed)
    profile = PROFILES[cfg.profile]
    step_s = cfg.step_minutes * 60

    anomaly_idx: int | None = None
    if cfg.anomaly != "none":
        if cfg.anomaly_day is not None:
            anomaly_idx = cfg.anomaly_day - 1
        else:
            anomaly_idx = pick_anomaly_day(rng, cfg.start_date, cfg.days)

    timeline, plans = build_timeline(
        rng, profile, cfg.start_date, cfg.days, cfg.noise_level, cfg.anomaly, anomaly_idx, step_s
    )
    inhabitant = Inhabitant(rng, cfg.noise_level)
    home = Home(rng, cfg.noise_level, plans, cfg.start_date.timetuple().tm_yday)

    end_s = cfg.days * DAY_S
    prev_state = State.SLEEP
    rooms: list[tuple[int, str | None]] = [(0, inhabitant.room)]
    t = 0
    while t < end_s:
        t1 = min(t + step_s, end_s)
        for a, b, seg in timeline.slices(t, t1):
            entered = seg.state is not prev_state
            room_prev = inhabitant.room
            room_new, still = inhabitant.next_room(seg, entered, b - a)
            home.process(a, b, seg, prev_state, room_prev, room_new, still)
            if room_new != rooms[-1][1]:
                rooms.append((a, room_new))
            prev_state = seg.state
        t = t1

    events = [e for e in sorted_events(home.events) if e.t < end_s]
    start = datetime.combine(cfg.start_date, datetime.min.time())
    return SimResult(cfg, events, plans, timeline, start, end_s, anomaly_idx, rooms)


def build_parser() -> argparse.ArgumentParser:
    """Sestaví parser argumentů příkazové řádky."""
    p = argparse.ArgumentParser(description="Stochastický simulátor chování obyvatele chytré domácnosti.")
    p.add_argument("--experiment", choices=sorted(EXPERIMENTS), help="předvolba experimentu; explicitní argumenty ji přebijí")
    p.add_argument("--days", type=int, help="počet simulovaných dní (výchozí 7)")
    p.add_argument("--step-minutes", type=int, help="diskrétní časový krok v minutách (výchozí 5)")
    p.add_argument("--profile", choices=sorted(PROFILES), help="profil denního harmonogramu (výchozí worker)")
    p.add_argument("--noise-level", type=float, help="míra náhodných odchylek 0.0–1.0 (výchozí 0.1)")
    p.add_argument("--anomaly", choices=ANOMALIES, help="anomální den (výchozí none)")
    p.add_argument("--anomaly-day", type=int, help="pořadí anomálního dne od 1 (výchozí náhodný pracovní den)")
    p.add_argument("--seed", type=int, help="seed generátoru; bez něj se vygeneruje a vypíše")
    p.add_argument("--format", choices=["csv", "json", "both"], help="výstupní formát (výchozí csv)")
    p.add_argument("--output", help="cesta k výstupu; přípona se doplní podle formátu (výchozí output)")
    p.add_argument("--start-date", help="datum prvního dne YYYY-MM-DD (výchozí 2026-11-16, pondělí)")
    p.add_argument("--plot", action="store_true", help="uloží grafy PNG (vyžaduje matplotlib)")
    return p


def resolve_args(ns: argparse.Namespace) -> dict[str, object]:
    """Výchozí hodnoty ← předvolba experimentu ← explicitně zadané argumenty."""
    values = dict(DEFAULTS)
    if ns.experiment:
        values.update(EXPERIMENTS[ns.experiment].overrides)
    for key in DEFAULTS:
        given = getattr(ns, key)
        if given is not None:
            values[key] = given
    return values


def validate(values: dict[str, object], parser: argparse.ArgumentParser) -> None:
    """Ověří rozsahy a formát argumentů a při chybě ukončí program hláškou parseru."""
    if not 1 <= int(values["days"]) <= 366:
        parser.error("--days musí být 1–366")
    if not 1 <= int(values["step_minutes"]) <= 30:
        parser.error("--step-minutes musí být 1–30")
    if not 0.0 <= float(values["noise_level"]) <= 1.0:
        parser.error("--noise-level musí být v intervalu 0.0–1.0")
    day = values["anomaly_day"]
    if day is not None and not 1 <= int(day) <= int(values["days"]):
        parser.error("--anomaly-day musí ležet v rozsahu simulovaných dní")
    try:
        date.fromisoformat(str(values["start_date"]))
    except ValueError:
        parser.error("--start-date musí mít formát YYYY-MM-DD")


def output_base(output: str) -> Path:
    """Vrátí cestu k výstupu bez přípony .csv nebo .json, kterou pak doplní zvolený formát."""
    path = Path(output)
    return path.with_suffix("") if path.suffix.lower() in (".csv", ".json") else path


def main(argv: list[str] | None = None) -> int:
    """Vstupní bod CLI: zpracuje argumenty, spustí simulaci a uloží výstupy."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    parser = build_parser()
    ns = parser.parse_args(argv)
    values = resolve_args(ns)
    validate(values, parser)

    seed = values["seed"]
    if seed is None:
        seed = random.SystemRandom().randrange(2**31)
    cfg = SimConfig(
        days=int(values["days"]),
        step_minutes=int(values["step_minutes"]),
        profile=str(values["profile"]),
        noise_level=float(values["noise_level"]),
        anomaly=str(values["anomaly"]),
        anomaly_day=int(values["anomaly_day"]) if values["anomaly_day"] is not None else None,
        seed=int(seed),
        start_date=date.fromisoformat(str(values["start_date"])),
    )

    if ns.experiment:
        print(f"Experiment {ns.experiment}: {EXPERIMENTS[ns.experiment].description}")
    print(
        f"Parametry: dní={cfg.days}, krok={cfg.step_minutes} min, profil={cfg.profile}, "
        f"šum={cfg.noise_level}, anomálie={cfg.anomaly}, seed={cfg.seed}, start={cfg.start_date}"
    )

    result = simulate(cfg)

    base = output_base(str(values["output"]))
    base.parent.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    fmt = str(values["format"])
    if fmt in ("csv", "both"):
        path = base.with_name(base.name + ".csv")
        write_csv(result.events, result.start, path)
        written.append(path)
    if fmt in ("json", "both"):
        path = base.with_name(base.name + ".json")
        write_json(result.events, result.start, path)
        written.append(path)
    states_path = base.with_name(base.name + "_states.csv")
    write_states_csv(result.timeline, result.start, result.end_s, states_path)
    written.append(states_path)

    if ns.plot:
        try:
            import matplotlib

            matplotlib.use("Agg")  # bez okna, jen ukládání do PNG
            import plot
        except ImportError as exc:
            print(f"\nGrafy nelze vykreslit, chybí matplotlib ({exc}). Nainstaluj ho: pip install matplotlib")
        else:
            written.extend(plot.save_all(result, base))

    print()
    print(summarize(result.events, result.plans, result.start))
    print("\nZapsané soubory:")
    for path in written:
        print(f"  {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
