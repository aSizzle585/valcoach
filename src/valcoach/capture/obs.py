"""Controls OBS recording over obs-websocket (built into OBS 28+).

OBS does the capture and hardware (NVENC) encoding; we only start/stop it.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from ..config import OBSConfig

# obsws-python logs full tracebacks on connection failure; we report errors ourselves.
logging.getLogger("obsws_python").setLevel(logging.CRITICAL)


class OBSUnavailable(RuntimeError):
    pass


@dataclass
class RecordingStart:
    start_epoch_ms: int  # wall-clock time of the first recorded frame (approx.)


class OBS:
    def __init__(self, cfg: OBSConfig):
        try:
            import obsws_python as obsws

            self._cl = obsws.ReqClient(host=cfg.host, port=cfg.port, password=cfg.password, timeout=5)
        except Exception as e:  # connection refused, auth failure, timeout
            raise OBSUnavailable(
                f"Can't reach OBS websocket at {cfg.host}:{cfg.port} ({type(e).__name__}: {e}). "
                "Is OBS open with Tools > WebSocket Server Settings > Enable enabled?"
            ) from e

    def version(self) -> str:
        v = self._cl.get_version()
        return f"OBS {v.obs_version}, websocket {v.obs_web_socket_version}"

    def record_directory(self) -> str:
        return self._cl.get_record_directory().record_directory

    def is_recording(self) -> bool:
        return bool(self._cl.get_record_status().output_active)

    def start(self) -> RecordingStart:
        if not self.is_recording():
            self._cl.start_record()
        # Derive the true start from OBS's own output duration once it's active.
        deadline = time.time() + 10
        while time.time() < deadline:
            st = self._cl.get_record_status()
            if st.output_active:
                now_ms = int(time.time() * 1000)
                return RecordingStart(start_epoch_ms=now_ms - int(st.output_duration or 0))
            time.sleep(0.2)
        raise OBSUnavailable("OBS did not start recording within 10s")

    def stop(self) -> str | None:
        """Stops recording; returns the output file path."""
        if not self.is_recording():
            return None
        resp = self._cl.stop_record()
        return getattr(resp, "output_path", None)

    def close(self) -> None:
        try:
            self._cl.disconnect()
        except Exception:
            pass
