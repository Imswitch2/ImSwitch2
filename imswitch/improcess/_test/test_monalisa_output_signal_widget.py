"""Global output convention is accessible in the DLL-equivalent advanced UI."""

from imswitch.improcess.reconstructors.monalisa.advanced_settings import AdvancedReconstructionDialog
from imswitch.improcess.reconstructors.monalisa.params import default_params


def test_global_output_signal_is_editable_in_dll_equivalent(qapp):
    dialog = AdvancedReconstructionDialog(default_params(), dll_equivalent=True)
    try:
        assert dialog.outputSignal.isEnabled()
        assert dialog.values()["output_signal"] == "integrated"
        index = dialog.outputSignal.findData("amplitude")
        assert index >= 0
        dialog.outputSignal.setCurrentIndex(index)
        assert dialog.values()["output_signal"] == "amplitude"
    finally:
        dialog.close()
