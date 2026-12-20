"""Regenerate the theme's self-hosted UI subset after Chinese labels change.
Run after pnpm install, with fonttools and brotli installed.
"""
from pathlib import Path
import re
import shutil
from fontTools import subset
from fontTools.ttLib import TTFont

theme = Path(__file__).resolve().parents[1] / 'theme'
source = theme / 'src'
fontsource = theme / 'node_modules/@fontsource/noto-sans-sc'
chars = set('世界线观测站技术生活随想')
for file in [*source.rglob('*.html'), *source.rglob('*.ts')]:
    text = re.sub(r'<!--.*?-->|/\*.*?\*/', '', file.read_text(encoding='utf8'), flags=re.S)
    text = re.sub(r'^\s*//.*$', '', text, flags=re.M)
    chars.update(re.findall(r'[\u3000-\u303f\u4e00-\u9fff\uff01-\uff60]', text))

font = TTFont(fontsource / 'files/noto-sans-sc-chinese-simplified-400-normal.woff2',
              recalcTimestamp=False)
worker = subset.Subsetter()
worker.populate(text=''.join(sorted(chars)))
worker.subset(font)
font.flavor = 'woff2'
(source / 'fonts').mkdir(exist_ok=True)
font.save(source / 'fonts/noto-ui.woff2')
licenses = theme / 'public/assets/licenses'
licenses.mkdir(parents=True, exist_ok=True)
shutil.copyfile(fontsource / 'LICENSE', licenses / 'noto-sans-sc.txt')
print(len(font.getBestCmap()), 'UI characters')
