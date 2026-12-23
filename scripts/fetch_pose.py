#!/usr/bin/env python3
"""Download what the workout page needs to count reps, once. The app has a button for the same thing
under Workouts. What is fetched, from where, and how it is checked: vestibule/downloads.py."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from vestibule.downloads import VENDOR, get_pose, pose_ready  # noqa: E402

if pose_ready() and "--force" not in sys.argv:
    print("already downloaded")
else:
    print("downloading MediaPipe and the pose model...")
    try:
        get_pose()
    except Exception as e:  # noqa: BLE001
        sys.exit(f"! {e}")
    print(f"done: {VENDOR}")
