"""Virtuální byt: stavy entit, kauzální generování událostí, model osvětlenosti a teploty."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

from config import (
    COFFEE_ENTITY,
    DOOR_ENTITY,
    ENV,
    LIGHT_ENTITY,
    LOCK_ENTITY,
    LUX_ENTITY,
    MOTION_ENTITY,
    NOISE,
    TEMP_ENTITY,
    TV_ENTITY,
    State,
)
from inhabitant import DAY_S, DayPlan, Segment


@dataclass(frozen=True)
class Event:
    """Změna stavu entity. `t` je v sekundách od začátku simulace, `seq` drží kauzální pořadí."""

    t: int
    seq: int
    entity_id: str
    state: str
    attributes: dict = field(default_factory=dict)


class Clock:
    """Kurzor času uvnitř jednoho podintervalu [a, b). Události jdou po sobě s malými rozestupy."""

    def __init__(self, rng: random.Random, a: int, b: int) -> None:
        """Nastaví hranice podintervalu a počáteční čas posune o malý náhodný odstup od jeho začátku."""
        self.rng = rng
        self.a = a
        self.b = b
        self.t = a + rng.randint(0, max(0, min(20, (b - a) // 4)))

    def now(self) -> int:
        """Vrátí aktuální čas oříznutý do rozsahu podintervalu."""
        return min(max(self.t, self.a), self.b - 1)

    def tick(self, lo: int = 1, hi: int = 5) -> int:
        """Posune čas o náhodný krok v rozmezí `lo` až `hi` sekund a vrátí nový čas."""
        self.t += self.rng.randint(lo, hi)
        return self.now()


def daylight_window(day_of_year: int, latitude_deg: float) -> tuple[float, float]:
    """Východ a západ slunce v minutách místního času (astronomická aproximace)."""
    decl = math.radians(23.44) * math.sin(2 * math.pi * (284 + day_of_year) / 365)
    lat = math.radians(latitude_deg)
    cos_w0 = max(-1.0, min(1.0, -math.tan(lat) * math.tan(decl)))
    half_day_min = math.degrees(math.acos(cos_w0)) / 15 * 60
    return ENV.solar_noon_min - half_day_min, ENV.solar_noon_min + half_day_min


class Home:
    """Stav všech entit bytu. Událost vznikne jen při skutečné změně stavu."""

    def __init__(self, rng: random.Random, noise: float, plans: list[DayPlan], start_doy: int) -> None:
        """Připraví výchozí stav všech entit, plány dnů a pomocné proměnné simulace."""
        self.rng = rng
        self.noise = noise
        self.plans = plans
        self.start_doy = start_doy
        self.events: list[Event] = []
        self._seq = 0
        self.state: dict[str, str] = {
            **{e: "off" for e in MOTION_ENTITY.values()},
            **{e: "off" for e in LIGHT_ENTITY.values()},
            DOOR_ENTITY: "closed",
            LOCK_ENTITY: "locked",
            COFFEE_ENTITY: "off",
            TV_ENTITY: "off",
        }
        self.motion_deadline: dict[str, int | None] = {room: None for room in MOTION_ENTITY}
        self.forgotten: list[str] = []
        self.pending: list[tuple[int, str, str, dict]] = []
        self.coffee_done: dict[int, bool] = {}
        self.extra_coffee_done: dict[int, bool] = {}
        self.guests_present = 0
        self.room_of_resident: str | None = "bedroom"
        self.vent_until: int | None = None
        self.temperature = 20.0
        self.reported_temp: float | None = None
        self.reported_lux: int | None = None

    # ── Základní operace ──────────────────────────────────────────────────────

    def emit(self, t: int, entity: str, state: str, attributes: dict | None = None) -> bool:
        """Nastaví entitě nový stav a zaznamená událost. Když se stav nemění, vrátí False."""
        if entity in self.state and self.state[entity] == state:
            return False
        self.state[entity] = state
        self.events.append(Event(t, self._seq, entity, state, attributes or {}))
        self._seq += 1
        return True

    def plan_for(self, t: int) -> DayPlan:
        """Vrátí plán dne, do kterého spadá čas `t`."""
        return self.plans[min(max(t // DAY_S, 0), len(self.plans) - 1)]

    def natural_lux(self, t: int) -> float:
        """Spočítá osvětlenost bytu denním světlem v čase `t` podle výšky slunce a oblačnosti."""
        plan = self.plan_for(t)
        sunrise, sunset = daylight_window(self.start_doy + t // DAY_S, ENV.latitude_deg)
        minute = (t % DAY_S) / 60
        if not sunrise < minute < sunset:
            return 0.0
        return ENV.indoor_lux_peak * plan.cloudiness * math.sin(math.pi * (minute - sunrise) / (sunset - sunrise))

    def is_dark(self, t: int) -> bool:
        """Zjistí, jestli je denního světla tak málo, že je potřeba svítit."""
        return self.natural_lux(t) < ENV.dark_threshold_lux

    @staticmethod
    def brightness(t: int, room: str, state: State, party: bool) -> int:
        """Určí jas rozsvíceného světla podle denní doby, místnosti, fáze dne a probíhajícího večírku."""
        hour = (t % DAY_S) / 3600
        if party:
            return 100
        if state is State.SLEEP:
            return 20
        if hour >= 22 or hour < 6:
            return 30
        if state is State.EVENING_LEISURE and room == "livingroom":
            return 60
        return 80

    # ── Světla a pohyb ────────────────────────────────────────────────────────

    def light_on(self, t: int, room: str, state: State, party: bool = False) -> None:
        """Rozsvítí světlo v místnosti, pokud je zhasnuté a obyvatel zrovna nespí v ložnici."""
        entity = LIGHT_ENTITY.get(room)
        if entity is None or self.state[entity] == "on":
            return
        if state is State.SLEEP and room == "bedroom":
            return
        self.emit(t, entity, "on", {"brightness": self.brightness(t, room, state, party)})

    def light_off(self, t: int, room: str) -> None:
        """Zhasne světlo v místnosti a vyřadí ji ze seznamu zapomenutých světel."""
        entity = LIGHT_ENTITY.get(room)
        if entity is not None:
            self.emit(t, entity, "off")
        if room in self.forgotten:
            self.forgotten.remove(room)

    def leave_room(self, clock: Clock, room: str, state: State) -> None:
        """Obyvatel opouští místnost: zhasne (pokud nezapomene) a pohybový senzor časem spadne."""
        entity = LIGHT_ENTITY.get(room)
        if entity is not None and self.state[entity] == "on" and self.guests_present == 0:
            p_forget = NOISE.forget_light_base + NOISE.forget_light_gain * self.noise
            if self.rng.random() < p_forget:
                if room not in self.forgotten:
                    self.forgotten.append(room)
            else:
                self.light_off(clock.tick(1, 3), room)
        if room in MOTION_ENTITY:
            self.motion_deadline[room] = clock.now() + self.rng.randint(*ENV.motion_timeout_s)
        if room == "livingroom" and self.state[TV_ENTITY] != "off" and state is not State.EVENING_LEISURE:
            self.emit(clock.tick(1, 3), TV_ENTITY, "off")

    def motion(self, t: int, room: str, until: int) -> None:
        """Aktivuje pohybový senzor místnosti a jeho vypnutí odloží nejméně do času `until`."""
        if room not in MOTION_ENTITY:
            return
        self.emit(t, MOTION_ENTITY[room], "on", {"room": room})
        current = self.motion_deadline[room]
        self.motion_deadline[room] = until if current is None else max(current, until)

    def flush_motion(self, limit: int, inclusive: bool) -> None:
        """Vypne pohybové senzory, kterým do zadané hranice vypršel termín vypnutí."""
        for room, deadline in self.motion_deadline.items():
            if deadline is not None and (deadline <= limit if inclusive else deadline < limit):
                self.emit(deadline, MOTION_ENTITY[room], "off", {"room": room})
                self.motion_deadline[room] = None

    def flush_pending(self, limit: int, inclusive: bool) -> None:
        """Odložené události (vypnutí kávovaru, časovač TV). Žádná jiná akce s nimi nekoliduje."""
        due = [p for p in self.pending if (p[0] <= limit if inclusive else p[0] < limit)]
        self.pending = [p for p in self.pending if p not in due]
        for t, entity, state, attrs in sorted(due, key=lambda p: p[0]):
            self.emit(t, entity, state, attrs)

    def enter_room(self, clock: Clock, room: str, state: State, b: int, party: bool) -> None:
        """Obyvatel vstoupí do místnosti: aktivuje pohybový senzor a za tmy rozsvítí."""
        t = clock.tick(1, 4)
        self.motion(t, room, b + self.rng.randint(*ENV.motion_timeout_s))
        if room in self.forgotten:
            self.forgotten.remove(room)
        if self.is_dark(t):
            self.light_on(clock.tick(1, 3), room, state, party)

    # ── Dveře ─────────────────────────────────────────────────────────────────

    def leave_home(self, clock: Clock) -> None:
        """Vygeneruje odchod z bytu: pohyb v předsíni, vypnutí TV, odemčení, otevření a zavření dveří a zamčení."""
        self.motion(clock.tick(2, 8), "hallway", clock.now() + self.rng.randint(*ENV.motion_timeout_s))
        if self.state[TV_ENTITY] != "off":
            self.emit(clock.tick(1, 3), TV_ENTITY, "off")
        self.emit(clock.tick(5, 20), LOCK_ENTITY, "unlocked")
        self.emit(clock.tick(2, 6), DOOR_ENTITY, "open")
        self.emit(clock.tick(3, 10), DOOR_ENTITY, "closed")
        self.emit(clock.tick(5, 15), LOCK_ENTITY, "locked")
        self.motion_deadline["hallway"] = clock.now() + self.rng.randint(*ENV.motion_timeout_s)

    def arrive_home(self, clock: Clock, b: int) -> None:
        """Vygeneruje příchod domů: odemčení, otevření dveří, pohyb v předsíni, zavření a bez hostů i zamčení."""
        self.emit(clock.tick(0, 3), LOCK_ENTITY, "unlocked")
        self.emit(clock.tick(2, 6), DOOR_ENTITY, "open")
        self.motion(clock.tick(1, 3), "hallway", b + self.rng.randint(*ENV.motion_timeout_s))
        self.emit(clock.tick(3, 10), DOOR_ENTITY, "closed")
        if self.guests_present == 0:
            self.emit(clock.tick(3, 10), LOCK_ENTITY, "locked")

    # ── Hlavní krok ───────────────────────────────────────────────────────────

    def process(
        self,
        a: int,
        b: int,
        seg: Segment,
        prev_state: State,
        room_prev: str | None,
        room_new: str | None,
        still: bool,
    ) -> None:
        """Vygeneruje události podintervalu [a, b), ve kterém je obyvatel ve fázi dne `seg.state`."""
        rng = self.rng
        state = seg.state
        plan = seg.plan or self.plan_for(a)
        entered = state is not prev_state
        party = bool(plan.party_guests) and state is State.EVENING_LEISURE
        clock = Clock(rng, a, b)
        self.room_of_resident = room_new

        self.flush_pending(a, inclusive=True)
        self.flush_motion(a, inclusive=True)

        # Přechody fází dne, které spouštějí akce nezávisle na místnosti.
        if entered and state is State.NIGHT_ROUTINE:
            if self.state[TV_ENTITY] != "off":
                if rng.random() < NOISE.forget_tv_gain * self.noise:
                    off_at = clock.now() + rng.randint(*ENV.tv_sleep_timer_s)
                    self.pending.append((off_at, TV_ENTITY, "off", {"source": "sleep_timer"}))
                else:
                    self.emit(clock.tick(1, 5), TV_ENTITY, "off")
            # Úklid před spaním: zhasne vše kromě místnosti, kde je, a zapomenutých světel.
            for room in LIGHT_ENTITY:
                if room != room_prev and room not in self.forgotten and self.state[LIGHT_ENTITY[room]] == "on":
                    self.light_off(clock.tick(1, 4), room)
        if entered and state is State.SLEEP:
            self.light_off(clock.tick(5, 30), "bedroom")
        if entered and state is State.MORNING_ROUTINE and plan.ventilate:
            self.vent_until = a + rng.randint(10, 20) * 60

        # Pohyb obyvatele.
        if room_prev is not None and room_new is None:
            if room_prev != "hallway":
                self.leave_room(clock, room_prev, state)
            self.leave_home(clock)
        elif room_prev is None and room_new is not None:
            self.arrive_home(clock, b)
            if room_new != "hallway":
                self.leave_room(clock, "hallway", state)
                self.enter_room(clock, room_new, state, b, party)
        elif room_prev is not None and room_new is not None and room_prev != room_new:
            self.leave_room(clock, room_prev, state)
            if "hallway" not in (room_prev, room_new):
                self.motion(clock.tick(2, 6), "hallway", clock.now() + rng.randint(*ENV.motion_timeout_s))
            self.enter_room(clock, room_new, state, b, party)
        elif room_new is not None:
            if not still:
                self.motion(clock.tick(0, 30), room_new, b + rng.randint(*ENV.motion_timeout_s))
            light = LIGHT_ENTITY.get(room_new)
            if light is not None:
                if self.state[light] == "off" and self.is_dark(clock.now()) and not (state is State.SLEEP):
                    self.light_on(clock.tick(1, 10), room_new, state, party)
                elif (
                    self.state[light] == "on"
                    and self.natural_lux(clock.now()) > 2.5 * ENV.dark_threshold_lux
                    and rng.random() < 0.25
                ):
                    self.light_off(clock.tick(1, 10), room_new)
            if entered and state is State.MORNING_ROUTINE and room_new == "bedroom" and self.is_dark(a):
                self.light_on(clock.tick(10, 40), "bedroom", state)

        # Spotřebiče.
        if room_new == "kitchen":
            self._coffee(clock, plan, state)
        if room_new == "livingroom" and self.state[TV_ENTITY] == "off" and not plan.party_guests:
            tv_allowed = state is State.EVENING_LEISURE and plan.watch_tv
            if plan.anomaly == "sick_day" and state is State.AFTERNOON_HOME:
                tv_allowed = True
            if tv_allowed and rng.random() < 0.6:
                self.emit(clock.tick(5, 40), TV_ENTITY, "playing", {"media_content_type": "tvshow"})

        if plan.party_guests:
            self._party(clock, plan, state, a, b)

        self.flush_pending(b, inclusive=False)
        self.flush_motion(b, inclusive=False)
        self._update_sensors(a, b, state, plan, clock)

    def _coffee(self, clock: Clock, plan: DayPlan, state: State) -> None:
        """Zapne kávovar na ranní nebo odpolední kávu a naplánuje jeho automatické vypnutí."""
        if state is State.MORNING_ROUTINE and not plan.skip_coffee and not self.coffee_done.get(plan.day):
            if self.rng.random() < 0.7:
                self.coffee_done[plan.day] = True
                on_at = clock.tick(5, 40)
                self.emit(on_at, COFFEE_ENTITY, "on", {"source": "manual"})
                off_at = on_at + self.rng.randint(*ENV.coffee_duration_s)
                self.pending.append((off_at, COFFEE_ENTITY, "off", {"source": "auto_off"}))
        elif (
            plan.extra_coffee_s is not None
            and state in (State.AFTERNOON_HOME, State.EVENING_LEISURE)
            and clock.now() >= plan.extra_coffee_s
            and not self.extra_coffee_done.get(plan.day)
        ):
            self.extra_coffee_done[plan.day] = True
            on_at = clock.tick(5, 40)
            self.emit(on_at, COFFEE_ENTITY, "on", {"source": "manual"})
            self.pending.append((on_at + self.rng.randint(*ENV.coffee_duration_s), COFFEE_ENTITY, "off", {"source": "auto_off"}))

    def _party(self, clock: Clock, plan: DayPlan, state: State, a: int, b: int) -> None:
        """Simuluje příchody a odchody hostů na večírek a jejich pohyb a svícení po bytě."""
        rng = self.rng
        last_departure = plan.party_guests[-1][1]
        for arrive, depart in plan.party_guests:
            if a <= arrive < b:
                clock.t = max(clock.t, arrive)
                if self.guests_present == 0:
                    self.emit(clock.tick(0, 2), LOCK_ENTITY, "unlocked")
                    self.emit(clock.tick(5, 30), TV_ENTITY, "playing", {"media_content_type": "music"})
                self.emit(clock.tick(2, 5), DOOR_ENTITY, "open")
                self.motion(clock.tick(1, 3), "hallway", clock.now() + rng.randint(*ENV.motion_timeout_s))
                self.emit(clock.tick(5, 25), DOOR_ENTITY, "closed")
                self.guests_present += 1
            if a <= depart < b:
                clock.t = max(clock.t, depart)
                self.motion(clock.tick(0, 2), "hallway", clock.now() + rng.randint(*ENV.motion_timeout_s))
                self.emit(clock.tick(5, 20), DOOR_ENTITY, "open")
                self.emit(clock.tick(5, 20), DOOR_ENTITY, "closed")
                self.guests_present = max(0, self.guests_present - 1)
                if depart == last_departure:
                    self.emit(clock.tick(5, 15), LOCK_ENTITY, "locked")
                    self.emit(clock.tick(10, 60), TV_ENTITY, "off")
        if self.guests_present > 0:
            for room in ("livingroom", "kitchen", "bathroom", "hallway"):
                if rng.random() < 0.5:
                    t = clock.tick(1, 20)
                    self.motion(t, room, b + rng.randint(*ENV.motion_timeout_s))
                    if self.is_dark(t):
                        self.light_on(clock.tick(1, 3), room, state, party=True)
                elif room == "bathroom" and self.room_of_resident != "bathroom" and rng.random() < 0.7:
                    self.light_off(clock.tick(1, 20), room)

    # ── Environmentální senzory ───────────────────────────────────────────────

    def outdoor_temp(self, t: int) -> float:
        """Vrátí venkovní teplotu v čase `t` podle denního cyklu a odchylky daného dne."""
        plan = self.plan_for(t)
        minute = (t % DAY_S) / 60
        diurnal = math.sin(2 * math.pi * (minute - 9 * 60) / 1440)  # maximum kolem 15:00
        return ENV.outdoor_mean_c + plan.outdoor_offset_c + ENV.outdoor_amplitude_c * diurnal

    def _target_temp_c(self, state: State, plan: DayPlan) -> float:
        """Vrátí žádanou teplotu termostatu podle fáze dne a případné dovolené."""
        if state is State.AWAY_WORK:
            return ENV.setpoint_vacation_c if plan.anomaly == "vacation" else ENV.setpoint_away_c
        if state is State.SLEEP:
            return ENV.setpoint_night_c
        return ENV.setpoint_day_c

    def _update_sensors(self, a: int, b: int, state: State, plan: DayPlan, clock: Clock) -> None:
        """Po minutách nasimuluje vývoj vnitřní teploty a nahlásí teplotu a osvětlenost, když se změní nad práh."""
        rng = self.rng
        setpoint = self._target_temp_c(state, plan)
        minutes = max(1, round((b - a) / 60))
        for i in range(minutes):
            t = a + i * 60
            t_out = self.outdoor_temp(t)
            loss = ENV.loss_coeff_per_min
            if self.vent_until is not None and t < self.vent_until:
                loss += ENV.vent_loss_coeff_per_min
            d_temp = -loss * (self.temperature - t_out)
            # Proporcionální termostat: výkon topení roste s odchylkou od žádané teploty.
            d_temp += min(ENV.heating_max_c_per_min, ENV.heating_gain_per_min * max(0.0, setpoint - self.temperature))
            d_temp += 0.004 * self.guests_present
            self.temperature += d_temp * (b - a) / 60 / minutes
        measured = self.temperature + rng.gauss(0, 0.03)
        t_report = clock.tick(1, 30)
        if self.reported_temp is None or abs(measured - self.reported_temp) >= ENV.temp_report_c:
            self.reported_temp = round(measured, 1)
            self.events.append(
                Event(t_report, self._seq, TEMP_ENTITY, f"{self.reported_temp:.1f}", {"unit_of_measurement": "°C"})
            )
            self._seq += 1

        lux = self.natural_lux(t_report)
        if self.state[LIGHT_ENTITY["livingroom"]] == "on":
            lux += ENV.lamp_lux * 0.8
        lux = max(0, round(lux + rng.gauss(0, 1.5)))
        last = self.reported_lux
        if last is None or abs(lux - last) >= max(ENV.lux_report_abs, ENV.lux_report_rel * last):
            self.reported_lux = lux
            self.events.append(Event(t_report, self._seq, LUX_ENTITY, str(lux), {"unit_of_measurement": "lx"}))
            self._seq += 1
