"""Priority and thread caps for everything that runs while the game does (R3).

Every subprocess (ffmpeg) is started with `popen_flags()`: below-normal priority, no console
window. The app's own process lowers itself with `lower_this_process()`. Thread caps keep
capture/analysis from spreading over every core.
"""

from __future__ import annotations

import os
import subprocess
import sys

BELOW_NORMAL = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0x00004000 if sys.platform == "win32" else 0)
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
NEW_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

# Worker threads for analysis libraries (OpenCV, numpy BLAS) and CPU encoders.
THREAD_CAP = 2
# Post-match worker processes (minimap rounds in parallel), each single-threaded at below-normal
# priority. Post-match work also pauses while a match is live (core/pause.py).
POSTMATCH_WORKERS = 4
# ffmpeg filter graphs run single-threaded: the work per frame is tiny and the game needs the cores.
FFMPEG_GLOBAL_THREAD_ARGS = ["-filter_threads", "1", "-filter_complex_threads", "1"]


def popen_flags(new_group: bool = False) -> int:
    """creationflags for every subprocess: below-normal priority and no console window."""
    flags = BELOW_NORMAL | NO_WINDOW
    if new_group:
        flags |= NEW_GROUP
    return flags


def lower_this_process() -> bool:
    """Puts the current process at below-normal priority. Returns True if it was applied."""
    if sys.platform != "win32":
        try:
            os.nice(10)
            return True
        except OSError:
            return False
    import ctypes

    k32 = ctypes.windll.kernel32
    return bool(k32.SetPriorityClass(k32.GetCurrentProcess(), BELOW_NORMAL))


def cap_threads(n: int = THREAD_CAP) -> None:
    """Caps worker threads of numeric libraries. Call before heavy imports where possible."""
    for var in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        os.environ[var] = str(n)
    cv2 = sys.modules.get("cv2")
    if cv2 is not None:
        cv2.setNumThreads(n)
