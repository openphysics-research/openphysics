import runpy
from pathlib import Path

import openphysics


def test_the_opener_scan_ignores_neighboring_packages(tmp_path, monkeypatch) -> None:
    site_packages = tmp_path / "site-packages"
    package = site_packages / "openphysics"
    package.mkdir(parents=True)
    (package / "daemon_runtime.py").write_text("opener = urllib.request.OpenerDirector()\n")
    (site_packages / "neighbor.py").write_text("from urllib.request import urlopen\n")
    monkeypatch.setattr(openphysics, "__file__", str(package / "__init__.py"))

    scanner = runpy.run_path(str(Path(__file__).with_name("test_one_engine_opener.py")))
    scanner["test_only_daemon_runtime_reaches_an_engine_opener"]()
