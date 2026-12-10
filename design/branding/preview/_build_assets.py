
from PIL import Image
from pathlib import Path
d = Path("/Users/crymang/Works/KunKun/design/branding/scope")
d.mkdir(parents=True, exist_ok=True)
big = Image.open("/Users/crymang/Works/KunKun/design/branding/preview/full-a.png").convert("RGBA") if Path("/Users/crymang/Works/KunKun/design/branding/preview/full-a.png").exists() else None
prev = Path("/Users/crymang/Works/KunKun/design/branding/preview")
src_big = Image.open(prev/"option-a-256.png").convert("RGBA")
src_small = Image.open(prev/"full-small.png").convert("RGBA")
sizes = [16,24,32,48,64,128,256]
paths = []
for s in sizes:
    src = src_big if s >= 48 else src_small
    img = src.resize((s,s), Image.LANCZOS)
    p = d/f"scope-{s}.png"
    img.save(p)
    paths.append(p)
# ico from the 256 set
from PIL import Image as I
base = src_big.resize((256,256), I.LANCZOS)
base.save(d/"scope.ico", sizes=[(16,16),(24,24),(32,32),(48,48),(64,64),(128,128),(256,256)])
print("assets:", len(paths))
