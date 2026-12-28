"""Ověření generátoru pseudonáhodných čísel a rozdělení, které z něj model vyrábí.

Testy generátoru (frekvenční, sériový, autokorelace) pracují s posloupností z U(0, 1)
ze stejného generátoru, jaký používá simulace (`random.Random(seed)`). Kritické hodnoty
se počítají jen ze standardní knihovny, bez scipy.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from statistics import NormalDist

from config import NOISE_SIGMA_GAIN, PROFILES, TimeAnchor
from inhabitant import Sampler


@dataclass(frozen=True)
class CheckResult:
    """Výsledek jednoho statistického testu: hodnota statistiky, kritická hodnota a popis."""

    name: str
    statistic: float
    critical: float
    detail: str

    @property
    def passed(self) -> bool:
        """Zjistí, jestli absolutní hodnota statistiky nepřekročila kritickou hodnotu."""
        return abs(self.statistic) <= self.critical


def uniform_sample(seed: int, n: int) -> list[float]:
    """Posloupnost n čísel z U(0, 1) ze stejného generátoru, jaký používá simulace."""
    rng = random.Random(seed)
    return [rng.random() for _ in range(n)]


def chi2_critical(df: int, alpha: float = 0.05) -> float:
    """Kritická hodnota χ² (Wilsonova–Hilfertyho aproximace, pro df ≥ 5 přesná na desetiny)."""
    z = NormalDist().inv_cdf(1 - alpha)
    a = 2 / (9 * df)
    return df * (1 - a + z * math.sqrt(a)) ** 3


def _chi2(observed: list[int], expected: float) -> float:
    """Spočítá statistiku χ² pozorovaných četností proti společné očekávané četnosti."""
    return sum((o - expected) ** 2 / expected for o in observed)


def frequency_test(u: list[float], k: int = 10, alpha: float = 0.05) -> CheckResult:
    """Frekvenční test: četnosti v k stejně širokých třídách proti rovnoměrnému rozdělení."""
    counts = [0] * k
    for x in u:
        counts[min(int(x * k), k - 1)] += 1
    df = k - 1
    return CheckResult("frekvenční test χ²", _chi2(counts, len(u) / k), chi2_critical(df, alpha), f"{k} tříd, {df} st. v.")


def serial_test(u: list[float], k: int = 10, alpha: float = 0.05) -> CheckResult:
    """Sériový test: nepřekrývající se dvojice (u₂ᵢ, u₂ᵢ₊₁) v mřížce k × k proti rovnoměrnému rozdělení."""
    counts = [0] * (k * k)
    pairs = len(u) // 2
    for i in range(pairs):
        a = min(int(u[2 * i] * k), k - 1)
        b = min(int(u[2 * i + 1] * k), k - 1)
        counts[a * k + b] += 1
    df = k * k - 1
    return CheckResult("sériový test χ²", _chi2(counts, pairs / (k * k)), chi2_critical(df, alpha), f"{k}×{k} buněk, {df} st. v.")


def autocorrelation(u: list[float], max_lag: int = 10) -> list[float]:
    """Výběrová autokorelace r₁ … r_max_lag."""
    n = len(u)
    mean = sum(u) / n
    dev = [x - mean for x in u]
    var = sum(d * d for d in dev)
    return [sum(dev[i] * dev[i + lag] for i in range(n - lag)) / var for lag in range(1, max_lag + 1)]


def autocorrelation_bound(n: int, alpha: float = 0.05) -> float:
    """Mez nevýznamné autokorelace ±z/√n (pro α = 0,05 je z = 1,96)."""
    return NormalDist().inv_cdf(1 - alpha / 2) / math.sqrt(n)


def autocorrelation_test(u: list[float], alpha: float = 0.05) -> CheckResult:
    """Test autokorelace s posunem 1: |r₁| musí ležet uvnitř meze ±z/√n."""
    return CheckResult("autokorelace r₁", autocorrelation(u, 1)[0], autocorrelation_bound(len(u), alpha), "posun 1")


def generator_tests(u: list[float], alpha: float = 0.05) -> list[CheckResult]:
    """Spustí na posloupnosti frekvenční, sériový a autokorelační test."""
    return [frequency_test(u, alpha=alpha), serial_test(u, alpha=alpha), autocorrelation_test(u, alpha=alpha)]


def wake_anchor(profile: str = "worker") -> TimeAnchor:
    """Kotva času probuzení ve všední den pro daný profil."""
    return PROFILES[profile].workday.wake


def wake_sample(seed: int, n: int, noise: float, profile: str = "worker") -> tuple[list[float], float, float]:
    """n časů probuzení (minuty od půlnoci) přímo ze vzorkovací funkce modelu.

    Vrací (vzorek, μ, σ_eff). Bere čísla před úpravou pořadí fází dne, takže jde o čisté
    normální rozdělení, které model zamýšlí.
    """
    anchor = wake_anchor(profile)
    sampler = Sampler(random.Random(seed), noise)
    sample = [sampler.minutes(anchor) for _ in range(n)]
    sigma_eff = anchor.sigma_min * (1.0 + NOISE_SIGMA_GAIN * noise)
    return sample, anchor.mean_min, sigma_eff
