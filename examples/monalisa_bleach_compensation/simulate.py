"""Offline closed-loop test of the bleaching-compensated MoNaLISA timelapse.

    python simulate.py [SCRIPT] [--start 5] [--max 30] [--exponent 0.4]
                       [--plant hela|demo|slow|steep] [--seeds 40] [--set NAME=VALUE ...]

Runs the script's own controller -- its constants and its Planner class,
taken from the file with ast, nothing that touches a microscope -- against a
model of the sample, many times with different noise, and prints how well it
held the target and how it compares with the naive timelapse, the same
sample at a constant START_POWER_ACT. Seconds instead of a quarter of an
hour per timelapse, so settings can be compared before a sample is spent
on them.

The sample model:

    intensity   I_t = N_t * f(P_t) * exp(noise)
    response    f(P) = 1 - exp(-(P / psat) ** m)      (a power law P ** m for psat >> P)
    bleaching   N_{t+1} = N_t * exp(-(k0 + k1 * f(P_t) + k2 * P_t))

'hela' (the default) is fitted to seven timelapses of HeLa OMP25-rsEGFP2
(OFF 125 mW, EXC 100 mW, 405 1 ms; 405 fixed at 10 mW, or compensated from
10 mW up to 50 mW): signal ~ P ** 0.2 between 10 and 50 mW, bleaching
2 % + 0.12 % per mW of 405 per timepoint, 3 % noise per timepoint. Below
10 mW it was not measured: try --plant-set m=0.5 and m=1 as well. 'demo' is
the MoNaLISA demo's rsEGFP2 virtual sample (EXC 10 %, OFF 15 %: m = 0.9,
psat = 11.6 %, 1.3 % noise); 'slow' bleaches about 1 % per timepoint,
'steep' answers with exponent 2 and saturates at 40. Put your own sample's
numbers in with --plant-set.
"""
import argparse
import ast
import math
import os

import numpy as np

PLANTS = {
    'hela': dict(psat=1e9, m=0.2, k0=0.02, k1=0.0, k2=0.0012, noise=0.03),
    'demo': dict(psat=11.6, m=0.9, k0=0.016, k1=0.012, k2=0.0011, noise=0.013),
    'slow': dict(psat=11.6, m=0.9, k0=0.004, k1=0.004, k2=0.0004, noise=0.013),
    'steep': dict(psat=40.0, m=2.0, k0=0.016, k1=0.012, k2=0.0011, noise=0.013),
}

_MICROSCOPE = {'scanState', 'settable', 'describe', 'checkLasers', 'powerDecimals',
               'setScanPower', 'checkScanPower', 'switchOff', 'recordScan', 'pixelSizeNm',
               'lockGrid', 'reconstruct', 'measure', 'waitForSlot', 'runTimelapse',
               'summarize'}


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


def timelapse(namespace, sample):
    """runTimelapse() with the sample for the microscope; powers rounded as the script does."""
    decimals = namespace['POWER_DECIMALS']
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
    parser.add_argument('--max', type=float, help='MAX_POWER_ACT')
    parser.add_argument('--exponent', type=float, help='RESPONSE_EXPONENT')
    parser.add_argument('--set', nargs='*', default=[], metavar='NAME=VALUE',
                        help='any other constant of the script, e.g. GAIN=0.7 CORRECT_EVERY=5')
    parser.add_argument('--plant', choices=sorted(PLANTS), default='hela')
    parser.add_argument('--plant-set', nargs='*', default=[], metavar='NAME=VALUE',
                        help='sample model numbers, e.g. k0=0.005 m=2 psat=40')
    parser.add_argument('--seeds', type=int, default=40)
    parser.add_argument('--hold-until', type=int, default=30,
                        help='score the timepoints from the reference up to this one')
    args = parser.parse_args()

    overrides = {}
    if args.start is not None:
        overrides['START_POWER_ACT'] = args.start
    if args.max is not None:
        overrides['MAX_POWER_ACT'] = args.max
    if args.exponent is not None:
        overrides['RESPONSE_EXPONENT'] = args.exponent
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
    rms, within, lost, final, floor, curves = [], [], [], [], [], []
    for seed in range(args.seeds):
        planner = timelapse(namespace, Sample(np.random.default_rng(seed), **plant))
        curves.append(planner.intensities)
        rel = (np.asarray(planner.intensities[first:])
               / np.asarray(planner.targets[first:], dtype=float) - 1.0)
        rms.append(np.sqrt(np.mean(rel[:end - first] ** 2)))
        within.append(np.mean(np.abs(rel) <= 0.05))
        lost.append(planner.lostAt if planner.lostAt is not None else namespace['TIMEPOINTS'])
        level = planner.targets[first - 1] / namespace['TARGET_FRACTION']   # the starting level
        final.append(planner.intensities[-1] / level)
        floor.append(min(planner.intensities[first:]) / level)
    print(f'{os.path.basename(args.script)} on the {args.plant} sample {plant}, '
          f'{args.seeds} runs, settings {overrides or "as in the script"}:')
    print(f'  rms deviation from the (moving) target, timepoints {first}-{end - 1}: '
          f'{np.mean(rms):.1%}')
    print(f'  timepoints within 5 % of the (moving) target (from {first} on):  '
          f'{np.mean(within):.0%}')
    print(f'  405 reached its ceiling at timepoint:          {np.mean(lost):.1f}')
    print(f'  last timepoint, of the starting level:         {np.mean(final):.0%}')
    print(f'  lowest timepoint, of the starting level:       {np.mean(floor):.0%}')
    # against the naive timelapse: START_POWER_ACT throughout, same sample, no noise
    sample = Sample(np.random.default_rng(0), **dict(plant, noise=0.0))
    naive = np.array([sample.scan(namespace['START_POWER_ACT'])
                      for _ in range(namespace['TIMEPOINTS'])])
    ratio = np.mean(curves, axis=0)[first:] / naive[first:]
    print(f'  against START_POWER_ACT throughout (mean of the runs / naive), from timepoint '
          f'{first} on:')
    print(f'    lowest {ratio.min():.2f}  last {ratio[-1]:.2f}  mean {ratio.mean():.2f}')


if __name__ == '__main__':
    main()
