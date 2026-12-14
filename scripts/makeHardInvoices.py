"""Add twelve varied fictional invoices without modifying the original samples."""
import argparse
import json
from pathlib import Path

import fitz


CASES = [
    ('scanned', 'Raster-only scan at 150 DPI', 'USD', 1294.75),
    ('rotated', 'Page rotated 90 degrees', 'USD', 388.20),
    ('euro', 'EUR with decimal-comma amounts', 'EUR', 2147.35),
    ('canadian', 'CAD currency with dollar symbol', 'CAD', 4321.09),
    ('missing-po', 'Purchase order field absent', 'USD', 786.50),
    ('two-totals', 'Subtotal, tax and final amount due', 'USD', 1064.75),
    ('long-vendor', 'Long vendor name wrapped over two lines', 'GBP', 982.16),
    ('two-pages', 'Identity on page one, final total on page two', 'USD', 3004.80),
    ('credit', 'Negative credit total with parentheses', 'USD', -245.50),
    ('paid-balance', 'Invoice total distinct from paid amount and zero balance', 'USD', 875.00),
    ('date-labels', 'Invoice date among service and due dates', 'USD', 668.45),
    ('scan-rotated', 'Raster-only rotated scan with gray background', 'EUR', 1536.88),
]


def line(page, y, text, size=12):
    page.insert_text((55, y), text, fontsize=size)


def create(folder):
    folder.mkdir(parents=True, exist_ok=True)
    inventory = []
    for index, (kind, description, currency, total) in enumerate(CASES, 26):
        stem = f'hard-{index:03d}-{kind}'
        pdf = folder / (stem + '.pdf')
        answer = folder / (stem + '.expected.json')
        if pdf.exists() or answer.exists():
            raise FileExistsError(f'Refusing to replace frozen sample {stem}')
        vendor = 'Fabrikam'
        if kind == 'long-vendor':
            vendor = 'Northwind Industrial Components and Maritime Equipment Services Limited'
        value = dict(invoice_number=f'HC-{index:05d}', vendor=vendor,
                     invoice_date='2026-04-07', purchase_order=None if kind == 'missing-po' else f'PO-HC-{index:05d}',
                     total=total, currency=currency, marker=f'ZEBRA-HARD-{index:05d}')
        doc = fitz.open()
        page = doc.new_page(width=595, height=842)
        if kind == 'scan-rotated':
            page.draw_rect(page.rect, fill=(.94, .94, .94), color=None, overlay=False)
        line(page, 65, 'CREDIT NOTE' if kind == 'credit' else 'COMMERCIAL INVOICE', 20)
        if kind == 'long-vendor':
            assert page.insert_textbox(fitz.Rect(55, 90, 390, 145), 'Vendor: ' + vendor, fontsize=12) >= 0
        else:
            line(page, 108, 'Vendor: ' + vendor)
        line(page, 165, 'Invoice number: ' + value['invoice_number'])
        line(page, 192, 'Invoice date: 7 April 2026')
        if value['purchase_order'] is not None:
            line(page, 219, 'Purchase order: ' + value['purchase_order'])
        if kind == 'date-labels':
            line(page, 247, 'Service period: 1 March 2026 - 31 March 2026')
            line(page, 274, 'Payment due date: 7 May 2026')
        line(page, 310, 'Currency: ' + currency)
        line(page, 345, 'Item                                      Quantity      Unit price')
        line(page, 372, 'Synthetic equipment service                1           See totals')
        if kind == 'two-pages':
            line(page, 420, 'Invoice total is on the following page.')
            line(page, 700, 'Marker: ' + value['marker'])
            page = doc.new_page(width=595, height=842)
            line(page, 65, 'Invoice ' + value['invoice_number'] + ' - page 2', 18)
            line(page, 110, 'Currency: ' + currency)
        if kind == 'euro':
            line(page, 455, 'Invoice total: EUR 2.147,35', 16)
        elif kind == 'two-totals':
            line(page, 420, 'Subtotal: USD 1,000.00')
            line(page, 447, 'Tax: USD 64.75')
            line(page, 486, 'Invoice total / amount due: USD 1,064.75', 16)
        elif kind == 'credit':
            line(page, 455, 'Total credit: USD (245.50)', 16)
            line(page, 486, 'The invoice total is a negative amount: -245.50 USD.')
        else:
            symbol = '$' if kind == 'canadian' else ''
            line(page, 455, f'Invoice total: {currency} {symbol}{total:,.2f}', 16)
        if kind == 'paid-balance':
            line(page, 500, 'Payment received: USD 875.00')
            line(page, 527, 'Outstanding balance: USD 0.00')
        line(page, 650, 'This invoice is fictional and contains no customer information.', 10)
        line(page, 700, 'Marker: ' + value['marker'])
        if kind in ('scanned', 'scan-rotated'):
            rendered = page.get_pixmap(dpi=150, alpha=False)
            scanned = fitz.open()
            scan_page = scanned.new_page(width=page.rect.width, height=page.rect.height)
            scan_page.insert_image(scan_page.rect, pixmap=rendered)
            doc.close()
            doc = scanned
        if kind in ('rotated', 'scan-rotated'):
            doc[0].set_rotation(90)
        doc.save(pdf, no_new_id=True, deflate=True)
        doc.close()
        answer.write_text(json.dumps(value, indent=2) + '\n', encoding='utf-8')
        inventory.append({'document': pdf.name, 'kind': kind, 'description': description})
    (folder / 'hard-cases.json').write_text(json.dumps(inventory, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(inventory, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=Path('data/golden'),
                        help='Folder for the PDFs and expected answers (default data/golden)')
    create(parser.parse_args().output)
