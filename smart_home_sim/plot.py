"""Volitelné grafy pro zprávu a notebook (matplotlib). Simulace sama tenhle modul nepotřebuje.

Funkce `plot_*` vracejí `Figure` a nic neukládají. V notebooku se zobrazí samy, v CLI je
uloží `save_all`. Backend si volí volající (CLI nastavuje Agg, notebook inline).
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING

import matplotlib.pyplot as plt
from matplotlib.figure import Figure
from matplotlib.patches import Patch
from matplotlib.ticker import MaxNLocator

from config import LUX_ENTITY, ROOMS, TEMP_ENTITY, State
from exporter import WEEKDAYS_CS, irregularities, state_intervals

if TYPE_CHECKING:
    from run_sim import SimResult

DAY_S = 86_400

# Kategorická paleta v pevném pořadí (validovaná na CVD odstup pro sousední dvojice).
SURFACE = "#fcfcfb"
TEXT_PRIMARY = "#0b0b0b"
TEXT_SECONDARY = "#52514e"
GRID = "#e2e1dc"
STATE_COLORS: dict[State, str] = {
    State.SLEEP: "#2a78d6",
    State.MORNING_ROUTINE: "#eb6834",
    State.AWAY_WORK: "#1baf7a",
    State.AFTERNOON_HOME: "#eda100",
    State.EVENING_LEISURE: "#e87ba4",
    State.NIGHT_ROUTINE: "#6D0083",
}
STATE_LABELS: dict[State, str] = {
    State.SLEEP: "spánek",
    State.MORNING_ROUTINE: "ranní rutina",
    State.AWAY_WORK: "mimo domov",
    State.AFTERNOON_HOME: "doma přes den",
    State.EVENING_LEISURE: "večerní odpočinek",
    State.NIGHT_ROUTINE: "příprava na spánek",
}
SERIES_1 = "#2a78d6"
SERIES_2 = "#eb6834"
SERIES_3 = "#1baf7a"
# Úrovně osy y v grafu trajektorie místností (zdola nahoru); None = mimo domov.
ROOM_LEVELS: list[str | None] = [None, *reversed(ROOMS)]
ROOM_LABELS: dict[str | None, str] = {
    None: "mimo domov",
    "bedroom": "ložnice",
    "bathroom": "koupelna",
    "kitchen": "kuchyň",
    "livingroom": "obývák",
    "hallway": "chodba",
}
IRREGULARITY_LABELS = {
    "night_motion": "noční pohyb",
    "forgotten_lights": "zapomenutá světla",
    "days_without_coffee": "dny bez kávy",
}
HOUR_TICKS = range(0, 25, 2)
# Pevný levý okraj grafu fází dne (palce), aby byly grafy pod sebou zarovnané bez ohledu na popisky dní.
STATES_LEFT_IN = 0.95


def _style(ax: plt.Axes, grid_axis: str = "x") -> None:
    """Nastaví grafu barvu pozadí, skryje rámeček a vykreslí mřížku v zadané ose."""
    ax.set_facecolor(SURFACE)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(GRID)
    ax.tick_params(colors=TEXT_SECONDARY, length=0)
    ax.grid(axis=grid_axis, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)


def _hour_axis(ax: plt.Axes) -> None:
    """Nastaví osu x na rozsah 0–24 hodin s popisky hodin."""
    ax.set_xlim(0, 24)
    ax.set_xticks(list(HOUR_TICKS), [f"{h}:00" for h in HOUR_TICKS])


def _state_legend(ax: plt.Axes) -> None:
    """Přidá nad graf legendu s barvami fází dne."""
    handles = [Patch(facecolor=STATE_COLORS[s], label=STATE_LABELS[s]) for s in State]
    ax.legend(
        handles=handles, ncol=6, frameon=False, loc="lower left", bbox_to_anchor=(0, 1.0),
        fontsize=8.5, labelcolor=TEXT_SECONDARY, handlelength=1.2, columnspacing=1.2,
    )


def _day_label(result: "SimResult", day: int, sep: str = " ") -> str:
    """Vrátí popisek dne s dnem v týdnu a datem, u anomálního dne i s názvem anomálie."""
    plan = result.plans[day]
    label = f"{WEEKDAYS_CS[plan.date.weekday()]} {plan.date.day}. {plan.date.month}."
    return f"{label}{sep}({plan.anomaly})" if plan.is_anomaly else label


def _day_states(result: "SimResult", day: int) -> list[tuple[float, float, State]]:
    """Úseky fází dne v rámci jednoho dne (0-based) v hodinách od půlnoci."""
    d0, d1 = day * DAY_S, (day + 1) * DAY_S
    out = []
    for a, b, state, _ in state_intervals(result.timeline, result.end_s):
        lo, hi = max(a, d0), min(b, d1)
        if hi > lo:
            out.append(((lo - d0) / 3600, (hi - d0) / 3600, state))
    return out


def plot_states(result: "SimResult", title: str | None = None) -> Figure:
    """Časová osa fází dne obyvatele po dnech (ground truth)."""
    days = len(result.plans)
    fig, ax = plt.subplots(figsize=(11, 0.55 * days + 1.8), facecolor=SURFACE)
    _style(ax)
    for day in range(days):
        for lo, hi, state in _day_states(result, day):
            ax.broken_barh(
                [(lo, hi - lo)], (days - 1 - day - 0.36, 0.72),
                facecolors=STATE_COLORS[state], edgecolor=SURFACE, linewidth=2,
            )
    _hour_axis(ax)
    labels = [_day_label(result, d, sep="\n") for d in reversed(range(days))]
    ax.set_yticks(range(days), labels, color=TEXT_PRIMARY)
    ax.set_title(title or "Fáze dne obyvatele po dnech", loc="left", color=TEXT_PRIMARY, fontsize=12, pad=28)
    _state_legend(ax)
    fig.tight_layout()
    fig.subplots_adjust(left=STATES_LEFT_IN / fig.get_figwidth())
    return fig


def _clip_steps(steps: list[tuple[int, object]], lo: int, hi: int) -> list[tuple[int, int, object]]:
    """Schodovitou funkci danou body změn (čas, hodnota) ořízne na okno [lo, hi) jako úseky (od, do, hodnota)."""
    out = []
    for i, (t, value) in enumerate(steps):
        end = steps[i + 1][0] if i + 1 < len(steps) else hi
        a, b = max(t, lo), min(end, hi)
        if b > a:
            out.append((a, b, value))
    return out


def plot_trajectory(result: "SimResult", day: int | None = None) -> Figure:
    """Trajektorie skrytých stavových proměnných: fáze dne a lokalizace obyvatele jako schodovité funkce času.

    Parametr `day` je pořadí dne od 1 pro detail jednoho dne. Hodnota None vykreslí celé simulované období.
    """
    if day is None:
        lo, hi = 0, result.end_s
    else:
        if not 1 <= day <= len(result.plans):
            raise ValueError(f"Den {day} není v rozsahu 1–{len(result.plans)}.")
        lo, hi = (day - 1) * DAY_S, day * DAY_S
    hours = lambda t: (t - lo) / 3600  # noqa: E731

    states = _clip_steps([(a, s) for a, _, s, _ in state_intervals(result.timeline, result.end_s)], lo, hi)
    rooms = _clip_steps(result.rooms, lo, hi)
    state_level = {s: i for i, s in enumerate(State)}
    room_level = {r: i for i, r in enumerate(ROOM_LEVELS)}

    fig, (ax_state, ax_room) = plt.subplots(
        2, 1, figsize=(11, 6.4), facecolor=SURFACE, sharex=True, gridspec_kw={"height_ratios": [1, 1]},
    )
    for ax, segments, level, colors in (
        (ax_state, states, state_level, lambda v: STATE_COLORS[v]),
        (ax_room, rooms, room_level, lambda v: SERIES_1),
    ):
        _style(ax, grid_axis="y")
        for i, (a, b, value) in enumerate(segments):
            ax.hlines(level[value], hours(a), hours(b), color=colors(value), linewidth=3.5)
            if i + 1 < len(segments):
                ax.vlines(hours(b), level[value], level[segments[i + 1][2]], color=GRID, linewidth=0.8)

    ax_state.set_yticks(range(len(State)), [STATE_LABELS[s] for s in State], color=TEXT_PRIMARY)
    ax_state.set_ylim(-0.6, len(State) - 0.4)
    ax_room.set_yticks(range(len(ROOM_LEVELS)), [ROOM_LABELS[r] for r in ROOM_LEVELS], color=TEXT_PRIMARY)
    ax_room.set_ylim(-0.6, len(ROOM_LEVELS) - 0.4)
    ax_state.set_title("Fáze dne", loc="left", color=TEXT_PRIMARY, fontsize=11)
    ax_room.set_title("Lokalizace obyvatele", loc="left", color=TEXT_PRIMARY, fontsize=11)

    if day is None:
        ax_room.set_xlim(0, hours(hi))
        ax_room.set_xticks([d * 24 for d in range(len(result.plans) + 1)], minor=False)
        ax_room.set_xticklabels([""] * (len(result.plans) + 1))
        ax_room.set_xticks([d * 24 + 12 for d in range(len(result.plans))], minor=True)
        ax_room.set_xticklabels([_day_label(result, d) for d in range(len(result.plans))], minor=True,
                                color=TEXT_PRIMARY, fontsize=8.5)
        for ax in (ax_state, ax_room):
            ax.tick_params(axis="x", which="minor", length=0)
            ax.grid(axis="x", color=GRID, linewidth=0.8)
        title = "Trajektorie systému za celé období"
    else:
        _hour_axis(ax_room)
        title = f"Trajektorie systému: {_day_label(result, day - 1)}"
    fig.suptitle(title, x=0.01, ha="left", color=TEXT_PRIMARY, fontsize=12)
    fig.tight_layout()
    return fig


def plot_events_by_hour(result: "SimResult", title: str | None = None) -> Figure:
    """Počet událostí chování (bez spojitých senzorů) podle hodiny dne, souhrnně za všechny dny."""
    counts = Counter((e.t % DAY_S) // 3600 for e in result.events if not e.entity_id.startswith("sensor."))
    hours = list(range(24))
    fig, ax = plt.subplots(figsize=(11, 3.6), facecolor=SURFACE)
    _style(ax, grid_axis="y")
    ax.bar([h + 0.5 for h in hours], [counts.get(h, 0) for h in hours], width=0.82,
           color=SERIES_1, edgecolor=SURFACE, linewidth=2)
    _hour_axis(ax)
    ax.set_title(title or "Události zařízení a pohybových senzorů podle hodiny dne",
                 loc="left", color=TEXT_PRIMARY, fontsize=12)
    ax.set_ylabel("počet událostí", color=TEXT_SECONDARY)
    fig.tight_layout()
    return fig


def plot_wake_sleep(result: "SimResult") -> Figure:
    """Čas probuzení a usnutí po dnech (dva panely) – ukazuje rozptyl daný gaussovským šumem."""
    days = list(range(len(result.plans)))
    series: list[tuple[str, State, str]] = [
        ("Čas probuzení", State.MORNING_ROUTINE, SERIES_1),
        ("Čas usnutí", State.SLEEP, SERIES_2),
    ]
    fig, axes = plt.subplots(2, 1, figsize=(11, 5.2), facecolor=SURFACE, sharex=True)
    for ax, (title, state, color) in zip(axes, series):
        _style(ax, grid_axis="y")
        values = []
        for plan in result.plans:
            start = plan.start_of(state)
            values.append((start - plan.day * DAY_S) / 3600 if start is not None else None)
        ax.plot(days, values, color=color, linewidth=2, marker="o", markersize=8,
                markeredgecolor=SURFACE, markeredgewidth=2)
        valid = [v for v in values if v is not None]
        low, high = int(min(valid)) - 1, int(max(valid)) + 2
        ax.set_ylim(low, high)
        ax.set_yticks(range(low, high + 1), [f"{h % 24}:00" for h in range(low, high + 1)])
        ax.set_title(title, loc="left", color=TEXT_PRIMARY, fontsize=11)
    axes[-1].set_xticks(days, [_day_label(result, d) for d in days], color=TEXT_PRIMARY, fontsize=8.5)
    fig.tight_layout()
    return fig


def plot_noise_comparison(results: dict[str, "SimResult"], title: str | None = None) -> Figure:
    """Srovnání běhů s různým šumem: časy probuzení a usnutí po dnech a počty nepravidelností."""
    fig = plt.figure(figsize=(11, 5.6), facecolor=SURFACE)
    grid = fig.add_gridspec(2, 2, width_ratios=[1.6, 1])
    ax_wake = fig.add_subplot(grid[0, 0])
    ax_sleep = fig.add_subplot(grid[1, 0], sharex=ax_wake)
    ax_bars = fig.add_subplot(grid[:, 1])
    colors = [SERIES_1, SERIES_2, SERIES_3]
    names = [f"{name} (šum {res.config.noise_level})" for name, res in results.items()]

    for ax, panel, state in ((ax_wake, "Čas probuzení", State.MORNING_ROUTINE), (ax_sleep, "Čas usnutí", State.SLEEP)):
        _style(ax, grid_axis="y")
        for res, color, name in zip(results.values(), colors, names):
            values = []
            for plan in res.plans:
                start = plan.start_of(state)
                values.append((start - plan.day * DAY_S) / 3600 if start is not None else None)
            ax.plot(range(len(values)), values, color=color, linewidth=2, marker="o", markersize=7,
                    markeredgecolor=SURFACE, markeredgewidth=1.5, label=name)
        low, high = (int(v) for v in ax.get_ylim())
        ax.set_yticks(range(low, high + 2), [f"{h % 24}:00" for h in range(low, high + 2)])
        ax.set_title(panel, loc="left", color=TEXT_PRIMARY, fontsize=11)
    first = next(iter(results.values()))
    ax_sleep.set_xticks(range(len(first.plans)), [_day_label(first, d) for d in range(len(first.plans))],
                        color=TEXT_PRIMARY, fontsize=8.5)
    ax_wake.tick_params(labelbottom=False)
    ax_wake.legend(frameon=False, fontsize=8.5, labelcolor=TEXT_SECONDARY, loc="lower left",
                   bbox_to_anchor=(0, 1.12), ncol=len(results))

    _style(ax_bars, grid_axis="y")
    counts = [irregularities(res) for res in results.values()]
    width = 0.8 / len(results)
    for i, (row, color, name) in enumerate(zip(counts, colors, names)):
        xs = [k + (i - (len(results) - 1) / 2) * width for k in range(len(IRREGULARITY_LABELS))]
        values = [row[key] for key in IRREGULARITY_LABELS]
        bars = ax_bars.bar(xs, values, width=width, color=color, edgecolor=SURFACE, linewidth=1.5, label=name)
        ax_bars.bar_label(bars, padding=2, color=TEXT_SECONDARY, fontsize=8.5)
    ax_bars.set_xticks(range(len(IRREGULARITY_LABELS)), list(IRREGULARITY_LABELS.values()), color=TEXT_PRIMARY, fontsize=8.5)
    ax_bars.set_title(f"Nepravidelnosti za {len(first.plans)} dní", loc="left", color=TEXT_PRIMARY, fontsize=11)
    ax_bars.set_ylabel("počet", color=TEXT_SECONDARY)
    ax_bars.yaxis.set_major_locator(MaxNLocator(integer=True))
    ax_bars.margins(y=0.08)

    fig.suptitle(title or "Vliv šumu na chování obyvatele", x=0.01, ha="left", color=TEXT_PRIMARY, fontsize=12)
    fig.tight_layout()
    return fig


def plot_rng_tests(u: list[float], k: int = 10, max_lag: int = 10, pairs: int = 5000) -> Figure:
    """Grafy k testům generátoru: frekvenční test, sériový test a autokorelace."""
    from rng_tests import autocorrelation, autocorrelation_bound

    fig, (ax_freq, ax_pairs, ax_acf) = plt.subplots(1, 3, figsize=(11, 3.8), facecolor=SURFACE)

    _style(ax_freq, grid_axis="y")
    counts = [0] * k
    for x in u:
        counts[min(int(x * k), k - 1)] += 1
    ax_freq.bar([(i + 0.5) / k for i in range(k)], counts, width=0.9 / k, color=SERIES_1)
    ax_freq.axhline(len(u) / k, color=SERIES_2, linewidth=1.5, label="očekávaná četnost")
    ax_freq.set_ylim(0, max(counts) * 1.3)
    ax_freq.set_xlim(0, 1)
    ax_freq.legend(frameon=False, fontsize=8.5, labelcolor=TEXT_SECONDARY, loc="upper right")
    ax_freq.set_title("Frekvenční test", loc="left", color=TEXT_PRIMARY, fontsize=11)
    ax_freq.set_xlabel("u", color=TEXT_SECONDARY)

    _style(ax_pairs, grid_axis="both")
    n = min(pairs, len(u) // 2)
    ax_pairs.scatter([u[2 * i] for i in range(n)], [u[2 * i + 1] for i in range(n)], s=1.5, color=SERIES_1, linewidths=0)
    ax_pairs.set_xlim(0, 1)
    ax_pairs.set_ylim(0, 1)
    ax_pairs.set_aspect("equal")
    ax_pairs.set_title("Sériový test", loc="left", color=TEXT_PRIMARY, fontsize=11)
    ax_pairs.set_xlabel("u₂ᵢ", color=TEXT_SECONDARY)
    ax_pairs.set_ylabel("u₂ᵢ₊₁", color=TEXT_SECONDARY)

    _style(ax_acf, grid_axis="y")
    lags = list(range(1, max_lag + 1))
    bound = autocorrelation_bound(len(u))
    ax_acf.bar(lags, autocorrelation(u, max_lag), width=0.6, color=SERIES_1)
    ax_acf.axhspan(-bound, bound, color=GRID, alpha=0.6, label="mez ±1,96/√N")
    ax_acf.axhline(0, color=TEXT_SECONDARY, linewidth=0.8)
    ax_acf.set_ylim(-3 * bound, 3 * bound)
    ax_acf.set_xticks(lags)
    ax_acf.legend(frameon=False, fontsize=8.5, labelcolor=TEXT_SECONDARY, loc="lower right")
    ax_acf.set_title("Autokorelace", loc="left", color=TEXT_PRIMARY, fontsize=11)
    ax_acf.set_xlabel("posun", color=TEXT_SECONDARY)

    fig.suptitle(f"Testy generátoru ({len(u):,} čísel z U(0, 1))".replace(",", " ", 1), x=0.01, ha="left",
                 color=TEXT_PRIMARY, fontsize=12)
    fig.tight_layout()
    return fig


def plot_distribution_check(sample: list[float], mu: float, sigma: float, title: str | None = None) -> Figure:
    """Histogram vzorku (minuty od půlnoci) s hustotou normálního rozdělení N(μ, σ)."""
    from statistics import NormalDist, fmean, pstdev

    fig, ax = plt.subplots(figsize=(11, 3.8), facecolor=SURFACE)
    _style(ax, grid_axis="y")
    lo, hi = mu - 4 * sigma, mu + 4 * sigma
    mean = round(fmean(sample))
    ax.hist(sample, bins=40, range=(lo, hi), density=True, color=SERIES_1, alpha=0.55, edgecolor=SURFACE,
            linewidth=1, label=f"vzorek (n = {len(sample)}): průměr {mean // 60}:{mean % 60:02d}, σ = {pstdev(sample):.1f} min")
    dist = NormalDist(mu, sigma)
    xs = [lo + (hi - lo) * i / 300 for i in range(301)]
    ax.plot(xs, [dist.pdf(x) for x in xs], color=SERIES_2, linewidth=2,
            label=f"N(μ = {int(mu // 60)}:{int(mu % 60):02d}, σ_eff = {sigma:.1f} min)")
    ticks = range(int(lo // 30) * 30 + 30, int(hi) + 1, 30)
    ax.set_xticks(list(ticks), [f"{t // 60}:{t % 60:02d}" for t in ticks])
    ax.set_xlim(lo, hi)
    ax.set_ylabel("hustota", color=TEXT_SECONDARY)
    ax.legend(frameon=False, fontsize=8.5, labelcolor=TEXT_SECONDARY, loc="upper right")
    ax.set_title(title or "Ověření rozdělení: čas probuzení", loc="left", color=TEXT_PRIMARY, fontsize=12)
    fig.tight_layout()
    return fig


def _sensor_series(result: "SimResult", entity: str, day: int) -> tuple[list[float], list[float]]:
    """Schodovitá řada hodnot senzoru pro jeden den (0-based). Začíná poslední hodnotou z předchozího dne."""
    d0, d1 = day * DAY_S, (day + 1) * DAY_S
    xs: list[float] = []
    ys: list[float] = []
    last: float | None = None
    for e in result.events:
        if e.entity_id != entity:
            continue
        if e.t < d0:
            last = float(e.state)
            continue
        if e.t >= d1:
            break
        if not xs and last is not None:
            xs.append(0.0)
            ys.append(last)
        xs.append((e.t - d0) / 3600)
        ys.append(float(e.state))
    if ys:
        xs.append(24.0)
        ys.append(ys[-1])
    return xs, ys


def plot_environment(result: "SimResult", day: int) -> Figure:
    """Fáze dne obyvatele, vnitřní teplota a osvětlenost během jednoho dne (`day` = pořadí od 1)."""
    idx = day - 1
    if not 0 <= idx < len(result.plans):
        raise ValueError(f"Den {day} není v rozsahu 1–{len(result.plans)}.")
    fig, (ax_state, ax_temp, ax_lux) = plt.subplots(
        3, 1, figsize=(11, 6.2), facecolor=SURFACE, sharex=True,
        gridspec_kw={"height_ratios": [0.35, 1, 1]},
    )
    _style(ax_state)
    for lo, hi, state in _day_states(result, idx):
        ax_state.broken_barh([(lo, hi - lo)], (0, 1), facecolors=STATE_COLORS[state], edgecolor=SURFACE, linewidth=2)
    ax_state.set_yticks([])
    ax_state.set_title(f"Prostředí během dne: {_day_label(result, idx)}", loc="left",
                       color=TEXT_PRIMARY, fontsize=12, pad=28)
    _state_legend(ax_state)

    for ax, entity, title, unit in (
        (ax_temp, TEMP_ENTITY, "Vnitřní teplota", "°C"),
        (ax_lux, LUX_ENTITY, "Osvětlenost v obýváku", "lx"),
    ):
        _style(ax, grid_axis="y")
        xs, ys = _sensor_series(result, entity, idx)
        ax.step(xs, ys, where="post", color=SERIES_1, linewidth=2)
        ax.set_title(title, loc="left", color=TEXT_PRIMARY, fontsize=11)
        ax.set_ylabel(unit, color=TEXT_SECONDARY)
    _hour_axis(ax_lux)
    fig.tight_layout()
    return fig


def save_all(result: "SimResult", base: Path) -> list[Path]:
    """Uloží standardní sadu grafů do PNG (použití z CLI)."""
    figures = {
        "_states.png": plot_states(result),
        "_hourly.png": plot_events_by_hour(result),
        "_wake_sleep.png": plot_wake_sleep(result),
    }
    paths = []
    for suffix, fig in figures.items():
        path = base.with_name(base.name + suffix)
        fig.savefig(path, dpi=150, facecolor=SURFACE)
        plt.close(fig)
        paths.append(path)
    return paths
