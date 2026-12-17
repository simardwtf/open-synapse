"""Pure lighting payload helpers shared by the lighting tab and tests."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from ..client import EffectInfo

RGB = tuple[int, int, int]

GREEN: RGB = (68, 214, 44)
WHITE: RGB = (255, 255, 255)
BLACK: RGB = (0, 0, 0)


@dataclass(frozen=True, slots=True)
class EffectCard:
    """One Synapse-style effect card grouping related OpenRazer effect ids."""

    key: str
    title: str
    variants: tuple[tuple[str, str], ...]  # (effect id, variant label)


EFFECT_CARDS: tuple[EffectCard, ...] = (
    EffectCard("static", "STATIC", (("static", "SINGLE"),)),
    EffectCard("spectrum", "SPECTRUM CYCLING", (("spectrum", "SPECTRUM"),)),
    EffectCard("wave", "WAVE", (("wave", "SPECTRUM"),)),
    EffectCard(
        "breathing",
        "BREATHING",
        (("breathing_single", "SINGLE"), ("breathing_dual", "DUAL"), ("breathing_random", "RANDOM")),
    ),
    EffectCard("reactive", "REACTIVE", (("reactive", "SINGLE"),)),
    EffectCard(
        "starlight",
        "STARLIGHT",
        (("starlight_single", "SINGLE"), ("starlight_dual", "DUAL"), ("starlight_random", "RANDOM")),
    ),
    EffectCard("ripple", "RIPPLE", (("ripple", "SINGLE"), ("ripple_random", "RANDOM"))),
    EffectCard("none", "OFF", (("none", "OFF"),)),
)

# Native OpenRazer speed ranges: 1 is the fastest / shortest afterglow.
SPEED_MAXIMUM: dict[str, int] = {
    "reactive": 4,
    "starlight_single": 3,
    "starlight_dual": 3,
    "starlight_random": 3,
}
DEFAULT_SPEED = 2


def available_cards(effects: Sequence[EffectInfo]) -> tuple[EffectCard, ...]:
    """Cards with at least one advertised variant, variants filtered likewise."""

    advertised = {effect.id for effect in effects}
    cards: list[EffectCard] = []
    for card in EFFECT_CARDS:
        variants = tuple(variant for variant in card.variants if variant[0] in advertised)
        if variants:
            cards.append(EffectCard(card.key, card.title, variants))
    return tuple(cards)


def card_for_effect(effect_id: str) -> str | None:
    for card in EFFECT_CARDS:
        if any(variant[0] == effect_id for variant in card.variants):
            return card.key
    return None


def speed_maximum(effect_id: str) -> int:
    return SPEED_MAXIMUM.get(effect_id, 3)


def slider_to_speed(effect_id: str, position: int) -> int:
    """Slider position (1 = slow .. max = fast) -> native speed (1 = fast)."""

    maximum = speed_maximum(effect_id)
    position = max(1, min(maximum, position))
    return maximum + 1 - position


def speed_to_slider(effect_id: str, speed: int | None) -> int:
    maximum = speed_maximum(effect_id)
    native = DEFAULT_SPEED if speed is None else max(1, min(maximum, speed))
    return maximum + 1 - native


def color_json(rgb: RGB) -> dict[str, int]:
    return {"red": int(rgb[0]), "green": int(rgb[1]), "blue": int(rgb[2])}


def rgb_from_json(value: object, fallback: RGB) -> RGB:
    if not isinstance(value, Mapping):
        return fallback
    channels = []
    for key in ("red", "green", "blue"):
        channel = value.get(key)
        if isinstance(channel, bool) or not isinstance(channel, int) or not 0 <= channel <= 255:
            return fallback
        channels.append(channel)
    return (channels[0], channels[1], channels[2])


def hardware_effect(
    info: EffectInfo,
    *,
    primary: RGB,
    secondary: RGB,
    speed: int | None,
    direction: str,
) -> dict[str, object]:
    """Contract-exact hardware effect payload; unused keys are ``null``."""

    return {
        "type": "hardware",
        "effect": info.id,
        "color": color_json(primary) if info.colors >= 1 else None,
        "secondary_color": color_json(secondary) if info.colors == 2 else None,
        "speed": (DEFAULT_SPEED if speed is None else speed) if info.speed else None,
        "direction": (direction if direction in ("left", "right") else "right") if info.direction else None,
    }


def per_key_effect(cells: Mapping[tuple[int, int], RGB], background: RGB | None) -> dict[str, object]:
    """Contract-exact per-key payload with cells sorted by matrix position."""

    return {
        "type": "per_key",
        "background": None if background is None else color_json(background),
        "cells": [
            {"row": row, "col": col, "color": color_json(cells[(row, col)])}
            for row, col in sorted(cells)
        ],
    }


def per_key_cells(effect: Mapping[str, object] | None) -> tuple[dict[tuple[int, int], RGB], RGB | None]:
    """Decode a stored per-key effect into a cell map and background."""

    if not effect or effect.get("type") != "per_key":
        return {}, None
    cells: dict[tuple[int, int], RGB] = {}
    raw_cells = effect.get("cells")
    if isinstance(raw_cells, list):
        for cell in raw_cells:
            if not isinstance(cell, Mapping):
                continue
            row, col = cell.get("row"), cell.get("col")
            if isinstance(row, int) and isinstance(col, int):
                cells[(row, col)] = rgb_from_json(cell.get("color"), WHITE)
    background_value = effect.get("background")
    background = None if background_value is None else rgb_from_json(background_value, BLACK)
    return cells, background


def hex_color(rgb: RGB) -> str:
    return "#{:02X}{:02X}{:02X}".format(*rgb)


def parse_hex(text: str) -> RGB | None:
    value = text.strip().lstrip("#")
    if len(value) == 3:
        value = "".join(character * 2 for character in value)
    if len(value) != 6:
        return None
    try:
        number = int(value, 16)
    except ValueError:
        return None
    return ((number >> 16) & 0xFF, (number >> 8) & 0xFF, number & 0xFF)


__all__ = [
    "EFFECT_CARDS",
    "EffectCard",
    "available_cards",
    "card_for_effect",
    "color_json",
    "hardware_effect",
    "hex_color",
    "parse_hex",
    "per_key_cells",
    "per_key_effect",
    "rgb_from_json",
    "slider_to_speed",
    "speed_maximum",
    "speed_to_slider",
]
