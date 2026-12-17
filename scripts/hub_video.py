"""Generate captioned 720p base clips. Requires Pillow, PyMuPDF, Noto Sans and FFmpeg."""
from pathlib import Path
from tempfile import TemporaryDirectory
from subprocess import run
from io import BytesIO
import sys
import fitz
from PIL import Image, ImageDraw, ImageFont
from render import read, ROOT, dump

MEDIA = ROOT/'media/hubs'
INK = '#102e39'
CREAM = '#f7f4e9'
LIME = '#bef277'
MONO = '/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf'

def font(size, style='Bold'):
    return ImageFont.truetype(MONO if style=='mono' else f'/usr/share/fonts/truetype/noto/NotoSans-{style}.ttf', size)

def fit(text, width, height, size):
    for n in range(size, 15, -1):
        f=font(n)
        lines=['']
        for word in text.split():
            test=(lines[-1]+' '+word).strip()
            if f.getlength(test)>width:
                lines.append(word)
            else:
                lines[-1]=test
        if len(lines)*n*1.35<=height and max(map(f.getlength,lines))<=width:
            return f,lines
    raise ValueError(text)

def frame(i,h,scene):
    bg,fg,accent = (INK,CREAM,LIME) if scene!=1 else (CREAM,INK,'#126453')
    im=Image.new('RGB',(1280,720),bg)
    d=ImageDraw.Draw(im)
    d.text((63,37),'REDICO',font=font(36),fill=fg)
    d.text((1214,48),f'КАТАЛОГ  /  {i:02d}',font=font(22,'mono'),anchor='ra',fill=fg)
    d.line((66,112,1214,112),fill=fg,width=2)
    for x in range(830,1220,24):
        for y in range(166,560,24):
            d.ellipse((x,y,x+2,y+2),fill='#557079' if scene!=1 else '#93aea1')
    d.ellipse((847,190,1185,528),fill=accent)
    svg=(ROOT/'media/icons'/f'{h["icon"]}.svg').read_text().replace('currentColor',bg).replace('stroke-width="2"','stroke-width="1.4"')
    with fitz.open(stream=svg.encode(),filetype='svg') as doc:
        page=doc[0]
        pix=page.get_pixmap(matrix=fitz.Matrix(420/page.rect.width,420/page.rect.width),alpha=True)
        icon=Image.open(BytesIO(pix.tobytes('png'))).resize((210,210),Image.Resampling.LANCZOS)
    im.paste(icon,(911,254),icon)
    labels=['ВИДЕОПАМЯТКА','ЧТО ПОДГОТОВИТЬ','ПРИМЕРЫ ПРОДУКЦИИ']
    d.text((66,160),labels[scene],font=font(25,'mono'),fill=accent)
    text=[h['name'],h['summary'],'  /  '.join(h['product_labels'])][scene]
    f,lines=fit(text,735,345,[74,44,52][scene])
    for j,line in enumerate(lines):
        d.text((62,225+int(j*f.size*1.35)),line,font=f,fill=fg)
    d.line((66,597,1214,597),fill=fg,width=1)
    for j in range(3):
        d.rectangle((67+79*j,653,130+79*j,660),fill=accent if scene==j else '#849894')
    d.text((1215,633),'Как подготовить заявку' if scene==0 else 'redico.ru  /  '+h['url'].split('/')[4],font=font(26,'Regular'),anchor='ra',fill=fg)
    return im

def render_clip(task):
    i,h=task
    target=MEDIA/h['id']
    with TemporaryDirectory() as tmp:
        folder=Path(tmp)
        for j in range(3):
            im=frame(i,h,j)
            if j==0:
                im.resize((896,504),Image.Resampling.LANCZOS).save(target.with_suffix('.png'),optimize=True)
            im.save(folder/f'{j}.png')
        (folder/'input').write_text('file 0.png\nduration 5\nfile 1.png\nduration 19\nfile 2.png\nduration 11\nfile 2.png\n')
        run(['ffmpeg','-loglevel','error','-y','-f','concat','-i',str(folder/'input'),'-filter_complex_threads','1','-filter_complex',
             '[0:v]fps=12[base];color=c=0x40b797:s=1280x8:r=12:d=35[bar];[base][bar]overlay=x=-1280+1280*t/35:y=712:shortest=1,fade=t=out:st=34.6:d=0.35,format=yuv420p',
             '-c:v','libx264','-threads','2','-preset','veryfast','-crf','20','-movflags','+faststart',str(target.with_suffix('.mp4'))],check=True)
    print(i,h['id'],flush=True)

if __name__=='__main__':
    hubs=read('hubs')
    MEDIA.mkdir(parents=True,exist_ok=True)
    dump('hub-narration',{h['id']:[h['name']+'.',h['summary'],'Примеры. '+'. '.join(h['product_labels'])+'.'] for h in hubs})
    # PyMuPDF requires isolated processes.
    from concurrent.futures import ProcessPoolExecutor
    with ProcessPoolExecutor(2) as pool:
        list(pool.map(render_clip,[(i,h) for i,h in enumerate(hubs,1) if not sys.argv[1:] or h['id'] in sys.argv[1:]]))
