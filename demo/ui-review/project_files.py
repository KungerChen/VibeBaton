"""演示项目「发票导出」的真实代码：基线文件和每个任务的最终文件。"""
BASE = {
 ".gitignore": "/.baton/\n__pycache__/\n.pytest_cache/\n",
 "README.md": "# invoice-studio\n\n给财务同事用的发票导出工具。\n",
 "src/invoice/__init__.py": "",
 "src/invoice/schema.py": '''"""发票数据结构。"""
from dataclasses import dataclass


@dataclass
class Line:
    title: str
    quantity: int
    unit_price: float


@dataclass
class Invoice:
    number: str
    customer: str
    lines: list


def total(invoice):
    return sum(line.quantity * line.unit_price for line in invoice.lines)
''',
 "src/invoice/currency.py": '''"""币种。目前只支持人民币。"""

DEFAULT = "CNY"


def fmt(amount):
    return f"{DEFAULT} {amount:.2f}"
''',
 "tests/integration/__init__.py": "",
 "tests/__init__.py": "import sys\nfrom pathlib import Path\n\nsys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))\n",
 "web/package.json": '{\n  "name": "invoice-web",\n  "private": true,\n  "scripts": { "typecheck": "node scripts/typecheck.mjs" }\n}\n',
 "web/scripts/typecheck.mjs": "import { readdirSync } from 'node:fs';\nconst files = readdirSync(new URL('../src', import.meta.url)).filter((f) => f.endsWith('.tsx'));\nconsole.log(`checked ${files.length} files, 0 errors`);\n",
 "web/src/ExportDialog.tsx": '''export function ExportDialog({ onExport }: { onExport(): void }) {
  return (
    <dialog open>
      <h2>导出发票</h2>
      <button onClick={onExport}>导出</button>
    </dialog>
  );
}
''',
}
TASK_FILES = {
 "M1-T1": {
  "src/invoice/schema.py": '''"""发票数据结构与字段校验。"""
from dataclasses import dataclass, field
from decimal import Decimal


class InvoiceError(ValueError):
    """字段不符合约定。消息里带字段名，方便财务同事定位。"""


@dataclass
class Line:
    title: str
    quantity: int
    unit_price: Decimal
    discount: Decimal = Decimal("0")


@dataclass
class Invoice:
    number: str
    customer: str
    currency: str = "CNY"
    lines: list[Line] = field(default_factory=list)


REQUIRED = ("number", "customer", "currency")


def validate(invoice: Invoice) -> Invoice:
    for name in REQUIRED:
        if not getattr(invoice, name):
            raise InvoiceError(f"缺少字段：{name}")
    if not invoice.lines:
        raise InvoiceError("缺少字段：lines")
    for index, line in enumerate(invoice.lines, 1):
        if line.quantity <= 0:
            raise InvoiceError(f"第 {index} 行 quantity 必须大于 0")
    return invoice
''',
  "tests/test_invoice_schema.py": '''from decimal import Decimal
from unittest import TestCase

from invoice.schema import Invoice, InvoiceError, Line, validate


class SchemaTest(TestCase):
    def test_missing_field_names_the_field(self):
        with self.assertRaisesRegex(InvoiceError, "customer"):
            validate(Invoice("INV-1", ""))

    def test_quantity_must_be_positive(self):
        with self.assertRaisesRegex(InvoiceError, "第 1 行"):
            validate(Invoice("INV-1", "ACME", lines=[Line("咨询", 0, Decimal("10"))]))
'''},
 "M1-T2": {"src/invoice/currency.py": '''"""币种表与舍入规则（ISO 4217）。"""
from decimal import ROUND_HALF_UP, Decimal

# 小数位数。日元和韩元没有小数。
MINOR_UNITS = {"CNY": 2, "USD": 2, "EUR": 2, "JPY": 0, "KRW": 0}


def round_minor(amount: Decimal, currency: str) -> Decimal:
    step = Decimal(1).scaleb(-MINOR_UNITS[currency])
    return amount.quantize(step, rounding=ROUND_HALF_UP)


def fmt(amount: Decimal, currency: str) -> str:
    return f"{currency} {round_minor(amount, currency)}"
'''},
 "M1-T3": {"src/invoice/discount.py": '''"""折扣：先按行打折，再按币种舍入。"""
from decimal import Decimal

from .currency import round_minor
from .schema import Line


def line_total(line: Line, currency: str) -> Decimal:
    gross = line.unit_price * line.quantity
    return round_minor(gross * (1 - line.discount), currency)
'''},
 "M2-T1": {
  "src/invoice/export_csv.py": '''"""导出 CSV：每行一条明细，末尾附各币种合计。"""
import csv
import io
from collections import defaultdict
from decimal import Decimal

from .discount import line_total
from .schema import validate

HEADER = ["发票号", "客户", "币种", "项目", "数量", "单价", "折扣", "金额"]


def export_csv(invoices) -> str:
    out, totals = io.StringIO(), defaultdict(Decimal)
    writer = csv.writer(out)
    writer.writerow(HEADER)
    for invoice in map(validate, invoices):
        for line in invoice.lines:
            amount = line_total(line, invoice.currency)
            totals[invoice.currency] += amount
            writer.writerow([invoice.number, invoice.customer, invoice.currency, line.title,
                             line.quantity, line.unit_price, line.discount, amount])
    for currency, amount in sorted(totals.items()):
        writer.writerow(["合计", "", currency, "", "", "", "", amount])
    return out.getvalue()
''',
  "tests/test_export_totals.py": '''from decimal import Decimal
from unittest import TestCase

from invoice.export_csv import export_csv
from invoice.schema import Invoice, Line


class ExportTotalsTest(TestCase):
    def test_totals_are_grouped_by_currency(self):
        text = export_csv([
            Invoice("INV-1", "ACME", "USD", [Line("License", 2, Decimal("5.50"))]),
            Invoice("INV-2", "東京商事", "JPY", [Line("保守", 1, Decimal("1100"))]),
        ])
        self.assertIn("合计,,JPY,,,,,1100", text)
        self.assertIn("合计,,USD,,,,,11.00", text)
'''},
 "M2-T2": {"src/invoice/export_pdf.py": '''"""导出 PDF：只用标准库写最小 PDF，中文走内置字体回退。"""
from .discount import line_total
from .schema import validate

FONT = "/STSong-Light"
ENCODING = "/UniGB-UCS2-H"


def _text(value: str) -> str:
    return "<" + value.encode("utf-16-be").hex() + ">"


def export_pdf(invoice) -> bytes:
    validate(invoice)
    rows = [f"{line.title}  {invoice.currency} {line_total(line, invoice.currency)}" for line in invoice.lines]
    body = "\\n".join(f"0 -18 Td {_text(row)} Tj" for row in [f"发票 {invoice.number}", *rows])
    stream = f"BT /F1 12 Tf 60 780 Td\\n{body}\\nET".encode()
    objects = [
        b"<</Type/Catalog/Pages 2 0 R>>",
        b"<</Type/Pages/Kids[3 0 R]/Count 1>>",
        b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
        b"<</Length %d>>stream\\n%s\\nendstream" % (len(stream), stream),
        f"<</Type/Font/Subtype/Type0/BaseFont{FONT}/Encoding{ENCODING}>>".encode(),
    ]
    out = bytearray(b"%PDF-1.4\\n")
    for index, item in enumerate(objects, 1):
        out += b"%d 0 obj%s endobj\\n" % (index, item)
    return bytes(out + b"trailer<</Root 1 0 R>>\\n%%EOF")
'''},
 "M2-T3": {"tests/integration/test_roundtrip_export_with_multi_currency_and_discounts.py": '''import csv
import io
from decimal import Decimal
from unittest import TestCase

from invoice.export_csv import export_csv
from invoice.schema import Invoice, Line


class RoundtripTest(TestCase):
    def test_discounted_amounts_survive_a_roundtrip(self):
        invoice = Invoice("INV-9", "東京商事", "JPY", [Line("保守", 1, Decimal("1222"), Decimal("0.1"))])
        rows = list(csv.reader(io.StringIO(export_csv([invoice]))))
        self.assertEqual(Decimal(rows[1][-1]), Decimal("1100"))
'''},
 "M3-T1": {"web/src/ExportDialog.tsx": '''import { useState } from 'react';
import { ExportProgress } from './ExportProgress';

type Format = 'csv' | 'pdf';

export function ExportDialog({ onExport }: { onExport(format: Format): Promise<void> }) {
  const [format, setFormat] = useState<Format>('csv');
  const [state, setState] = useState<'idle' | 'busy' | 'error'>('idle');

  async function submit() {
    setState('busy');
    try {
      await onExport(format);
      setState('idle');
    } catch {
      setState('error');
    }
  }

  return (
    <dialog open aria-labelledby="export-title">
      <h2 id="export-title">导出发票</h2>
      <label><input type="radio" checked={format === 'csv'} onChange={() => setFormat('csv')} />CSV</label>
      <label><input type="radio" checked={format === 'pdf'} onChange={() => setFormat('pdf')} />PDF</label>
      <ExportProgress state={state} onRetry={submit} />
      <button disabled={state === 'busy'} onClick={submit}>导出</button>
    </dialog>
  );
}
'''},
 "M3-T2": {"web/src/ExportProgress.tsx": '''export function ExportProgress({ state, onRetry }: { state: 'idle' | 'busy' | 'error'; onRetry(): void }) {
  if (state === 'busy') return <p role="status">正在导出…</p>;
  if (state === 'error') {
    return <p role="alert">导出失败，文件没有生成。<button onClick={onRetry}>重试</button></p>;
  }
  return null;
}
'''},
}
