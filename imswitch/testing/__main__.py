"""``python -m imswitch.testing [--demo NAME | --setup FILE] [SCRIPT]``

Start ImSwitch on a simulated microscope in a throwaway HOME, run SCRIPT in
it, close it, and print what happened. Exit code 0 only when the run succeeded.
"""
import argparse
import json
import sys

from . import DEFAULT_MODULES, run


def main(argv=None):
    parser = argparse.ArgumentParser(prog='python -m imswitch.testing',
                                     description=__doc__.strip().splitlines()[-2])
    parser.add_argument('script', nargs='?', help='a .py file; without it the '
                        'program is only started and closed')
    parser.add_argument('--setup', help='shipped setup, by file name')
    parser.add_argument('--demo', help='demo name (python -m imswitch.demo lists them)')
    parser.add_argument('--modules', default=','.join(DEFAULT_MODULES),
                        help='comma-separated module ids (default: %(default)s)')
    parser.add_argument('--home', help='throwaway HOME to use (default: a new one)')
    parser.add_argument('--timeout', type=float, default=120.0)
    parser.add_argument('--viewer', choices=('auto', 'real', 'stub'), default='auto')
    parser.add_argument('--screenshot', action='store_true',
                        help='save final.png of the window before closing')
    parser.add_argument('--allow-errors', action='store_true')
    parser.add_argument('--allow-dialogs', action='store_true')
    parser.add_argument('--json', action='store_true', help='print the result as JSON')
    args = parser.parse_args(argv)

    result = run(args.script, setup=args.setup, demo=args.demo,
                 modules=[m for m in args.modules.split(',') if m], home=args.home,
                 timeout=args.timeout, viewer=args.viewer, screenshot=args.screenshot,
                 allowErrors=args.allow_errors, allowDialogs=args.allow_dialogs)
    if args.json:
        print(json.dumps(result.__dict__, indent=1, default=repr))
    else:
        print(result.explain())
        if result.reported:
            print('reported:', json.dumps(result.reported, indent=1, default=repr))
        for path in result.screenshots:
            print('screenshot:', path)
    return 0 if result.ok else 1


if __name__ == '__main__':
    sys.exit(main())
