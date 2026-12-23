"""Settings of the showcase display, loaded from config/showcase.yaml."""
from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SHOWCASE_YAML = REPO_ROOT / "config" / "showcase.yaml"


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a typo in the YAML should not go unnoticed


class PositionConfig(_Section):
    """A camera position that gets its own video on the display."""
    id: str = Field(pattern=r"^[a-z0-9_]+$")
    label: str
    cam_id: str
    side: Literal["front", "back"]
    spot: Literal["top", "bottom"]
    roll_deg: float | None = None  # None = every clip of this camera
    roll_tolerance_deg: float = Field(default=15.0, gt=0)
    drive_a: float | None = None
    drive_a_tolerance: float = Field(default=5.0, gt=0)
    rotate_180: bool = False


class ScenesConfig(_Section):
    """One round: overview, one position in large, its time-lapse, the 3D model. 0 = leave out."""
    overview_s: float = Field(default=40.0, gt=0)
    focus_s: float = Field(default=14.0, ge=0)
    timelapse_s: float = Field(default=12.0, ge=0)
    model_s: float = Field(default=30.0, ge=0)


class ModelConfig(_Section):
    """Sizes of the 3D model in mm."""
    plate_thickness: float = Field(default=25.0, gt=0)
    plate_width: float = Field(default=100.0, gt=0)
    plate_length: float = Field(default=600.0, gt=0)
    grip_width: float = Field(default=150.0, gt=0)
    grip_length: float = Field(default=125.0, gt=0)
    working_distance: float = Field(default=300.0, gt=0)
    lens_to_pivot: float = Field(default=38.0, ge=0)


class PreviewConfig(_Section):
    width: int = Field(default=1280, ge=160)
    max_fps: float = Field(default=30.0, gt=0)
    crf: int = Field(default=23, ge=0, le=51)
    cache_dir: Path = Path("data/showcase")

    @field_validator("cache_dir")
    @classmethod
    def _below_repo(cls, value: Path) -> Path:
        return REPO_ROOT / value  # an absolute path stays as it is


class ServerConfig(_Section):
    host: str = "127.0.0.1"
    port: int = 8100


class BrowserConfig(_Section):
    left: int = 0
    top: int = 0


class ShowcaseSettings(_Section):
    title: str = "Schwingversuch"
    specimen: str | None = None
    intro: str = ""
    target_cycles: int | None = Field(default=None, gt=0)
    logo: Path | None = None
    recordings_dir: Path | None = None
    camera_app_url: str | None = "http://127.0.0.1:8000"
    scan_interval_s: float = Field(default=5.0, gt=0)
    positions: list[PositionConfig] = Field(min_length=1)
    scenes: ScenesConfig = Field(default_factory=ScenesConfig)
    model: ModelConfig = Field(default_factory=ModelConfig)
    preview: PreviewConfig = Field(default_factory=PreviewConfig)
    server: ServerConfig = Field(default_factory=ServerConfig)
    browser: BrowserConfig = Field(default_factory=BrowserConfig)

    @field_validator("logo")
    @classmethod
    def _next_to_yaml(cls, value: Path | None) -> Path | None:
        return value and SHOWCASE_YAML.parent / value

    @field_validator("positions")
    @classmethod
    def _unique_ids(cls, value: list[PositionConfig]) -> list[PositionConfig]:
        ids = [p.id for p in value]
        if len(ids) != len(set(ids)):
            raise ValueError("position ids must be unique")
        return value


def load_showcase_settings(path: Path = SHOWCASE_YAML) -> ShowcaseSettings:
    with open(path, encoding="utf-8") as f:
        return ShowcaseSettings(**(yaml.safe_load(f) or {}))
