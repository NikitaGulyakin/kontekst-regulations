import io
import sys
import types
import unittest
import zipfile
from unittest.mock import patch

from document_processing import extract_document, MAX_FILE_SIZE, MAX_DOCX_XML_SIZE


def make_docx(xml, duplicates=False):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('word/document.xml', xml)
        if duplicates:
            z.writestr('word/document.xml', xml)
    return buf.getvalue()


class DocumentProcessingTests(unittest.TestCase):
    def test_text_utf8_cp1251_utf16(self):
        value = 'Решение принимает директор.\nВерсия 1.'
        for enc in ('utf-8', 'cp1251', 'utf-16'):
            with self.subTest(encoding=enc):
                result = extract_document('REG.TXT', value.encode(enc))
                self.assertEqual(result['text'], value)
                self.assertEqual(result['sections'], [{'text': value, 'page': None}])

    def test_binary_and_empty_rejected(self):
        for data in (b'\x00binary', b'', b'  \n  '):
            with self.subTest(data=data):
                with self.assertRaises(ValueError):
                    extract_document('x.txt', data)

    def test_unsupported_format_and_size(self):
        with self.assertRaises(ValueError):
            extract_document('x.exe', b'ok')
        with self.assertRaises(ValueError):
            extract_document('x.txt', b'x' * (MAX_FILE_SIZE + 1))

    def test_docx_paragraphs_and_table(self):
        xml = b'''<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Title</w:t></w:r></w:p><w:tbl><w:tr><w:tc><w:p><w:r><w:t>Table cell</w:t></w:r></w:p></w:tc></w:tr></w:tbl></w:body></w:document>'''
        result = extract_document('x.docx', make_docx(xml))
        self.assertEqual(result['text'], 'Title\n\nTable cell')
        self.assertEqual(result['sections'][0]['page'], None)

    def test_docx_heading_list_and_table_order(self):
        xml = b'''<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>
        <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>Heading</w:t></w:r></w:p>
        <w:p><w:pPr><w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr></w:pPr><w:r><w:t>List item</w:t></w:r></w:p>
        <w:tbl><w:tr><w:tc><w:p><w:r><w:t>Approver</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>Director</w:t></w:r></w:p></w:tc></w:tr>
        <w:tr><w:tc><w:p><w:r><w:t>Owner</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>Lawyer</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
        <w:p><w:r><w:t>After table</w:t></w:r></w:p></w:body></w:document>'''
        actual = extract_document('x.docx', make_docx(xml))['text']
        self.assertEqual(actual, 'Heading\n\nList item\n\nApprover\tDirector\n\nOwner\tLawyer\n\nAfter table')

    def test_docx_textbox_nested_paragraph_preserves_order(self):
        xml = b'''<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>
        <w:p><w:r><w:t>Before</w:t></w:r><w:r><w:drawing><w:txbxContent><w:p><w:r><w:t>Inside</w:t></w:r></w:p></w:txbxContent></w:drawing></w:r>
        <w:r><w:t>After</w:t></w:r></w:p></w:body></w:document>'''
        actual = extract_document('x.docx', make_docx(xml))['text']
        self.assertEqual(actual, 'Before\n\nInside\n\nAfter')

    def test_docx_nested_table_does_not_lose_parent_cell(self):
        xml = b'''<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>
        <w:tbl><w:tr><w:tc><w:p><w:r><w:t>Outer</w:t></w:r></w:p>
        <w:tbl><w:tr><w:tc><w:p><w:r><w:t>Inner left</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>Inner right</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
        </w:tc><w:tc><w:p><w:r><w:t>Other cell</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
        </w:body></w:document>'''
        actual = extract_document('x.docx', make_docx(xml))['text']
        self.assertEqual(actual, 'Outer\nInner left\tInner right\tOther cell')

    def test_malformed_docx(self):
        with self.assertRaises(ValueError):
            extract_document('x.docx', b'not a zip')
        with self.assertRaises(ValueError):
            extract_document('x.docx', make_docx(b'<unclosed>'))
        with self.assertRaises(ValueError):
            extract_document('x.docx', make_docx(b'<root/>'))

    def test_deeply_nested_docx_paragraphs_processed_without_recursion(self):
        buf = io.BytesIO()
        nested = '<w:p>' * 4000 + '<w:r><w:t>Текст</w:t></w:r>' + '</w:p>' * 4000
        xml = '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>' + nested + '</w:body></w:document>'
        with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('word/document.xml', xml)
        self.assertEqual(extract_document('nested.docx', buf.getvalue())['text'], 'Текст')

    def test_docx_extreme_nested_tables_rejected(self):
        nested = '<w:tbl><w:tr><w:tc>' * 40 + '<w:p><w:r><w:t>Data</w:t></w:r></w:p>' + '</w:tc></w:tr></w:tbl>' * 40
        xml = '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>' + nested + '</w:body></w:document>'
        with self.assertRaisesRegex(ValueError, 'вложенность таблиц'):
            extract_document('nested.docx', make_docx(xml))

    def test_docx_too_large_when_decompressed(self):
        with self.assertRaisesRegex(ValueError, 'слишком велико'):
            extract_document('x.docx', make_docx(b'x' * (MAX_DOCX_XML_SIZE + 1)))

    def test_docx_rejects_dtd_utf8_and_utf16(self):
        xml = '<!DOCTYPE x [<!ENTITY y "hi">]><x>&y;</x>'
        for enc in ('utf-8', 'utf-16'):
            with self.subTest(encoding=enc):
                with self.assertRaisesRegex(ValueError, 'XML'):
                    extract_document('x.docx', make_docx(xml.encode(enc)))

    def test_pdf_requires_optional_dependency(self):
        with patch.dict(sys.modules, {'pypdf': None}):
            with self.assertRaisesRegex(ValueError, 'pypdf'):
                extract_document('x.pdf', b'%PDF-1.7\n')

    def test_pdf_pages_preserve_page_numbers(self):
        class Page:
            def __init__(self, text): self.text = text
            def extract_text(self): return self.text
        class Reader:
            def __init__(self, stream, strict):
                self.pages = [Page('First page'), Page(''), Page('Third page')]
                self.is_encrypted = False
        fake = types.ModuleType('pypdf')
        fake.PdfReader = Reader
        with patch.dict(sys.modules, {'pypdf': fake}):
            result = extract_document('x.pdf', b'%PDF-1.7\n')
        self.assertEqual(result['text'], 'First page\n\nThird page')
        self.assertEqual(result['sections'], [{'text': 'First page', 'page': 1}, {'text': 'Third page', 'page': 3}])

    def test_pdf_scans_encrypted_and_malformed(self):
        class Page:
            def extract_text(self): return ''
        class Reader:
            def __init__(self, stream, strict):
                self.pages = [Page()]
                self.is_encrypted = False
        fake = types.ModuleType('pypdf'); fake.PdfReader = Reader
        with patch.dict(sys.modules, {'pypdf': fake}):
            with self.assertRaisesRegex(ValueError, 'OCR'):
                extract_document('x.pdf', b'%PDF-1.7\n')
            with self.assertRaisesRegex(ValueError, 'не похож'):
                extract_document('x.pdf', b'wrong')
            class EncryptedReader(Reader):
                def __init__(self, stream, strict):
                    super().__init__(stream, strict)
                    self.is_encrypted = True
            fake.PdfReader = EncryptedReader
            with self.assertRaisesRegex(ValueError, 'паролем'):
                extract_document('x.pdf', b'%PDF-1.7\n')

if __name__ == '__main__':
    unittest.main()
