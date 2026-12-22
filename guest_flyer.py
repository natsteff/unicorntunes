"""Guest QR artwork and print flyer shared by the Host Desk and guest page."""
from io import BytesIO

from PIL import Image, ImageDraw, ImageOps
from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.lib.colors import HexColor
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas


def guest_qr(url, web_root=None):
    qr = QrCodeWidget(url, barLevel='H').qr
    qr.make()
    modules = qr.getModuleCount()
    scale, quiet = 16, 4
    size = (modules + 2 * quiet) * scale
    artwork = Image.new('RGB', (size, size), 'white')
    draw = ImageDraw.Draw(artwork)
    for row, values in enumerate(qr.modules):
        for column, dark in enumerate(values):
            if dark:
                x, y = (column + quiet) * scale, (row + quiet) * scale
                draw.rectangle((x, y, x + scale - 1, y + scale - 1), fill='black')

    # Small symbols have no alignment pattern in the center. Keep all
    # functional patterns intact for larger symbols, including long URLs.
    if web_root is not None and modules <= 41:
        diameter = 5 * scale
        left = (size - diameter) // 2
        draw.ellipse((left, left, left + diameter - 1, left + diameter - 1), fill='white')
        inset = scale // 2
        badge_size = diameter - 2 * inset
        with Image.open(web_root / 'qr-unicorn.png') as icon:
            badge = ImageOps.grayscale(icon).resize((badge_size, badge_size), Image.Resampling.LANCZOS)
        mask = Image.new('L', badge.size)
        ImageDraw.Draw(mask).ellipse((0, 0, badge_size - 1, badge_size - 1), fill=255)
        artwork.paste(badge, (left + inset, left + inset), mask)
    return artwork


def wifi_qr(network):
    def escape(value):
        return ''.join(chr(92) + char if char in (';', ',', ':', '"', chr(92)) else char for char in value)

    ssid, security = escape(network['ssid']), network['security']
    password = escape(network.get('password', ''))
    return guest_qr(f'WIFI:T:{security};S:{ssid};P:{password};;')


def guest_flyer(url, web_root, monochrome=False):
    output = BytesIO()
    pdf = canvas.Canvas(output, pagesize=(360, 612))
    pdf.setTitle('UnicornTunes Guest QR Code Flyer')
    pdf.setFillColor(HexColor('#111111'))
    with Image.open(web_root / 'foxtunes-logo.png') as source:
        logo = source.convert('RGBA')
    if monochrome:
        gray = ImageOps.grayscale(logo)
        logo = Image.merge('RGBA', (gray, gray, gray, logo.getchannel('A')))
    pdf.drawImage(ImageReader(logo), 40, 433, 280, 140, mask='auto')
    pdf.setFont('Helvetica-Bold', 22)
    pdf.drawCentredString(180, 395, 'Request a song')
    pdf.drawImage(ImageReader(guest_qr(url, web_root)), 60, 138, 240, 240)
    font = 'Helvetica-Bold'
    text = pdf.beginText(0, 118)
    text.setFont(font, 11)
    text.setLeading(13)
    # Wrap unusually long origins without truncating the guest address.
    line = ''
    for character in url:
        if stringWidth(line + character, font, 11) > 300:
            text.setXPos(180 - stringWidth(line, font, 11) / 2)
            text.textLine(line)
            text.setTextOrigin(0, text.getY())
            line = ''
        line += character
    text.setXPos(180 - stringWidth(line, font, 11) / 2)
    text.textLine(line)
    pdf.drawText(text)
    pdf.linkURL(url, (28, text.getY(), 332, 130), relative=0)
    pdf.setFont('Helvetica', 10)
    pdf.drawCentredString(180, text.getY() - 13, 'Connect to the venue Wi-Fi and scan the code.')
    pdf.drawCentredString(180, text.getY() - 30, 'Search or browse, then tap Request to add a song.')
    pdf.showPage()
    pdf.save()
    return output.getvalue()
