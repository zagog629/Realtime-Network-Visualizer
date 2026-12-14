import ipaddress

import pytest

from netviz import cli


@pytest.fixture
def served(monkeypatch):
    """Stand in for run_server: record what `serve` would have started."""
    calls = []
    monkeypatch.setattr(cli, "run_server", lambda **kwargs: calls.append(kwargs))
    return calls


@pytest.fixture
def swept(monkeypatch, tmp_path):
    """Stand in for arp_sweep, with no OUI cache on disk."""
    calls = []
    monkeypatch.setattr(cli, "arp_sweep", lambda network, **kwargs: calls.append(network) or [])
    monkeypatch.setattr(cli, "OUI_CACHE", tmp_path / "missing-oui.csv")
    return calls

# --------------------------------------------------------------------------
# Size limit: serve refuses big networks like sweep always has
# --------------------------------------------------------------------------

def test_serve_refuses_a_slash_8_without_force(served, capsys):
    assert cli.main(["serve", "-t", "10.0.0.0/8"]) == 2
    assert served == []  # never got as far as starting the watcher
    assert "Refusing to sweep 10.0.0.0/8 (16777216 addresses); use --force." in capsys.readouterr().err


def test_serve_allows_a_big_network_with_force(served):
    assert cli.main(["serve", "-t", "10.0.0.0/8", "--force"]) == 0
    assert served[0]["network"] == ipaddress.ip_network("10.0.0.0/8")


def test_serve_allows_exactly_a_slash_16(served):
    assert cli.main(["serve", "-t", "172.16.0.0/16"]) == 0
    assert served[0]["network"] == ipaddress.ip_network("172.16.0.0/16")


def test_serve_checks_an_auto_detected_network_too(served, monkeypatch):
    monkeypatch.setattr(cli, "local_network", lambda iface: ("eth0", ipaddress.ip_network("10.0.0.0/8")))
    assert cli.main(["serve"]) == 2
    assert served == []


def test_sweep_still_refuses_without_force(swept, capsys):
    assert cli.main(["sweep", "-t", "10.0.0.0/8"]) == 2
    assert swept == []
    assert "use --force" in capsys.readouterr().err

# --------------------------------------------------------------------------
# serve options reach the server
# --------------------------------------------------------------------------

def test_serve_passes_options_through(served):
    cli.main(["serve", "-t", "192.168.1.0/24", "-i", "eth0", "--leave-after", "2", "--interval", "15"])

    kwargs = served[0]
    assert kwargs["network"] == ipaddress.ip_network("192.168.1.0/24")
    assert kwargs["iface"] == "eth0"
    assert kwargs["leave_after"] == 2
    assert kwargs["interval"] == 15.0


def test_serve_defaults_to_three_missed_sweeps(served):
    cli.main(["serve", "-t", "192.168.1.0/24"])
    assert served[0]["leave_after"] == 3


@pytest.mark.parametrize("value", ["0", "-1"])
def test_leave_after_must_be_positive(served, value):
    with pytest.raises(SystemExit):
        cli.main(["serve", "-t", "192.168.1.0/24", "--leave-after", value])
    assert served == []

# --------------------------------------------------------------------------
# The update-oui tip points at a command that exists
# --------------------------------------------------------------------------

def test_missing_oui_tip_names_the_real_command(swept, capsys):
    assert cli.main(["sweep", "-t", "192.168.1.0/24"]) == 0

    err = capsys.readouterr().err
    assert "python3 cli.py update-oui" in err
    assert "netviz update-oui" not in err


def test_help_shows_the_real_program_name(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    assert capsys.readouterr().out.startswith("usage: cli.py")
