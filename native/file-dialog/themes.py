"""Bundle the existing Files palette and widget styling in the native dialog."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'files'))
from appearance import COLORS, stylesheet

Path(sys.argv[1]).write_text(json.dumps({
    theme: {'colors': colors, 'style': stylesheet(theme)} for theme, colors in COLORS.items()
}))
