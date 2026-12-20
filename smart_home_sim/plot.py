"""Volitelné grafy pro zprávu a notebook (matplotlib). Simulace sama tenhle modul nepotřebuje.

Funkce `plot_*` vracejí `Figure` a nic neukládají; v notebooku se zobrazí samy, v CLI je
uloží `save_all`. Backend si volí volající (CLI nastavuje Agg, notebook inline).
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING

import matplotlib.pyplot as plt
from matplotlib.figure import Figure
from matplotlib.patches import Patch

from config import LUX_ENTITY, TEMP_ENTITY, State
from exporter import WEEKDAYS_CS, state_intervals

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
HOUR_TICKS = range(0, 25, 2)


def _style(ax: plt.Axes, grid_axis: str = "x") -> None:
    ax.set_facecolor(SURFACE)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(GRID)
    ax.tick_params(colors=TEXT_SECONDARY, length=0)
    ax.grid(axis=grid_axis, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)


def _hour_axis(ax: plt.Axes) -> None:
    ax.set_xlim(0, 24)
    ax.set_xticks(list(HOUR_TICKS), [f"{h}:00" for h in HOUR_TICKS])


def _state_legend(ax: plt.Axes) -> None:
    handles = [Patch(facecolor=STATE_COLORS[s], label=STATE_LABELS[s]) for s in State]
    ax.legend(
        handles=handles, ncol=6, frameon=False, loc="lower left", bbox_to_anchor=(0, 1.0),
        fontsize=8.5, labelcolor=TEXT_SECONDARY, handlelength=1.2, columnspacing=1.2,
    )


def _day_label(result: "SimResult", day: int) -> str:
    plan = result.plans[day]
    label = f"{WEEKDAYS_CS[plan.date.weekday()]} {plan.date.day}. {plan.date.month}."
    return f"{label} ({plan.anomaly})" if plan.is_anomaly else label


def _day_states(result: "SimResult", day: int) -> list[tuple[float, float, State]]:
    """Úseky stavů v rámci jednoho dne (0-based) v hodinách od půlnoci."""
    d0, d1 = day * DAY_S, (day + 1) * DAY_S
    out = []
    for a, b, state, _ in state_intervals(result.timeline, result.end_s):
        lo, hi = max(a, d0), min(b, d1)
        if hi > lo:
            out.append(((lo - d0) / 3600, (hi - d0) / 3600, state))
    return out


def plot_states(result: "SimResult", title: str | None = None) -> Figure:
    """Časová osa stavů obyvatele po dnech (ground truth)."""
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
    ax.set_yticks(range(days), [_day_label(result, d) for d in reversed(range(days))], color=TEXT_PRIMARY)
    ax.set_title(title or "Stavy obyvatele v průběhu dne", loc="left", color=TEXT_PRIMARY, fontsize=12, pad=28)
    _state_legend(ax)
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


def _sensor_series(result: "SimResult", entity: str, day: int) -> tuple[list[float], list[float]]:
    """Schodovitá řada hodnot senzoru pro jeden den (0-based); začíná poslední hodnotou z předchozího dne."""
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
    """Stav obyvatele, vnitřní teplota a osvětlenost během jednoho dne (`day` = pořadí od 1)."""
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
