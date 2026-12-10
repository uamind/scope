
from PIL import Image, ImageDraw
from pathlib import Path
d = Path("/Users/crymang/Works/KunKun/design/branding/v2")
dark=(11,14,20,255); light=(244,246,250,255)
def tile(src, size, bg):
    im=Image.open(d/f"master-{src}.png").convert("RGBA").resize((size,size), Image.LANCZOS)
    c=Image.new("RGBA",(size,size),bg); c.alpha_composite(im); return c
cols=[256,96,48,32,16]
W=sum(cols)+22*len(cols)+240
H=(256+34)*6+30
sheet=Image.new("RGBA",(W,H),(20,22,28,255)); dr=ImageDraw.Draw(sheet)
y=22
for k in "123456":
    x=22
    for i,s in enumerate(cols):
        bg = light if i==0 else dark
        t=tile(k,s,bg)
        sheet.alpha_composite(t,(x,y))
        if i==0: dr.rectangle([x,y,x+s-1,y+s-1],outline=(205,210,220,255))
        x+=s+22
    dr.text((W-190,y+110),f"候选 {k}",fill=(235,240,250,255))
    y+=256+34
sheet.convert("RGB").save(d/"sheet-v2.png")
print(sheet.size)
