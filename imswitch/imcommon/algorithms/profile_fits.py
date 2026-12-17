"""Pure functions and data structures for profile analysis (no Qt/napari dependencies).

Shared by imcontrol's live Line Profile panel and ImProcess's Profile panel,
which are one widget (``imswitch.imcommon.view.guitools.ProfileWidget``); the
fits it offers therefore live here rather than in either app.
"""

from __future__ import annotations

import ast
import time
import warnings
from dataclasses import dataclass, field

import numpy as np


def curve_fit(*args, **kwargs):
    """``scipy.optimize.curve_fit``, imported on first use.

    Kept out of module scope so importing the shared algorithms stays cheap
    (see the package docstring).
    """
    from scipy.optimize import curve_fit as _curve_fit

    return _curve_fit(*args, **kwargs)


@dataclass
class FitResult:
    name: str
    x: np.ndarray
    y: np.ndarray
    summary: str
    metrics: dict = field(default_factory=dict)


class ProfileFit:
    """Base contract for profile fit backends."""

    id = "none"
    label = "No fit"
    #: Why the last ``fit`` returned None, in words for the user; empty when
    #: the backend has nothing more to say than "fit failed".
    last_error = ""

    def fit(self, x: np.ndarray, y: np.ndarray) -> FitResult | None:
        return None


class GaussianFit(ProfileFit):
    """Single Gaussian plus constant offset."""

    id = "gaussian"
    label = "Gaussian"

    @staticmethod
    def _model(x, offset, amplitude, center, sigma):
        return offset + amplitude * np.exp(-((x - center) ** 2) / (2 * sigma ** 2))

    def fit(self, x: np.ndarray, y: np.ndarray) -> FitResult | None:
        finite = np.isfinite(x) & np.isfinite(y)
        x = np.asarray(x[finite], dtype=float)
        y = np.asarray(y[finite], dtype=float)
        if x.size < 4:
            return None

        offset0 = float(np.nanmin(y))
        amplitude0 = float(np.nanmax(y) - offset0)
        if amplitude0 <= 0:
            return None
        center0 = float(x[np.nanargmax(y)])
        sigma0 = _initial_sigma(x, y, offset0, amplitude0)

        try:
            popt, _ = curve_fit(
                self._model,
                x,
                y,
                p0=(offset0, amplitude0, center0, sigma0),
                bounds=(
                    [-np.inf, 0.0, float(x.min()), 1e-6],
                    [np.inf, np.inf, float(x.max()), np.inf],
                ),
                maxfev=10000,
            )
        except Exception:
            return None

        xx = np.linspace(float(x.min()), float(x.max()), max(200, x.size))
        yy = self._model(xx, *popt)
        _, amplitude, center, sigma = popt
        fwhm = 2.354820045 * abs(float(sigma))
        summary = (
            f"A={amplitude:.4g}, center={center:.4g}, "
            f"sigma={abs(float(sigma)):.4g}, FWHM={fwhm:.4g}"
        )
        metrics = {
            "fit_amplitude": amplitude,
            "fit_center": center,
            "fit_sigma": abs(sigma),
            "fit_fwhm": fwhm
        }
        return FitResult(self.label, xx, yy, summary, metrics)


class TwoGaussianFit(ProfileFit):
    """Two independent positive Gaussians plus constant offset."""

    id = "two-gaussian"
    label = "Two Gaussians"

    @staticmethod
    def _model(x, offset, amplitude1, center1, sigma1, amplitude2, center2, sigma2):
        return (
            offset
            + amplitude1 * np.exp(-((x - center1) ** 2) / (2 * sigma1 ** 2))
            + amplitude2 * np.exp(-((x - center2) ** 2) / (2 * sigma2 ** 2))
        )

    def fit(self, x: np.ndarray, y: np.ndarray) -> FitResult | None:
        finite = np.isfinite(x) & np.isfinite(y)
        x = np.asarray(x[finite], dtype=float)
        y = np.asarray(y[finite], dtype=float)
        if x.size < 7:
            return None

        offset0 = float(np.nanmin(y))
        amplitude_total = float(np.nanmax(y) - offset0)
        if amplitude_total <= 0:
            return None

        center1, center2 = _initial_two_peak_centers(x, y)
        span = max(float(x.max() - x.min()), 1e-6)
        sigma0 = max(span / 10.0, 1e-6)
        amplitude1 = amplitude_total
        amplitude2 = max(amplitude_total / 2.0, 1e-6)

        try:
            popt, _ = curve_fit(
                self._model,
                x,
                y,
                p0=(
                    offset0,
                    amplitude1,
                    center1,
                    sigma0,
                    amplitude2,
                    center2,
                    sigma0,
                ),
                bounds=(
                    [-np.inf, 0.0, float(x.min()), 1e-6, 0.0, float(x.min()), 1e-6],
                    [np.inf, np.inf, float(x.max()), np.inf, np.inf, float(x.max()), np.inf],
                ),
                maxfev=30000,
            )
        except Exception:
            return None

        offset, amp1, cen1, sig1, amp2, cen2, sig2 = _sort_two_gaussian_params(popt)
        xx = np.linspace(float(x.min()), float(x.max()), max(200, x.size))
        yy = self._model(xx, offset, amp1, cen1, sig1, amp2, cen2, sig2)
        fwhm1 = 2.354820045 * abs(float(sig1))
        fwhm2 = 2.354820045 * abs(float(sig2))
        distance = abs(float(cen2) - float(cen1))
        summary = (
            f"A1={amp1:.4g}, c1={cen1:.4g}, sigma1={abs(float(sig1)):.4g}; "
            f"A2={amp2:.4g}, c2={cen2:.4g}, sigma2={abs(float(sig2)):.4g}; "
            f"distance={distance:.4g}"
        )
        metrics = {
            "fit_offset": offset,
            "fit_amplitude_1": amp1,
            "fit_center_1": cen1,
            "fit_sigma_1": abs(sig1),
            "fit_fwhm_1": fwhm1,
            "fit_amplitude_2": amp2,
            "fit_center_2": cen2,
            "fit_sigma_2": abs(sig2),
            "fit_fwhm_2": fwhm2,
            "fit_center_distance": distance,
        }
        return FitResult(self.label, xx, yy, summary, metrics)


class ExponentialFit(ProfileFit):
    """Single exponential decay/rise plus constant offset."""

    id = "exponential"
    label = "Exponential"

    @staticmethod
    def _model(x, offset, amplitude, tau):
        shifted = x - float(np.min(x))
        return offset + amplitude * np.exp(-shifted / tau)

    def fit(self, x: np.ndarray, y: np.ndarray) -> FitResult | None:
        finite = np.isfinite(x) & np.isfinite(y)
        x = np.asarray(x[finite], dtype=float)
        y = np.asarray(y[finite], dtype=float)
        if x.size < 4:
            return None
        span = float(x.max() - x.min())
        if span <= 0:
            return None

        offset0 = float(y[-1])
        amplitude0 = float(y[0] - offset0)
        if abs(amplitude0) <= 1e-12:
            offset0 = float(np.nanmin(y))
            amplitude0 = float(np.nanmax(y) - offset0)
        if abs(amplitude0) <= 1e-12:
            return None
        tau0 = max(span / 3.0, 1e-6)

        try:
            popt, _ = curve_fit(
                self._model,
                x,
                y,
                p0=(offset0, amplitude0, tau0),
                bounds=(
                    [-np.inf, -np.inf, 1e-9],
                    [np.inf, np.inf, np.inf],
                ),
                maxfev=20000,
            )
        except Exception:
            return None

        offset, amplitude, tau = popt
        tau = abs(float(tau))
        xx = np.linspace(float(x.min()), float(x.max()), max(200, x.size))
        yy = self._model(xx, offset, amplitude, tau)
        half_length = tau * np.log(2.0)
        summary = (
            f"A={amplitude:.4g}, offset={offset:.4g}, "
            f"tau={tau:.4g}, half-length={half_length:.4g}"
        )
        metrics = {
            "fit_offset": float(offset),
            "fit_amplitude": float(amplitude),
            "fit_tau": tau,
            "fit_half_length": float(half_length),
        }
        return FitResult(self.label, xx, yy, summary, metrics)


class ExpressionError(ValueError):
    """A custom fit expression (or its start values) that cannot be used.

    The message is written for the person who typed the expression.
    """


def _erf(value):
    from scipy.special import erf

    return erf(value)


#: What a custom fit expression may call. Names not listed here (and not
#: ``x`` or a constant) are fit parameters.
EXPRESSION_FUNCTIONS = {
    "sin": np.sin, "cos": np.cos, "tan": np.tan,
    "arcsin": np.arcsin, "arccos": np.arccos, "arctan": np.arctan,
    "asin": np.arcsin, "acos": np.arccos, "atan": np.arctan,
    "sinh": np.sinh, "cosh": np.cosh, "tanh": np.tanh,
    "exp": np.exp, "log": np.log, "ln": np.log, "log10": np.log10, "log2": np.log2,
    "sqrt": np.sqrt, "abs": np.abs, "sign": np.sign, "sinc": np.sinc,
    "erf": _erf, "minimum": np.minimum, "maximum": np.maximum,
}
#: Named constants. ``e`` is deliberately not one: it is the fifth letter
#: people reach for when naming parameters; Euler's number is ``exp(1)``.
EXPRESSION_CONSTANTS = {"pi": float(np.pi)}
#: The independent variable of a custom fit expression.
EXPRESSION_VARIABLE = "x"

_BINARY_OPERATORS = (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow, ast.Mod)
_UNARY_OPERATORS = (ast.UAdd, ast.USub)


class _FloatConstants(ast.NodeTransformer):
    """Make every number a float, so ``9**9**9`` overflows instead of
    grinding out an exact integer."""

    def visit_Constant(self, node):  # noqa: N802 - ast naming
        return ast.copy_location(ast.Constant(float(node.value)), node)


def parse_fit_expression(expression: str):
    """Check a custom fit expression and return ``(code, parameter_names)``.

    The expression is arithmetic in ``x``: numbers, ``+ - * / ** %``,
    parentheses, the functions in ``EXPRESSION_FUNCTIONS`` and ``pi``. Every
    other name is a fit parameter, in order of first appearance. Nothing else
    of Python is accepted (no attributes, indexing, comparisons, strings), so
    an expression can compute a curve and do nothing else.

    Raises ``ExpressionError`` with a message for the user.
    """
    text = str(expression or "").strip()
    if not text:
        raise ExpressionError("Type a formula in x, for example a*sin(b*x+c).")
    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError as exc:
        where = f" at character {exc.offset}" if exc.offset else ""
        raise ExpressionError(f"Not a valid formula{where}.") from None

    names: dict[str, tuple[int, int]] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Expression, ast.Load, *_BINARY_OPERATORS, *_UNARY_OPERATORS)):
            continue
        if isinstance(node, ast.BinOp):
            if isinstance(node.op, ast.BitXor):
                raise ExpressionError("Write powers as **, for example x**2 (not x^2).")
            if not isinstance(node.op, _BINARY_OPERATORS):
                raise ExpressionError(
                    "Only + - * / ** and % are available as operators."
                )
            continue
        if isinstance(node, ast.UnaryOp):
            if not isinstance(node.op, _UNARY_OPERATORS):
                raise ExpressionError("Only + and - may stand in front of a term.")
            continue
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or node.func.id not in EXPRESSION_FUNCTIONS:
                called = node.func.id if isinstance(node.func, ast.Name) else "that"
                raise ExpressionError(
                    f"{called}() is not available. Functions: "
                    + ", ".join(sorted(EXPRESSION_FUNCTIONS)) + "."
                )
            if node.keywords or any(isinstance(arg, ast.Starred) for arg in node.args):
                raise ExpressionError("Functions take plain arguments only.")
            continue
        if isinstance(node, ast.Name):
            position = (node.lineno, node.col_offset)
            if node.id not in names or position < names[node.id]:
                names[node.id] = position
            continue
        if isinstance(node, ast.Constant):
            value = node.value
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ExpressionError("Only plain numbers may appear in the formula.")
            continue
        raise ExpressionError(
            "Only arithmetic is available: numbers, x, parameter names, "
            "+ - * / **, parentheses and functions such as sin() or exp()."
        )

    # A function named without being called (``a*sin``) would otherwise be
    # multiplied as if it were a number.
    used_as_value = {
        node.id
        for parent in ast.walk(tree)
        for node in ast.iter_child_nodes(parent)
        if isinstance(node, ast.Name)
        and not (isinstance(parent, ast.Call) and parent.func is node)
    }
    for name in sorted(used_as_value & set(EXPRESSION_FUNCTIONS)):
        raise ExpressionError(f"{name} is a function: write {name}(...).")

    if EXPRESSION_VARIABLE not in used_as_value:
        raise ExpressionError("The formula does not contain x, the position along the profile.")
    parameters = [
        name for name in sorted(used_as_value, key=lambda item: names[item])
        if name != EXPRESSION_VARIABLE and name not in EXPRESSION_CONSTANTS
    ]
    if not parameters:
        raise ExpressionError(
            "The formula has no fit parameters. Name them with letters, "
            "for example a*x+b."
        )
    tree = ast.fix_missing_locations(_FloatConstants().visit(tree))
    return compile(tree, "<fit expression>", "eval"), tuple(parameters)


def parse_start_values(text: str, parameters) -> dict[str, float]:
    """Read ``"a=1, b=0.3"`` into ``{"a": 1.0, "b": 0.3}``.

    Parameters left out get no entry. Raises ``ExpressionError`` for a name
    the formula does not have or a value that is not a number.
    """
    values: dict[str, float] = {}
    for part in str(text or "").replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        name, sep, value = part.partition("=")
        name = name.strip()
        if not sep:
            raise ExpressionError(f"Write start values as name=number, for example {parameters[0]}=1.")
        if name not in parameters:
            raise ExpressionError(
                f"{name} is not a parameter of the formula ({', '.join(parameters)})."
            )
        try:
            number = float(value)
        except ValueError:
            raise ExpressionError(f"The start value of {name} is not a number.") from None
        if not np.isfinite(number):
            raise ExpressionError(f"The start value of {name} is not a number.")
        values[name] = number
    return values


class CustomFit(ProfileFit):
    """Least-squares fit of a formula the user typed, such as ``a*sin(b*x+c)``.

    ``x`` is the position along the profile; every other name is a fit
    parameter. Start values the user gives are used as they are; for the
    rest many parameter sets drawn from the data's own scales (its range,
    its span, its dominant period) are scored, the fit is run from the best
    few and the best result is kept, because a single start at 1 leaves most
    periodic or exponential models in the wrong minimum.
    """

    id = "custom"
    label = "Custom formula"

    #: With start values left open: how many random parameter sets are
    #: scored, how many of the best are then fitted from, and the time the
    #: search may take; the panel refits on every refresh.
    CANDIDATES = 3000
    REFINED = 6
    TIME_BUDGET_S = 0.6
    #: A scored parameter set this good ends the scoring.
    CLOSE_R2 = 0.95
    #: A start that explains this much of the variance ends the search.
    GOOD_R2 = 0.99
    #: A live profile is refitted from where the last fit ended, and that is
    #: accepted without a new search while R² stays within this of the last
    #: search's.
    WARM_START_TOLERANCE = 0.05

    def __init__(self, expression: str = "", start_values: str = ""):
        self.expression = ""
        self.start_text = ""
        self.parameters: tuple[str, ...] = ()
        self.error = ""
        self.last_error = ""
        self._code = None
        self._starts: dict[str, float] = {}
        #: Parameters and R² of the last successful fit (see ``_start_points``).
        self._previous: np.ndarray | None = None
        self._previous_r2 = float("-inf")
        self.configure(expression, start_values)

    def configure(self, expression: str, start_values: str = "") -> bool:
        """Set the formula and start values; False (and ``error``) if unusable."""
        self.expression = str(expression or "").strip()
        self.start_text = str(start_values or "").strip()
        self._previous = None
        try:
            self._code, self.parameters = parse_fit_expression(self.expression)
            self._starts = parse_start_values(self.start_text, self.parameters)
        except ExpressionError as exc:
            self._code, self._starts = None, {}
            self.error = str(exc)
            return False
        self.error = ""
        return True

    def evaluate(self, x, *values) -> np.ndarray:
        """The formula at ``x`` for the parameter values, as a float array."""
        scope = dict(zip(self.parameters, values))
        scope[EXPRESSION_VARIABLE] = x
        namespace = {"__builtins__": {}, **EXPRESSION_FUNCTIONS, **EXPRESSION_CONSTANTS}
        # Overflow and the like give inf/nan, which callers handle; a numpy
        # warning raised from inside the bare namespace would fail instead.
        with np.errstate(all="ignore"):
            result = np.asarray(eval(self._code, namespace, scope))  # noqa: S307 - validated AST
        if np.iscomplexobj(result):
            return np.full(np.shape(x), np.nan)
        return np.broadcast_to(result.astype(float), np.shape(x)).copy()

    def fit(self, x: np.ndarray, y: np.ndarray) -> FitResult | None:
        self.last_error = ""
        if self._code is None:
            self.last_error = self.error
            return None
        x = np.asarray(x, dtype=float)
        y = np.asarray(y, dtype=float)
        finite = np.isfinite(x) & np.isfinite(y)
        x, y = x[finite], y[finite]
        count = len(self.parameters)
        if x.size <= count:
            self.last_error = (
                f"{count} parameters need more than {count} points; the profile has {x.size}."
            )
            return None

        total = float(np.sum((y - y.mean()) ** 2))

        def r_squared(residual):
            return 1.0 - residual / total if total > 0 else float("nan")

        dense = _between_samples(x)
        best = None
        deadline = time.monotonic() + self.TIME_BUDGET_S
        with warnings.catch_warnings(), np.errstate(all="ignore"):
            warnings.simplefilter("ignore")
            for index, (start, enough) in enumerate(self._start_points(dense, y, deadline)):
                if index and time.monotonic() > deadline:
                    break
                try:
                    popt, pcov = curve_fit(
                        self.evaluate, x, y, p0=start, maxfev=400 * (count + 1)
                    )
                    residual = self._residual(dense, y, popt)
                except Exception:
                    continue
                if residual is None or not np.all(np.isfinite(popt)):
                    continue
                if best is None or residual < best[0]:
                    best = (residual, popt, pcov)
                    if r_squared(residual) >= enough:
                        break
        if best is None:
            self.last_error = (
                "no parameters fit this profile; try start values, for example "
                f"{self.parameters[0]}=1"
            )
            return None

        residual, popt, pcov = best
        r2 = r_squared(residual)
        self._previous = np.array(popt, dtype=float)
        self._previous_r2 = r2 if np.isfinite(r2) else float("-inf")
        errors = np.sqrt(np.diag(pcov)) if np.all(np.isfinite(pcov)) else np.full(count, np.nan)
        xx = np.linspace(float(x.min()), float(x.max()), max(200, x.size))
        yy = self.evaluate(xx, *popt)
        metrics: dict = {"fit_model": self.expression}
        for name, value, error in zip(self.parameters, popt, errors):
            metrics[f"fit_{name}"] = float(value)
            metrics[f"fit_{name}_err"] = float(error)
        metrics["fit_r2"] = float(r2)
        summary = ", ".join(
            f"{name}={value:.4g}" for name, value in zip(self.parameters, popt)
        ) + f", R²={r2:.4g}"
        return FitResult(self.label, xx, yy, summary, metrics)

    def _at_samples(self, dense: np.ndarray, values) -> np.ndarray | None:
        """The curve at the samples, or None for a curve that is no answer.

        ``dense`` is the samples with points in between (``_between_samples``).
        On evenly spaced samples ``sin(b*x)`` fits exactly as well with ``b``
        raised by a multiple of 2*pi/step: the same values at the samples, a
        wild oscillation between them. A curve that travels much further
        between the samples than through them is such an alias, and is
        refused however small its residual.
        """
        curve = self.evaluate(dense, *values)
        return curve[::_DENSE_FACTOR] if self._plausible(curve) else None

    def _residual(self, dense: np.ndarray, y: np.ndarray, values) -> float | None:
        """Sum of squared residuals at the samples; None if ``_at_samples`` is."""
        at_samples = self._at_samples(dense, values)
        if at_samples is None:
            return None
        residual = float(np.sum((at_samples - y) ** 2))
        return residual if np.isfinite(residual) else None

    def _start_points(self, dense: np.ndarray, y: np.ndarray, deadline: float):
        """Yield ``(start vector, R² that ends the search)``, most trusted first."""
        x = dense[::_DENSE_FACTOR]
        given = [self._starts.get(name) for name in self.parameters]

        def with_given(values):
            return [
                float(value if fixed is None else fixed)
                for value, fixed in zip(values, given)
            ]

        ones = with_given([1.0] * len(given))
        if all(value is not None for value in given):
            yield ones, self.GOOD_R2
            return
        # Where the last fit ended: the next frame of a live profile is
        # almost the same curve, and searching again four times a second
        # would stall the panel.
        if self._previous is not None and len(self._previous) == len(given):
            yield (
                with_given(self._previous),
                min(self.GOOD_R2, self._previous_r2 - self.WARM_START_TOLERANCE),
            )
        # Score many parameter sets and fit from the few that already lie
        # closest. Two things keep the number that must be drawn right at
        # once small. Parameters the formula is linear in (amplitudes,
        # offsets, slopes) are not drawn at all: for each draw of the others
        # they are solved for exactly. And "closest" is judged twice: by the
        # residual as it stands, and by the residual left once the candidate
        # is scaled and shifted onto the data, which finds the right period,
        # position or width of a formula that has no free amplitude.
        rng = np.random.default_rng(0)
        open_ = [index for index, value in enumerate(given) if value is None]
        linear = self._linear_parameters(x, open_, rng)
        drawn = [index for index in open_ if index not in linear]
        draw = _parameter_sampler(x, y, rng)
        centred = y - y.mean()
        total = float(np.sum(centred ** 2))
        as_is, by_shape, chosen = [], [], []
        index = -1
        # The scoring stops at the first parameter set that is close; should
        # the fit from there disappoint, it is taken up again without that
        # shortcut.
        for stop_when_close in (True, False):
            stopped = False
            while index + 1 < self.CANDIDATES:
                index += 1
                if index % 16 == 0 and time.monotonic() > deadline - self.TIME_BUDGET_S / 2:
                    break
                candidate = list(ones)
                if index:
                    for position, value in zip(drawn, draw(len(drawn))):
                        candidate[position] = float(value)
                try:
                    with np.errstate(all="ignore"):
                        curve = self._solve_linear(dense, y, candidate, linear)
                    if curve is None or not self._plausible(curve):
                        continue
                except Exception:
                    continue
                curve = curve[::_DENSE_FACTOR]
                # numpy scalars throughout: a candidate may be astronomically
                # large, and Python floats raise on overflow where numpy gives inf.
                with np.errstate(all="ignore"):
                    residual = np.sum((curve - y) ** 2)
                    shape = curve - curve.mean()
                    power = np.sum(shape ** 2)
                    left = total - np.sum(shape * centred) ** 2 / power
                    flat = power <= 1e-12 * np.sum(curve ** 2)
                if not np.isfinite(residual):
                    continue
                as_is.append((float(residual), candidate))
                if np.isfinite(left) and not flat:
                    by_shape.append((float(left), candidate))
                if not drawn:
                    break  # nothing to draw: one solve is the whole search
                if (
                    stop_when_close and total > 0
                    and 1.0 - float(residual) / total >= self.CLOSE_R2
                ):
                    stopped = True
                    break  # close enough for the fit to finish from here
            as_is.sort(key=lambda item: item[0])
            by_shape.sort(key=lambda item: item[0])
            first = (
                as_is[: self.REFINED] if linear
                else by_shape[: self.REFINED] + as_is[:2]
            )
            for _score, candidate in first:
                if candidate not in chosen:
                    chosen.append(candidate)
                    yield candidate, self.GOOD_R2
            if not stopped:
                return

    def _linear_parameters(self, x: np.ndarray, candidates, rng) -> list[int]:
        """Indices among ``candidates`` the formula is jointly linear in.

        Found by trying, not by reading the formula: a parameter is taken
        when stepping it 0, 1, 2 moves the curve in equal steps, and when
        doing so does not change the step of any parameter already taken
        (which rules out products such as ``a*b``). Checked at a few random
        values of everything else; a parameter that cannot be evaluated at
        0 (``x/a``) is simply not linear.
        """
        probe = x[np.linspace(0, x.size - 1, min(x.size, 24)).astype(int)]
        span = float(x.max() - x.min()) or 1.0
        bases = [
            [float(value) for value in rng.uniform(0.3, 0.9, len(self.parameters)) * span]
            for _ in range(3)
        ]
        for base in bases:
            for position, name in enumerate(self.parameters):
                if name in self._starts:
                    base[position] = self._starts[name]

        def at(base, settings):
            values = list(base)
            for position, value in settings.items():
                values[position] = value
            with np.errstate(all="ignore"):
                return self.evaluate(probe, *values)

        def vanishes(difference, *terms):
            size = max(float(np.max(np.abs(term))) for term in terms)
            return bool(np.all(np.isfinite(difference))) and float(
                np.max(np.abs(difference))
            ) <= 1e-9 * max(size, 1e-300)

        taken: list[int] = []
        for position in candidates:
            try:
                accepted = True
                for base in bases:
                    zeros = {index: 0.0 for index in taken}
                    f0 = at(base, {**zeros, position: 0.0})
                    f1 = at(base, {**zeros, position: 1.0})
                    f2 = at(base, {**zeros, position: 2.0})
                    if not vanishes(f2 - 2.0 * f1 + f0, f0, f1, f2) or vanishes(f1 - f0, f1, f0):
                        accepted = False
                        break
                    for other in taken:
                        g1 = at(base, {**zeros, other: 1.0, position: 0.0})
                        g11 = at(base, {**zeros, other: 1.0, position: 1.0})
                        if not vanishes(g11 - g1 - f1 + f0, g11, g1, f1, f0):
                            accepted = False
                            break
                    if not accepted:
                        break
            except Exception:
                accepted = False
            if accepted:
                taken.append(position)
        return taken

    def _solve_linear(self, dense, y, candidate, linear) -> np.ndarray | None:
        """Set the ``linear`` entries of ``candidate`` to their least-squares
        values (in place) and return the resulting curve on ``dense``."""
        if not linear:
            return self.evaluate(dense, *candidate)
        values = list(candidate)
        for position in linear:
            values[position] = 0.0
        rest = self.evaluate(dense, *values)
        columns = []
        for position in linear:
            values[position] = 1.0
            columns.append(self.evaluate(dense, *values) - rest)
            values[position] = 0.0
        basis = np.column_stack(columns)
        at_samples = basis[::_DENSE_FACTOR]
        target = y - rest[::_DENSE_FACTOR]
        if not (np.all(np.isfinite(at_samples)) and np.all(np.isfinite(target))):
            return None
        # Columns scaled to unit length: amplitudes of very different size
        # (a slope per nanometre beside an offset) would otherwise be lost
        # to rounding in the solve.
        norms = np.linalg.norm(at_samples, axis=0)
        if not np.all(norms > 0):
            return None
        solved = np.linalg.lstsq(at_samples / norms, target, rcond=None)[0] / norms
        if not np.all(np.isfinite(solved)):
            return None
        for position, value in zip(linear, solved):
            candidate[position] = float(value)
        return rest + basis @ solved

    @staticmethod
    def _plausible(curve: np.ndarray) -> bool:
        """False for a curve on ``_between_samples`` points that is not finite
        or oscillates between the samples (see ``_at_samples``)."""
        if not np.all(np.isfinite(curve)):
            return False
        at_samples = curve[::_DENSE_FACTOR]
        travelled = float(np.sum(np.abs(np.diff(curve))))
        through_samples = float(np.sum(np.abs(np.diff(at_samples))))
        height = float(curve.max() - curve.min())
        return not (
            travelled > 2.0 * through_samples + 1e-9 * max(height, 1.0)
            and travelled > 2.0 * height
        )


#: Points per sample interval in ``_between_samples``.
_DENSE_FRACTIONS = (0.0, 0.2113, 0.4721, 0.7639)
_DENSE_FACTOR = len(_DENSE_FRACTIONS)


def _between_samples(x: np.ndarray) -> np.ndarray:
    """``x`` with ``_DENSE_FACTOR - 1`` points put in each gap; every
    ``_DENSE_FACTOR``-th value is a sample.

    The points in a gap are unevenly spaced on purpose: an even subdivision
    is itself a regular grid, on which a high enough frequency aliases to a
    smooth curve again.
    """
    if x.size < 2:
        return np.repeat(x, 1)
    steps = np.array(_DENSE_FRACTIONS)
    dense = (x[:-1, None] + np.diff(x)[:, None] * steps[None, :]).ravel()
    return np.append(dense, x[-1])


def _parameter_sampler(x: np.ndarray, y: np.ndarray, rng):
    """A function drawing ``n`` plausible values for parameters of unknown role.

    Half the draws come from ``_data_scales``, the numbers this curve
    suggests. The rest cover what those miss: any position along the
    profile, any width between one sample and the whole profile, and any
    frequency that fits between the two.
    """
    scales = _data_scales(x, y)
    low, high = float(x.min()), float(x.max())
    span = (high - low) or 1.0
    step = span / max(x.size - 1, 1)

    def draw(count: int) -> np.ndarray:
        kinds = rng.random(count)
        values = rng.choice(scales, size=count)
        position = rng.uniform(low, high, count)
        width = step * (span / step) ** rng.random(count)
        return np.where(
            kinds < 0.5, values,
            np.where(kinds < 0.7, position,
                     np.where(kinds < 0.9, width, 2.0 * np.pi / (2.0 * width))),
        )

    return draw


def _data_scales(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Numbers a parameter of a model of this curve plausibly is near."""
    span = float(x.max() - x.min()) or 1.0
    y_range = float(y.max() - y.min()) or 1.0
    scales = [
        1.0, -1.0, 0.0,
        y_range, y_range / 2.0, float(y.min()), float(y.max()), float(y.mean()),
        span, span / 4.0, 1.0 / span, float(x[np.argmax(y)]), float(x.mean()),
    ]
    # Where the peaks are and how wide the highest is, for anything bell-shaped.
    scales.extend(_peak_positions(x, y))
    above = y >= y.min() + y_range / 2.0
    if 0 < np.count_nonzero(above) < y.size:
        scales.append(np.count_nonzero(above) * span / max(x.size - 1, 1) / 2.354820045)
    # Angular frequencies: the strongest one in the data, and the first few
    # that fit the span, for sines and cosines.
    scales.extend(2.0 * np.pi * k / span for k in (1, 2, 3))
    if x.size >= 8:
        spectrum = np.abs(np.fft.rfft(y - y.mean()))
        if spectrum[1:].size and spectrum[1:].max() > 0:
            peak = int(np.argmax(spectrum[1:])) + 1
            step = span / (x.size - 1)
            scales.append(2.0 * np.pi * peak / (x.size * step))
    return np.array([value for value in scales if np.isfinite(value)], dtype=float)


def _peak_positions(x: np.ndarray, y: np.ndarray, count: int = 4) -> list[float]:
    """Positions of the ``count`` highest local maxima of a lightly smoothed ``y``."""
    if y.size < 5:
        return []
    smooth = np.convolve(y, np.ones(3) / 3.0, mode="same")
    inner = np.arange(1, y.size - 1)
    peaks = inner[(smooth[inner] > smooth[inner - 1]) & (smooth[inner] >= smooth[inner + 1])]
    highest = peaks[np.argsort(smooth[peaks])[::-1][:count]]
    return [float(x[index]) for index in highest]


class CubicSplineFit(ProfileFit):
    """A cubic spline through the profile, or a smoothed one.

    Not a model: it has no parameters to report. What it gives is a smooth
    curve between the samples, and from that curve the peak position at
    sub-sample precision and the full width at half maximum, for profiles no
    formula describes.

    ``smoothing`` 0 passes through every sample. Above 0 the spline may miss
    the samples by that multiple of the profile's own noise (estimated from
    its sample-to-sample jitter): 1 removes about the noise, larger is
    smoother.
    """

    id = "spline"
    label = "Cubic spline"

    def __init__(self, smoothing: float = 0.0):
        self.smoothing = max(float(smoothing), 0.0)

    def fit(self, x: np.ndarray, y: np.ndarray) -> FitResult | None:
        self.last_error = ""
        x = np.asarray(x, dtype=float)
        y = np.asarray(y, dtype=float)
        finite = np.isfinite(x) & np.isfinite(y)
        x, y = x[finite], y[finite]
        # A spline needs strictly increasing x; samples at the same place
        # are averaged.
        x, inverse = np.unique(x, return_inverse=True)
        if x.size != y.size:
            y = np.bincount(inverse, weights=y) / np.bincount(inverse)
        if x.size < 4:
            self.last_error = "a cubic spline needs at least 4 points"
            return None

        try:
            if self.smoothing > 0:
                from scipy.interpolate import UnivariateSpline

                noise = estimate_noise(y)
                spline = UnivariateSpline(
                    x, y, k=3, s=self.smoothing * x.size * noise ** 2
                )
            else:
                from scipy.interpolate import CubicSpline

                spline = CubicSpline(x, y)
            xx = np.linspace(float(x[0]), float(x[-1]), min(max(200, 10 * x.size), 20000))
            yy = np.asarray(spline(xx), dtype=float)
        except Exception as exc:
            self.last_error = str(exc)
            return None
        if not np.all(np.isfinite(yy)):
            return None

        peak = int(np.argmax(yy))
        metrics = {
            "fit_smoothing": self.smoothing,
            "fit_peak_position": float(xx[peak]),
            "fit_peak_value": float(yy[peak]),
        }
        summary = f"peak={yy[peak]:.4g} at {xx[peak]:.4g}"
        fwhm = full_width_at_half_maximum(xx, yy)
        if fwhm is not None:
            metrics["fit_fwhm"] = fwhm
            summary += f", FWHM={fwhm:.4g}"
        else:
            summary += ", FWHM not within the profile"
        return FitResult(self.label, xx, yy, summary, metrics)


def estimate_noise(y: np.ndarray) -> float:
    """Standard deviation of the sample-to-sample noise of a curve.

    From second differences, which a smooth signal nearly cancels in: for
    white noise of deviation s they have deviation s*sqrt(6). The median
    keeps a few sharp features from counting as noise.
    """
    y = np.asarray(y, dtype=float)
    if y.size < 3:
        return 0.0
    second = y[:-2] - 2.0 * y[1:-1] + y[2:]
    return float(1.4826 * np.median(np.abs(second - np.median(second))) / np.sqrt(6.0))


def full_width_at_half_maximum(x: np.ndarray, y: np.ndarray) -> float | None:
    """Width of the highest peak of a densely sampled curve at half its height.

    Height is measured from the curve's minimum. None when the curve does
    not fall to half height on both sides of the peak within ``x``.
    """
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    if x.size < 3:
        return None
    peak = int(np.argmax(y))
    base = float(y.min())
    if y[peak] - base <= 0:
        return None
    half = base + (float(y[peak]) - base) / 2.0

    def crossing(indices):
        previous = peak
        for index in indices:
            if y[index] <= half:
                # Linear between the two samples that straddle half height.
                fraction = (y[previous] - half) / (y[previous] - y[index])
                return float(x[previous] + fraction * (x[index] - x[previous]))
            previous = index
        return None

    left = crossing(range(peak - 1, -1, -1))
    right = crossing(range(peak + 1, x.size))
    if left is None or right is None:
        return None
    return float(right - left)


def _initial_sigma(x: np.ndarray, y: np.ndarray, offset: float, amplitude: float) -> float:
    """A Gaussian's sigma to start from, in the units of ``x``.

    From the stretch of the profile above half height. The start used to be
    a sixth of the span but never less than 1, which is pixels: on a profile
    in micrometres a peak 0.05 wide was started 20 times too wide, and one
    fit in five to ten then ended on the baseline.
    """
    span = float(x.max() - x.min())
    above = np.asarray(y) >= offset + amplitude / 2.0
    step = span / max(x.size - 1, 1)
    width = float(np.count_nonzero(above)) * step
    if 0 < width < span:
        return max(width / 2.354820045, step / 2.0)
    return max(span / 6.0, 1e-12)


def _initial_two_peak_centers(x: np.ndarray, y: np.ndarray) -> tuple[float, float]:
    corrected = np.asarray(y, dtype=float) - float(np.nanmin(y))
    first_index = int(np.nanargmax(corrected))
    span = max(float(x.max() - x.min()), 1e-6)
    min_separation = span / 8.0
    distances = np.abs(np.asarray(x, dtype=float) - float(x[first_index]))
    masked = np.where(distances >= min_separation, corrected, -np.inf)
    if np.isfinite(masked).any():
        second_index = int(np.nanargmax(masked))
    else:
        second_index = 0 if first_index != 0 else x.size - 1
    centers = sorted((float(x[first_index]), float(x[second_index])))
    return centers[0], centers[1]


def _sort_two_gaussian_params(params):
    offset, amp1, cen1, sig1, amp2, cen2, sig2 = [float(value) for value in params]
    if cen1 <= cen2:
        return offset, amp1, cen1, abs(sig1), amp2, cen2, abs(sig2)
    return offset, amp2, cen2, abs(sig2), amp1, cen1, abs(sig1)


def build_profile_record(kind, x, y, *, length_px, length_scaled, unit, fit_metrics=None) -> dict:
    """Build a profile result record (PURE function, no Qt/napari dependencies)."""
    if len(y) == 0:
        record = {
            "kind": kind,
            "n_samples": 0,
            "length_px": length_px,
            f"length_{unit}": length_scaled,
            "min": float("nan"),
            "max": float("nan"),
            "mean": float("nan"),
        }
    else:
        record = {
            "kind": kind,
            "n_samples": len(y),
            "length_px": length_px,
            f"length_{unit}": length_scaled,
            "min": float(np.nanmin(y)),
            "max": float(np.nanmax(y)),
            "mean": float(np.nanmean(y)),
        }
    if fit_metrics:
        for key, value in fit_metrics.items():
            record[key] = value
    return record
