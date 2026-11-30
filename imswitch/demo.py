""" Start ImSwitch on one of the simulated microscopes it ships with.

    python -m imswitch.demo              # lists the demos
    python -m imswitch.demo monalisa     # or: --monalisa
    imswitch-demo sted --debug

A demo is ``imswitch --demo <name>``, which is ``--setup`` with a shipped mock
setup: it runs without hardware, for this run only, and leaves the setup
ImSwitch normally starts with alone.
Arguments other than the demo's name go to ``imswitch`` unchanged. """
import os
import shutil
import sys
from dataclasses import dataclass


@dataclass(frozen=True)
class Demo:
    name: str
    summary: str
    setups: tuple  # shipped setup files, by file name; the first one present is used


#: A demo whose setup this installation does not ship is not offered.
DEMOS = (
    Demo('widefield', 'Camera and stage on a virtual cell (tubulin): live view, snap, recording.',
         ('example_mock.json',)),
    # The two setups with a virtual sample: what is scanned shows structure.
    Demo('monalisa', 'MoNaLISA: a scanned foci lattice on virtual rsEGFP2 mitochondria.',
         ('simple_monalisa_mock_scan_setup.json', 'mock_scan_monalisa_live.json')),
    Demo('sted', 'STED: galvos, an APD and a 775 nm donut on a virtual vimentin cell.',
         ('sted_mock_setup.json', 'simple_mock_setup.json', 'galvo_apd_mock_scan_setup.json')),
    Demo('confocal', 'Confocal point scanning with galvos and an APD on a virtual sample.',
         ('simple_mock_setup.json', 'galvo_apd_mock_scan_setup.json')),
    Demo('etsted', 'Event-triggered STED: a widefield camera triggers scans.',
         ('etsted_advanced_mock_setup.json',)),
    Demo('flim', 'Point scanning with a simulated time tagger: lifetime imaging.',
         ('galvo_flim_mock_scan_setup.json',)),
    Demo('lightsheet', 'Light sheet (Snouty) with setup modes and smart modes.',
         ('example_snouty_smart_modes.json',)),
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
    option, or an option spelling a demo (``--monalisa``); the value of
    ``--scale`` is not taken for a name. """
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
            skip = arg == '--scale'
    return name, rest


def findDemo(name):
    """ The available demo of this name; ValueError, listing the demos, when
    there is none. """
    demo = next((d for d in availableDemos() if d.name == str(name).lower()), None)
    if demo is None:
        raise ValueError(f'there is no demo "{name}"; there are: '
                         + ', '.join(d.name for d in availableDemos()))
    return demo


def placeSetup(name):
    """ The setup of the demo ``name`` as ``--setup`` takes it: its name in
    the setup folder in use. A folder that does not hold the file (another
    folder was chosen in Preferences, or the examples were removed) gets a
    copy; a file that is there is used as it is and never overwritten.

    Imports ImControl, so call it once the application is prepared. """
    from imswitch.imcontrol.model import configfiletools

    relName, shippedPath = shippedSetupOf(findDemo(name))
    target = configfiletools.getSetupFilePath(relName)
    if not os.path.isfile(target):
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copyfile(shippedPath, target)
    return relName


def withSetupInsteadOfDemo(argv, setupName):
    """ ``argv`` with ``--demo NAME`` (or ``--demo=NAME``) replaced by
    ``--setup setupName``. """
    out, skip = [], False
    for arg in argv:
        if skip:
            skip = False
        elif arg == '--demo':
            out += ['--setup', setupName]
            skip = True
        elif arg.startswith('--demo='):
            out += ['--setup', setupName]
        else:
            out.append(arg)
    return out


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
