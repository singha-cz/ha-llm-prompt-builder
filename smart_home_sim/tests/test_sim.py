"""Testy simulátoru: reprodukovatelnost, kauzalita událostí a kompatibilita s main.py.

Spuštění z kořene repozitáře:
    python -m unittest discover smart_home_sim/tests
"""

from __future__ import annotations

import contextlib
import io
import itertools
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

SIM_DIR = Path(__file__).resolve().parents[1]
REPO_DIR = SIM_DIR.parent
sys.path.insert(0, str(SIM_DIR))
sys.path.insert(0, str(REPO_DIR))

from config import COFFEE_ENTITY, DOOR_ENTITY, LOCK_ENTITY, MOTION_ENTITY, ROOMS, State  # noqa: E402
from exporter import state_intervals, write_csv, write_json  # noqa: E402
from inhabitant import transition_matrix  # noqa: E402
from run_sim import SimConfig, SimResult, main, simulate  # noqa: E402

PROFILES = ["worker", "home_office", "student"]
ANOMALIES = ["none", "sick_day", "party", "vacation"]
NOISES = [0.0, 0.35, 1.0]


def run(**kwargs) -> SimResult:
    """Spustí simulaci s parametry zadanými jako klíčové argumenty."""
    return simulate(SimConfig(**kwargs))


def all_runs():
    """Kombinace profilů, anomálií a šumu pro kontrolu invariantů."""
    for i, (profile, anomaly, noise) in enumerate(itertools.product(PROFILES, ANOMALIES, NOISES)):
        yield (profile, anomaly, noise), run(profile=profile, anomaly=anomaly, noise_level=noise, seed=100 + i, days=7)


class TestReproducibility(unittest.TestCase):
    """Testy reprodukovatelnosti: stejný seed dává stejný výstup."""

    def test_same_seed_same_csv(self) -> None:
        """Dva běhy se stejným seedem zapíšou bajtově shodné CSV."""
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for name in ("a", "b"):
                res = run(seed=42, noise_level=0.35, anomaly="sick_day")
                path = Path(tmp) / f"{name}.csv"
                write_csv(res.events, res.start, path)
                paths.append(path)
            self.assertEqual(paths[0].read_bytes(), paths[1].read_bytes())

    def test_different_seed_differs(self) -> None:
        """Různé seedy dají různé posloupnosti událostí."""
        a = run(seed=1)
        b = run(seed=2)
        self.assertNotEqual([(e.t, e.entity_id, e.state) for e in a.events], [(e.t, e.entity_id, e.state) for e in b.events])

    def test_cli_same_seed_identical_files(self) -> None:
        """Dvě spuštění CLI se stejným seedem vytvoří shodné soubory CSV i JSON."""
        with tempfile.TemporaryDirectory() as tmp:
            outputs = []
            for name in ("x", "y"):
                base = Path(tmp) / name
                with contextlib.redirect_stdout(io.StringIO()):
                    main(["--seed", "7", "--format", "both", "--output", str(base), "--step-minutes", "1"])
                outputs.append((base.with_suffix(".csv").read_bytes(), base.with_suffix(".json").read_bytes()))
            self.assertEqual(outputs[0], outputs[1])


class TestCausality(unittest.TestCase):
    """Testy kauzální konzistence vygenerovaných událostí."""

    @classmethod
    def setUpClass(cls) -> None:
        """Jednou vygeneruje běhy pro všechny kombinace profilů, anomálií a šumu."""
        cls.runs = list(all_runs())

    def test_timestamps_monotonic(self) -> None:
        """Časy událostí jdou chronologicky a leží uvnitř simulovaného období."""
        for params, res in self.runs:
            times = [e.t for e in res.events]
            self.assertEqual(times, sorted(times), params)
            self.assertTrue(all(0 <= t < res.end_s for t in times), params)

    def test_events_only_on_change(self) -> None:
        """Behaviorální entita vyšle událost jen při skutečné změně stavu."""
        for params, res in self.runs:
            last: dict[str, str] = {}
            for e in res.events:
                if e.entity_id.startswith("sensor."):
                    continue
                self.assertNotEqual(last.get(e.entity_id), e.state, f"{params} {e}")
                last[e.entity_id] = e.state

    def test_door_and_lock_sequence(self) -> None:
        """Dveře se otevírají jen odemčené, zámek se nezamyká při otevřených dveřích."""
        for params, res in self.runs:
            lock, door = "locked", "closed"
            for e in res.events:
                if e.entity_id == DOOR_ENTITY:
                    if e.state == "open":
                        self.assertEqual(lock, "unlocked", f"{params} otevřeno při zamčeném zámku {e}")
                        self.assertEqual(door, "closed", params)
                    door = e.state
                elif e.entity_id == LOCK_ENTITY:
                    if e.state == "locked":
                        self.assertEqual(door, "closed", f"{params} zamčeno při otevřených dveřích {e}")
                    lock = e.state
            self.assertEqual(door, "closed", params)

    def test_leaving_sequence(self) -> None:
        """Odchod do práce: unlocked → open → closed → locked během pár desítek sekund."""
        res = run(seed=3, profile="worker")
        for plan in res.plans:
            leave = plan.start_of(State.AWAY_WORK)
            if leave is None:
                continue
            seq = [(e.entity_id, e.state) for e in res.events if leave <= e.t < leave + 300
                   and e.entity_id in (DOOR_ENTITY, LOCK_ENTITY)]
            self.assertEqual(
                seq,
                [(LOCK_ENTITY, "unlocked"), (DOOR_ENTITY, "open"), (DOOR_ENTITY, "closed"), (LOCK_ENTITY, "locked")],
            )

    def test_no_motion_while_away(self) -> None:
        """Během pobytu mimo domov se nespustí žádný pohybový senzor."""
        motion = set(MOTION_ENTITY.values())
        for params, res in self.runs:
            for a, b, state, _ in state_intervals(res.timeline, res.end_s):
                if state is not State.AWAY_WORK:
                    continue
                # Okraje intervalu patří k odchodu a příchodu (chodba, dveře).
                inside = [e for e in res.events if a + 60 <= e.t < b - 1 and e.entity_id in motion and e.state == "on"]
                self.assertEqual(inside, [], params)

    def test_coffee_not_at_night_without_anomaly(self) -> None:
        """Bez anomálie se kávovar nezapne před půl pátou ráno."""
        for params, res in self.runs:
            if params[1] != "none":
                continue
            for e in res.events:
                if e.entity_id == COFFEE_ENTITY and e.state == "on":
                    minute = (e.t % 86_400) // 60
                    self.assertGreaterEqual(minute, 4 * 60 + 30, f"{params} {e}")

    def test_worker_weekend_without_away(self) -> None:
        """Pracující odchází do práce jen ve všední dny."""
        res = run(seed=11, profile="worker", days=14)
        for plan in res.plans:
            if plan.is_weekend:
                self.assertIsNone(plan.start_of(State.AWAY_WORK), plan.date)
            else:
                self.assertIsNotNone(plan.start_of(State.AWAY_WORK), plan.date)

    def test_sick_day_stays_home(self) -> None:
        """V den nemoci zůstane obyvatel doma a dveře se neotevřou."""
        res = run(seed=5, anomaly="sick_day", anomaly_day=3)
        plan = res.plans[2]
        self.assertEqual(plan.anomaly, "sick_day")
        self.assertIsNone(plan.start_of(State.AWAY_WORK))
        d0 = 2 * 86_400
        doors = [e for e in res.events if d0 <= e.t < d0 + 86_400 and e.entity_id == DOOR_ENTITY]
        self.assertEqual(doors, [])
        self.assertEqual([p.day for p in res.plans if p.is_anomaly], [2])

    def test_default_anomaly_day_is_workday(self) -> None:
        """Bez zadaného dne připadne anomálie vždy na pracovní den."""
        for seed in range(20):
            res = run(seed=seed, anomaly="party", start_date=date(2026, 11, 16))
            anomalous = [p for p in res.plans if p.is_anomaly]
            self.assertEqual(len(anomalous), 1)
            self.assertFalse(anomalous[0].is_weekend)


class TestModel(unittest.TestCase):
    """Testy vlastností stochastického modelu."""

    def test_transition_matrices_are_stochastic(self) -> None:
        """Řádky přechodových matic jsou nezáporné a dávají součet jedna."""
        for state in State:
            for anomaly in ANOMALIES:
                for noise in (0.0, 0.5, 1.0):
                    matrix = transition_matrix(state, anomaly, noise, step_min=1)
                    for src in ROOMS:
                        self.assertAlmostEqual(sum(matrix[src].values()), 1.0, places=9)
                        self.assertTrue(all(p >= 0 for p in matrix[src].values()))

    def test_higher_noise_more_spread(self) -> None:
        """Směrodatná odchylka času probuzení roste s noise_level."""
        def wake_std(noise: float) -> float:
            """Vrátí směrodatnou odchylku času probuzení ve všední dny pro danou úroveň šumu."""
            res = run(seed=9, noise_level=noise, days=60)
            wakes = [(p.start_of(State.MORNING_ROUTINE) - p.day * 86_400) / 60 for p in res.plans if not p.is_weekend]
            mean = sum(wakes) / len(wakes)
            return (sum((w - mean) ** 2 for w in wakes) / len(wakes)) ** 0.5

        self.assertGreater(wake_std(0.8), wake_std(0.0))

    def test_room_trajectory_matches_states(self) -> None:
        """Trajektorie místností je chronologická a obyvatel je mimo domov právě ve fázi AWAY_WORK."""
        res = run(seed=5, days=7)
        times = [t for t, _ in res.rooms]
        self.assertEqual(res.rooms[0], (0, "bedroom"))
        self.assertEqual(times, sorted(times))
        self.assertTrue(all(a[1] != b[1] for a, b in zip(res.rooms, res.rooms[1:])))
        for a, b, state, _ in state_intervals(res.timeline, res.end_s):
            mid = (a + b) // 2
            room = next(r for t, r in reversed(res.rooms) if t <= mid)
            self.assertEqual(room is None, state is State.AWAY_WORK, (a, state, room))

    def test_higher_noise_more_irregularities(self) -> None:
        """S vyšším šumem přibývá nočního pohybu, zapomenutých světel i dnů bez kávy."""
        from exporter import irregularities

        low = irregularities(run(seed=9, noise_level=0.05, days=30))
        high = irregularities(run(seed=9, noise_level=0.8, days=30))
        for key in ("night_motion", "forgotten_lights", "days_without_coffee"):
            self.assertGreater(high[key], low[key], key)


class TestNotebookHelpers(unittest.TestCase):
    """Pomocné funkce, na kterých stojí notebook simulator.ipynb."""

    @classmethod
    def setUpClass(cls) -> None:
        """Jednou spustí simulaci s nemocí ve druhém dni, kterou sdílejí všechny testy třídy."""
        cls.res = run(seed=42, anomaly="sick_day", anomaly_day=2)

    def test_event_records(self) -> None:
        """Záznamy odpovídají událostem jedna k jedné a pokrývají všech sedm dní."""
        from exporter import event_records

        records = event_records(self.res.events, self.res.start)
        self.assertEqual(len(records), len(self.res.events))
        self.assertEqual({r["day"] for r in records}, set(range(1, 8)))
        first = records[0]
        self.assertEqual(first["domain"], first["entity_id"].split(".")[0])

    def test_day_overview_matches_plans(self) -> None:
        """Přehled dnů sedí s plány a jeho časy se objeví v textovém souhrnu."""
        from exporter import day_overview, summarize

        rows = day_overview(self.res.plans, self.res.events)
        self.assertEqual([r["day"] for r in rows], list(range(1, 8)))
        self.assertEqual(sum(r["events"] for r in rows), len(self.res.events))
        sick = rows[1]
        self.assertEqual(sick["anomaly"], "sick_day")
        self.assertIsNone(sick["leave"])
        self.assertIsNone(sick["back"])
        monday = rows[0]
        self.assertIsNotNone(monday["leave"])
        self.assertLess(monday["leave"], monday["back"])
        text = summarize(self.res.events, self.res.plans, self.res.start)
        for r in rows:
            self.assertIn(f"vstává {r['wake']}", text)

    def test_plots_return_figures(self) -> None:
        """Funkce pro grafy vracejí figury matplotlib a neplatný den odmítnou."""
        try:
            import matplotlib

            matplotlib.use("Agg")
            import matplotlib.pyplot as plt
            import plot
        except ImportError:
            self.skipTest("matplotlib není nainstalovaný")
        for fig in (
            plot.plot_states(self.res),
            plot.plot_events_by_hour(self.res),
            plot.plot_wake_sleep(self.res),
            plot.plot_environment(self.res, 2),
        ):
            self.assertIsInstance(fig, matplotlib.figure.Figure)
            plt.close(fig)
        with self.assertRaises(ValueError):
            plot.plot_environment(self.res, 8)


class TestMainCompatibility(unittest.TestCase):
    """Test kompatibility výstupu JSON s nástrojem main.py."""

    def test_json_loads_in_main(self) -> None:
        """Soubor JSON ze simulátoru načte main.py a dostane z něj všechny behaviorální události."""
        import main as prompt_builder

        res = run(seed=21)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sim.json"
            write_json(res.events, res.start, path)
            loaded = prompt_builder.load_from_json(path)
        behavioral = [e for e in res.events if not e.entity_id.startswith("sensor.")]
        self.assertEqual(len(loaded), len(behavioral))
        self.assertTrue(all(ev["t"].endswith("Z") and len(ev["t"]) == 20 for ev in loaded))


if __name__ == "__main__":
    unittest.main()


class TestRngChecks(unittest.TestCase):
    """Testy generátoru v rng_tests.py: dobrý generátor projde, vadná posloupnost ne."""

    def test_chi2_critical_matches_tables(self) -> None:
        """Kritické hodnoty χ² odpovídají tabulkovým."""
        from rng_tests import chi2_critical

        self.assertAlmostEqual(chi2_critical(9), 16.919, delta=0.05)
        self.assertAlmostEqual(chi2_critical(99), 123.225, delta=0.05)

    def test_mersenne_twister_passes(self) -> None:
        """Generátor Mersenne Twister projde všemi testy."""
        from rng_tests import generator_tests, uniform_sample

        for result in generator_tests(uniform_sample(42, 50_000)):
            self.assertTrue(result.passed, result)

    def test_defects_are_detected(self) -> None:
        """Testy odhalí nerovnoměrné rozdělení i závislost mezi po sobě jdoucími čísly."""
        import random

        from rng_tests import autocorrelation_test, frequency_test, serial_test

        rng = random.Random(1)
        skewed = [rng.random() ** 1.2 for _ in range(50_000)]  # nerovnoměrné rozdělení
        self.assertFalse(frequency_test(skewed).passed)
        smooth = [(rng.random() + rng.random()) / 2 for _ in range(50_000)]
        walk = [smooth[0]]
        for x in smooth[1:]:  # každé číslo závisí na předchozím
            walk.append((walk[-1] + x) / 2)
        self.assertFalse(autocorrelation_test(walk).passed)
        self.assertFalse(serial_test(walk).passed)

    def test_wake_sample_matches_model(self) -> None:
        """Vzorek časů probuzení má průměr a směrodatnou odchylku podle modelu."""
        from statistics import fmean, pstdev

        from rng_tests import wake_sample

        sample, mu, sigma = wake_sample(7, 20_000, 0.1)
        self.assertAlmostEqual(fmean(sample), mu, delta=1.0)
        self.assertAlmostEqual(pstdev(sample), sigma, delta=0.5)
