import json
import subprocess
import sys

import pytest
from docx import Document

from orin.config import Config
from orin.intake import DocumentIntake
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
    preview = SmartReader().read(str(path))
    assert preview.text == paragraph
    assert preview.region_found


def test_reader_returns_ordinary_terms_without_a_party_preamble(tmp_path):
    text = (
        'Records and information concerning delivery dates and outstanding purchase requests are reviewed monthly. '
        'The receiving office checks proof of delivery against the inventory register and reports differences. '
        'Notices go to the addresses shown on the next page.'
    )
    path = tmp_path / 'terms.txt'
    path.write_text(text)
    program = ('import json,sys; from orin.smart_reader import SmartReader; '
               'r=SmartReader().read(sys.argv[1]); print(json.dumps([r.text, r.region_found]))')
    result = subprocess.run([sys.executable, '-c', program, str(path)], capture_output=True, text=True,
                            check=True, timeout=8)
    assert json.loads(result.stdout) == [text, False]


@pytest.mark.parametrize("extension", ["txt", "docx"])
@pytest.mark.parametrize("tail_at_limit", [False, True])
def test_only_a_complete_text_preview_can_clear_signature_review(tmp_path, monkeypatch, extension, tail_at_limit):
    monkeypatch.setattr(Config, "_instance", Config(SMALL_LM_ENABLED=False, RFDETR_MODEL_PATH=""))
    cfg = Config.get()
    limit = cfg.TXT_OUTPUT_LIMIT if extension == "txt" else cfg.TEXT_OUTPUT_LIMIT
    path = tmp_path / f"agreement.{extension}"
    heading = "Master Services Agreement\nSupplier: Willow Reach LLC\nCustomer: Quay Holdings"
    signing = "/s/ Avery Cole"
    filler_size = limit - len(heading) - len(signing) - 2 - (extension == "docx")
    text = f"{heading}\n{'.' * filler_size}\n{signing}"
    if tail_at_limit:
        text += "\nThe rest of this record continues after the preview."
    if extension == "txt":
        path.write_text(text)
    else:
        document = Document()
        for line in text.splitlines():
            document.add_paragraph(line)
        document.save(path)

    record = DocumentIntake().analyze(str(path))

    assert record.error is None
    assert len(record.text_content) == limit
    assert record.signature_analysis["text_truncated"] is tail_at_limit
    if tail_at_limit:
        assert record.status == "supporting"
        assert record.signature_analysis["review_required"]
    else:
        assert record.status == "final"
        assert not record.signature_analysis["review_required"]
