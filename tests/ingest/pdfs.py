"""Generated fictional PDFs (BR-009): no real book text is stored in the repo."""

from io import BytesIO

from pypdf import PdfWriter
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
    NumberObject,
)


def _page(writer: PdfWriter, text: str) -> None:
    page = writer.add_blank_page(300, 400)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
    )
    stream = DecodedStreamObject()
    stream.set_data(f"BT /F1 10 Tf 20 360 Td ({text}) Tj ET".encode())
    page[NameObject("/Contents")] = writer._add_object(stream)


def build(
    labels=True, outline=True, roman_front=2, label_from=0, extra=0, same_page=False
) -> bytes:
    """Pages: 2 roman front matter (i, ii), then 5 body pages labelled 1..5.

    Outline: Preface (p.0); Chapter One (p.2) with sections 1.1 (p.2) and 1.2 (p.3);
    Chapter Two (p.5) with section 2.1 (p.6). Each page's text is "pgN word word ...".
    """
    w = PdfWriter()
    for n in range(roman_front + 5 + extra):
        _page(w, " ".join([f"pg{n}"] + [f"w{n}x{k}" for k in range(12)]))
    if labels:
        # Written by hand: PdfWriter.set_page_label always adds a range at page 0,
        # but real files may start their first range later (pages before it unlabelled).
        nums = ArrayObject()
        for start, style, st in (
            (label_from, "/r", None),
            (roman_front, "/D", 1),
        ):
            d = DictionaryObject({NameObject("/S"): NameObject(style)})
            if st:
                d[NameObject("/St")] = NumberObject(st)
            nums += [NumberObject(start), d]
        w._root_object[NameObject("/PageLabels")] = DictionaryObject(
            {NameObject("/Nums"): nums}
        )
    if outline:
        w.add_outline_item(title="Preface", page_number=0)
        c1 = w.add_outline_item(title="Chapter One", page_number=2)
        w.add_outline_item(title="1.1 Alpha", page_number=2, parent=c1)
        w.add_outline_item(title="1.2 Beta", page_number=3, parent=c1)
        if same_page:
            w.add_outline_item(title="1.3 Delta", page_number=3, parent=c1)
        c2 = w.add_outline_item(title="Chapter Two", page_number=5)
        w.add_outline_item(title="2.1 Gamma", page_number=6, parent=c2)
    out = BytesIO()
    w.write(out)
    return out.getvalue()
