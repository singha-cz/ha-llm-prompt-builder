"""Model obyvatele: denní plán (gaussovské kotvy), stavový automat a Markovův řetězec místností."""

from __future__ import annotations

import bisect
import random
from dataclasses import dataclass, field
from datetime import date

from config import (
    ANOMALY_ROOM_MODELS,
    MIN_SEGMENT_MIN,
    MIN_SLEEP_MIN,
    MIN_STATE_MIN,
    NOISE,
    NOISE_SIGMA_GAIN,
    ROOM_MODELS,
    ROOMS,
    DaySchedule,
    Profile,
    RoomModel,
    State,
    TimeAnchor,
)

DAY_S = 86_400


@dataclass
class Segment:
    """Úsek časové osy, ve kterém je obyvatel v jedné fázi dne. Konec určuje začátek dalšího úseku."""

    start_s: int            # sekundy od začátku simulace
    state: State
    plan: "DayPlan | None"  # den, ke kterému úsek patří (None = noc před prvním dnem)


@dataclass
class DayPlan:
    """Navzorkovaný plán jednoho dne a příznaky, které z něj čte prostředí."""

    day: int
    date: date
    is_weekend: bool
    anomaly: str
    segments: list[Segment] = field(default_factory=list)
    night_trip_rate: float = 0.0           # očekávaný počet nočních cest na WC během spánku po tomto dni
    skip_coffee: bool = False
    ventilate: bool = False
    watch_tv: bool = True                  # večer se dívá na TV (jinak třeba čte)
    cloudiness: float = 1.0                # násobek denního světla (0.25 = zataženo, 1 = jasno)
    outdoor_offset_c: float = 0.0          # odchylka venkovní teploty dne od průměru
    extra_coffee_s: int | None = None      # odpolední káva/čaj (nemoc)
    party_guests: list[tuple[int, int]] = field(default_factory=list)  # (příchod, odchod) v s

    @property
    def is_anomaly(self) -> bool:
        """Zjistí, jestli je den anomální."""
        return self.anomaly != "none"

    def start_of(self, state: State) -> int | None:
        """Vrátí začátek fáze dne `state` v sekundách, nebo None, když ji plán neobsahuje."""
        for seg in self.segments:
            if seg.state is state:
                return seg.start_s
        return None


class Sampler:
    """Vzorkování kotevních časů se šumem. Drží jediný RNG simulace."""

    def __init__(self, rng: random.Random, noise: float) -> None:
        """Uloží sdílený generátor náhodných čísel a míru šumu."""
        self.rng = rng
        self.noise = noise

    def minutes(self, anchor: TimeAnchor) -> float:
        """Navzorkuje čas kotvy v minutách od půlnoci z normálního rozdělení, které šum rozšíří."""
        sigma = anchor.sigma_min * (1.0 + NOISE_SIGMA_GAIN * self.noise)
        return self.rng.gauss(anchor.mean_min, sigma)

    def at(self, day_start_s: int, anchor: TimeAnchor) -> int:
        """Vrátí čas kotvy v sekundách od začátku simulace pro den začínající v `day_start_s`."""
        return day_start_s + round(self.minutes(anchor) * 60)

    def uniform_s(self, day_start_s: int, lo_min: float, hi_min: float) -> int:
        """Vrátí náhodný čas dne, rovnoměrně rozložený mezi `lo_min` a `hi_min` minutami od půlnoci."""
        return day_start_s + round(self.rng.uniform(lo_min, hi_min) * 60)


def _enforce_order(points: list[tuple[int, State]], not_before: int, min_gap_s: int) -> list[tuple[int, State]]:
    """Vynutí rostoucí pořadí kotev s minimálním odstupem (gaussovský šum by je mohl přeházet)."""
    fixed: list[tuple[int, State]] = []
    prev, gap = not_before, 0
    for t, state in points:
        t = max(t, prev + gap)
        fixed.append((t, state))
        prev, gap = t, max(min_gap_s, MIN_STATE_MIN.get(state, 0) * 60)
    return fixed


def sample_day_plan(
    sampler: Sampler,
    profile: Profile,
    day: int,
    day_date: date,
    anomaly: str,
    prev_sleep_s: int,
    step_s: int,
) -> DayPlan:
    """Navzorkuje plán dne `day` (0 = první simulovaný den)."""
    rng = sampler.rng
    noise = sampler.noise
    d0 = day * DAY_S
    is_weekend = day_date.weekday() >= 5
    sched: DaySchedule = profile.weekend if is_weekend else profile.workday
    plan = DayPlan(day=day, date=day_date, is_weekend=is_weekend, anomaly=anomaly)

    min_gap_s = max(MIN_SEGMENT_MIN * 60, step_s)
    not_before = max(prev_sleep_s + MIN_SLEEP_MIN * 60, d0 + 4 * 3600)

    points: list[tuple[int, State]] = []
    if anomaly == "sick_day":
        base = profile.workday
        wake = sampler.at(d0, TimeAnchor(base.wake.mean_min + 90, 30))
        points = [
            (wake, State.MORNING_ROUTINE),
            (wake + round(rng.gauss(60, 20) * 60), State.AFTERNOON_HOME),
            (sampler.at(d0, TimeAnchor(17 * 60 + 30, 30)), State.EVENING_LEISURE),
            (night := sampler.at(d0, TimeAnchor(21 * 60 + 30, 20)), State.NIGHT_ROUTINE),
            (night + round(rng.gauss(25, 8) * 60), State.SLEEP),
        ]
        if rng.random() < 0.6:
            plan.extra_coffee_s = sampler.uniform_s(d0, 14 * 60, 16 * 60)
    elif anomaly == "vacation":
        wake = sampler.at(d0, TimeAnchor(5 * 60 + 15, 10))
        leave = sampler.at(d0, TimeAnchor(5 * 60 + 50, 10))
        back = sampler.at(d0, TimeAnchor(23 * 60, 20))
        night = back + round(rng.uniform(10, 20) * 60)
        points = [
            (wake, State.MORNING_ROUTINE),
            (leave, State.AWAY_WORK),
            (back, State.AFTERNOON_HOME),
            (night, State.NIGHT_ROUTINE),
            (night + round(rng.uniform(15, 25) * 60), State.SLEEP),
        ]
    else:
        wake = sampler.at(d0, sched.wake)
        points.append((wake, State.MORNING_ROUTINE))
        if sched.home_from is not None:
            points.append((sampler.at(d0, sched.home_from), State.AFTERNOON_HOME))
        if sched.leave is not None and sched.back is not None and rng.random() < sched.away_prob:
            leave = sampler.at(d0, sched.leave)
            back = leave + round(sampler.minutes(sched.back) * 60) if sched.back_is_duration else sampler.at(d0, sched.back)
            points.append((leave, State.AWAY_WORK))
            points.append((back, State.AFTERNOON_HOME))
        if anomaly == "party":
            # Večírek začíná až po návratu domů (při velkém šumu se může návrat opozdit).
            home_since = _enforce_order(points, not_before, min_gap_s)[-1][0]
            evening = max(sampler.at(d0, TimeAnchor(18 * 60 + 30, 20)), home_since + 15 * 60)
            first_guest_min = max(19 * 60, (evening - d0) / 60 + 15)
            groups = rng.randint(3, 5)
            arrivals = sorted(sampler.uniform_s(d0, first_guest_min, first_guest_min + 120) for _ in range(groups))
            departures = sorted(
                max(a + 3600, sampler.uniform_s(d0, 23 * 60, 25 * 60 + 30)) for a in arrivals
            )
            plan.party_guests = list(zip(arrivals, departures))
            night = departures[-1] + round(rng.uniform(10, 25) * 60)
            points += [
                (evening, State.EVENING_LEISURE),
                (night, State.NIGHT_ROUTINE),
                (night + round(rng.uniform(15, 30) * 60), State.SLEEP),
            ]
        else:
            night = sampler.at(d0, sched.night)
            points += [
                (sampler.at(d0, sched.evening), State.EVENING_LEISURE),
                (night, State.NIGHT_ROUTINE),
                (night + round(sampler.minutes(sched.sleep) * 60), State.SLEEP),
            ]

    # Pořadí fází dne je dané cyklem automatu (pořadím v seznamu); časy se jen opraví na rostoucí.
    for t, state in _enforce_order(points, not_before, min_gap_s):
        plan.segments.append(Segment(t, state, plan))

    plan.night_trip_rate = NOISE.night_trip_base + NOISE.night_trip_gain * noise
    if anomaly == "sick_day":
        plan.night_trip_rate += 1.5
    plan.skip_coffee = rng.random() < NOISE.skip_coffee_base + NOISE.skip_coffee_gain * noise
    plan.ventilate = anomaly != "vacation" and rng.random() < NOISE.ventilate_base + NOISE.ventilate_gain * noise
    plan.watch_tv = rng.random() > NOISE.skip_tv_base + NOISE.skip_tv_gain * noise
    plan.cloudiness = rng.uniform(0.25, 1.0)
    plan.outdoor_offset_c = rng.gauss(0.0, 2.0)
    return plan


class Timeline:
    """Spojitá časová osa fází dne přes všechny dny."""

    def __init__(self, segments: list[Segment]) -> None:
        """Uloží úseky fází dne a připraví seznam jejich začátků pro binární vyhledávání."""
        self.segments = segments
        self._starts = [s.start_s for s in segments]

    def at(self, t: int) -> Segment:
        """Vrátí úsek fáze dne, do kterého spadá čas `t`."""
        i = bisect.bisect_right(self._starts, t) - 1
        return self.segments[max(i, 0)]

    def slices(self, a: int, b: int) -> list[tuple[int, int, Segment]]:
        """Rozdělí interval [a, b) na podintervaly podle hranic fází dne."""
        out: list[tuple[int, int, Segment]] = []
        i = max(bisect.bisect_right(self._starts, a) - 1, 0)
        t = a
        while t < b:
            seg = self.segments[i]
            nxt = self.segments[i + 1].start_s if i + 1 < len(self.segments) else b
            end = min(nxt, b)
            if end > t:
                out.append((t, end, seg))
            t = end
            i += 1
            if i >= len(self.segments):
                if t < b:
                    out.append((t, b, self.segments[-1]))
                break
        return out


def build_timeline(
    rng: random.Random,
    profile: Profile,
    start: date,
    days: int,
    noise: float,
    anomaly: str,
    anomaly_day: int | None,
    step_s: int,
) -> tuple[Timeline, list[DayPlan]]:
    """Navzorkuje plány všech dnů a spojí je do jedné časové osy (začíná spánkem o půlnoci)."""
    from datetime import timedelta

    sampler = Sampler(rng, noise)
    segments: list[Segment] = [Segment(0, State.SLEEP, None)]
    plans: list[DayPlan] = []
    prev_sleep = -7 * 3600  # předchozí večer cca v 17:00, aby první probuzení nebylo omezeno
    for day in range(days):
        day_anomaly = anomaly if (anomaly != "none" and day == anomaly_day) else "none"
        plan = sample_day_plan(sampler, profile, day, start + timedelta(days=day), day_anomaly, prev_sleep, step_s)
        plans.append(plan)
        segments.extend(plan.segments)
        prev_sleep = plan.segments[-1].start_s
    return Timeline(segments), plans


def pick_anomaly_day(rng: random.Random, start: date, days: int) -> int:
    """Výchozí anomální den: náhodný pracovní den (ne první, aby byl vidět kontrast s normálem)."""
    from datetime import timedelta

    candidates = [d for d in range(days) if (start + timedelta(days=d)).weekday() < 5]
    if len(candidates) > 1:
        candidates = candidates[1:]
    return rng.choice(candidates) if candidates else 0


def room_model(state: State, anomaly: str) -> RoomModel:
    """Vrátí model pohybu po místnostech pro fázi dne, u anomálního dne jeho upravenou variantu."""
    return ANOMALY_ROOM_MODELS.get(anomaly, {}).get(state, ROOM_MODELS[state])


def transition_matrix(state: State, anomaly: str = "none", noise: float = 0.0, step_min: float = 5.0) -> dict[str, dict[str, float]]:
    """Explicitní přechodová matice místností (pro dokumentaci a testy)."""
    model = room_model(state, anomaly)
    p_stay = model.p_stay ** (step_min / 5.0)
    eps = NOISE.random_move_gain * noise
    matrix: dict[str, dict[str, float]] = {}
    for src in ROOMS:
        row = {dst: 0.0 for dst in ROOMS}
        targets = {r: w for r, w in model.weights.items() if r != src}
        total = sum(targets.values())
        if total <= 0 or not model.weights:
            row[src] = 1.0
        else:
            row[src] = p_stay
            others = [r for r in ROOMS if r != src]
            for r in others:
                w = (1 - eps) * targets.get(r, 0.0) / total + eps / len(others)
                row[r] += (1 - p_stay) * w
        matrix[src] = row
    return matrix


class Inhabitant:
    """Lokalizace obyvatele v bytě. Místnost se mění Markovovým řetězcem podle aktuální fáze dne."""

    SLEEP_REF_S = 7.5 * 3600  # referenční délka noci pro přepočet frekvence nočních cest

    def __init__(self, rng: random.Random, noise: float) -> None:
        """Uloží generátor a míru šumu a obyvatele umístí do ložnice."""
        self.rng = rng
        self.noise = noise
        self.room: str | None = "bedroom"

    def next_room(self, seg: Segment, entered: bool, duration_s: int) -> tuple[str | None, bool]:
        """Vrátí (nová místnost, obyvatel je v klidu) pro podinterval délky `duration_s`."""
        rng = self.rng
        state = seg.state
        anomaly = seg.plan.anomaly if seg.plan else "none"
        model = room_model(state, anomaly)

        if state is State.AWAY_WORK:
            self.room = None
            return None, True

        if state is State.SLEEP:
            if entered:
                self.room = "bedroom"
            elif self.room == "bathroom":
                self.room = "bedroom"
            else:
                rate = seg.plan.night_trip_rate if seg.plan else NOISE.night_trip_base
                if rng.random() < rate * duration_s / self.SLEEP_REF_S:
                    self.room = "bathroom"
            return self.room, self.room == "bedroom"

        if entered and model.entry_room is not None and (state is not State.AFTERNOON_HOME or self.room is None):
            self.room = model.entry_room
            return self.room, False
        if self.room is None:  # návrat domů v jiné fázi dne než AFTERNOON_HOME
            self.room = model.entry_room or "hallway"
            return self.room, False

        p_stay = model.p_stay ** (duration_s / 300)
        if rng.random() < p_stay or not model.weights:
            return self.room, rng.random() < model.p_still

        eps = NOISE.random_move_gain * self.noise
        others = [r for r in ROOMS if r != self.room]
        targets = {r: model.weights.get(r, 0.0) for r in others}
        total = sum(targets.values())
        if total <= 0 or rng.random() < eps:
            self.room = rng.choice(others)
        else:
            self.room = rng.choices(others, weights=[targets[r] for r in others])[0]
        return self.room, False
