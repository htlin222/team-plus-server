#!/usr/bin/env python3
"""Catppuccin theming for the curses UI (https://catppuccin.com).

Four flavors, cycled with `t`. Exact Catppuccin RGB via curses.init_color when
the terminal allows it (can_change_color); otherwise each hex is mapped to the
nearest xterm-256 color. Everything is exposed as curses attrs via `pair()`.
"""
from __future__ import annotations

import curses
import os

FLAVORS = ["mocha", "macchiato", "frappe", "latte"]  # cycle order (dark → light)

# https://catppuccin.com/palette/ — exact hex per flavor.
PALETTES: dict[str, dict[str, str]] = {
    "mocha": {
        "rosewater": "f5e0dc", "flamingo": "f2cdcd", "pink": "f5c2e7", "mauve": "cba6f7",
        "red": "f38ba8", "maroon": "eba0ac", "peach": "fab387", "yellow": "f9e2af",
        "green": "a6e3a1", "teal": "94e2d5", "sky": "89dceb", "sapphire": "74c7ec",
        "blue": "89b4fa", "lavender": "b4befe", "text": "cdd6f4", "subtext1": "bac2de",
        "subtext0": "a6adc8", "overlay2": "9399b2", "overlay1": "7f849c", "overlay0": "6c7086",
        "surface2": "585b70", "surface1": "45475a", "surface0": "313244",
        "base": "1e1e2e", "mantle": "181825", "crust": "11111b",
    },
    "macchiato": {
        "rosewater": "f4dbd6", "flamingo": "f0c6c6", "pink": "f5bde6", "mauve": "c6a0f6",
        "red": "ed8796", "maroon": "ee99a0", "peach": "f5a97f", "yellow": "eed49f",
        "green": "a6da95", "teal": "8bd5ca", "sky": "91d7e3", "sapphire": "7dc4e4",
        "blue": "8aadf4", "lavender": "b7bdf8", "text": "cad3f5", "subtext1": "b8c0e0",
        "subtext0": "a5adcb", "overlay2": "939ab7", "overlay1": "8087a2", "overlay0": "6e738d",
        "surface2": "5b6078", "surface1": "494d64", "surface0": "363a4f",
        "base": "24273a", "mantle": "1e2030", "crust": "181926",
    },
    "frappe": {
        "rosewater": "f2d5cf", "flamingo": "eebebe", "pink": "f4b8e4", "mauve": "ca9ee6",
        "red": "e78284", "maroon": "ea999c", "peach": "ef9f76", "yellow": "e5c890",
        "green": "a6d189", "teal": "81c8be", "sky": "99d1db", "sapphire": "85c1dc",
        "blue": "8caaee", "lavender": "babbf1", "text": "c6d0f5", "subtext1": "b5bfe2",
        "subtext0": "a5adce", "overlay2": "949cbb", "overlay1": "838ba7", "overlay0": "737994",
        "surface2": "626880", "surface1": "51576d", "surface0": "414559",
        "base": "303446", "mantle": "292c3c", "crust": "232634",
    },
    "latte": {
        "rosewater": "dc8a78", "flamingo": "dd7878", "pink": "ea76cb", "mauve": "8839ef",
        "red": "d20f39", "maroon": "e64553", "peach": "fe640b", "yellow": "df8e1d",
        "green": "40a02b", "teal": "179299", "sky": "04a5e5", "sapphire": "209fb5",
        "blue": "1e66f5", "lavender": "7287fd", "text": "4c4f69", "subtext1": "5c5f77",
        "subtext0": "6c6f85", "overlay2": "7c7f93", "overlay1": "8c8fa1", "overlay0": "9ca0b0",
        "surface2": "acb0be", "surface1": "bcc0cc", "surface0": "ccd0da",
        "base": "eff1f5", "mantle": "e6e9ef", "crust": "dce0e8",
    },
}

# Accent colors that cycle for distinct per-sender text in group chats.
SENDER_ACCENTS = ["blue", "green", "peach", "mauve", "teal", "pink",
                  "yellow", "sky", "lavender", "flamingo", "sapphire", "maroon"]


def _hex_rgb(h: str) -> tuple[int, int, int]:
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _nearest_basic(r: int, g: int, b: int) -> int:
    """Map RGB to the nearest of the 8 basic ANSI colors (for <256-color terms)."""
    basics = {0: (0, 0, 0), 1: (205, 0, 0), 2: (0, 205, 0), 3: (205, 205, 0),
              4: (0, 0, 238), 5: (205, 0, 205), 6: (0, 205, 205), 7: (229, 229, 229)}
    return min(basics, key=lambda i: sum((a - b2) ** 2 for a, b2 in zip(basics[i], (r, g, b))))


def _nearest_256(r: int, g: int, b: int) -> int:
    """Map an RGB triple to the closest xterm-256 palette index."""
    def cube(v: int) -> int:
        # 6x6x6 color cube steps at 0,95,135,175,215,255
        steps = (0, 95, 135, 175, 215, 255)
        best, bi = 1 << 30, 0
        for i, s in enumerate(steps):
            d = abs(s - v)
            if d < best:
                best, bi = d, i
        return bi
    ci = 16 + 36 * cube(r) + 6 * cube(g) + cube(b)
    # also consider the grayscale ramp for near-gray colors
    gray = round((r + g + b) / 3)
    gi = 232 + min(23, max(0, (gray - 8) // 10))
    # pick whichever is closer
    cr = (0, 95, 135, 175, 215, 255)
    cube_rgb = (cr[cube(r)], cr[cube(g)], cr[cube(b)])
    gv = 8 + 10 * (gi - 232)
    dc = sum((a - b) ** 2 for a, b in zip(cube_rgb, (r, g, b)))
    dg = sum((a - b) ** 2 for a, b in zip((gv, gv, gv), (r, g, b)))
    return gi if dg < dc else ci


class Theme:
    def __init__(self) -> None:
        self.flavor = FLAVORS[0]
        self.enabled = False
        self._can_custom = False
        self._next_color = 16
        self._color_cache: dict[str, int] = {}
        self._roles: dict[str, int] = {}   # role → pair number
        self._next_pair = 1

    # ---- setup ---------------------------------------------------------
    def start(self, flavor: str | None = None) -> None:
        if not curses.has_colors():
            return  # monochrome terminal → pair() falls back to A_NORMAL
        try:
            curses.start_color()
        except curses.error:
            return
        try:
            curses.use_default_colors()
        except curses.error:
            pass
        self.enabled = True
        # `can_change_color()` lies on many terminals (Terminal.app, some tmux
        # setups): it returns True but init_color is silently ignored, leaving
        # our custom color slots at their default dark values → unreadable. So
        # default to the always-correct nearest-256 mapping; only use init_color
        # for exact Catppuccin RGB when explicitly opted in (TUI_TRUECOLOR=1) on
        # a terminal that really honors it.
        self._can_custom = (
            os.environ.get("TUI_TRUECOLOR") == "1"
            and curses.can_change_color()
            and curses.COLORS >= 32
        )
        self.apply(flavor or self.flavor)

    def _color(self, name: str) -> int:
        hexv = PALETTES[self.flavor][name]
        key = f"{self.flavor}:{name}"
        if key in self._color_cache:
            return self._color_cache[key]
        r, g, b = _hex_rgb(hexv)
        if self._can_custom and self._next_color < curses.COLORS:
            idx = self._next_color
            self._next_color += 1
            curses.init_color(idx, r * 1000 // 255, g * 1000 // 255, b * 1000 // 255)
        elif curses.COLORS >= 256:
            idx = _nearest_256(r, g, b)
        else:
            idx = _nearest_basic(r, g, b)  # 8/16-color terminals
        self._color_cache[key] = idx
        return idx

    def _pair(self, role: str, fg: str, bg: str) -> None:
        num = self._roles.get(role)
        if num is None:
            num = self._next_pair
            self._next_pair += 1
            self._roles[role] = num
        curses.init_pair(num, self._color(fg), self._color(bg))

    def apply(self, flavor: str) -> None:
        self.flavor = flavor
        if not self.enabled:
            return
        p = self._pair
        p("text", "text", "base")
        p("title", "mauve", "crust")
        p("selected", "text", "surface1")
        p("unread", "peach", "base")
        p("unread_sel", "peach", "surface1")
        p("group", "sapphire", "base")   # channels/groups in the sidebar
        p("meta", "overlay1", "base")
        p("mine", "green", "base")
        p("other", "text", "base")
        p("status", "subtext0", "mantle")
        p("status_hi", "peach", "mantle")
        p("hint", "overlay1", "surface0")
        p("hint_key", "yellow", "surface0")
        p("dialog", "text", "surface0")
        p("dialog_border", "lavender", "surface0")
        p("dialog_key", "green", "surface0")
        for i, acc in enumerate(SENDER_ACCENTS):
            p(f"sender{i}", acc, "base")

    # ---- lookup --------------------------------------------------------
    def pair(self, role: str) -> int:
        if not self.enabled:
            return curses.A_NORMAL
        num = self._roles.get(role, 0)
        return curses.color_pair(num)

    def sender_pair(self, sender_id: object) -> int:
        i = (hash(str(sender_id)) & 0x7FFFFFFF) % len(SENDER_ACCENTS)
        return self.pair(f"sender{i}")

    def cycle(self) -> str:
        i = (FLAVORS.index(self.flavor) + 1) % len(FLAVORS)
        self.apply(FLAVORS[i])
        return self.flavor

    def base_pair(self) -> int:
        return self.pair("text")
