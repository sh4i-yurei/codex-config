"""Check the public caller workflow contract."""

from pathlib import Path
import re

import yaml


ROOT = Path(__file__).resolve().parents[1]


def test_python_ci_caller():
    path = ROOT / ".github/workflows/ci.yml"
    assert path.is_file()
    workflow = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
    # The commit moves with each update, so only its form is fixed.
    prefix, _, commit = workflow["jobs"]["python"].pop("uses").partition("@")
    assert prefix == "sh4i-yurei/ci-workflows/.github/workflows/python.yml"
    assert re.fullmatch(r"[0-9a-f]{40}", commit)
    assert workflow == {
        "name": "Python checks",
        "on": {"push": {}},
        "permissions": {"contents": "read"},
        "jobs": {
            "python": {
                "with": {
                    "coverage_floor": "1",
                    "install_command": "python -m pip install ruff==0.16.0 pytest==9.1.1 pytest-cov==7.1.0",
                    "caller_workflow": ".github/workflows/ci.yml",
                    "caller_job": "python",
                },
            }
        },
    }
