
from PIL import Image, ImageDraw
from pathlib import Path
d=Path("/Users/crymang/Works/KunKun/design/branding/v3")
dark=(11,14,20,255); light=(244,246,250,255)
cols=[232,88,40,24,16]
W=sum(cols)+20*len(cols)+170
H=(232+30)*6+24
sheet=Image.new("RGBA",(W,H),(19,21,27,255)); dr=ImageDraw.Draw(sheet)
y=20
for k in "123456":
    x=20
    for i,sz in enumerate(cols):
        bg=light if i==0 else dark
        im=Image.open(d/f"m-{k}.png").convert("RGBA").resize((sz,sz),Image.LANCZOS)
        c=Image.new("RGBA",(sz,sz),bg); c.alpha_composite(im); sheet.alpha_composite(c,(x,y))
        if i==0: dr.rectangle([x,y,x+sz-1,y+sz-1],outline=(205,210,220,255))
        x+=sz+20
    dr.text((W-140,y+104),k,fill=(240,244,252,255))
    y+=232+30
sheet.convert("RGB").save(d/"sheet-v3.png")
print(sheet.size)
