"""Guard against testing a different Bluetooth stack from the selected Core."""

import json
from importlib.metadata import version
from importlib.resources import files

import pytest
from packaging.requirements import Requirement


@pytest.mark.parametrize("package", ["bleak", "habluetooth"])
def test_bluetooth_version_matches_home_assistant(package):
    manifest = files("homeassistant").joinpath("components/bluetooth/manifest.json")
    requirements = json.loads(manifest.read_text(encoding="utf-8"))["requirements"]
    specs = {req.name: req.specifier for req in map(Requirement, requirements)}
    installed = version(package)
    assert package in specs, f"Review Core's Bluetooth requirements for {package}"
    assert installed in specs[package], (
        f"Installed {package} {installed}, Core requires {package}{specs[package]}. "
        "Install with the matching Core constraints as described in tests/README.md."
    )
