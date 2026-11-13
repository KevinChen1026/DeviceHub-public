"""Allows `python -m devicehub_agent` (used by the installed scheduled task)."""

import sys

from devicehub_agent.main import main

sys.exit(main())
