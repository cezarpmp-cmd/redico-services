"""Bundle the current catalogue and local media for offline use."""
import argparse
from base64 import b64encode
import json
import mimetypes
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
from render import ROOT


def export(dest):
    dest.mkdir(exist_ok=True, parents=True)
    assets = {}
    page = (ROOT / 'index.html').read_text()
    with ZipFile(dest / 'REDICO-catalog.zip', 'w', ZIP_DEFLATED) as archive:
        archive.write(ROOT / 'index.html', 'index.html')
        for path in sorted((ROOT / 'media').rglob('*')):
            if not path.is_file():
                continue
            name = path.relative_to(ROOT).as_posix()
            archive.write(path, name)
            if path.suffix not in {'.svg', '.png', '.mp4', '.ttf'}:
                continue
            mime = mimetypes.guess_type(name)[0] or 'application/octet-stream'
            data = f'data:{mime};base64,' + b64encode(path.read_bytes()).decode()
            if path.suffix == '.ttf':
                page = page.replace(f'url("{name}")', f'url("{data}")')
            else:
                assets[name] = data
    licenses = '\n'.join((ROOT / p).read_text() for p in ['media/icons/LICENSE', 'media/fonts/OFL.txt'])
    page = page.replace('<!doctype html>', '<!doctype html>\n<!--\n' + licenses.replace('--', '—') + '\n-->')
    marker = 'const asset=url=>url;'
    if marker not in page:
        raise ValueError('Asset resolver missing')
    page = page.replace(marker, 'const assets=' + json.dumps(assets) + '; const asset=url=>assets[url];')
    (dest / 'REDICO-catalog.html').write_text(page)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('destination', type=Path)
    export(parser.parse_args().destination)
