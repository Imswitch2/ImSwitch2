"""Offline closed-loop test of the bleaching-compensated MoNaLISA timelapse.

    python simulate.py [SCRIPT] [--start 5] [--exponent 0.84] [--saturation 13.1]
                       [--plant demo|slow|steep] [--seeds 40] [--set NAME=VALUE ...]

Runs the script's own controller -- its constants and its Planner class,
taken from the file with ast, nothing that touches a microscope -- against a
model of the sample, many times with different noise, and prints how well it
held the target. Seconds instead of a quarter of an hour per timelapse, so
settings can be compared before a sample is spent on them.

The sample model (fitted to the MoNaLISA demo: its rsEGFP2 virtual sample at
EXC 10 %, OFF 15 %, a 324-frame scan):

    intensity   I_t = N_t * f(P_t) * exp(noise)
    response    f(P) = 1 - exp(-(P / psat) ** m)
    bleaching   N_{t+1} = N_t * exp(-(k0 + k1 * f(P_t) + k2 * P_t))

The demo gives m = 0.9, psat = 11.6 %, k0 = 1.6 %, k1 = 1.2 %, k2 = 0.11 % per
% of 405, and 1.3 % noise per timepoint; it reproduces the demo's intensity
and power traces of the original script to a few %. 'slow' bleaches about 1 %
per timepoint (holdable for the whole run), 'steep' answers with exponent 2
and saturates at 40 %. Put your own sample's numbers in with --plant-set.
"""
import argparse
import ast
import math
import os

import numpy as np

PLANTS = {
    'demo': dict(psat=11.6, m=0.9, k0=0.016, k1=0.012, k2=0.0011, noise=0.013),
    'slow': dict(psat=11.6, m=0.9, k0=0.004, k1=0.004, k2=0.0004, noise=0.013),
    'steep': dict(psat=40.0, m=2.0, k0=0.016, k1=0.012, k2=0.0011, noise=0.013),
}

_MICROSCOPE = {'scanState', 'settable', 'describe', 'checkLasers', 'setScanPower', 'switchOff',
               'recordScan', 'pixelSizeNm', 'lockCalibration', 'reconstruct', 'measure',
               'waitForSlot', 'runTimelapse', 'runCalibration', 'summarize'}


def loadController(path, **overrides):
    """The script's UPPER_CASE constants, classes and pure functions, as a namespace."""
    tree = ast.parse(open(path, encoding='utf-8').read())
    keep = []
    for node in tree.body:
        if isinstance(node, ast.Import):
            keep.append(node)
        elif isinstance(node, ast.ImportFrom) and not (node.module or '').startswith('imswitch'):
            keep.append(node)
        elif isinstance(node, ast.Assign) and all(isinstance(t, ast.Name) and t.id.isupper()
                                                  for t in node.targets):
            keep.append(node)
        elif isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name not in _MICROSCOPE:
            keep.append(node)
    namespace = {}
    exec(compile(ast.Module(body=keep, type_ignores=[]), path, 'exec'), namespace)
    namespace.update(overrides)
    if 'Planner' not in namespace:
        raise SystemExit(f'{path} has no Planner class: not the compensated timelapse')
    return namespace


class Sample:
    def __init__(self, rng, psat, m, k0, k1, k2, noise):
        self.rng, self.psat, self.m = rng, psat, m
        self.k0, self.k1, self.k2, self.noise = k0, k1, k2, noise
        self.n = 1.0

    def f(self, power):
        return 1.0 - math.exp(-(max(power, 0.0) / self.psat) ** self.m)

    def scan(self, power):
        """One timepoint at this 405 power: its mean intensity; bleaches the sample."""
        k = self.k0 + self.k1 * self.f(power) + self.k2 * power
        mean = (1.0 - math.exp(-k)) / k     # the scan's mean over its own bleaching
        value = self.n * mean * self.f(power) * math.exp(self.rng.normal(0.0, self.noise))
        self.n *= math.exp(-k)
        return value


def timelapse(namespace, sample, decimals=1):
    """runTimelapse() with the sample for the microscope; powers rounded as the widget does."""
    planner = namespace['Planner']()
    power = round(planner.start(), decimals)
    for t in range(namespace['TIMEPOINTS']):
        decision = planner.record(t, power, sample.scan(power))
        if decision.next_power is not None:
            power = max(round(decision.next_power, decimals), 10.0 ** -decimals)
    return planner


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('script', nargs='?',
                        default=os.path.join(here, 'monalisa_bleach_compensated_timelapse.py'))
    parser.add_argument('--start', type=float, help='START_POWER_ACT')
    parser.add_argument('--exponent', type=float, help='RESPONSE_EXPONENT')
    parser.add_argument('--saturation', type=float, help='SATURATION_POWER (0 = None)')
    parser.add_argument('--set', nargs='*', default=[], metavar='NAME=VALUE',
                        help='any other constant of the script, e.g. GAIN=0.7 CORRECT_EVERY=5')
    parser.add_argument('--plant', choices=sorted(PLANTS), default='demo')
    parser.add_argument('--plant-set', nargs='*', default=[], metavar='NAME=VALUE',
                        help='sample model numbers, e.g. k0=0.005 m=2 psat=40')
    parser.add_argument('--seeds', type=int, default=40)
    parser.add_argument('--hold-until', type=int, default=30,
                        help='score the timepoints from the reference up to this one')
    args = parser.parse_args()

    overrides = {}
    if args.start is not None:
        overrides['START_POWER_ACT'] = args.start
    if args.exponent is not None:
        overrides['RESPONSE_EXPONENT'] = args.exponent
    if args.saturation is not None:
        overrides['SATURATION_POWER'] = args.saturation or None
    for item in args.set:
        name, value = item.split('=', 1)
        overrides[name] = ast.literal_eval(value)
    plant = dict(PLANTS[args.plant])
    for item in args.plant_set:
        name, value = item.split('=', 1)
        plant[name] = float(value)

    namespace = loadController(args.script, **overrides)
    first = namespace['SETTLE_TIMEPOINTS'] + namespace['REFERENCE_TIMEPOINTS']
    end = min(args.hold_until, namespace['TIMEPOINTS'])
    rms, within, lost, final = [], [], [], []
    for seed in range(args.seeds):
        planner = timelapse(namespace, Sample(np.random.default_rng(seed), **plant))
        rel = np.asarray(planner.intensities) / planner.target - 1.0
        rms.append(np.sqrt(np.mean(rel[first:end] ** 2)))
        within.append(np.mean(np.abs(rel[first:]) <= 0.05))
        lost.append(planner.lostAt if planner.lostAt is not None else namespace['TIMEPOINTS'])
        final.append(rel[-1] + 1.0)
    print(f'{os.path.basename(args.script)} on the {args.plant} sample {plant}, '
          f'{args.seeds} runs, settings {overrides or "as in the script"}:')
    print(f'  rms deviation from the target, timepoints {first}-{end - 1}: {np.mean(rms):.1%}')
    print(f'  timepoints within 5 % of the target (from {first} on):  {np.mean(within):.0%}')
    print(f'  405 reached its ceiling at timepoint:          {np.mean(lost):.1f}')
    print(f'  last timepoint, of the target:                 {np.mean(final):.0%}')


if __name__ == '__main__':
    main()
