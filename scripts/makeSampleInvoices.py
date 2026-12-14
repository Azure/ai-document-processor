"""Create deterministic fictional invoice PDFs and known answers."""
import argparse
import json
from pathlib import Path

import fitz


def make_invoice(folder, index, prefix='invoice'):
    folder.mkdir(parents=True, exist_ok=True)
    name = f'{prefix}-{index:03d}'
    value = {
        'invoice_number': f'INV-{index:05d}',
        'vendor': ['Contoso', 'Fabrikam', 'Northwind Traders'][index % 3],
        'invoice_date': f'2026-11-{index % 28 + 1:02d}',
        'purchase_order': f'PO-{index:05d}' if index % 5 else None,
        'total': round(125.5 + index * 74.25, 2),
        'currency': 'USD',
        'marker': f'ZEBRA-{prefix}-{index:05d}',
    }
    document = fitz.open()
    page = document.new_page()
    text = '\n'.join([
        'INVOICE - SYNTHETIC SAMPLE', f"Vendor: {value['vendor']}",
        f"Invoice number: {value['invoice_number']}", f"Invoice date: {value['invoice_date']}",
        f"Purchase order: {value['purchase_order'] or 'Not provided'}",
        f"Total: USD {value['total']:,.2f}", f"Marker: {value['marker']}",
        'This is an invented invoice. No customer information is included.',
    ])
    page.insert_text((60, 70), text, fontsize=12)
    document.save(folder / f'{name}.pdf', no_new_id=True)
    document.close()
    (folder / f'{name}.expected.json').write_text(json.dumps(value, indent=2) + '\n', encoding='utf-8')
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=Path('data/golden'),
                        help='Folder for the PDFs and expected answers (default data/golden)')
    parser.add_argument('--count', type=int, default=25, help='Number of invoices (default 25)')
    parser.add_argument('--prefix', default='invoice', help='File name prefix (default invoice)')
    args = parser.parse_args()
    for index in range(1, args.count + 1):
        make_invoice(args.output, index, args.prefix)
    print(f'Created {args.count} synthetic invoices and expected answers in {args.output}')


if __name__ == '__main__':
    main()
