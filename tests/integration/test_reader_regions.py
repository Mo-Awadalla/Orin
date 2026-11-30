import json
import subprocess
import sys

import pytest

from orin.smart_reader import SmartReader


@pytest.mark.parametrize('paragraph', [
    'MASTER SERVICES AGREEMENT',
    'This arrangement is between Quay Holdings and Meridian Paper LLC (the Provider).',
    'The customer and Meridian Paper LLC, hereinafter called the Provider, sign separately.',
    'Meridian Paper, a Delaware corporation, supplies the filing equipment.',
])
def test_reader_recognizes_titles_and_party_preambles(tmp_path, paragraph):
    path = tmp_path / 'record.txt'
    path.write_text(paragraph)
    assert SmartReader().read(str(path)) == (paragraph, True, 0)


def test_reader_returns_ordinary_terms_without_a_party_preamble(tmp_path):
    text = (
        'Records and information concerning delivery dates and outstanding purchase requests are reviewed monthly. '
        'The receiving office checks proof of delivery against the inventory register and reports differences. '
        'Notices go to the addresses shown on the next page.'
    )
    path = tmp_path / 'terms.txt'
    path.write_text(text)
    program = ('import json,sys; from orin.smart_reader import SmartReader; '
               'print(json.dumps(SmartReader().read(sys.argv[1])))')
    result = subprocess.run([sys.executable, '-c', program, str(path)], capture_output=True, text=True,
                            check=True, timeout=8)
    assert json.loads(result.stdout) == [text, False, 0]
