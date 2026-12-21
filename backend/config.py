from pathlib import Path
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    recordings_dir: Path = Path("recordings")
    storage_threshold_pct: float = 85.0  # trigger cleanup above this %
    storage_max_age_days: int = 7
    mjpeg_quality: int = 85  # JPEG quality for MJPEG stream (1-100)
    stream_fps: int = 20
    # --- Video recording codec -------------------------------------------
    # "mjpeg" keeps the classic behaviour (every frame a full JPEG, huge
    # files). "h265" / "h264" use the camera's hardware video encoder for the
    # recording and a separate, smaller MJPEG stream for the live preview.
    record_codec: str = "mjpeg"
    # Target bitrate per resolution at up to 30 fps (scaled up above that).
    record_bitrate_kbps: dict[str, int] = {
        "4k": 50_000,
        "1080p": 16_000,
        "720p": 8_000,
        "480p": 4_000,
    }
    # A recording can only start on a keyframe, so this is also the longest
    # delay between "start recording" and the first stored frame.
    record_keyframe_interval_s: float = 0.5
    # Live preview while an H.264/H.265 recording stream is active.
    record_preview_resolution: str = "720p"
    record_preview_fps: int = 15  # 0 = same as the stream FPS
    snapshot_fps: int = 1  # default still-capture FPS
    host_yolo_model: str = "yolov8n.pt"  # default host-side model
    poe_subnet: str = "169.254.0.0/16"
    cors_origins: list[str] = ["*"]

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8"}


settings = Settings()
