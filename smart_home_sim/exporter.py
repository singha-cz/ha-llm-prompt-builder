"""Serializace logu do CSV / JSON (formát Home Assistantu) a souhrnná statistika."""

from __future__ import annotations

import csv
import hashlib
import json
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from config import COFFEE_ENTITY, DOOR_ENTITY, ENTITY_ROOM, LIGHT_ENTITY, MOTION_ENTITY, State
from environment import Event
from inhabitant import DayPlan, Timeline

if TYPE_CHECKING:
    from run_sim import SimResult

WEEKDAYS_CS = ["po", "út", "st", "čt", "pá", "so", "ne"]


def to_datetime(start: datetime, t: int) -> datetime:
    """Převede čas v sekundách od začátku simulace na datum a čas."""
    return start + timedelta(seconds=t)


def sorted_events(events: list[Event]) -> list[Event]:
    """Chronologické pořadí. Při shodném čase rozhoduje pořadí vzniku (kauzalita)."""
    return sorted(events, key=lambda e: (e.t, e.seq))


def event_records(events: list[Event], start: datetime) -> list[dict]:
    """Události jako slovníky (např. pro pandas DataFrame). Klíč `day` obsahuje pořadí dne od 1."""
    return [
        {
            "timestamp": to_datetime(start, ev.t),
            "day": ev.t // 86_400 + 1,
            "entity_id": ev.entity_id,
            "domain": ev.entity_id.split(".")[0],
            "room": ENTITY_ROOM.get(ev.entity_id, "?"),
            "state": ev.state,
            "attributes": ev.attributes,
        }
        for ev in events
    ]


def write_csv(events: list[Event], start: datetime, path: Path) -> None:
    """Zapíše události do CSV se sloupci timestamp, entity_id, state a attributes."""
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["timestamp", "entity_id", "state", "attributes"])
        for rec in event_records(events, start):
            writer.writerow([
                rec["timestamp"].strftime("%Y-%m-%d %H:%M:%S"),
                rec["entity_id"],
                rec["state"],
                json.dumps(rec["attributes"], ensure_ascii=False),
            ])


def _context_id(ev: Event) -> str:
    """Deterministické ID kontextu (HA používá 26 znaků ULID). Stejný seed → stejné ID."""
    raw = f"{ev.t}|{ev.seq}|{ev.entity_id}|{ev.state}".encode()
    return hashlib.sha1(raw).hexdigest()[:26].upper()


def write_json(events: list[Event], start: datetime, path: Path) -> None:
    """Seznam stavových objektů jako v HA (`entity_id`, `state`, `attributes`, `last_changed`)."""
    records = []
    for ev in events:
        ts = to_datetime(start, ev.t).strftime("%Y-%m-%dT%H:%M:%SZ")
        records.append(
            {
                "entity_id": ev.entity_id,
                "state": ev.state,
                "attributes": ev.attributes,
                "last_changed": ts,
                "last_updated": ts,
                "context": {"id": _context_id(ev), "user_id": None, "parent_id": None},
            }
        )
    path.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")


def state_intervals(timeline: Timeline, end_s: int) -> list[tuple[int, int, State, int | None]]:
    """Skutečný průběh fází dne obyvatele (ground truth) jako (začátek, konec, fáze, den)."""
    out = []
    segs = [s for s in timeline.segments if s.start_s < end_s]
    for i, seg in enumerate(segs):
        stop = segs[i + 1].start_s if i + 1 < len(segs) else end_s
        if stop > seg.start_s:
            out.append((seg.start_s, min(stop, end_s), seg.state, seg.plan.day if seg.plan else None))
    return out


def write_states_csv(timeline: Timeline, start: datetime, end_s: int, path: Path) -> None:
    """Ground truth fází dne pro vyhodnocení detekce (co obyvatel skutečně dělal)."""
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["start", "end", "state"])
        for a, b, state, _ in state_intervals(timeline, end_s):
            writer.writerow(
                [to_datetime(start, a).strftime("%Y-%m-%d %H:%M:%S"), to_datetime(start, b).strftime("%Y-%m-%d %H:%M:%S"), state.value]
            )


def _hhmm(seconds_of_day: float) -> str:
    """Naformátuje sekundy od půlnoci jako čas HH:MM."""
    minutes = round(seconds_of_day / 60)
    return f"{minutes // 60 % 24:02d}:{minutes % 60:02d}"


def day_overview(plans: list[DayPlan], events: list[Event]) -> list[dict]:
    """Přehled dnů: klíčové časy plánu (HH:MM, None = nenastalo) a počty událostí."""
    per_day = Counter(e.t // 86_400 for e in events)
    behavior_per_day = Counter(e.t // 86_400 for e in events if not e.entity_id.startswith("sensor."))
    rows = []
    for plan in plans:
        d0 = plan.day * 86_400

        def at(t: int | None) -> str | None:
            """Převede absolutní čas na HH:MM v rámci dne. Hodnotu None nechá beze změny."""
            return _hhmm(t - d0) if t is not None else None

        leave = plan.start_of(State.AWAY_WORK)
        back = next(
            (s.start_s for s in plan.segments if leave is not None and s.start_s > leave and s.state is not State.AWAY_WORK),
            None,
        )
        rows.append({
            "day": plan.day + 1,
            "date": plan.date,
            "weekday": WEEKDAYS_CS[plan.date.weekday()],
            "weekend": plan.is_weekend,
            "anomaly": plan.anomaly,
            "wake": at(plan.start_of(State.MORNING_ROUTINE)),
            "leave": at(leave),
            "back": at(back),
            "sleep": at(plan.start_of(State.SLEEP)),
            "events": per_day.get(plan.day, 0),
            "behavior_events": behavior_per_day.get(plan.day, 0),
        })
    return rows


def state_at(events: list[Event], entity: str, t: int) -> str | None:
    """Stav entity v čase t (sekundy od začátku simulace). Když entita do té doby nemá žádnou událost, vrátí None."""
    value = None
    for e in events:
        if e.t > t:
            break
        if e.entity_id == entity:
            value = e.state
    return value


def _forgotten_lights(events: list[Event], end_s: int, min_s: int) -> int:
    """Kolikrát svítilo světlo aspoň `min_s` sekund v místnosti bez pohybu, zatímco byl obyvatel jinde.

    Odchod pozná podle pohybu v jiné místnosti nebo otevření vchodových dveří, takže nepočítá
    obyvatele, který jen dlouho nehybně sedí. Každé rozsvícení se počítá nanejvýš jednou.
    """
    count = 0
    for room, light in LIGHT_ENTITY.items():
        motion = MOTION_ENTITY.get(room)
        elsewhere = {m for r, m in MOTION_ENTITY.items() if r != room} | {DOOR_ENTITY}
        light_on = motion_on = counted = left = False
        idle_since: int | None = None
        for e in [*events, None]:
            t = e.t if e is not None else end_s
            if idle_since is not None and left and not counted and t - idle_since >= min_s:
                count += 1
                counted = True
            if e is None:
                break
            if e.entity_id in elsewhere:
                left = left or (idle_since is not None and e.state in ("on", "open"))
                continue
            if e.entity_id == light:
                light_on = e.state == "on"
                counted = counted and light_on
            elif e.entity_id == motion:
                motion_on = e.state == "on"
            else:
                continue
            if light_on and not motion_on:
                if idle_since is None:
                    idle_since, left = e.t, False
            else:
                idle_since, left = None, False
    return count


def irregularities(res: "SimResult") -> dict[str, int]:
    """Nepravidelnosti chování za celou simulaci, spočítané jen z událostí (to, co uvidí i detekce).

    - `night_motion`: aktivace pohybových senzorů během spánku (bez prvních a posledních 10 minut);
    - `forgotten_lights`: světlo svítí aspoň 30 minut v místnosti bez pohybu, obyvatel je jinde;
    - `lights_3am`: noci, kdy ve 3:00 svítilo nějaké světlo;
    - `days_without_coffee`: dny bez zapnutí kávovaru.
    """
    days = len(res.plans)
    sleep_spans = [(a + 600, b - 600) for a, b, s, _ in state_intervals(res.timeline, res.end_s) if s is State.SLEEP]
    motion = set(MOTION_ENTITY.values())
    coffee_days = {e.t // 86_400 for e in res.events if e.entity_id == COFFEE_ENTITY and e.state == "on"}
    return {
        "night_motion": sum(
            1 for e in res.events
            if e.entity_id in motion and e.state == "on" and any(a <= e.t < b for a, b in sleep_spans)
        ),
        "forgotten_lights": _forgotten_lights(res.events, res.end_s, 30 * 60),
        "lights_3am": sum(
            1 for d in range(1, days)
            if any(state_at(res.events, light, d * 86_400 + 3 * 3600) == "on" for light in LIGHT_ENTITY.values())
        ),
        "days_without_coffee": days - len(coffee_days),
    }


def summarize(events: list[Event], plans: list[DayPlan], start: datetime) -> str:
    """Sestaví textový přehled událostí v členění podle domény, místnosti, entity a dne."""
    lines: list[str] = []
    total = len(events)
    lines.append(f"Vygenerováno událostí: {total}")

    def block(title: str, counter: Counter) -> None:
        """Přidá do přehledu blok s počty a podíly událostí seřazenými od nejčetnějších."""
        lines.append(f"\n{title}")
        width = max((len(str(k)) for k in counter), default=0)
        for key, n in counter.most_common():
            share = 100 * n / total if total else 0
            lines.append(f"  {str(key):<{width}}  {n:>6}  ({share:4.1f} %)")

    block("Podle domény:", Counter(e.entity_id.split(".")[0] for e in events))
    block("Podle místnosti:", Counter(ENTITY_ROOM.get(e.entity_id, "?") for e in events))
    block("Podle entity:", Counter(e.entity_id for e in events))

    lines.append("\nPodle dne:")
    for row in day_overview(plans, events):
        tag = f"   [anomálie: {row['anomaly']}]" if row["anomaly"] != "none" else ""
        times = f"vstává {row['wake']}" if row["wake"] is not None else ""
        times += f", odchází {row['leave']}" if row["leave"] is not None else ", doma"
        times += f", usíná {row['sleep']}" if row["sleep"] is not None else ""
        lines.append(f"  {row['date'].isoformat()} ({row['weekday']})  {row['events']:>5} událostí   {times}{tag}")
    return "\n".join(lines)
