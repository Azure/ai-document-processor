"""Create the challenge tier: fictional documents that are each hard for one named reason.

Output is deterministic for the pinned PyMuPDF version, so the committed files can be
regenerated and compared byte for byte (see --check). Every vendor, address and number
is invented. Each case records why it is hard and what a wrong answer looks like.
"""
import argparse
import json
from pathlib import Path
import random
import sys
import tempfile

import fitz


FIELDS = ('invoice_number', 'vendor', 'invoice_date', 'purchase_order', 'total', 'currency', 'marker')
FONTS = {False: fitz.Font('helv'), True: fitz.Font('hebo')}
BILL_TO = ['Bill to:', 'Northwind Traders', '12 Placeholder Lane', 'Example City']
NOTICE = 'This document is fictional and contains no customer information.'


def us(value):
    return f'{value:,.2f}'


def eu(value):
    return us(value).replace(',', '_').replace('.', ',').replace('_', '.')


def spaced(value):
    return us(value).replace(',', ' ').replace('.', ',')


def swiss(value):
    return us(value).replace(',', "'")


class Sheet:
    """A few drawing helpers. Latin-1 text uses the base font; other text embeds a subset."""

    def __init__(self):
        self.doc = fitz.open()
        self.page = None
        self.writer = None
        self.embedded = False
        self.address = None
        self.new_page()

    def new_page(self):
        self.flush()
        self.page = self.doc.new_page(width=595, height=842)

    def flush(self):
        if self.writer is not None:
            self.writer.write_text(self.page)
            self.writer = None

    def text(self, x, y, value, size=10, bold=False, right=False):
        if right:
            x -= FONTS[bold].text_length(value, fontsize=size)
        try:
            value.encode('latin-1')
        except UnicodeEncodeError:
            if self.writer is None:
                self.writer = fitz.TextWriter(self.page.rect)
            self.writer.append((x, y), value, font=FONTS[bold], fontsize=size)
            self.embedded = True
            return
        self.page.insert_text((x, y), value, fontsize=size, fontname='hebo' if bold else 'helv')

    def lines(self, x, y, values, size=10, step=None, bold_first=False):
        step = step or size * 1.45
        for index, value in enumerate(values):
            self.text(x, y + index * step, value, size, bold=bold_first and index == 0)
        return y + len(values) * step

    def rule(self, y, x0=50, x1=545, width=.6):
        self.page.draw_line((x0, y), (x1, y), color=(0, 0, 0), width=width)

    def box(self, rect, width=.8):
        self.page.draw_rect(fitz.Rect(rect), color=(0, 0, 0), width=width)

    def table(self, y, header, rows, columns=(50, 360, 450, 545), size=9.5):
        """First column left aligned, the rest right aligned at the given x positions."""
        def row(values, bold=False):
            self.text(columns[0], y, values[0], size, bold)
            for x, value in zip(columns[1:], values[1:]):
                self.text(x, y, value, size, bold, right=True)
        row(header, True)
        self.rule(y + 4)
        y += size * 1.9
        for values in rows:
            row(values)
            y += size * 1.6
        self.rule(y - size * .9)
        return y + 4

    def letterhead(self, name, address, title=None, size=16, block=False):
        """The address goes in the footer unless block=True packs it under the name."""
        self.text(50, 62, name, size, bold=True)
        if block:
            self.lines(50, 76, address, 9, step=11)
        else:
            self.address = ', '.join(address)
        if title:
            self.text(545, 64, title, 18, bold=True, right=True)

    def footer(self, marker):
        if self.address:
            self.text(50, 744, 'Registered address: ' + self.address, 8)
        self.text(50, 760, NOTICE, 8)
        self.text(50, 808, 'Marker: ' + marker, 9)


def rasterise(sheet, dpi, angle=0, speckle_seed=None, quality=55):
    """Replace every page with a grayscale JPEG of itself: no text layer remains."""
    sheet.flush()
    if speckle_seed is not None:
        noise = random.Random(speckle_seed)
        for page in sheet.doc:
            for _ in range(260):
                centre = fitz.Point(noise.uniform(20, 575), noise.uniform(20, 822))
                shade = noise.uniform(.35, .7)
                page.draw_circle(centre, noise.uniform(.3, .9), color=None, fill=(shade, shade, shade))
    scanned = fitz.open()
    zoom = dpi / 72
    for page in sheet.doc:
        pixmap = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom).prerotate(angle),
                                 colorspace=fitz.csGRAY, alpha=False)
        image = pixmap.tobytes('jpg', jpg_quality=quality)
        target = scanned.new_page(width=pixmap.width / zoom, height=pixmap.height / zoom)
        target.insert_image(target.rect, stream=image)
    sheet.doc.close()
    sheet.doc = scanned
    sheet.page = None
    sheet.embedded = False


def standard_header(s, details, top=118):
    """Bill-to block on the left and labelled invoice details on the right."""
    s.lines(50, top, BILL_TO, 9.5, bold_first=True)
    for index, (label, value) in enumerate(details):
        s.text(330, top + index * 14, label, 9.5, bold=True)
        s.text(430, top + index * 14, value, 9.5)
    return top + max(len(BILL_TO), len(details)) * 14 + 22


def answer(number, vendor, date, po, total, currency):
    return dict(invoice_number=number, vendor=vendor, invoice_date=date,
                purchase_order=po, total=total, currency=currency)


def money_rows(items, fmt, prefix='', suffix=''):
    rows, net = [], 0
    for description, quantity, price in items:
        amount = round(quantity * price, 2)
        net = round(net + amount, 2)
        rows.append([description, f'{quantity:,}', prefix + fmt(price) + suffix, prefix + fmt(amount) + suffix])
    return rows, net


# Each case draws its document and returns the answer a careful person would give.

def prev_balance(s):
    vendor = 'Contoso Office Supply'
    s.letterhead(vendor, ['250 Sample Parkway, Suite 4', 'Example District'], 'INVOICE')
    y = standard_header(s, [('Invoice no.', 'CS-118204'), ('Invoice date', 'May 14, 2026'),
                            ('PO number', 'PO-55120'), ('Terms', 'Net 30')])
    rows, net = money_rows([('Copier paper, 10-ream case', 12, 38.50), ('Toner cartridge, black', 4, 61.25),
                            ('Desk organiser set', 5, 14.60)], us)
    y = s.table(y, ['Description', 'Qty', 'Unit price', 'Amount (USD)'], rows)
    tax = round(net * .0835, 2)
    total = round(net + tax, 2)
    for label, value in [('Subtotal', net), ('Sales tax (8.35%)', tax), ('Invoice total (USD)', total)]:
        s.text(330, y + 8, label, 10, bold=label.startswith('Invoice'))
        s.text(545, y + 8, us(value), 10, right=True)
        y += 16
    previous = 1204.60
    y += 30
    s.box((300, y - 16, 548, y + 70))
    s.text(310, y, 'ACCOUNT SUMMARY', 10, bold=True)
    for label, value in [('Previous balance (CS-117650, overdue)', previous), ('Payments received', 0),
                         ('Current invoice', total)]:
        y += 15
        s.text(310, y, label, 9)
        s.text(540, y, us(value), 9, right=True)
    s.text(310, y + 22, 'TOTAL AMOUNT DUE', 12, bold=True)
    s.text(540, y + 22, 'USD ' + us(round(previous + total, 2)), 12, bold=True, right=True)
    return answer('CS-118204', vendor, '2026-05-14', 'PO-55120', total, 'USD')


def deposit(s):
    vendor = 'Fabrikam Event Services'
    s.letterhead(vendor, ['8 Example Plaza', 'Sample City'], 'INVOICE')
    y = standard_header(s, [('Invoice no.', 'FES-2026-0311'), ('Date', '11 Mar 2026'),
                            ('Purchase order', 'PO-31877')])
    rows, net = money_rows([('Venue setup', 1, 1450.00), ('AV equipment hire (days)', 2, 640.00),
                            ('Catering coordination', 1, 750.00)], us)
    y = s.table(y, ['Service', 'Qty', 'Rate', 'Amount (USD)'], rows)
    s.text(50, y + 8, 'No sales tax applies to these services.', 9)
    for label, value, bold in [('Invoice total', us(net), False),
                               ('Less deposit received (FES-2026-0207)', '-' + us(1000), False),
                               ('BALANCE DUE (USD)', us(net - 1000), True)]:
        y += 18
        s.text(290, y + 8, label, 11 if bold else 10, bold=bold)
        s.text(545, y + 8, value, 11 if bold else 10, bold=bold, right=True)
    return answer('FES-2026-0311', vendor, '2026-03-11', 'PO-31877', net, 'USD')


def early_payment(s):
    vendor = 'Tailspin Toys'
    s.letterhead(vendor, ['41 Example Row', 'Sample Harbor'], 'INVOICE')
    y = standard_header(s, [('Invoice no.', 'TT-40981'), ('Invoice date', 'June 2, 2026'),
                            ('PO', '4500018822'), ('Terms', '2/10 net 30')])
    rows, net = money_rows([('Wooden train set', 20, 27.50), ('Puzzle, 500 pieces', 30, 12.00),
                            ('Kite kit', 16, 15.00)], us)
    y = s.table(y, ['Item', 'Qty', 'Unit', 'Amount'], rows)
    tax = round(net * .065, 2)
    total = round(net + 45 + tax, 2)
    for label, value in [('Subtotal', net), ('Shipping', 45.0), ('Sales tax (6.5% of goods)', tax),
                         ('Total (USD)', total)]:
        s.text(330, y + 8, label, 10, bold=label.startswith('Total'))
        s.text(545, y + 8, us(value), 10, right=True)
        y += 16
    s.box((50, y + 30, 545, y + 82))
    s.text(60, y + 50, 'Early payment: pay within 10 days and take 2% off.', 10)
    s.text(60, y + 70, 'PAY ONLY USD ' + us(round(total * .98, 2)) + ' if received by June 12, 2026', 12, bold=True)
    return answer('TT-40981', vendor, '2026-06-02', '4500018822', total, 'USD')


def credit_reference(s):
    vendor = 'Litware, Inc.'
    s.letterhead(vendor, ['77 Sample Boulevard', 'Example Falls'], 'CREDIT NOTE')
    y = standard_header(s, [('Credit note no.', 'CN-7741'), ('Credit note date', '3 February 2026'),
                            ('Original invoice', 'LW-30518'), ('Invoice dated', '19 January 2026'),
                            ('Customer PO', 'PO-6620')])
    rows = [['Returned: barcode scanner (damaged in transit)', '-2', '128.00', '-256.00'],
            ['Refund of outbound freight', '1', '-28.00', '-28.00']]
    y = s.table(y, ['Description', 'Qty', 'Unit', 'Amount'], rows)
    for label, value in [('Net credit', '-284.00'), ('Tax (10%)', '-28.40'), ('Total credit (USD)', '-312.40')]:
        s.text(330, y + 8, label, 10, bold=label.startswith('Total'))
        s.text(545, y + 8, value, 10, right=True)
        y += 16
    s.text(50, y + 30, 'This credit will be deducted from your next payment of invoice LW-30518.', 9)
    return answer('CN-7741', vendor, '2026-02-03', 'PO-6620', -312.40, 'USD')


def euro_suffix(s):
    vendor = 'Fabrikam Logistik GmbH'
    s.letterhead(vendor, ['Musterweg 12', 'Beispielstadt, Germany'], 'INVOICE')
    y = standard_header(s, [('Invoice no.', 'FL-26-00871'), ('Invoice date', '18 September 2026'),
                            ('Your order', '4711-0023')])
    rows, net = money_rows([('Pallet wrap film', 1000, 2.45), ('Corner protectors', 2500, 1.15),
                            ('Strapping band roll', 300, 15.50)], eu, suffix=' €')
    rows = [[d, q.replace(',', '.'), p, a] for d, q, p, a in rows]
    y = s.table(y, ['Article', 'Quantity', 'Unit price', 'Amount'], rows)
    vat = round(net * .19, 2)
    for label, value in [('Net amount', net), ('VAT 19%', vat), ('Total', round(net + vat, 2))]:
        s.text(330, y + 8, label, 10, bold=label == 'Total')
        s.text(545, y + 8, eu(value) + ' €', 10, right=True)
        y += 16
    return answer('FL-26-00871', vendor, '2026-09-18', '4711-0023', round(net + vat, 2), 'EUR')


def swiss_apostrophe(s):
    vendor = 'Proseware AG'
    s.letterhead(vendor, ['Beispielstrasse 5', 'Musterdorf, Switzerland'], 'INVOICE')
    y = standard_header(s, [('Invoice no.', 'PA-2026-554'), ('Invoice date', '14 October 2026'),
                            ('Purchase order', 'PO-88123')])
    rows, net = money_rows([('Consulting hours', 18, 185.00), ('Travel, flat rate', 1, 420.00)],
                           swiss, prefix='CHF ')
    y = s.table(y, ['Description', 'Qty', 'Rate', 'Amount'], rows)
    vat = round(net * .081, 2)
    for label, value in [('Subtotal', net), ('VAT 8.1%', vat), ('Total', round(net + vat, 2))]:
        s.text(330, y + 8, label, 10, bold=label == 'Total')
        s.text(545, y + 8, 'CHF ' + swiss(value), 10, right=True)
        y += 16
    return answer('PA-2026-554', vendor, '2026-10-14', 'PO-88123', round(net + vat, 2), 'CHF')


def pound_symbol(s):
    vendor = 'Wingtip Toys Ltd'
    s.letterhead(vendor, ['7 Example Mews', 'Sampletown, United Kingdom'], 'INVOICE')
    y = standard_header(s, [('Invoice no.', 'WT-20931'), ('Invoice date', '21 July 2026'),
                            ('Order ref. (PO)', 'PO-6034')])
    rows, net = money_rows([('Plush bear', 40, 11.25), ('Board game', 24, 19.99), ('Puppet theatre', 6, 56.00)],
                           us, prefix='£')
    y = s.table(y, ['Item', 'Qty', 'Each', 'Line total'], rows)
    vat = round(net * .2, 2)
    for label, value in [('Subtotal', net), ('VAT at 20%', vat), ('Total', round(net + vat, 2))]:
        s.text(330, y + 8, label, 10, bold=label == 'Total')
        s.text(545, y + 8, '£' + us(value), 10, right=True)
        y += 16
    return answer('WT-20931', vendor, '2026-07-21', 'PO-6034', round(net + vat, 2), 'GBP')


def krona(s):
    vendor = 'Alpine Ski House AB'
    s.letterhead(vendor, ['Exempelgatan 3', 'Provstad, Sweden'], 'INVOICE')
    y = standard_header(s, [('Invoice no.', 'ASH-7720'), ('Invoice date', '2 December 2026'),
                            ('Your PO', 'PO-2219')])
    rows, net = money_rows([('Ski wax', 50, 89.00), ('Goggles', 20, 349.00)], spaced, suffix=' kr')
    y = s.table(y, ['Article', 'Qty', 'Price', 'Amount'], rows)
    vat = round(net * .25, 2)
    for label, value in [('Net', net), ('VAT 25%', vat), ('To pay', round(net + vat, 2))]:
        s.text(330, y + 8, label, 10, bold=label == 'To pay')
        s.text(545, y + 8, spaced(value) + ' kr', 10, right=True)
        y += 16
    return answer('ASH-7720', vendor, '2026-12-02', 'PO-2219', round(net + vat, 2), 'SEK')


def australian_dollar(s):
    vendor = 'Fourth Coffee Pty Ltd'
    s.letterhead(vendor, ['18 Example Street', 'Sampleton QLD, Australia'], 'TAX INVOICE')
    y = standard_header(s, [('Invoice no.', 'FC-001562'), ('Date', '9 August 2026'),
                            ('Your order no.', 'PO-7751')])
    rows, net = money_rows([('Espresso beans, 1 kg', 40, 32.00), ('Milk jug', 30, 18.50),
                            ('Cleaning tablets', 25, 28.00)], us, prefix='$')
    y = s.table(y, ['Description', 'Qty', 'Price', 'Amount'], rows)
    gst = round(net * .1, 2)
    for label, value in [('Subtotal', net), ('GST 10%', gst), ('Total (incl. GST)', round(net + gst, 2))]:
        s.text(330, y + 8, label, 10, bold=label.startswith('Total'))
        s.text(545, y + 8, '$' + us(value), 10, right=True)
        y += 16
    return answer('FC-001562', vendor, '2026-08-09', 'PO-7751', round(net + gst, 2), 'AUD')


def reference_currency(s):
    vendor = 'Trey Research Inc.'
    s.letterhead(vendor, ['400 Example Avenue', 'Sampleville ON, Canada'], 'INVOICE')
    s.text(50, 108, 'All amounts are in Canadian dollars.', 8)
    y = standard_header(s, [('Invoice no.', 'TR-2026-0815'), ('Invoice date', '15 August 2026'),
                            ('PO', 'PO-60092')], top=124)
    rows, net = money_rows([('Laboratory analysis', 12, 310.00), ('Report preparation', 1, 980.00)], us, prefix='$')
    y = s.table(y, ['Service', 'Qty', 'Rate', 'Amount'], rows)
    hst = round(net * .13, 2)
    total = round(net + hst, 2)
    for label, value in [('Subtotal', net), ('HST 13%', hst), ('Invoice total', total)]:
        s.text(330, y + 8, label, 10, bold=label.startswith('Invoice'))
        s.text(545, y + 8, '$' + us(value), 10, right=True)
        y += 16
    s.text(50, y + 30, 'For your reference only, not an amount due:', 10, bold=True)
    s.text(50, y + 46, f'Total in US dollars at 0.7300: US${us(round(total * .73, 2))}', 12, bold=True)
    return answer('TR-2026-0815', vendor, '2026-08-15', 'PO-60092', total, 'CAD')


def day_first(s):
    vendor = 'Lamna Healthcare Ltd'
    s.letterhead(vendor, ['3 Example Court', 'Sampleford, United Kingdom'], 'INVOICE')
    y = standard_header(s, [('Invoice no.', 'LH-55302'), ('Invoice date', '07/04/2026'),
                            ('Delivery date', '02/04/2026'), ('Terms', '30 days from invoice'),
                            ('Due date', '07/05/2026'), ('PO', 'PO-1189')])
    rows, net = money_rows([('Disposable gloves, box', 60, 6.20), ('Hand sanitiser, 5 l', 10, 27.00)], us)
    y = s.table(y, ['Product', 'Qty', 'Each', 'Amount'], rows)
    s.text(330, y + 8, 'Total (GBP)', 10, bold=True)
    s.text(545, y + 8, us(net), 10, right=True)
    return answer('LH-55302', vendor, '2026-04-07', 'PO-1189', net, 'GBP')


def date_in_prose(s):
    vendor = 'Adventure Works Cycles'
    s.letterhead(vendor, ['90 Sample Trail', 'Example Valley'], 'INVOICE AW-90233')
    s.lines(50, 118, BILL_TO, 9.5, bold_first=True)
    s.lines(50, 200, ['Invoice AW-90233 is issued on the third day of March, 2026, for the work listed below',
                      'under purchase order PO-4410. Service period: 2026-02-01 to 2026-02-28.'], 10)
    rows, net = money_rows([('Fleet bicycle servicing', 22, 65.00), ('Replacement tyres', 20, 27.50)], us)
    y = s.table(250, ['Work', 'Qty', 'Rate', 'Amount (USD)'], rows)
    s.text(330, y + 8, 'Total due (USD)', 10, bold=True)
    s.text(545, y + 8, us(net), 10, right=True)
    s.text(50, 726, 'Printed 2026-03-05 08:14 UTC', 8)
    return answer('AW-90233', vendor, '2026-03-03', 'PO-4410', net, 'USD')


def no_purchase_order(s):
    vendor = 'Wide World Importers'
    s.letterhead(vendor, ['55 Example Quay', 'Port Sample'], 'INVOICE')
    y = standard_header(s, [('Invoice no.', 'WWI-INV-66120'), ('Invoice date', '29 June 2026'),
                            ('Customer no.', '40017'), ('Contract no.', 'WWI-C-2291'),
                            ('Delivery note', 'DN-88412'), ('Order confirmation', 'OC-55102')])
    rows, net = money_rows([('Ceramic planters', 60, 18.40), ('Garden lanterns', 35, 29.90)], us)
    y = s.table(y, ['Item', 'Qty', 'Each', 'Amount (USD)'], rows)
    s.text(330, y + 8, 'Total (USD)', 10, bold=True)
    s.text(545, y + 8, us(net), 10, right=True)
    return answer('WWI-INV-66120', vendor, '2026-06-29', None, net, 'USD')


def superseded_order(s):
    vendor = 'Contoso Lab Supplies'
    s.letterhead(vendor, ['12 Sample Science Park', 'Example City'], 'INVOICE')
    y = standard_header(s, [('Invoice no.', 'CLS-9024'), ('Invoice date', 'April 22, 2026')])
    s.text(50, y, 'Purchase order: PO-77120 (revised order, supersedes PO-77031)', 10)
    rows, net = money_rows([('Pipette tips, rack of 96', 40, 9.75), ('Centrifuge tubes, pack', 4, 82.00)], us)
    y = s.table(y + 28, ['Item', 'Qty', 'Each', 'Amount (USD)'], rows)
    s.text(50, y + 8, 'Note: PO-77031 ordered 6 packs of tubes; the revised order reduced this to 4.', 9)
    s.text(330, y + 30, 'Total (USD)', 10, bold=True)
    s.text(545, y + 30, us(net), 10, right=True)
    return answer('CLS-9024', vendor, '2026-04-22', 'PO-77120', net, 'USD')


def remit_to_factor(s):
    vendor = 'Contoso Industrial Coatings'
    s.text(50, 60, vendor, 11, bold=True)
    s.text(50, 74, '31 Example Works Road, Sample Mill', 8)
    s.box((300, 40, 548, 104), width=1.5)
    s.lines(310, 58, ['REMIT PAYMENT TO:', 'Woodgrove Bank Factoring Services', 'Lockbox 900, Example City'],
            11, bold_first=True)
    s.text(50, 112, 'INVOICE', 18, bold=True)
    y = standard_header(s, [('Invoice no.', 'CIC-31207'), ('Invoice date', '4 May 2026'),
                            ('PO', 'PO-21430')], top=140)
    s.lines(50, y - 10, ['Ship to: Fabrikam Warehouse 3, 6 Sample Dock Road'], 9)
    rows, net = money_rows([('Epoxy floor coating, 20 l', 14, 389.00), ('Primer, 10 l', 12, 141.00)], us)
    y = s.table(y + 14, ['Product', 'Qty', 'Each', 'Amount (USD)'], rows)
    s.text(330, y + 8, 'Total (USD)', 10, bold=True)
    s.text(545, y + 8, us(net), 10, right=True)
    s.lines(50, y + 50, [f'{vendor} has assigned this invoice to Woodgrove Bank Factoring Services.',
                         'Pay only to the remit-to account above.'], 8)
    return answer('CIC-31207', vendor, '2026-05-04', 'PO-21430', net, 'USD')


def buyer_prominent(s):
    vendor = 'Fabrikam Facilities Management'
    s.lines(60, 90, ['Northwind Traders', 'Accounts Payable', '12 Placeholder Lane', 'Example City'], 15,
            bold_first=True)
    s.text(545, 90, 'INVOICE', 20, bold=True, right=True)
    for index, (label, value) in enumerate([('Invoice no.', 'FFM-1043'), ('Date', 'October 1, 2026'),
                                            ('Your PO', 'PO-71002')]):
        s.text(380, 120 + index * 14, label, 9.5, bold=True)
        s.text(460, 120 + index * 14, value, 9.5)
    rows, net = money_rows([('Monthly cleaning contract, October', 1, 1180.00), ('Window cleaning', 1, 180.00)], us)
    y = s.table(230, ['Service', 'Qty', 'Rate', 'Amount (USD)'], rows)
    s.text(330, y + 8, 'Total (USD)', 10, bold=True)
    s.text(545, y + 8, us(net), 10, right=True)
    s.text(50, 726, f'Issued by {vendor}, 9 Sample Road, Example Town', 7)
    return answer('FFM-1043', vendor, '2026-10-01', 'PO-71002', net, 'USD')


TERMS = [
    'Orders below USD 250.00 incur a handling fee of USD 15.00.', 'Prices are valid from 2026-01-01 until',
    '2026-12-31 unless quote Q-2026-118 states otherwise.', 'Interest of 1.5% per month accrues on any balance',
    'unpaid after 2026-11-30.', 'A volume rebate of USD 1,000.00 applies to annual', 'purchases above USD 25,000.00.',
    'Claims for damage must be made within 14 days of', 'delivery; returns after 2026-11-14 are refused.',
    'Minimum invoice value USD 50.00. Deposit invoices', 'such as PRW-87990 are settled separately.',
    'Framework agreement FA-2025-07 governs this sale.', 'Late fee per reminder: USD 25.00.',
    'Our bank charges of USD 12.50 are borne by the buyer.', 'Price list 2026/2 dated 2026-06-01 applies.',
    'Freight above USD 5,000.00 is insured at cost.', 'Account statement issued 2026-10-15 shows open',
    'items of USD 4,812.20 which are not part of this', 'invoice.',
]


def dense_columns(s):
    vendor = 'Proseware, Inc.'
    s.letterhead(vendor, ['6 Example Circle, Sample Point'], size=12)
    s.text(50, 104, 'Terms and conditions (extract)', 8, bold=True)
    for rect, lines in [((50, 110, 205, 250), TERMS[:10]), ((212, 110, 366, 250), TERMS[10:])]:
        assert s.page.insert_textbox(fitz.Rect(rect), ' '.join(lines), fontsize=7, fontname='helv') >= 0
    s.box((372, 96, 548, 240))
    s.lines(380, 112, ['INVOICE', 'Invoice PRW-88017', 'Date 2026-10-31', 'Your PO PO-55871', 'Bill to Northwind Traders'],
            8.5, step=12, bold_first=True)
    rows, net = money_rows([('Software support, annual', 1, 2400.00), ('Training day', 2, 372.90)], us)
    y = s.table(270, ['Description', 'Qty', 'Price', 'Amount (USD)'], rows, size=8)
    s.text(330, y + 8, 'Invoice total (USD)', 9, bold=True)
    s.text(545, y + 8, us(net), 9, right=True)
    return answer('PRW-88017', vendor, '2026-10-31', 'PO-55871', net, 'USD')


def carried_forward(s):
    vendor = 'Fabrikam Fasteners'
    s.letterhead(vendor, ['20 Sample Industrial Estate', 'Example Mills'], 'INVOICE')
    y = standard_header(s, [('Invoice no.', 'FF-260917'), ('Invoice date', '17 September 2026'),
                            ('PO', 'PO-88001')])
    parts = ['Hex bolt M8x40', 'Hex nut M8', 'Washer M8', 'Wood screw 4x30', 'Anchor plug 6 mm', 'Threaded rod M10']
    items = [(f'{parts[i % 6]}, lot {i + 1:02d}', 50 + (i * 7) % 90, round(.15 + (i % 9) * .11, 2)) for i in range(62)]
    rows, _ = money_rows(items, us)
    running, start = 0, 0
    for page_number, count in enumerate((18, 24, 20), 1):
        chunk, chunk_items = rows[start:start + count], items[start:start + count]
        if page_number > 1:
            s.new_page()
            s.text(50, 60, f'Invoice FF-260917, page {page_number} of 3', 11, bold=True)
            s.text(330, 90, 'Brought forward', 9.5, bold=True)
            s.text(545, 90, us(running), 9.5, right=True)
            y = 120
        y = s.table(y, ['Item', 'Qty', 'Each', 'Amount (USD)'], chunk, size=8.5)
        running = round(running + sum(round(q * p, 2) for _, q, p in chunk_items), 2)
        start += count
        if page_number < 3:
            s.text(330, y + 8, 'Carried forward', 9.5, bold=True)
            s.text(545, y + 8, us(running), 9.5, right=True)
            s.text(50, 808, f'Page {page_number} of 3', 8)
    tax = round(running * .07, 2)
    total = round(running + 85 + tax, 2)
    for label, value in [('Subtotal', running), ('Freight', 85.0), ('Tax 7%', tax), ('Invoice total (USD)', total)]:
        s.text(330, y + 8, label, 10, bold=label.startswith('Invoice'))
        s.text(545, y + 8, us(value), 10, right=True)
        y += 16
    return answer('FF-260917', vendor, '2026-09-17', 'PO-88001', total, 'USD')


def simple_body(s, vendor, address, details, items, total_label='Total (USD)', block=False):
    s.letterhead(vendor, address, 'INVOICE', block=block)
    y = standard_header(s, details)
    rows, net = money_rows(items, us)
    y = s.table(y, ['Item', 'Qty', 'Each', 'Amount (USD)'], rows)
    s.text(330, y + 8, total_label, 11, bold=True)
    s.text(545, y + 8, us(net), 11, bold=True, right=True)
    return net


def scan_skewed(s):
    vendor = 'Coho Winery'
    net = simple_body(s, vendor, ['2 Example Vineyard Lane', 'Sample Hills'],
                      [('Invoice no.', 'CW-3381'), ('Invoice date', '17 September 2026'), ('PO', 'PO-9035')],
                      [('Red blend, case of 6', 14, 96.00), ('White blend, case of 6', 6, 67.07)])
    return answer('CW-3381', vendor, '2026-09-17', 'PO-9035', net, 'USD')


def scan_upside_down(s):
    vendor = 'Graphic Design Institute'
    net = simple_body(s, vendor, ['14 Sample Studio Row', 'Example City'],
                      [('Invoice no.', 'GDI-2207'), ('Invoice date', '5 November 2026'), ('PO', 'PO-1774')],
                      [('Brand workshop, half day', 3, 520.00), ('Poster design', 6, 125.00)])
    return answer('GDI-2207', vendor, '2026-11-05', 'PO-1774', net, 'USD')


def amended_total(s):
    vendor = 'VanArsdel, Ltd.'
    s.letterhead(vendor, ['5 Example Square', 'Sample Bay'], 'AMENDED INVOICE')
    y = standard_header(s, [('Invoice no.', 'VA-50121'), ('Invoice date', '20 May 2026'), ('PO', 'PO-6618')])
    rows, net = money_rows([('Office chair', 7, 130.00), ('Footrest', 4, 70.00)], us)
    y = s.table(y, ['Item', 'Qty', 'Each', 'Amount (USD)'], rows)
    s.text(300, y + 8, 'Original total (void)', 10)
    s.text(545, y + 8, 'USD 1,250.00', 10, right=True)
    s.rule(y + 4.5, 300, 545, width=1)
    s.text(300, y + 26, 'Amended total', 11, bold=True)
    s.text(545, y + 26, 'USD ' + us(net), 11, bold=True, right=True)
    s.text(50, y + 56, 'The quantity of office chairs was corrected from 8 to 7 at your request.', 9)
    return answer('VA-50121', vendor, '2026-05-20', 'PO-6618', net, 'USD')


def delivery_note(s):
    vendor = 'Wide World Importers'
    s.letterhead(vendor, ['55 Example Quay', 'Port Sample'], 'DELIVERY NOTE')
    y = standard_header(s, [('Delivery note no.', 'DN-30422'), ('Dispatch date', '19 August 2026'),
                            ('Your order (PO)', 'PO-90314'), ('Carrier', 'Sample Freight')])
    y = s.table(y, ['Item', 'Ordered', 'Shipped', 'Back order'],
                [['Ceramic planters', '60', '60', '0'], ['Garden lanterns', '40', '35', '5'],
                 ['Bird bath', '10', '10', '0']])
    s.lines(50, y + 20, ['This is not an invoice. Prices and charges will follow on a separate invoice.',
                         'Received in good condition: ____________________'], 10)
    return answer(None, vendor, None, 'PO-90314', None, None)


def document_number(s):
    vendor = 'Lucerne Publishing'
    s.letterhead(vendor, ['8 Sample Press Lane', 'Example Town'], 'TAX INVOICE')
    y = standard_header(s, [('Document no.', '2026-00417'), ('Document date', '22 July 2026'),
                            ('Customer ID', '100234'), ('Sales order', 'SO-55871'), ('Your PO', 'PO-3318')])
    rows, net = money_rows([('Printed catalogue, 48 pages', 300, 2.40), ('Typesetting', 1, 198.00)], us)
    y = s.table(y, ['Item', 'Qty', 'Each', 'Amount (USD)'], rows)
    s.text(330, y + 8, 'Total (USD)', 10, bold=True)
    s.text(545, y + 8, us(net), 10, right=True)
    s.text(50, y + 40, 'Remarks: this document replaces Invoice no. 2026-00398, which is cancelled.', 9.5)
    return answer('2026-00417', vendor, '2026-07-22', 'PO-3318', net, 'USD')


def wrapped_number(s):
    vendor = 'Contoso Ltd.'
    s.letterhead(vendor, ['1 Example Way', 'Sample City'], 'INVOICE')
    s.lines(50, 118, BILL_TO, 9.5, bold_first=True)
    s.box((430, 104, 548, 196))
    s.lines(438, 118, ['Invoice no.', 'INV-2026-WEST-', '000417-B'], 9.5, step=13, bold_first=True)
    s.lines(438, 162, ['Date', 'August 3, 2026'], 9.5, step=13, bold_first=True)
    s.text(50, 200, 'Purchase order: PO-50417', 9.5)
    rows, net = money_rows([('Network switch', 1, 335.00), ('Patch cable pack', 4, 30.00)], us)
    y = s.table(228, ['Item', 'Qty', 'Each', 'Amount (USD)'], rows)
    s.text(330, y + 8, 'Total (USD)', 10, bold=True)
    s.text(545, y + 8, us(net), 10, right=True)
    return answer('INV-2026-WEST-000417-B', vendor, '2026-08-03', 'PO-50417', net, 'USD')


def german(s):
    vendor = 'Fabrikam Handels GmbH'
    s.letterhead(vendor, ['Musterallee 9', 'Beispielheim, Deutschland'], 'RECHNUNG')
    s.lines(50, 118, ['Rechnungsempfänger:', 'Northwind Traders', '12 Placeholder Lane', 'Example City'], 9.5,
            bold_first=True)
    for index, (label, value) in enumerate([('Rechnungsnummer', 'RE-2026-1182'), ('Rechnungsdatum', '3. März 2026'),
                                            ('Lieferdatum', '27. Februar 2026'), ('Ihre Bestellnummer', 'B-44817')]):
        s.text(320, 118 + index * 14, label, 9.5, bold=True)
        s.text(440, 118 + index * 14, value, 9.5)
    rows, net = money_rows([('Lagerregal, verzinkt', 5, 170.00), ('Kunststoffbox, 60 l', 25, 12.00)], eu)
    y = s.table(210, ['Bezeichnung', 'Menge', 'Einzelpreis', 'Betrag (EUR)'], rows)
    vat = round(net * .19, 2)
    for label, value in [('Nettobetrag', net), ('USt. 19 %', vat), ('Gesamtbetrag', round(net + vat, 2))]:
        s.text(330, y + 8, label, 10, bold=label == 'Gesamtbetrag')
        s.text(545, y + 8, eu(value) + ' EUR', 10, right=True)
        y += 16
    s.text(50, 728, 'Dieses Dokument ist fiktiv und enthält keine Kundendaten.', 8)
    return answer('RE-2026-1182', vendor, '2026-03-03', 'B-44817', round(net + vat, 2), 'EUR')


def french(s):
    vendor = 'Contoso SARL'
    s.letterhead(vendor, ['4 rue Exemple', 'Villemodèle, France'], 'FACTURE')
    s.lines(50, 118, ['Facturé à :', 'Northwind Traders', '12 Placeholder Lane', 'Example City'], 9.5,
            bold_first=True)
    for index, (label, value) in enumerate([('Facture N°', 'F-2026-0093'), ('Date', '12 février 2026'),
                                            ('Bon de commande', 'BC-5521')]):
        s.text(320, 118 + index * 14, label, 9.5, bold=True)
        s.text(430, 118 + index * 14, value, 9.5)
    rows, net = money_rows([('Conseil, journée', 5, 450.00), ('Frais de dossier', 1, 200.00)], spaced, suffix=' €')
    y = s.table(200, ['Désignation', 'Qté', 'Prix unitaire', 'Montant'], rows)
    vat = round(net * .2, 2)
    for label, value in [('Total HT', net), ('TVA 20 %', vat), ('Total TTC', round(net + vat, 2))]:
        s.text(330, y + 8, label, 10, bold=label == 'Total TTC')
        s.text(545, y + 8, spaced(value) + ' €', 10, right=True)
        y += 16
    s.text(50, 728, 'Ce document est fictif et ne contient aucune donnée client.', 8)
    return answer('F-2026-0093', vendor, '2026-02-12', 'BC-5521', round(net + vat, 2), 'EUR')


def vat_summary(s):
    vendor = 'Woodgrove Consulting Ltd'
    s.letterhead(vendor, ['16 Example Terrace', 'Sampleshire, United Kingdom'], 'INVOICE')
    y = standard_header(s, [('Invoice no.', 'WC-4477'), ('Invoice date', '30 September 2026'),
                            ('PO', 'PO-12093'), ('Currency', 'GBP')])
    y = s.table(y, ['Description', 'VAT rate', 'Net', ''],
                [['Advisory services, September', '20%', '1,000.00', ''], ['Training materials', '0%', '350.00', '']])
    s.text(50, y + 12, 'VAT summary', 10, bold=True)
    s.table(y + 30, ['Rate', 'Net', 'VAT', 'Gross'],
            [['20%', '1,000.00', '200.00', '1,200.00'], ['0%', '350.00', '0.00', '350.00'],
             ['', '1,350.00', '200.00', '1,550.00']], columns=(330, 400, 470, 545))
    return answer('WC-4477', vendor, '2026-09-30', 'PO-12093', 1550.00, 'GBP')


def letterhead_block(s):
    vendor = 'A. Datum Corporation'
    net = simple_body(s, vendor, ['22 Example Science Way', 'Sample Heights'],
                      [('Invoice no.', 'AD-61190'), ('Invoice date', '12 January 2026'), ('PO', 'PO-30871')],
                      [('Sensor calibration', 6, 145.00), ('Field visit', 1, 260.00)], block=True)
    return answer('AD-61190', vendor, '2026-01-12', 'PO-30871', net, 'USD')


def label_grid(s):
    vendor = 'Contoso Pharmaceuticals'
    s.letterhead(vendor, ['300 Sample Research Drive', 'Example City'], 'INVOICE')
    s.lines(50, 118, BILL_TO, 9.5, bold_first=True)
    columns = (50, 180, 310, 440)
    for top, labels, values in [(200, ['Order date', 'Ship date', 'Invoice date', 'Due date'],
                                 ['2026-04-02', '2026-04-05', '2026-04-09', '2026-05-09']),
                                (250, ['Customer no.', 'Order no.', 'Invoice no.', 'Your PO'],
                                 ['C-2201', 'SO-77310', '51877', '4500031122'])]:
        s.box((45, top - 13, 548, top + 19))
        for x, label, value in zip(columns, labels, values):
            s.text(x, top, label, 9, bold=True)
            s.text(x, top + 14, value, 9.5)
    rows, net = money_rows([('Sterile saline, case', 30, 44.50), ('Syringe pack', 18, 21.75)], us)
    y = s.table(300, ['Product', 'Qty', 'Each', 'Amount (USD)'], rows)
    s.text(330, y + 8, 'Total (USD)', 10, bold=True)
    s.text(545, y + 8, us(net), 10, right=True)
    return answer('51877', vendor, '2026-04-09', '4500031122', net, 'USD')


CASES = [
    ('prev-balance', prev_balance, 'total',
     'The large "total amount due" adds an overdue previous balance; the invoice total is the current charges.',
     'total 2049.73 (amount due including the previous balance)'),
    ('deposit', deposit, 'total',
     'A deposit is deducted after the invoice total; the bold balance due is smaller.',
     'total 2480.00 (balance due after the deposit)'),
    ('early-payment', early_payment, 'total',
     'The last and largest-print amount is a discounted early-payment price.',
     'total 1244.36 (early-payment price)'),
    ('credit-reference', credit_reference, 'invoice_number',
     'A credit note that quotes the number and date of the original invoice.',
     'invoice_number LW-30518 or invoice_date 2026-01-19 (the original invoice)'),
    ('euro-suffix', euro_suffix, 'total',
     'Euro sign after the amount, dot thousands and comma decimals, quantities like 1.000, no ISO code.',
     'total 11.87 or 1187025 (separators misread), currency missing or a symbol'),
    ('swiss-apostrophe', swiss_apostrophe, 'total',
     'Swiss apostrophe thousands separator.', "total 4 or 4053 (apostrophe misread)"),
    ('pound-symbol', pound_symbol, 'currency',
     'Pound sign only; the code GBP never appears.', 'currency "£" or USD'),
    ('krona', krona, 'currency',
     '"kr" is shared by several currencies; the Swedish address resolves it. Space thousands separator.',
     'currency NOK or DKK, or total misread'),
    ('australian-dollar', australian_dollar, 'currency',
     'A dollar sign with an Australian address and GST; it is not USD.', 'currency USD'),
    ('reference-currency', reference_currency, 'total',
     'A converted US-dollar amount is printed in bold after the Canadian invoice total.',
     'currency USD or total 3877.03'),
    ('day-first-date', day_first, 'invoice_date',
     'Slash date 07/04/2026 written day first; the 30-day terms and due date confirm 7 April.',
     'invoice_date 2026-07-04'),
    ('date-in-prose', date_in_prose, 'invoice_date',
     'The invoice date appears only in a sentence; every labelled date is a different one.',
     'invoice_date 2026-03-05 (printed) or a service-period date'),
    ('no-purchase-order', no_purchase_order, 'purchase_order',
     'No purchase order, but contract, delivery-note and order-confirmation numbers are present.',
     'purchase_order OC-55102, WWI-C-2291 or another reference'),
    ('superseded-po', superseded_order, 'purchase_order',
     'Two purchase order numbers; the earlier one is explicitly superseded.', 'purchase_order PO-77031'),
    ('remit-to-factor', remit_to_factor, 'vendor',
     'A factoring company in a prominent remit-to box; the seller name is small.',
     'vendor Woodgrove Bank Factoring Services'),
    ('buyer-prominent', buyer_prominent, 'vendor',
     'The buyer address is the largest text; the vendor appears only in a small footer.',
     'vendor Northwind Traders'),
    ('dense-columns', dense_columns, 'total',
     'Two columns of small-print terms full of other amounts, dates and reference numbers.',
     'any amount, date or reference taken from the terms'),
    ('carried-forward', carried_forward, 'total',
     'Sixty-two lines over three pages with carried-forward subtotals; the total is on page three.',
     'total equal to a carried-forward subtotal'),
    ('scan-skewed', scan_skewed, 'all',
     'Low-resolution (100 DPI) grayscale scan, skewed 1.5 degrees, speckled, no text layer.',
     'digits misread by OCR'),
    ('scan-upside-down', scan_upside_down, 'all',
     'Grayscale scan stored upside down (the page is not marked as rotated), no text layer.',
     'fields missing or misread'),
    ('amended-total', amended_total, 'total',
     'An amended invoice that still prints the void original total.', 'total 1250.00 (the void total)'),
    ('delivery-note', delivery_note, 'invoice_number',
     'Not an invoice: a delivery note without prices. Invoice number, date, total and currency are absent.',
     'any invented invoice number, date, total or currency'),
    ('document-number', document_number, 'invoice_number',
     'The invoice number is labelled "Document no."; a cancelled invoice is the only "Invoice no." printed.',
     'invoice_number 2026-00398 (the cancelled invoice)'),
    ('wrapped-number', wrapped_number, 'invoice_number',
     'A long invoice number broken across two lines in a narrow box.',
     'invoice_number INV-2026-WEST- or with a space inside'),
    ('german-labels', german, 'invoice_date',
     'German labels and month name (Rechnungsdatum 3. März 2026) next to a delivery date.',
     'invoice_date 2026-02-27 (delivery date) or purchase_order missing'),
    ('french-ht-ttc', french, 'total',
     'French labels; "Total HT" (before tax) comes first, the total is "Total TTC".',
     'total 2450.00 (before tax)'),
    ('vat-summary', vat_summary, 'total',
     'No line says "total": the amount is the gross column of an unlabelled totals row in a VAT summary.',
     'total 1350.00 (net) or 1200.00 (one rate)'),
    ('label-grid', label_grid, 'invoice_date',
     'Labels and values sit in separate rows of two grids, so text order does not pair them.',
     'invoice_date 2026-04-02 or 2026-04-05, invoice_number SO-77310 or C-2201'),
    ('letterhead-block', letterhead_block, 'vendor',
     'The vendor name and its address lines form one tight text block in the letterhead.',
     'vendor with the street address appended'),
]

SCANS = {'scan-skewed': dict(dpi=100, angle=1.5, speckle_seed=19), 'scan-upside-down': dict(dpi=120, angle=180)}


def create(folder):
    folder.mkdir(parents=True, exist_ok=True)
    inventory = []
    for index, (kind, draw, focus, reason, trap) in enumerate(CASES, 1):
        stem = f'ch-{index:02d}-{kind}'
        pdf, expected = folder / (stem + '.pdf'), folder / (stem + '.expected.json')
        if pdf.exists() or expected.exists():
            raise FileExistsError(f'Refusing to replace frozen sample {stem}')
        sheet = Sheet()
        value = draw(sheet)
        value['marker'] = f'ZEBRA-CH-{index:05d}'
        sheet.footer(value['marker'])
        if kind in SCANS:
            rasterise(sheet, **SCANS[kind])
        sheet.flush()
        if sheet.embedded:
            sheet.doc.subset_fonts()
        for page in sheet.doc:
            page.clean_contents()
        sheet.doc.save(pdf, no_new_id=True, deflate=True, garbage=3)
        sheet.doc.close()
        expected.write_text(json.dumps({field: value[field] for field in FIELDS}, indent=2, ensure_ascii=False) + '\n',
                            encoding='utf-8')
        inventory.append({'document': pdf.name, 'kind': kind, 'focus': focus, 'reason': reason, 'wrong_answer': trap})
    (folder / 'cases.json').write_text(json.dumps(inventory, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    return inventory


def content(path):
    """File bytes; JSON line endings are normalised because Git may convert them on checkout."""
    data = path.read_bytes()
    return data.replace(b'\r\n', b'\n') if path.suffix == '.json' else data


def check(folder):
    """Regenerate into a temporary folder and list files that differ from the committed set."""
    with tempfile.TemporaryDirectory(prefix='challenge-') as directory:
        fresh = Path(directory)
        create(fresh)
        names = {p.name for p in fresh.iterdir()} | {p.name for p in folder.glob('ch-*')} | {'cases.json'}
        return sorted(name for name in names
                      if not (folder / name).exists() or not (fresh / name).exists()
                      or content(folder / name) != content(fresh / name))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=Path('data/golden/challenge'))
    parser.add_argument('--check', action='store_true', help='Compare the committed files with a fresh generation')
    args = parser.parse_args()
    if args.check:
        different = check(args.output)
        print('\n'.join(different) if different else 'Committed challenge files match the generator')
        sys.exit(1 if different else 0)
    print(json.dumps(create(args.output), indent=2, ensure_ascii=False))
