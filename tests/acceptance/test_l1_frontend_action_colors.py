import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / 'frontend'
BUTTON_TAG = re.compile(r'<button\b[^>]*>', re.I)
ERROR_BUTTON_CLASS = re.compile(r'class=["\'][^"\']*\b(?:btn-danger|btn-outline-danger|sp-danger)\b', re.I)


def test_action_buttons_do_not_use_error_styling():
    sources = [FRONTEND / 'index.html', FRONTEND / 'admin.html']
    sources.extend((FRONTEND / 'js').rglob('*.js'))
    for path in sources:
        source = path.read_text(encoding='utf-8')
        for tag in BUTTON_TAG.findall(source):
            assert not ERROR_BUTTON_CLASS.search(tag), f'{path.relative_to(ROOT)}: {tag}'


def test_action_warning_styles_use_orange_theme_tokens():
    css = (FRONTEND / 'css/style.css').read_text(encoding='utf-8')
    assert '.soft-root .sp-btn-ghost.sp-warning { color: var(--warning-color); }' in css
    assert '.soft-root .sp-btn-ghost.sp-warning:hover { background: var(--warning-bg); color: var(--warning-hover); }' in css
    assert re.search(r'\.btn-warning, \.btn-warning:disabled \{[^}]*background: var\(--accent-orange\);', css, re.S)
