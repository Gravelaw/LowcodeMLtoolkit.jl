"""Regressions beside the linear and the logistic one: counts, ordered steps, one that resists outliers, and rows that
come in groups. Each takes the outcome and the columns of the factors, and gives a `Fit`."""

from __future__ import annotations

import warnings
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import scipy

from .portable import PipelineError

FEW_GROUPS, SOME_GROUPS = 20, 50  # a GEE needs the first, and below the second its errors are repaired
MOST_STEPS = 10


@dataclass
class Fit:
    """What a regression found. `df` is None where the normal curve is meant."""

    params: np.ndarray
    cov: np.ndarray
    df_resid: float
    more: dict[str, Any] = field(default_factory=dict)

    @property
    def bse(self) -> np.ndarray:
        return np.sqrt(np.diag(self.cov))

    @property
    def _law(self):
        return scipy.stats.t(self.df_resid) if np.isfinite(self.df_resid) else scipy.stats.norm()

    @property
    def pvalues(self) -> np.ndarray:
        return 2 * self._law.sf(np.abs(self.params / self.bse))

    def conf_int(self, alpha: float = 0.05) -> np.ndarray:
        reach = self._law.isf(alpha / 2) * self.bse
        return np.column_stack([self.params - reach, self.params + reach])

    def cov_params(self) -> np.ndarray:
        return self.cov


def _scaled(x: np.ndarray) -> np.ndarray:
    """What each column is divided by, so that days since 1970 beside shares do not disturb the calculation."""
    size = np.abs(x).max(axis=0)
    return np.where(size > 0, size, 1.0)


def _settled(fit: Any) -> Any:
    if not getattr(fit, "converged", True) or not np.isfinite(fit.params).all():
        raise PipelineError(_NO_END, "separation")
    return fit


_NO_END = (
    "The calculation found no end, mostly because one group is very small or all alike. Remove a factor or join its rare "
    "labels."
)


def _sandwich(x: np.ndarray, weight: np.ndarray, score: np.ndarray, groups: np.ndarray | None) -> np.ndarray:
    """Errors that hold when the spread is not the one of the model. `weight` is that of each row in the calculation
    and `score` its error. Without groups each error is made larger by how much its row pulls the line (HC3)."""
    bread = np.linalg.inv((x.T * weight) @ x)
    if groups is None:
        pull = weight * np.einsum("ij,jk,ik->i", x, bread, x)
        rows = x * (score / np.clip(1 - pull, 1e-9, None))[:, None]
        return bread @ (rows.T @ rows) @ bread
    many, n, k = int(groups.max()) + 1, *x.shape
    sums = np.zeros((many, k))
    np.add.at(sums, groups, x * score[:, None])
    return bread @ (sums.T @ sums) @ bread * (many / (many - 1) * (n - 1) / (n - k))


# ---- counts


def poisson(
    y: np.ndarray, x: np.ndarray, exposure: np.ndarray | None = None, groups: np.ndarray | None = None
) -> Fit:
    """How often something happens, as a rate. The errors do not trust that the spread equals the average."""
    import statsmodels.api as sm

    size, offset = _scaled(x), None if exposure is None else np.log(exposure)
    z = x / size
    fit = _settled(sm.GLM(y, z, family=sm.families.Poisson(), offset=offset).fit(maxiter=200))
    cov = _sandwich(z, fit.mu, y - fit.mu, groups) / np.outer(size, size)
    df = len(y) - x.shape[1] if groups is None else int(groups.max())
    return Fit(fit.params / size, cov, df, {"spread": float(fit.pearson_chi2 / fit.df_resid)})


def negative_binomial(y: np.ndarray, x: np.ndarray, exposure: np.ndarray | None = None) -> Fit:
    """Counts whose spread grows faster than their average: average + extra * average²."""
    import statsmodels.api as sm

    size, offset = _scaled(x), None if exposure is None else np.log(exposure)
    z = x / size
    counts, times = np.unique(y, return_counts=True)

    def worse(log_extra: float, mu: np.ndarray) -> float:
        r = np.exp(-log_extra)
        whole = (times * (scipy.special.gammaln(counts + r) - scipy.special.gammaln(r))).sum()
        return -(whole + (r * np.log(r / (r + mu)) + y * np.log(mu / (r + mu))).sum())

    fit = _settled(sm.GLM(y, z, family=sm.families.Poisson(), offset=offset).fit(maxiter=200))
    extra, params, mu, free = 0.0, np.asarray(fit.params), np.asarray(fit.mu), len(y) - x.shape[1]
    del fit
    for _ in range(100):
        best = scipy.optimize.minimize_scalar(
            worse, bounds=(-18, 8), args=(mu,), method="bounded", options={"xatol": 1e-9}
        )
        before, extra = extra, float(np.exp(best.x))
        params, mu = _with_extra(y, z, offset, extra, params)
        if abs(extra - before) <= 1e-7 * max(extra, 1e-3):
            break
    cov = np.linalg.inv((z.T * (mu / (1 + extra * mu))) @ z) / np.outer(size, size)
    spread = float(((y - mu) ** 2 / (mu + extra * mu**2)).sum() / free)
    return Fit(params / size, cov, free, {"extra": extra, "spread": spread})


def _with_extra(y, z, offset, extra: float, start: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The coefficients for a known extra spread, by Fisher scoring from a start that is near. It keeps two columns in
    memory, so a million rows are no trouble."""

    def expected(at: np.ndarray) -> np.ndarray:
        line = z @ at
        return np.exp(np.minimum(line if offset is None else line + offset, 700))

    def worse(mu: np.ndarray) -> float:
        return float(((y + 1 / extra) * np.log1p(extra * mu) - y * np.log(np.maximum(mu, 1e-300))).sum())

    at, mu = start, expected(start)
    now = worse(mu)
    for _ in range(200):
        weight = 1 / (1 + extra * mu)
        try:
            step = np.linalg.solve((z.T * (mu * weight)) @ z, z.T @ ((y - mu) * weight))
        except np.linalg.LinAlgError as error:
            raise PipelineError(_NO_END, "separation") from error
        part = 1.0
        while (
            not (new := worse(tried := expected(at + part * step))) <= now + 1e-10 * abs(now) and part > 1e-6
        ):
            part /= 2
        at, mu, now = at + part * step, tried, new
        if np.abs(part * step).max() <= 1e-9 * max(1.0, np.abs(at).max()):
            break
    if not np.isfinite(at).all():
        raise PipelineError(_NO_END, "separation")
    return at, mu


# ---- rows that come in groups


def together(
    y: np.ndarray, x: np.ndarray, groups: np.ndarray, kind: str, exposure: np.ndarray | None = None
) -> Fit:
    """Generalized estimating equations: any two rows of a group are equally alike. `kind` is number, yes or count."""
    import statsmodels.api as sm

    many = int(groups.max()) + 1
    if many < FEW_GROUPS:
        raise PipelineError(
            f"There are {many} groups, and this way needs {FEW_GROUPS} or more. With so few, compare one value per "
            "group, such as its average.",
            "few_groups",
        )
    family = {"number": sm.families.Gaussian, "yes": sm.families.Binomial, "count": sm.families.Poisson}[kind]
    size, offset = _scaled(x), None if exposure is None else np.log(exposure)
    order = np.argsort(groups, kind="stable")
    # Amounts in the billions that differ by a few are as good as small ones once their middle is taken off.
    middle, unit = 0.0, 1.0
    if kind not in ("yes", "count") and np.ptp(y) > 0:
        unit = float(y.std())
        middle = float(y.mean()) if np.ptp(x[:, 0]) == 0 and x[0, 0] else 0.0
    model = sm.GEE(
        ((y - middle) / unit)[order],
        (x / size)[order],
        groups=groups[order],
        family=family(),
        cov_struct=sm.cov_struct.Exchangeable(),
        offset=None if offset is None else offset[order],
    )
    few = many < SOME_GROUPS
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        fit = _settled(model.fit(cov_type="bias_reduced" if few else "robust", maxiter=200))
    params, cov = fit.params * unit / size, np.asarray(fit.cov_params()) * unit**2 / np.outer(size, size)
    if middle:
        params[0] += middle / x[0, 0]
    alike = float(np.ravel(model.cov_struct.dep_params)[0])
    return Fit(params, cov, many - x.shape[1], {"alike": alike, "groups": many, "repaired": few})


# ---- one that resists outliers


def resistant(y: np.ndarray, x: np.ndarray) -> Fit:
    """Huber's regression: a row far from the line counts less, the further the less."""
    import statsmodels.api as sm

    size = _scaled(x)
    fit = sm.RLM(y, x / size, M=sm.robust.norms.HuberT()).fit(maxiter=500, tol=1e-10)
    if not np.isfinite(fit.bse).all() or fit.scale <= 1e-12 * max(np.abs(y).max(), 1):
        raise PipelineError(
            "More than half of the rows lie exactly on the line, so there is no spread to judge the others by. Use the "
            "usual regression."
        )
    cov = np.asarray(fit.cov_params()) / np.outer(size, size)
    more = {"weights": np.asarray(fit.weights), "fitted": np.asarray(fit.fittedvalues)}
    return Fit(fit.params / size, cov, len(y) - x.shape[1], more)


# ---- steps in an order


def ordered(y: np.ndarray, x: np.ndarray, groups: np.ndarray | None = None) -> Fit:
    """Proportional odds: how the odds of a higher step change. `y` counts the steps from 0, and `x` has no column of
    ones, because each step has a threshold of its own (`thresholds`)."""
    n, k, steps = len(y), x.shape[1], int(y.max()) + 1
    middle, size = x.mean(axis=0), np.where(x.std(axis=0) > 0, x.std(axis=0), 1.0)
    z = (x - middle) / size
    share = np.cumsum(np.bincount(y, minlength=steps))[:-1] / n
    at = np.concatenate([scipy.special.logit(share), np.zeros(k)])
    marks = np.zeros((n, steps + 1))
    marks[np.arange(n), y + 1] = 1  # the threshold above a row, and below it the one before
    above, below = marks[:, 1:steps], marks[:, 2 : steps + 1]
    upper, lower = np.hstack([above, -z]), np.hstack([below, -z])

    def look(at: np.ndarray):
        up = np.where(y < steps - 1, upper @ at, np.inf)
        down = np.where(y > 0, lower @ at, -np.inf)
        p_up, p_down = scipy.special.expit(up), scipy.special.expit(down)
        # From the nearer end, or the last digits of a small chance are lost.
        chance = np.where(up + down > 0, scipy.special.expit(-down) - scipy.special.expit(-up), p_up - p_down)
        return p_up, p_down, chance

    def value(at: np.ndarray) -> float:
        chance = look(at)[2]
        return -np.inf if (chance <= 0).any() else float(np.log(chance).sum())

    best = value(at)
    for _ in range(100):
        p_up, p_down, chance = look(at)
        f_up, f_down = p_up * (1 - p_up), p_down * (1 - p_down)
        g_up, g_down = f_up * (1 - 2 * p_up), f_down * (1 - 2 * p_down)
        scores = upper * (f_up / chance)[:, None] - lower * (f_down / chance)[:, None]
        bend = (upper.T * (g_up / chance)) @ upper - (lower.T * (g_down / chance)) @ lower - scores.T @ scores
        try:
            step = np.linalg.solve(-bend, scores.sum(axis=0))
        except np.linalg.LinAlgError as error:
            raise PipelineError(_ENDLESS, "separation") from error
        part = 1.0
        while (new := value(at + part * step)) < best - 1e-12 * abs(best) and part > 1e-8:
            part /= 2
        at, gain, best = at + part * step, new - best, new
        if abs(gain) <= 1e-12 * max(abs(best), 1) and np.abs(step).max() < 1e-7:
            break
    if not np.isfinite(at).all() or np.abs(at[steps - 1 :]).max(initial=0) > 15:
        raise PipelineError(_ENDLESS, "separation")
    cov = np.linalg.inv(-bend)
    if groups is not None:
        sums = np.zeros((int(groups.max()) + 1, len(at)))
        np.add.at(sums, groups, scores)
        cov = cov @ (sums.T @ sums) @ cov * (len(sums) / (len(sums) - 1))
    # Back to the units of the columns.
    slopes = at[steps - 1 :] / size
    thresholds = at[: steps - 1] + slopes @ middle
    df = np.inf if groups is None else len(sums) - 1
    inner = cov[steps - 1 :, steps - 1 :] / np.outer(size, size)
    return Fit(slopes, inner, df, {"thresholds": thresholds.tolist(), "log_likelihood": best})


_ENDLESS = "A factor separates the steps perfectly, so its effect cannot be estimated. Remove it, or join its rare labels."


def one_slope(y: np.ndarray, x: np.ndarray) -> dict | None:
    """Brant's test: does one effect fit every step? Each step is also looked at alone, as reached or not. `slopes` has a
    row for each step and a column for each factor. None when a step alone cannot be calculated."""
    import statsmodels.api as sm

    cuts, k = int(y.max()), x.shape[1]
    size = np.where(x.std(axis=0) > 0, x.std(axis=0), 1.0)
    z = np.column_stack([np.ones(len(y)), (x - x.mean(axis=0)) / size])
    found, chances, breads = [], [], []
    for cut in range(cuts):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            try:
                fit = sm.Logit((y > cut).astype(float), z).fit(disp=0, maxiter=200)
            except (np.linalg.LinAlgError, ValueError, sm.tools.sm_exceptions.PerfectSeparationError):
                return None
        if not fit.mle_retvals.get("converged") or np.abs(fit.params[1:]).max(initial=0) > 15:
            return None
        p = fit.predict()
        found.append(fit.params[1:])
        chances.append(p)
        breads.append(np.linalg.inv((z.T * (p * (1 - p))) @ z))
    whole = np.zeros((cuts * k, cuts * k))
    for i in range(cuts):
        for j in range(i, cuts):  # the chance to be above j is a part of that above i
            both = (z.T * (chances[j] * (1 - chances[i]))) @ z
            block = (breads[i] @ both @ breads[j])[1:, 1:]
            whole[i * k : (i + 1) * k, j * k : (j + 1) * k] = block
            whole[j * k : (j + 1) * k, i * k : (i + 1) * k] = block.T
    slopes = np.array(found)

    def test(columns: list[int]) -> tuple[float, int]:
        turn = np.zeros(((cuts - 1) * len(columns), cuts * k))
        for i in range(cuts - 1):
            for row, c in enumerate(columns):
                turn[i * len(columns) + row, c] = 1
                turn[i * len(columns) + row, (i + 1) * k + c] = -1
        gap = turn @ slopes.ravel()
        value = float(gap @ np.linalg.solve(turn @ whole @ turn.T, gap))
        return value, len(gap)

    try:
        statistic, df = test(list(range(k)))
        each = [float(scipy.stats.chi2.sf(*test([c]))) for c in range(k)]
    except np.linalg.LinAlgError:
        return None
    return {
        "statistic": statistic,
        "df": df,
        "p": float(scipy.stats.chi2.sf(statistic, df)),
        "each": each,
        "slopes": (slopes / size).tolist(),
    }
