import io
import unittest
import zipfile
from cm_library_formats import extract, MAX_TEXT

class LibraryFormatTests(unittest.TestCase):
    def test_text(self):
        self.assertEqual(extract(b'hello', '.txt'), 'hello')
    def test_html_hidden(self):
        self.assertEqual(extract(b'<p>visible</p><script>hidden</script>', '.html').strip(), 'visible')
    def test_input_limit(self):
        with self.assertRaises(ValueError):
            extract(b'x' * (MAX_TEXT + 1), '.txt')
    def test_unsupported(self):
        with self.assertRaises(ValueError):
            extract(b'x', '.exe')
    def test_docx(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w') as archive:
            archive.writestr('word/document.xml', '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:p><w:r><w:t>hello</w:t></w:r></w:p></w:document>')
        self.assertEqual(extract(stream.getvalue(), '.docx'), 'hello')
