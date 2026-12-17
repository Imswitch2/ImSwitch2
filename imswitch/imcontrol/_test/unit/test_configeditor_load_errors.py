"""What the Config Studio tells the user when a file cannot be opened."""
import pytest

from imswitch.imcontrol.model.configeditor.io import load_config_file


def test_invalid_json_names_the_file_and_the_place(tmp_path):
    path = tmp_path / "broken.json"
    path.write_text('{"detectors": {\n  "cam": }', encoding="utf-8")
    with pytest.raises(ValueError) as error:
        load_config_file(str(path))
    text = str(error.value)
    assert str(path) in text and "line 2" in text


def test_a_json_list_is_not_a_setup(tmp_path):
    path = tmp_path / "list.json"
    path.write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(ValueError, match="JSON object"):
        load_config_file(str(path))
