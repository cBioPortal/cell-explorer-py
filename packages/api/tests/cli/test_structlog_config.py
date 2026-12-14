"""The chat CLI must configure structlog so warnings go to stderr, info is dropped."""

import subprocess
import sys

CODE = (
    "import cell_explorer_api.cli.main, structlog; "
    "l = structlog.get_logger('cli.test'); "
    "l.info('cli.info_event'); l.warning('cli.warn_event', a=1)"
)


def test_cli_structlog_warning_on_stderr_info_dropped():
    r = subprocess.run([sys.executable, "-c", CODE], capture_output=True, text=True)
    assert "cli.warn_event" in r.stderr
    assert "cli.warn_event" not in r.stdout
    assert "cli.info_event" not in r.stdout
    assert "cli.info_event" not in r.stderr
