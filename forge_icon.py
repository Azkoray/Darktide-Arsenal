"""Original faceted A and ingot, drawn on a 64-unit grid."""
from pathlib import Path
shapes=[
('#f3c761',[(7,51),(29,10),(35,10),(31,22),(16,51)]),
('#d59536',[(35,10),(57,51),(47,51),(31,22)]),
('#ffe8a3',[(32,30),(40,43),(32,40),(24,43)]),
('#eab24a',[(24,48),(32,45),(40,48),(32,54)])]
def svg():
    parts=['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect width="64" height="64" rx="12" fill="#10151e"/>']
    for color,pts in shapes:
        parts.append('<polygon fill="'+color+'" points="'+' '.join(f'{x},{y}' for x,y in pts)+'"/>')
    return ''.join(parts)+'</svg>'
if __name__=='__main__':
    from PIL import Image,ImageDraw
    im=Image.new('RGBA',(512,512))
    d=ImageDraw.Draw(im)
    d.rounded_rectangle((0,0,511,511),96,fill='#10151e')
    for color,pts in shapes:d.polygon([(x*8,y*8) for x,y in pts],fill=color)
    im.save(Path(__file__).with_name('arsenal.ico'),sizes=[(n,n) for n in (16,24,32,48,64,128,256)])

