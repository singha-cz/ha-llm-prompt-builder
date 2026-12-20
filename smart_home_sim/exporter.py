"""Serializace logu do CSV / JSON (formát Home Assistantu) a souhrnná statistika."""

from __future__ import annotations

import csv
import hashlib
import json
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path

from config import ENTITY_ROOM, State
from environment import Event
from inhabitant import DayPlan, Timeline

WEEKDAYS_CS = ["po", "út", "st", "čt", "pá", "so", "ne"]


def to_datetime(start: datetime, t: int) -> datetime:
    return start + timedelta(seconds=t)


def sorted_events(events: list[Event]) -> list[Event]:
    """Chronologické pořadí; při shodném čase rozhoduje pořadí vzniku (kauzalita)."""
    return sorted(events, key=lambda e: (e.t, e.seq))


def event_records(events: list[Event], start: datetime) -> list[dict]:
    """Události jako slovníky (např. pro pandas DataFrame); `day` je pořadí dne od 1."""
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
    """Deterministické ID kontextu (HA používá 26 znaků ULID); stejný seed → stejné ID."""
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
    """Skutečný průběh stavů obyvatele (ground truth) jako (začátek, konec, stav, den)."""
    out = []
    segs = [s for s in timeline.segments if s.start_s < end_s]
    for i, seg in enumerate(segs):
        stop = segs[i + 1].start_s if i + 1 < len(segs) else end_s
        if stop > seg.start_s:
            out.append((seg.start_s, min(stop, end_s), seg.state, seg.plan.day if seg.plan else None))
    return out


def write_states_csv(timeline: Timeline, start: datetime, end_s: int, path: Path) -> None:
    """Ground truth stavů pro vyhodnocení detekce (co obyvatel skutečně dělal)."""
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["start", "end", "state"])
        for a, b, state, _ in state_intervals(timeline, end_s):
            writer.writerow(
                [to_datetime(start, a).strftime("%Y-%m-%d %H:%M:%S"), to_datetime(start, b).strftime("%Y-%m-%d %H:%M:%S"), state.value]
            )


def _hhmm(seconds_of_day: float) -> str:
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


def summarize(events: list[Event], plans: list[DayPlan], start: datetime) -> str:
    lines: list[str] = []
    total = len(events)
    lines.append(f"Vygenerováno událostí: {total}")

    def block(title: str, counter: Counter) -> None:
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
