# DaFeiYu v2 OpenViking launcher shim (uses v2 ov-server venv python)
import sys
sys.argv = ["openviking-server"] + sys.argv[1:]
from openviking_cli.server_bootstrap import main
main()