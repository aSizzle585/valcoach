"""Buy-type classification. Team buy types match vlr.gg / VCT dataset categories."""

from __future__ import annotations

from ..config import EconomyConfig

PISTOL = "pistol"
TEAM_TYPES = ("eco", "semi-eco", "semi-buy", "full-buy")
PLAYER_TYPES = ("eco", "half", "light", "full")


def player_buy_type(loadout_value: int, cfg: EconomyConfig) -> str:
    if loadout_value <= cfg.player_eco_max:
        return "eco"
    if loadout_value <= cfg.player_half_max:
        return "half"
    if loadout_value <= cfg.player_light_max:
        return "light"
    return "full"


def team_buy_type(total_loadout: int, cfg: EconomyConfig, is_pistol: bool = False) -> str:
    if is_pistol:
        return PISTOL
    if total_loadout <= cfg.team_eco_max:
        return "eco"
    if total_loadout <= cfg.team_semi_eco_max:
        return "semi-eco"
    if total_loadout <= cfg.team_semi_buy_max:
        return "semi-buy"
    return "full-buy"


def normalize_buy_type(label: str) -> str | None:
    """Map dataset spellings ('Full buy', 'Semi-eco', 'Pistol Won'...) onto our labels."""
    s = label.strip().lower().replace("_", " ").replace("-", " ")
    s = " ".join(s.split())
    if "pistol" in s:
        return PISTOL
    if s in ("eco", "eco won", "$", "eco 0 5k") or s.startswith("eco"):
        return "eco"
    if s.startswith("semi eco"):
        return "semi-eco"
    if s.startswith("semi buy"):
        return "semi-buy"
    if s.startswith("full"):
        return "full-buy"
    return None
