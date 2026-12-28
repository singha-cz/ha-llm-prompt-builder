"""Výchozí parametry simulace: profily obyvatele, časová okna, pravděpodobnosti a předvolby experimentů.

Všechny časy jsou v minutách od půlnoci daného dne (hodnota > 1440 znamená čas po půlnoci
následujícího dne, např. 1470 = 00:30).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class State(str, Enum):
    """Fáze dne obyvatele, tedy stavy konečného automatu, který jeho chování modeluje."""

    SLEEP = "SLEEP"
    MORNING_ROUTINE = "MORNING_ROUTINE"
    AWAY_WORK = "AWAY_WORK"
    AFTERNOON_HOME = "AFTERNOON_HOME"
    EVENING_LEISURE = "EVENING_LEISURE"
    NIGHT_ROUTINE = "NIGHT_ROUTINE"


# ── Byt ────────────────────────────────────────────────────────────────────────

ROOMS: list[str] = ["bedroom", "bathroom", "kitchen", "livingroom", "hallway"]

# Ložnice nemá pohybový senzor, chodba nemá chytré světlo.
MOTION_ENTITY: dict[str, str] = {
    "kitchen": "binary_sensor.motion_kitchen",
    "bathroom": "binary_sensor.motion_bathroom",
    "livingroom": "binary_sensor.motion_livingroom",
    "hallway": "binary_sensor.motion_hallway",
}
LIGHT_ENTITY: dict[str, str] = {
    "kitchen": "light.kitchen",
    "bathroom": "light.bathroom",
    "livingroom": "light.living_room",
    "bedroom": "light.bedroom",
}

DOOR_ENTITY = "binary_sensor.front_door"
LOCK_ENTITY = "lock.smart_lock"
COFFEE_ENTITY = "switch.coffee_maker"
TV_ENTITY = "media_player.living_room_tv"
TEMP_ENTITY = "sensor.indoor_temperature"
LUX_ENTITY = "sensor.illuminance"

# Přiřazení entit k místnostem (pro souhrnnou statistiku).
ENTITY_ROOM: dict[str, str] = {
    **{eid: room for room, eid in MOTION_ENTITY.items()},
    **{eid: room for room, eid in LIGHT_ENTITY.items()},
    DOOR_ENTITY: "hallway",
    LOCK_ENTITY: "hallway",
    COFFEE_ENTITY: "kitchen",
    TV_ENTITY: "livingroom",
    TEMP_ENTITY: "livingroom",
    LUX_ENTITY: "livingroom",
}


# ── Časová okna ────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class TimeAnchor:
    """Gaussovsky rozdělený čas (minuty od půlnoci) nebo délka trvání (minuty)."""

    mean_min: float
    sigma_min: float


@dataclass(frozen=True)
class DaySchedule:
    """Kotevní časy jednoho typu dne.

    `leave`/`back` popisují pobyt mimo domov. Když je `away_prob` < 1, pobyt nastane jen
    s danou pravděpodobností (např. polední pochůzka u home office). Při `back_is_duration`
    je `back` délka pobytu venku místo absolutního času návratu.
    """

    wake: TimeAnchor
    evening: TimeAnchor
    night: TimeAnchor
    sleep: TimeAnchor  # délka NIGHT_ROUTINE (minuty) – usnutí = začátek večerní rutiny + délka
    leave: TimeAnchor | None = None
    back: TimeAnchor | None = None
    away_prob: float = 1.0
    back_is_duration: bool = False
    # Začátek fáze AFTERNOON_HOME, pokud obyvatel ráno neodchází (víkend, home office).
    home_from: TimeAnchor | None = None


@dataclass(frozen=True)
class Profile:
    """Profil obyvatele: popis a denní harmonogram pro všední den a víkend."""

    name: str
    description: str
    workday: DaySchedule
    weekend: DaySchedule


_WEEKEND_COMMON = DaySchedule(
    wake=TimeAnchor(8 * 60 + 30, 40),
    home_from=TimeAnchor(10 * 60 + 30, 30),
    evening=TimeAnchor(19 * 60 + 30, 45),
    night=TimeAnchor(23 * 60 + 15, 30),
    sleep=TimeAnchor(25, 10),
)

PROFILES: dict[str, Profile] = {
    "worker": Profile(
        name="worker",
        description="Zaměstnanec s pevnou pracovní dobou mimo domov.",
        workday=DaySchedule(
            wake=TimeAnchor(6 * 60 + 45, 15),
            leave=TimeAnchor(7 * 60 + 45, 10),
            back=TimeAnchor(16 * 60 + 45, 25),
            evening=TimeAnchor(19 * 60, 30),
            night=TimeAnchor(22 * 60 + 30, 20),
            sleep=TimeAnchor(20, 8),
        ),
        weekend=_WEEKEND_COMMON,
    ),
    "home_office": Profile(
        name="home_office",
        description="Práce z domova, v poledne krátká pochůzka mimo byt.",
        workday=DaySchedule(
            wake=TimeAnchor(7 * 60 + 15, 20),
            home_from=TimeAnchor(8 * 60 + 15, 15),
            leave=TimeAnchor(12 * 60 + 15, 20),
            back=TimeAnchor(45, 15),
            away_prob=0.6,
            back_is_duration=True,
            evening=TimeAnchor(18 * 60 + 30, 30),
            night=TimeAnchor(22 * 60 + 45, 25),
            sleep=TimeAnchor(20, 8),
        ),
        weekend=_WEEKEND_COMMON,
    ),
    "student": Profile(
        name="student",
        description="Student s proměnlivým rozvrhem a pozdní večerkou.",
        workday=DaySchedule(
            wake=TimeAnchor(7 * 60 + 45, 30),
            leave=TimeAnchor(8 * 60 + 40, 25),
            back=TimeAnchor(15 * 60 + 30, 60),
            evening=TimeAnchor(19 * 60 + 30, 45),
            night=TimeAnchor(23 * 60 + 30, 30),
            sleep=TimeAnchor(25, 10),
        ),
        weekend=DaySchedule(
            wake=TimeAnchor(9 * 60 + 45, 50),
            home_from=TimeAnchor(11 * 60 + 15, 30),
            evening=TimeAnchor(20 * 60, 45),
            night=TimeAnchor(24 * 60 + 15, 40),
            sleep=TimeAnchor(25, 10),
        ),
    ),
}


# ── Pohyb po bytě (Markovův řetězec místností) ─────────────────────────────────

@dataclass(frozen=True)
class RoomModel:
    """Parametry přechodové matice místností pro jednu fázi dne.

    Matice vzniká jako P = p_stay·I + (1 − p_stay)·W, kde W je řádek vah cílových místností
    (bez aktuální místnosti, znormalizovaný). `p_stay` platí pro referenční krok 5 minut a pro
    jiný krok se přepočítá jako p_stay^(krok/5), aby chování nezáviselo na diskretizaci.
    """

    p_stay: float
    weights: dict[str, float]
    entry_room: str | None
    # Pravděpodobnost, že se obyvatel během kroku nehne (pohybový senzor pak může zhasnout).
    p_still: float = 0.2


ROOM_MODELS: dict[State, RoomModel] = {
    State.SLEEP: RoomModel(p_stay=1.0, weights={"bedroom": 1.0}, entry_room="bedroom", p_still=1.0),
    State.MORNING_ROUTINE: RoomModel(
        p_stay=0.55,
        weights={"bathroom": 0.35, "kitchen": 0.35, "bedroom": 0.15, "hallway": 0.10, "livingroom": 0.05},
        entry_room="bedroom",
        p_still=0.1,
    ),
    State.AWAY_WORK: RoomModel(p_stay=1.0, weights={}, entry_room=None, p_still=1.0),
    State.AFTERNOON_HOME: RoomModel(
        p_stay=0.70,
        weights={"kitchen": 0.40, "livingroom": 0.35, "bathroom": 0.10, "bedroom": 0.10, "hallway": 0.05},
        entry_room="hallway",
        p_still=0.25,
    ),
    State.EVENING_LEISURE: RoomModel(
        p_stay=0.85,
        weights={"livingroom": 0.70, "kitchen": 0.15, "bathroom": 0.10, "bedroom": 0.05},
        entry_room="livingroom",
        p_still=0.5,
    ),
    State.NIGHT_ROUTINE: RoomModel(
        p_stay=0.55,
        weights={"bathroom": 0.50, "bedroom": 0.40, "kitchen": 0.10},
        entry_room="bathroom",
        p_still=0.1,
    ),
}

# Úpravy modelů místností pro anomální dny (přepisují ROOM_MODELS pro danou fázi dne).
ANOMALY_ROOM_MODELS: dict[str, dict[State, RoomModel]] = {
    "sick_day": {
        State.MORNING_ROUTINE: RoomModel(
            p_stay=0.65,
            weights={"bathroom": 0.40, "kitchen": 0.30, "bedroom": 0.30},
            entry_room="bedroom",
            p_still=0.3,
        ),
        State.AFTERNOON_HOME: RoomModel(
            p_stay=0.75,
            weights={"bedroom": 0.40, "bathroom": 0.20, "kitchen": 0.20, "livingroom": 0.20},
            entry_room="bedroom",
            p_still=0.6,
        ),
        State.EVENING_LEISURE: RoomModel(
            p_stay=0.75,
            weights={"livingroom": 0.45, "bedroom": 0.25, "bathroom": 0.15, "kitchen": 0.15},
            entry_room="livingroom",
            p_still=0.6,
        ),
    },
    "party": {
        State.EVENING_LEISURE: RoomModel(
            p_stay=0.45,
            weights={"livingroom": 0.40, "kitchen": 0.35, "bathroom": 0.10, "hallway": 0.15},
            entry_room="kitchen",
            p_still=0.05,
        ),
    },
}

# Minimální délka jedné fáze dne (minuty); kratší segment by se při hrubém kroku ztratil.
MIN_SEGMENT_MIN = 10
# Delší minimum pro fáze, které nejdou rozumně zkrátit (hygiena, snídaně, oblékání).
MIN_STATE_MIN: dict[State, int] = {State.MORNING_ROUTINE: 25}
# Minimální délka spánku (minuty) mezi usnutím a dalším probuzením.
MIN_SLEEP_MIN = 5 * 60

# Kolikrát víc se roztáhne σ kotevních časů při noise_level = 1: σ_eff = σ·(1 + gain·noise).
NOISE_SIGMA_GAIN = 2.0


# ── Prostředí ──────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class EnvironmentConfig:
    """Parametry prostředí bytu: denní světlo, tepelný model, prahy hlášení senzorů a časování spotřebičů."""

    latitude_deg: float = 50.0          # zhruba střední Evropa
    solar_noon_min: float = 12 * 60     # místní čas slunečního poledne
    indoor_lux_peak: float = 450.0      # špičková denní osvětlenost v obýváku (jasno)
    dark_threshold_lux: float = 80.0    # pod touto hodnotou obyvatel rozsvítí
    lamp_lux: float = 180.0             # příspěvek light.living_room při 100 % jasu
    lux_report_rel: float = 0.10        # relativní změna nutná k zápisu illuminance
    lux_report_abs: float = 5.0         # minimální absolutní změna k zápisu illuminance

    setpoint_day_c: float = 21.5
    setpoint_night_c: float = 19.0
    setpoint_away_c: float = 18.5
    setpoint_vacation_c: float = 17.0
    heating_max_c_per_min: float = 0.03  # maximální výkon topení
    heating_gain_per_min: float = 0.04   # zesílení P regulátoru termostatu
    loss_coeff_per_min: float = 0.0006   # Newtonovo ochlazování k venkovní teplotě
    vent_loss_coeff_per_min: float = 0.015
    outdoor_mean_c: float = 4.0
    outdoor_amplitude_c: float = 3.5
    temp_report_c: float = 0.15         # hystereze zápisu teploty

    motion_timeout_s: tuple[int, int] = (90, 150)
    coffee_duration_s: tuple[int, int] = (180, 360)
    tv_sleep_timer_s: tuple[int, int] = (45 * 60, 120 * 60)


ENV = EnvironmentConfig()


@dataclass(frozen=True)
class NoiseModel:
    """Pravděpodobnosti náhodných odchylek jako lineární funkce noise_level ∈ [0, 1]."""

    forget_light_base: float = 0.005
    forget_light_gain: float = 0.20
    night_trip_base: float = 0.10      # očekávaný počet nočních cest na WC za noc
    night_trip_gain: float = 1.20
    skip_coffee_base: float = 0.03
    skip_coffee_gain: float = 0.35
    random_move_gain: float = 0.15     # podíl uniformního rozdělení v přechodové matici
    forget_tv_gain: float = 0.30
    skip_tv_base: float = 0.10         # pravděpodobnost večera bez TV
    skip_tv_gain: float = 0.30
    ventilate_base: float = 0.25
    ventilate_gain: float = 0.40


NOISE = NoiseModel()


# ── Předvolby experimentů pro zprávu ───────────────────────────────────────────

@dataclass(frozen=True)
class Experiment:
    """Předvolba experimentu: popis a hodnoty, kterými přepíše výchozí argumenty CLI."""

    description: str
    overrides: dict[str, object] = field(default_factory=dict)


EXPERIMENTS: dict[str, Experiment] = {
    "exp1": Experiment(
        "Běžný týdenní režim s nízkým šumem.",
        {"days": 7, "profile": "worker", "noise_level": 0.05, "anomaly": "none", "output": "output_exp1"},
    ),
    "exp2": Experiment(
        "Týden s vysokou mírou nepravidelností.",
        {"days": 7, "profile": "worker", "noise_level": 0.8, "anomaly": "none", "output": "output_exp2"},
    ),
    "exp3": Experiment(
        "Týden s jedním dnem, ve kterém nastala anomálie (nemoc).",
        {"days": 7, "profile": "worker", "noise_level": 0.10, "anomaly": "sick_day", "output": "output_exp3"},
    ),
}

ANOMALIES: list[str] = ["none", "sick_day", "party", "vacation"]
