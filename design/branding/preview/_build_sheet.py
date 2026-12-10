
from PIL import Image
from pathlib import Path
base = Path("/Users/crymang/Works/KunKun/design/branding/preview")
opts = ["a","b","c","d","e","f"]
dark = (11,14,20,255); light=(243,245,249,255)
def cell(bg, path, size):
    im = Image.open(path).convert("RGBA")
    if im.size != (size,size):
        im = im.resize((size,size), Image.LANCZOS)
    canvas = Image.new("RGBA",(size,size),bg)
    canvas.alpha_composite(im)
    return canvas
# grid: rows = options (+old), cols = 256 | light 256 | 64 | 32 | 16
sizes=[256,256,64,32,16]
label_h=0
W = sum(s for s in sizes) + 20*len(sizes) + 40
rowh = 256+40
H = rowh*7 + 40
sheet = Image.new("RGBA",(W,H),(24,26,32,255))
from PIL import ImageDraw
d = ImageDraw.Draw(sheet)
rows = [(o, f"option-{o}") for o in opts] + [("old",None)]
y=20
for key, fname in rows:
    x=20
    for i,s in enumerate(sizes):
        bg = light if (i==1) else dark
        if fname:
            p = base/f"{fname}-{s}.png"
        else:
            p = base/"old/logo-256.png"
        c = cell(bg,p,s)
        if i==1:
            # add a thin border for light tile
            tile = Image.new("RGBA",(s,s),bg)
            tile.alpha_composite(Image.open(p).convert("RGBA").resize((s,s), Image.LANCZOS))
            c=tile
            d.rectangle([x,y,x+s-1,y+s-1], outline=(200,205,215,255))
        sheet.alpha_composite(c,(x,y))
        x += s+20
    d.text((W-160, y+8), key.upper(), fill=(230,235,245,255))
    y += rowh
out = base/"compare-sheet.png"
sheet.convert("RGB").save(out)
print(out, sheet.size)
