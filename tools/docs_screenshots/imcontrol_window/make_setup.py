"""Write the screenshot setup (no 'mock' in any displayed name) into the private config."""
import json, os, sys
from pathlib import Path
src = Path(__file__).resolve().parents[3] / 'imswitch/_data/user_defaults/imcontrol_setups/mock/point_scanning/simple_mock_setup.json'
d = json.loads(src.read_text())
variant = sys.argv[1] if len(sys.argv) > 1 else 'confocal'
def laser(ao, line, wl):
    return {"analogChannel": f"Dev1/{ao}", "digitalLine": f"Dev1/port0/{line}",
            "managerName": "NidaqLaserManager", "managerProperties": {},
            "wavelength": wl, "valueRangeMin": 0, "valueRangeMax": 5}
lasers = {"488 nm": laser("ao3", "line1", 488), "640 nm": laser("ao5", "line3", 640)}
pos = d['positioners']
positioners = {"Galvo X": dict(pos['X'], axes=["X"]), "Galvo Y": dict(pos['Y'], axes=["Y"])}
import copy
base = d['detectors']['APD']
def apd(ctr, pfi, band):
    a = copy.deepcopy(base)
    a['managerProperties'].update({"ctrInputLine": f"Dev1/{ctr}", "terminal": pfi})
    a['managerProperties']['mockSample'] = {
        "axes": {"Galvo X": 5.0, "Galvo Y": 5.0},
        "image": "cell_tubulin_vimentin",
        "excitation": list(lasers),
        "detectionBandNm": band,
        "darkCountRate": 250,
    }
    return a
detectors = {"APD green": apd("ctr0", "PFI0", [500, 560]), "APD red": apd("ctr1", "PFI1", [660, 740])}
out = {
    "__comment__": "Two-colour point-scanning confocal on simulated hardware (simulated NI-DAQ), "
                   "imaging a virtual cell with tubulin (AF488) and vimentin (ATTO 647N). "
                   "Written for the documentation screenshot.",
    "detectors": detectors,
    "lasers": lasers,
    "positioners": positioners,
    "scan": d['scan'],
    "nidaq": d['nidaq'],
    "availableWidgets": d['availableWidgets'],
    "processing": d['processing'],
}
dst = Path(os.environ['HOME']) / 'ImSwitchConfig/imcontrol_setups' / f'{sys.argv[2] if len(sys.argv) > 2 else "confocal_two_colour"}.json'
dst.write_text(json.dumps(out, indent=2))
print(dst)
