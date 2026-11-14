"""PyInstaller entry point for devicehub-agent.exe.

The installed scheduled task runs:
    devicehub-agent.exe --env-file C:\ProgramData\DeviceHub\agent.env --log-file ...\agent.log
"""

import sys

from devicehub_agent.main import main

if __name__ == "__main__":
    sys.exit(main())
