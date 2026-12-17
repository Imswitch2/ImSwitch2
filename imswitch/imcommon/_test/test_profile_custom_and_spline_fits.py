"""The Profile panel's *Custom formula* and *Cubic spline* fits (Qt-free part)."""

import time

import numpy as np
import pytest

from imswitch.imcommon.algorithms.profile_fits import (
    CubicSplineFit,
    CustomFit,
    ExpressionError,
    GaussianFit,
    estimate_noise,
    full_width_at_half_maximum,
    parse_fit_expression,
    parse_start_values,
)


def _x(count=120, span=100.0):
    return np.linspace(0.0, span, count)


def _noise(x, sigma, seed=1):
    return np.random.default_rng(seed).normal(0.0, sigma, x.size)


# -- reading the formula -------------------------------------------------------

def test_every_name_but_x_is_a_parameter_in_order_of_appearance():
    _code, parameters = parse_fit_expression("offset + amp*sin(k*x + phase) + amp")

    assert parameters == ("offset", "amp", "k", "phase")


def test_functions_and_pi_are_not_parameters_but_e_is():
    _code, parameters = parse_fit_expression("a*exp(-x/b) + c*cos(2*pi*x/d) + e")

    assert parameters == ("a", "b", "c", "d", "e")


@pytest.mark.parametrize("expression, says", [
    ("", "Type a formula"),
    ("a*x^2", "**"),
    ("a*(x", "Not a valid formula"),
    ("import os", "Not a valid formula"),
    ("__import__('os').system('true')", "not available"),
    ("a.real*x", "Only arithmetic"),
    ("x[0]*a", "Only arithmetic"),
    ("a if x else b", "Only arithmetic"),
    ("(lambda: a)()*x", "not available"),
    ("'s'*x*a", "plain numbers"),
    ("a*sin", "sin(...)"),
    ("foo(x)*a", "foo() is not available"),
    ("a*sin(x, out=b)", "plain arguments"),
    ("3*x+1", "no fit parameters"),
    ("a+b", "does not contain x"),
])
def test_what_is_not_a_formula_is_refused_in_words(expression, says):
    with pytest.raises(ExpressionError) as error:
        parse_fit_expression(expression)

    assert says in str(error.value)


def test_a_formula_can_only_compute():
    """Nothing reachable from a formula but the listed functions."""
    fit = CustomFit("a*x")
    with pytest.raises(NameError):
        eval(fit._code, {"__builtins__": {}}, {"a": 1.0})  # x itself is missing

    for attempt in ("open('f')*a*x", "a*x.__class__", "exec('1')*a*x", "a*x; 1"):
        assert CustomFit(attempt).error


def test_a_huge_integer_power_overflows_instead_of_hanging():
    fit = CustomFit("9**9**9**9 * a * x")
    started = time.monotonic()

    assert fit.fit(_x(), _x()) is None
    assert time.monotonic() - started < 5.0


def test_start_values_are_read_by_name():
    assert parse_start_values("b = 0.3; a=-2e3,", ("a", "b", "c")) == {"b": 0.3, "a": -2000.0}

    for text, says in (("q=1", "not a parameter"), ("a=fast", "not a number"),
                       ("a", "name=number"), ("a=nan", "not a number")):
        with pytest.raises(ExpressionError) as error:
            parse_start_values(text, ("a", "b"))
        assert says in str(error.value)


# -- fitting it ----------------------------------------------------------------

def test_the_sine_of_the_request_is_found_without_start_values():
    x = _x()
    y = 50.0 * np.sin(0.31 * x + 1.0) + _noise(x, 3.0)

    result = CustomFit("a*sin(b*x+c)").fit(x, y)

    assert result is not None
    assert abs(result.metrics["fit_a"]) == pytest.approx(50.0, rel=0.05)
    assert abs(result.metrics["fit_b"]) == pytest.approx(0.31, rel=0.01)
    assert result.metrics["fit_r2"] > 0.98
    assert result.metrics["fit_model"] == "a*sin(b*x+c)"
    assert "R²" in result.summary and "b=" in result.summary


@pytest.mark.parametrize("span", [6.0, 100.0, 2500.0])
@pytest.mark.parametrize("expression, truth, model", [
    ("a*exp(-x/b)+c", {"a": 300.0, "b": 0.17, "c": 40.0},
     lambda u: 300.0 * np.exp(-u / 0.17) + 40.0),
    ("a*x**2+b*x+c", None, lambda u: 80.0 * u ** 2 - 30.0 * u + 7.0),
    ("a*exp(-(x-b)**2/(2*c**2))+d", {"a": 80.0, "b": 0.6, "d": 10.0},
     lambda u: 80.0 * np.exp(-(u - 0.6) ** 2 / (2 * 0.04 ** 2)) + 10.0),
    ("a/(1+((x-b)/c)**2)+d", {"a": 80.0, "b": 0.3, "d": 10.0},
     lambda u: 80.0 / (1 + ((u - 0.3) / 0.03) ** 2) + 10.0),
    # (a, c, d) and (-a, -c, d + 2a) are the same edge: only b is unique.
    ("a*(1+erf((x-b)/c))+d", {"b": 0.5},
     lambda u: 40.0 * (1 + np.tanh(1.2 * (u - 0.5) / 0.05)) + 10.0),
])
def test_common_models_are_found_at_any_length_scale(expression, truth, model, span):
    """Pixels, micrometres or nanometres: no start values needed.

    ``truth`` is in units of the span for lengths and absolute for heights.
    """
    x = _x(span=span)
    y = model(x / span) + _noise(x, 1.5)

    result = CustomFit(expression).fit(x, y)

    assert result is not None
    assert result.metrics["fit_r2"] > 0.97
    for name, value in (truth or {}).items():
        expected = value * span if name == "b" else value
        assert result.metrics[f"fit_{name}"] == pytest.approx(expected, rel=0.1)


def test_start_values_given_for_every_parameter_are_the_only_start():
    x = _x()
    y = 50.0 * np.sin(0.31 * x + 1.0)

    near = CustomFit("a*sin(b*x+c)", "a=40, b=0.3, c=1").fit(x, y)
    far = CustomFit("a*sin(b*x+c)", "a=40, b=3, c=1").fit(x, y)

    assert near.metrics["fit_b"] == pytest.approx(0.31, rel=1e-3)
    # The user's start is taken at its word: no search rescues a wrong one.
    assert far is None or far.metrics["fit_r2"] < 0.5


def test_parameter_uncertainties_are_reported():
    x = _x()
    y = 3.0 * x + 7.0 + _noise(x, 2.0)

    metrics = CustomFit("a*x+b").fit(x, y).metrics

    assert metrics["fit_a"] == pytest.approx(3.0, abs=5 * metrics["fit_a_err"])
    assert 0 < metrics["fit_a_err"] < 0.05


def test_why_a_fit_failed_is_kept_for_the_panel():
    unreadable = CustomFit("a*x^2")
    assert unreadable.fit(_x(), _x()) is None
    assert "**" in unreadable.last_error

    too_few = CustomFit("a*x**2+b*x+c")
    assert too_few.fit(np.arange(3.0), np.arange(3.0)) is None
    assert "3 parameters" in too_few.last_error

    no_solution = CustomFit("a*sqrt(-1-x**2)")
    assert no_solution.fit(_x(), _x()) is None
    assert "start values" in no_solution.last_error


def test_gaps_in_the_profile_are_left_out():
    x = _x()
    y = 3.0 * x + 7.0
    y[10:14] = np.nan

    assert CustomFit("a*x+b").fit(x, y).metrics["fit_a"] == pytest.approx(3.0)


def test_a_live_profile_is_refitted_from_where_the_last_fit_ended():
    x = _x()
    fit = CustomFit("a*sin(b*x+c)+d")
    fit.fit(x, 50.0 * np.sin(0.31 * x + 1.0) + 200.0 + _noise(x, 2.0))
    searched = []
    original = fit._start_points

    def counting(*args):
        for item in original(*args):
            searched.append(item)
            yield item

    fit._start_points = counting
    result = fit.fit(x, 52.0 * np.sin(0.312 * x + 1.1) + 198.0 + _noise(x, 2.0, seed=2))

    assert len(searched) == 1  # the previous parameters were enough
    assert result.metrics["fit_b"] == pytest.approx(0.312, rel=0.01)

    fit.configure("a*sin(b*x+c)+d", "")
    assert fit._previous is None  # a new formula starts afresh


# -- cubic spline --------------------------------------------------------------

def test_the_plain_spline_passes_through_every_sample():
    x = _x(30)
    y = 80.0 * np.exp(-(x - 60.0) ** 2 / (2 * 8.0 ** 2)) + _noise(x, 2.0)

    result = CubicSplineFit().fit(x, y)

    assert result.name == "Cubic spline"
    assert result.x.size >= 10 * x.size
    assert np.interp(x, result.x, result.y) == pytest.approx(y, abs=0.5)


def test_the_spline_measures_peak_and_width_between_the_samples():
    x = np.arange(0.0, 41.0, 2.0)  # coarse: the peak at 19.3 is on no sample
    sigma = 4.0
    y = 100.0 * np.exp(-(x - 19.3) ** 2 / (2 * sigma ** 2)) + 5.0

    metrics = CubicSplineFit().fit(x, y).metrics

    assert metrics["fit_peak_position"] == pytest.approx(19.3, abs=0.1)
    assert metrics["fit_peak_value"] == pytest.approx(105.0, abs=0.5)
    assert metrics["fit_fwhm"] == pytest.approx(2.3548 * sigma, rel=0.02)


def test_smoothing_brings_a_noisy_profile_closer_to_what_is_underneath():
    x = _x(200)
    clean = 80.0 * np.exp(-(x - 60.0) ** 2 / (2 * 8.0 ** 2)) + 10.0
    y = clean + _noise(x, 5.0)

    def error(smoothing):
        result = CubicSplineFit(smoothing).fit(x, y)
        return float(np.sqrt(np.mean((result.y - np.interp(result.x, x, clean)) ** 2)))

    assert error(1.0) < 0.5 * error(0.0)
    assert CubicSplineFit(1.0).fit(x, y).metrics["fit_fwhm"] == pytest.approx(
        2.3548 * 8.0, rel=0.1
    )


def test_a_peak_cut_off_by_the_end_of_the_profile_has_no_width():
    x = _x(50)
    result = CubicSplineFit().fit(x, x.copy())  # rises to the last sample

    assert "fit_fwhm" not in result.metrics
    assert "FWHM not within the profile" in result.summary
    assert result.metrics["fit_peak_position"] == pytest.approx(100.0)


def test_a_spline_copes_with_gaps_repeats_and_too_few_points():
    x = np.array([0.0, 1.0, 1.0, 2.0, 3.0, 4.0, 5.0])
    y = np.array([0.0, 1.0, 3.0, np.nan, 3.0, 2.0, 1.0])

    result = CubicSplineFit().fit(x, y)
    assert np.interp(1.0, result.x, result.y) == pytest.approx(2.0, abs=0.05)

    short = CubicSplineFit()
    assert short.fit(x[:3], np.array([0.0, 1.0, 2.0])) is None
    assert "4 points" in short.last_error


def test_noise_is_estimated_from_the_curve_itself():
    x = _x(2000)
    smooth = 50.0 * np.sin(x / 15.0)

    assert estimate_noise(smooth + _noise(x, 4.0)) == pytest.approx(4.0, rel=0.1)
    assert estimate_noise(smooth) < 0.05


def test_half_maximum_is_measured_from_the_baseline():
    x = np.linspace(-10.0, 10.0, 2001)
    y = 7.0 + np.clip(1.0 - np.abs(x) / 4.0, 0.0, None)  # triangle, FWHM 4

    assert full_width_at_half_maximum(x, y) == pytest.approx(4.0, abs=0.01)
    assert full_width_at_half_maximum(x, np.full_like(x, 3.0)) is None


def test_a_frequency_that_only_fits_at_the_samples_is_not_an_answer():
    """On whole-pixel positions b and b + 2*pi fit the samples equally well."""
    x = np.arange(120.0)
    y = 200.0 + 50.0 * np.sin(0.31 * x + 1.0)

    found = CustomFit("a*sin(b*x+c)+d").fit(x, y)
    assert abs(found.metrics["fit_b"]) == pytest.approx(0.31, rel=1e-3)
    # The curve drawn between the samples stays within the data's range.
    assert found.y.max() <= 251.0 and found.y.min() >= 149.0

    aliased = CustomFit("a*sin(b*x+c)+d", f"a=50, b={0.31 + 2 * np.pi}, c=1, d=200")
    assert aliased.fit(x, y) is None


def test_a_fit_that_overflows_on_the_way_gives_a_curve_or_a_reason():
    """numpy's overflow warning used to escape from the formula's namespace."""
    x = _x()
    fit = CustomFit("a*exp(b*x)")

    assert fit.evaluate(x, 1.0, 1e6)[-1] == np.inf
    result = fit.fit(x, 2.0 * np.exp(0.03 * x))
    assert result.metrics["fit_b"] == pytest.approx(0.03, rel=1e-3)


def test_candidates_too_large_to_square_are_skipped_not_raised():
    """Positions in nanometres make exp(b*x) astronomically large for most b."""
    x = np.arange(100) * 65.0

    result = CustomFit("a*exp(b*x)+c").fit(x, 5.0 * np.exp(0.0004 * x) + 3.0)

    assert result.metrics["fit_b"] == pytest.approx(0.0004, rel=1e-3)


# -- the Gaussian fit on scaled profiles ---------------------------------------

@pytest.mark.parametrize("step", [1.0, 0.02, 0.001, 65.0])
def test_the_gaussian_fit_does_not_assume_positions_are_pixels(step):
    """Its starting width was at least 1, far too wide for a peak in micrometres."""
    rng = np.random.default_rng(0)
    found = 0
    for _ in range(60):
        count = int(rng.integers(40, 200))
        x = np.arange(count) * step
        length = count * step
        center = rng.uniform(0.2, 0.8) * length
        sigma = rng.uniform(0.02, 0.1) * length
        amplitude = rng.uniform(20.0, 500.0)
        y = (
            amplitude * np.exp(-(x - center) ** 2 / (2 * sigma ** 2))
            + rng.uniform(0.0, 300.0)
            + rng.normal(0.0, 0.03 * amplitude, count)
        )
        result = GaussianFit().fit(x, y)
        found += bool(
            result is not None
            and abs(result.metrics["fit_center"] - center) < 0.3 * sigma
            and abs(result.metrics["fit_sigma"] - sigma) < 0.3 * sigma
        )

    assert found == 60


# -- the search for a start ----------------------------------------------------

@pytest.mark.parametrize("expression, linear", [
    ("a*sin(b*x+c)+d", {"a", "d"}),
    ("a*exp(-(x-b)**2/(2*c**2))+d*exp(-(x-e)**2/(2*f**2))+g", {"a", "d", "g"}),
    ("a*x**2+b*x+c", {"a", "b", "c"}),
    ("a*b*x+c", {"a", "c"}),          # a and b multiply: only one of them
    ("x/a+b", {"b"}),                 # a cannot even be 0
    ("exp(-x/b)", set()),
    ("(a+b)**2*x+c*abs(d)", {"c"}),
])
def test_parameters_the_formula_is_linear_in_are_recognised(expression, linear):
    fit = CustomFit(expression)
    x = _x()

    found = fit._linear_parameters(x, range(len(fit.parameters)), np.random.default_rng(0))

    assert {fit.parameters[index] for index in found} == linear


def test_a_formula_linear_in_everything_is_solved_without_a_search():
    x = _x()
    y = 0.02 * x ** 2 - 3.0 * x + 7.0
    fit = CustomFit("a*x**2+b*x+c")
    scored = []
    solve = fit._solve_linear
    fit._solve_linear = lambda *args: scored.append(1) or solve(*args)

    result = fit.fit(x, y)

    assert len(scored) == 1

    assert result.metrics["fit_a"] == pytest.approx(0.02)
    assert result.metrics["fit_b"] == pytest.approx(-3.0)
    assert result.metrics["fit_c"] == pytest.approx(7.0)


def test_two_gaussians_typed_by_hand_are_found_without_start_values():
    """Seven parameters: three are solved for, four are searched."""
    rng = np.random.default_rng(4)
    expression = "a*exp(-(x-b)**2/(2*c**2))+d*exp(-(x-e)**2/(2*f**2))+g"
    found = 0
    for _ in range(12):
        x = np.arange(int(rng.integers(80, 300))) * float(rng.choice([1.0, 0.05, 65.0]))
        length = x[-1]
        first, second = rng.uniform(0.15, 0.4) * length, rng.uniform(0.6, 0.85) * length
        y = (
            rng.uniform(100, 500) * np.exp(-(x - first) ** 2 / (2 * (0.04 * length) ** 2))
            + rng.uniform(100, 500) * np.exp(-(x - second) ** 2 / (2 * (0.03 * length) ** 2))
            + 50.0 + rng.normal(0.0, 4.0, x.size)
        )
        result = CustomFit(expression).fit(x, y)
        if result is None:
            continue
        centres = sorted((result.metrics["fit_b"], result.metrics["fit_e"]))
        found += centres == pytest.approx([first, second], abs=0.01 * length)

    assert found >= 10
