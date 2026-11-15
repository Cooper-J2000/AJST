import csv
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CJK = re.compile(r'[\u3400-\u9fff]')


def frontend_dictionary():
    source = (ROOT / 'frontend/js/i18n/translations.js').read_text(encoding='utf-8')
    match = re.search(
        r'EN_MESSAGES = Object\.freeze\((.*?)\);\n\nexport const SERVER_ZH_MESSAGES',
        source,
        re.S,
    )
    assert match
    return json.loads(match.group(1))


def read_tsv(path):
    with path.open(encoding='utf-8', newline='') as handle:
        return dict(csv.reader(handle, delimiter='\t', quoting=csv.QUOTE_NONE))


def test_frontend_english_dictionary_is_complete_and_clean():
    messages = frontend_dictionary()
    assert len(messages) > 2000
    for chinese, english in messages.items():
        assert CJK.search(chinese), chinese
        assert not CJK.search(english), (chinese, english)
        assert 'TODO' not in english, (chinese, english)
        assert chinese.count('${…}') == english.count('${…}'), (chinese, english)


def test_generated_dictionary_matches_repository_tsv():
    source = read_tsv(ROOT / 'frontend/js/i18n/frontend.tsv')
    assert source == frontend_dictionary()


def test_language_switch_shares_the_display_settings_panel():
    theme = (ROOT / 'frontend/js/theme.js').read_text(encoding='utf-8')
    app = (ROOT / 'frontend/js/app.js').read_text(encoding='utf-8')
    admin = (ROOT / 'frontend/admin.html').read_text(encoding='utf-8')
    assert "['zh', '中文'], ['en', 'English']" in theme
    assert "setLanguage(language)" in theme
    assert "panel.append(row1, row2, row3)" in theme
    assert "initThemePanel(themeBtn)" in app
    assert "initThemePanel(document.getElementById('themeToggle'))" in admin
