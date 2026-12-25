#!/usr/bin/env python3
"""Build the addon ZIP. build_zip.sh holds the only exclude list."""

import os
import subprocess
import sys

if __name__ == '__main__':
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'build_zip.sh')
    sys.exit(subprocess.call(['bash', script]))
