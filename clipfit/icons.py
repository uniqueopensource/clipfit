"""Small high-contrast line icons for the editor's tool rail."""
from PIL import Image,ImageDraw,ImageTk
from .appearance import colors
from .ui import ACCENT, MUTED

def icon(name,active=False,size=22, *, master=None):
    im=Image.new('RGBA',(96,96))
    d=ImageDraw.Draw(im)
    p = colors(master) if master is not None else None
    col = (p.ACCENT if active else p.MUTED) if p else (ACCENT if active else MUTED)
    def line(*pts):
        d.line([4*i for i in pts],fill=col,width=7,joint='curve')
    def rect(a,b,c,e):
        d.rounded_rectangle((a*4,b*4,c*4,e*4),radius=10,outline=col,width=7)
    def dot(x,y,r):
        d.ellipse(((x-r)*4,(y-r)*4,(x+r)*4,(y+r)*4),outline=col,width=7)
    if name=='Media':
        rect(2,5,22,20);line(3,16,8,11,12,15,15,12,21,18);dot(16,9,1.5)
    elif name=='Audio':
        line(8,17,8,6,20,3,20,15);dot(5.5,17.5,3);dot(17.5,15.5,3)
    elif name=='Text':
        line(4,9,4,5,20,5,20,9);line(12,5,12,20);line(8,20,16,20)
    elif name=='Captions':
        rect(2,4,22,20);line(5,12,12,12);line(14,12,19,12);line(5,16,8,16);line(10,16,19,16)
    elif name=='Effects':
        line(10,2,12,9,19,11,12,13,10,21,8,13,1,11,8,9,10,2);line(19,2,19,7);line(16,4,22,4)
    elif name=='Stickers':
        line(5,3,19,3,21,5,21,14,14,21,5,21,3,19,3,5,5,3);line(14,21,14,14,21,14)
        dot(8,9,1);dot(14,9,1);line(7,13,10,15,12,14)
    elif name=='Transition':
        rect(2,5,22,20);line(7,16,16,8);line(12,8,16,8,16,12)
    elif name=='Stock':
        rect(2,5,22,20);line(10,9,15,12,10,16,10,9)
    elif name=='Split':
        dot(5,6,3.4);dot(5,18,3.4);line(8,8,21,20);line(8,16,21,4)
    return ImageTk.PhotoImage(im.resize((size,size),Image.Resampling.LANCZOS), master=master)
