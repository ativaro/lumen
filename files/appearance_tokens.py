"""Shared colors and geometry for QWidget and QML surfaces."""
from lumen_i18n import tr

DEFAULT_DESIGN = 'glass'
DESIGNS = [(tr('Glas'), 'glass'), (tr('Graphit'), 'graphite'), (tr('Atelier'), 'atelier'), (tr('Mitternacht'), 'midnight'), ('Frosted', 'frosted'), ('Frosted Glass Dark', 'frosted-dark')]
# Hosted apps support these companion themes. Both frosted variants remain local preferences.
FROSTED_HOST_THEMES = {'frosted': 'atelier', 'frosted-dark': 'graphite'}
# Qt ARGB colours for the three stops in the window's translucent backing.
FROST_STOPS = {
    'frosted': ['#d1f8fcff', '#b1e6f4fc', '#c4e1effa'],
    'frosted-dark': ['#cc2a3d4c', '#b4142130', '#bf1e2f3c'],
}
DESCRIPTIONS = {
    'frosted-dark': tr('Dunkles Rauchglas, Eisblau und helle Schrift'),
    'frosted': tr('Helles Milchglas, kühles Petrol und dunkle Schrift'),
    'glass': tr('Rauchblau, Mint und weiche Konturen · Standard'),
    'graphite': tr('Matte Graphitflächen, Silber und ruhige Kontraste'),
    'atelier': tr('Warmes Elfenbein, Oliv und feine Kanten'),
    'midnight': tr('Tiefes Nachtblau und klare Linien'),
}
# Window, content, hover, text, button, border, muted, accent, on-accent.
COLORS = {
    'glass': ('#202c34', '#19242b', '#344f5d', '#f0f6f8', '#2b4350', '#526d79', '#b1c5cf', '#9be5d8', '#123a38'),
    'graphite': ('#222529', '#1a1c1f', '#2a2e33', '#eff1f3', '#2a2e33', '#393e45', '#aab1ba', '#d7dce2', '#1a1c1f'),
    'atelier': ('#f2efe8', '#fcfaf5', '#e5e1d6', '#302e29', '#ebe7dd', '#c4bfb2', '#645e54', '#52634f', '#ffffff'),
    'midnight': ('#10151f', '#141c29', '#29364e', '#eef1fa', '#1d283b', '#3d4c65', '#a9b7ce', '#a7b6ff', '#18203d'),
    'frosted-dark': ('#202d38', '#15212a', '#354854', '#eff6fa', '#293943', '#597281', '#e1eef6', '#a4d8ed', '#122d3a'),
    'frosted': ('#e6eff4', '#f7fbfd', '#d7e5ed', '#192d39', '#eaf3f7', '#8ca4b2', '#293e4b', '#215d74', '#ffffff'),
    # Retain the earlier light choice for saved settings and system-style fallback.
    'clear': ('#f5f7fa', '#ffffff', '#eef2f6', '#192333', '#edf1f6', '#dce3ec', '#647184', '#1969d9', '#ffffff'),
}
RADII = {'frosted-dark': 14, 'frosted': 14, 'glass': 16, 'graphite': 10, 'atelier': 8, 'midnight': 6, 'clear': 8, 'system': 8}

# The Panorama key faces used by the server navigation and native topbar.
TOPBAR_KEYS = {
    'frosted-dark': ('#314450', '#22313b', '#38e6f6ff', '#660a1118', '#a4d8ed', '#d7eef8'),
    'frosted': ('#eff6fa', '#dbe9f0', '#ddffffff', '#33516a78', '#286477', '#153d50'),
    'graphite': ('#292d32', '#1d2024', '#12ffffff', '#65000000', '#94d8c9', '#d3f6ec'),
    'glass': ('#29434f', '#172b35', '#14ffffff', '#75071923', '#94d8c9', '#d3f6ec'),
    'atelier': ('#f6f3ec', '#e8e4dc', '#ddffffff', '#25524939', '#2f6653', '#253f35'),
    'midnight': ('#1c2737', '#0d1522', '#12ffffff', '#65000000', '#b2bfff', '#e2e9ff'),
}


def normalize_design(name):
    name = {'lumen': 'graphite', 'studio': 'atelier'}.get(name, name)
    return name if name in COLORS or name == 'system' else DEFAULT_DESIGN


