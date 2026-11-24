import math
from itertools import cycle

# ---------- Visual config ----------
BAR_WIDTH = 20
SPINNER_FRAMES = ["❄️", "✺", "✶", "✻", "❅", "✻", "✶", "✺"]  # 8-frame spin
SNOW_PER_FILLED = 3  # number of snow emojis to show in the left filled area (they'll spin)

# ---------- Unicode styling helpers ----------
BOLD_UPPER = "𝐀𝐁𝐂𝐃𝐄𝐅𝐆𝐇𝐈𝐉𝐊𝐋𝐌𝐍𝐎𝐏𝐐𝐑𝐒𝐓𝐔𝐕𝐖𝐗𝐘𝐙"
BOLD_LOWER = "𝐚𝐛𝐜𝐝𝐞𝐟𝐠𝐡𝐢𝐣𝐤𝐥𝐦𝐧𝐨𝐩𝐪𝐫𝐬𝐭𝐮𝐯𝐰𝐱𝐲𝐳"
BOLD_DIGITS = "𝟎𝟏𝟐𝟑𝟒𝟓𝟔𝟕𝟖𝟗"

FANCY_UPPER = "𝙰𝙱𝙲𝙳𝙴𝙵𝙶𝙷𝙸𝙹𝙺𝙻𝙼𝙽𝙾𝙿𝚀𝚁𝚂𝚃𝚄𝚅𝚆𝚇𝚈𝚉"
FANCY_LOWER = "𝚊𝚋𝚌𝚍𝚎𝚏𝚐𝚑𝚒𝚓𝚔𝚕𝚖𝚗𝚘𝚙𝚚𝚛𝚜𝚝𝚞𝚟𝚠𝚡𝚢𝚣"
FANCY_DIGITS = "0𝟷𝟸𝟹𝟺𝟻𝟼𝟽𝟾𝟿"

_ascii_upper = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_ascii_lower = "abcdefghijklmnopqrstuvwxyz"
_ascii_digits = "0123456789"

bold_map = {}
fancy_map = {}
for a, b in zip(_ascii_upper, BOLD_UPPER):
    bold_map[ord(a)] = ord(b)
for a, b in zip(_ascii_lower, BOLD_LOWER):
    bold_map[ord(a)] = ord(b)
for a, b in zip(_ascii_digits, BOLD_DIGITS):
    bold_map[ord(a)] = ord(b)

for a, b in zip(_ascii_upper, FANCY_UPPER):
    fancy_map[ord(a)] = ord(b)
for a, b in zip(_ascii_lower, FANCY_LOWER):
    fancy_map[ord(a)] = ord(b)
for i, ch in enumerate(_ascii_digits):
    if i < len(FANCY_DIGITS):
        fancy_map[ord(ch)] = ord(FANCY_DIGITS[i])

def to_bold_math(s: str) -> str:
    """Convert ASCII letters/digits in s to mathematical bold glyphs where available."""
    return s.translate(bold_map)

def to_fancy(s: str) -> str:
    """Convert ASCII letters/digits to a 'fancy' monospace-like glyph where available."""
    return s.translate(fancy_map)

def render_anime_bar(percent: float, width: int = BAR_WIDTH, spinner_frame=None, snow_char="❄️"):
    """Return a bar using snow and empty blocks; spinner_frame can replace left-most snow positions."""
    pct = max(0.0, min(100.0, percent))
    filled = int(round((pct / 100.0) * width))
    # build
    bar = []
    for i in range(width):
        if i < filled:
            bar.append(snow_char)
        else:
            bar.append("▫️")
    # insert spinner (replace left-most snow positions up to SNOW_PER_FILLED)
    if spinner_frame and filled > 0:
        for i in range(min(SNOW_PER_FILLED, filled)):
            bar[i] = spinner_frame
    return "".join(bar)

def human_time(s: int):
    s = int(round(s))
    if s < 60:
        return f"{s}s"
    m = s // 60
    s2 = s % 60
    return f"{m}m{s2:02d}s"
