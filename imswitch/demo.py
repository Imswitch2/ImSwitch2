""" Start ImSwitch on one of the simulated microscopes it ships with.

    python -m imswitch.demo              # lists the demos
    python -m imswitch.demo monalisa     # or: --monalisa
    imswitch-demo sted --debug

A demo is ``imswitch --demo <name>``, which is ``--setup`` with a shipped mock
setup: it runs without hardware, for this run only, and leaves the setup
ImSwitch normally starts with alone.
Arguments other than the demo's name go to ``imswitch`` unchanged. """
import os
import sys
from dataclasses import dataclass


@dataclass(frozen=True)
class Demo:
    name: str
    summary: str
    setups: tuple  # shipped setup files, by file name; the first one present is used


#: A demo whose setup this installation does not ship is not offered.
DEMOS = (
    Demo('widefield', 'Widefield: a camera, a laser, an XY stage and a focus drive on a virtual '
                      'cell (tubulin); tiling, autofocus, timelapse.',
         ('widefield_mock_setup.json', 'example_mock.json')),
    # The two setups with a virtual sample: what is scanned shows structure.
    Demo('monalisa', 'MoNaLISA: a scanned foci lattice on virtual rsEGFP2 mitochondria.',
         ('simple_monalisa_mock_scan_setup.json', 'mock_scan_monalisa_live.json')),
    Demo('sted', 'STED: galvos, an APD and a 775 nm donut on a virtual vimentin cell.',
         ('sted_mock_setup.json', 'simple_mock_setup.json', 'galvo_apd_mock_scan_setup.json')),
    Demo('confocal', 'Confocal point scanning with galvos and an APD on a virtual sample.',
         ('confocal_mock_setup.json', 'simple_mock_setup.json', 'galvo_apd_mock_scan_setup.json')),
    Demo('slm', 'STED with a simulated SLM: the SLMs panel (SLMCore) without hardware.',
         ('sted_slm_mock_setup.json',)),
    Demo('etsted', 'Event-triggered STED: widefield events on a cell trigger STED close-ups.',
         ('etsted_advanced_mock_setup.json',)),
    Demo('storm', 'STORM: blinking Alexa 647 single molecules on a virtual cell (tubulin).',
         ('storm_mock_setup.json',)),
    Demo('flim', 'Point scanning with a simulated time tagger: lifetime imaging.',
         ('galvo_flim_mock_scan_setup.json',)),
)


def shippedSetupOf(demo):
    """ ``(name relative to the shipped setup folder, path)`` of the first of
    the demo's setups this installation ships, or None. """
    from imswitch.imcontrol.model import setupfolder

    folder = setupfolder.shippedSetupFolder()
    for fileName in demo.setups:
        found = setupfolder.findSetupFile(folder, fileName)
        if found is not None:
            return found, setupfolder.setupFilePath(folder, found)
    return None


def availableDemos():
    """ The demos this installation can run, in listing order. """
    return [demo for demo in DEMOS if shippedSetupOf(demo) is not None]


def describeDemos():
    demos = availableDemos()
    width = max((len(demo.name) for demo in demos), default=0)
    lines = ['Simulated microscopes (no hardware needed):', '']
    lines += [f'  {demo.name.ljust(width)}  {demo.summary}' for demo in demos]
    lines += ['', 'Start one with:  python -m imswitch.demo <name>',
              'Options of imswitch (--debug, --scale) may follow the name.']
    return '\n'.join(lines)


def splitArguments(argv):
    """ ``(demo name or None, arguments for imswitch)`` from the command line
    after the program name. The name is the first argument that is not an
    option, or an option spelling a demo (``--monalisa``); the values of
    ``--scale`` and ``--modules`` are not taken for a name. """
    names = {demo.name for demo in DEMOS}
    name, rest, skip = None, [], False
    for arg in argv:
        if skip:
            rest.append(arg)
            skip = False
        elif name is None and arg.startswith('--') and arg[2:].lower() in names:
            name = arg[2:].lower()
        elif name is None and not arg.startswith('-'):
            name = arg.lower()
        else:
            rest.append(arg)
            skip = arg in ('--scale', '--modules')
    return name, rest


def findDemo(name):
    """ The available demo of this name; ValueError, listing the demos, when
    there is none. """
    demo = next((d for d in availableDemos() if d.name == str(name).lower()), None)
    if demo is None:
        raise ValueError(f'there is no demo "{name}"; there are: '
                         + ', '.join(d.name for d in availableDemos()))
    return demo


#: Where a demo's setup is copied, inside the setup folder: a hidden folder,
#: which the setup lists, the setup picker and name lookups all skip.
DEMO_FOLDER = '.demo'


def placeSetup(name):
    """ The setup of the demo ``name``, freshly copied from the one ImSwitch
    ships, as the setup folder names it: ``.demo/<shipped name>``. The copy
    is replaced at every launch, so a demo always runs the shipped setup --
    never a file of the same name the user edited in the setup folder, which
    is left alone -- and what a demo saves to its setup lasts until the next.

    Imports ImControl, so call it once the application is prepared. """
    from imswitch.imcontrol.model import configfiletools, setup_patch

    relName, shippedPath = shippedSetupOf(findDemo(name))
    demoName = f'{DEMO_FOLDER}/{relName}'.replace('\\', '/')
    target = configfiletools.getSetupFilePath(demoName)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(shippedPath, encoding='utf-8') as shipped:
        setup_patch.writeTextAtomically(target, shipped.read())
    return demoName


def useForThisRun(name):
    """ Run on the demo ``name`` (``imswitch --demo``): its setup is placed
    (see placeSetup) and used as ``--setup`` would, for this run only; the
    setup ImSwitch normally starts with is not changed. The command line
    keeps ``--demo``, so a restart places the shipped setup again. """
    from imswitch.imcontrol.model import configfiletools

    setupName = placeSetup(name)
    configfiletools.useSetupForThisRun(setupName)
    return setupName


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    name, rest = splitArguments(argv)
    if name is None or any(arg in ('-h', '--help', '--list') for arg in argv):
        print(describeDemos())
        return 0
    if any(arg == '--setup' or arg.startswith('--setup=') for arg in rest):
        print('A demo brings its own setup; leave --setup out.', file=sys.stderr)
        return 2

    if name not in {demo.name for demo in DEMOS}:
        print(f'There is no demo "{name}".\n\n{describeDemos()}', file=sys.stderr)
        return 2

    from imswitch.__main__ import main as launch

    sys.argv = [sys.argv[0], '--demo', name, *rest]
    launch()
    return 0


if __name__ == '__main__':
    sys.exit(main())
