import signal
import sys

from .app import main

signal.signal(signal.SIGINT, signal.SIG_DFL)
sys.exit(main())
