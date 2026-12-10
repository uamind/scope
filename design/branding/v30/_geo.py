
from PIL import Image, ImageDraw, ImageFont
import math
SS=8; CANVAS=256.0; INSET=10.0; PR=56.0; CR=26.0
BRACKETS=(
 ((99.0,46.0),(74.0,46.0),(74.0,72.0),(48.0,72.0),(48.0,97.0)),
 ((157.0,46.0),(182.0,46.0),(182.0,72.0),(208.0,72.0),(208.0,97.0)),
 ((99.0,210.0),(74.0,210.0),(74.0,184.0),(48.0,184.0),(48.0,159.0)),
 ((157.0,210.0),(182.0,210.0),(182.0,184.0),(208.0,184.0),(208.0,159.0)),
)
def render(size, plate, glyph, dot, stroke=None, dotr=None):
    px=size*SS; k=px/CANVAS
    w = (stroke if stroke else (26.0 if size>=48 else 34.0))
    dr_r = (dotr if dotr else (21.0 if size>=48 else 25.0))
    img=Image.new("RGBA",(px,px),(0,0,0,0)); d=ImageDraw.Draw(img)
    ins=INSET*k
    d.rounded_rectangle([ins,ins,px-ins,px-ins], radius=PR*k, fill=plate+(255,))
    W=w*k; R=W/2.0; Rc=CR*k
    for arm_s, entry, centre, exit_, arm_e in BRACKETS:
        # horizontal arm
        x0=min(arm_s[0],entry[0])*k - R; x1=max(arm_s[0],entry[0])*k + R
        y0=entry[1]*k - R; y1=entry[1]*k + R
        d.rounded_rectangle([x0,y0,x1,y1], radius=R, fill=glyph+(255,))
        # vertical arm
        ya=min(exit_[1],arm_e[1])*k - R; yb=max(exit_[1],arm_e[1])*k + R
        xa=exit_[0]*k - R; xb=exit_[0]*k + R
        d.rounded_rectangle([xa,ya,xb,yb], radius=R, fill=glyph+(255,))
        # corner sector
        cx,cy=centre[0]*k, centre[1]*k
        a_entry=math.degrees(math.atan2(entry[1]-centre[1], entry[0]-centre[0]))%360
        a_exit=math.degrees(math.atan2(exit_[1]-centre[1], exit_[0]-centre[0]))%360
        dlt=(a_exit-a_entry)%360
        start = a_entry if abs(dlt-90)<1 else a_exit
        Ro=Rc+R; Ri=Rc-R
        d.pieslice([cx-Ro,cy-Ro,cx+Ro,cy+Ro], start, start+90, fill=glyph+(255,))
        if Ri>0:
            d.ellipse([cx-Ri,cy-Ri,cx+Ri,cy+Ri], fill=plate+(255,))
    c=128.0*k; rr=dr_r*k
    d.ellipse([c-rr,c-rr,c+rr,c+rr], fill=dot+(255,))
    return img.resize((size,size), Image.LANCZOS)

plate=(242,244,248); glyph=(18,20,26); dot=(255,159,28)
im=render(256, plate, glyph, dot)
im.save("/Users/crymang/Works/KunKun/design/branding/v30/t256.png")
crop=im.crop((28,28,150,150)).resize((488,488), Image.NEAREST)
bg=Image.new("RGBA",(488,488),(18,20,26,255)); bg.alpha_composite(crop)
bg.convert("RGB").save("/Users/crymang/Works/KunKun/design/branding/v30/crop2.png")
print("ok")
