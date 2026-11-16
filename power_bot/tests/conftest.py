"""powerlogic.py 與 bot.py 同資料夾、不是套件；把該資料夾放進 sys.path 才能 import。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
