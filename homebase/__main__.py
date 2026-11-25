import sys

from vestibule.__main__ import main

print("note: Homebase is now Vestibule; use `python -m vestibule` from now on.", file=sys.stderr)
sys.exit(main())
