#!/usr/bin/env python3
"""B3 launcher.

The implementation lives in the b3_agent package. Run B3 with:

    python b3.py

or:

    python -m b3_agent
"""

import sys

from b3_agent.cli import main

if __name__ == "__main__":
    sys.exit(main())
