"""Bounded, offline text extraction; no external resources or executable content."""
import io
import posixpath
import xml.etree.ElementTree as ET
import zipfile
from html.parser import HTMLParser
from urllib.parse import unquote, urlsplit

MAX_TEXT = 262144
SUPPORTED_SUFFIXES = frozenset(('.txt','.md','.html','.htm','.docx','.epub'))
_HIDDEN_TAGS = frozenset(('script','style','template','head'))

class _HTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = []
    def handle_starttag(self, tag, attrs):
        if tag in _HIDDEN_TAGS: self.hidden.append(tag)
        elif not self.hidden and tag in ('p','div','br','li','h1','h2','h3','tr'): self.parts.append('\n')
    def handle_endtag(self, tag):
        if tag in _HIDDEN_TAGS:
            # An unrelated closing tag must not prematurely expose a hidden block.
            if self.hidden and self.hidden[-1] == tag: self.hidden.pop()
        elif not self.hidden and tag in ('p','div','li','tr'): self.parts.append('\n')
    def handle_data(self, data):
        if not self.hidden: self.parts.append(data)

def _xml(raw):
    xml = raw.decode('utf-8')
    if '<!DOCTYPE' in xml.upper() or '<!ENTITY' in xml.upper():
        raise ValueError('XML declarations forbidden')
    return ET.fromstring(xml)


def _epub_path(base, href):
    # Only archive-relative document names; no external or parent traversal.
    uri = urlsplit(href)
    if uri.scheme or uri.netloc or uri.query or uri.fragment:
        raise ValueError('external or ambiguous EPUB reference')
    name = unquote(uri.path, errors='strict')
    if (not name or name.startswith('/') or '\\' in name or
            any(part in ('', '.', '..') for part in name.split('/')) or
            any(ord(ch) < 32 for ch in name)):
        raise ValueError('invalid EPUB member path')
    return posixpath.join(base, name)


def _epub(data):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        names = {entry.filename for entry in entries}
        if (len(entries) > 256 or len(names) != len(entries) or
                sum(entry.file_size for entry in entries) > 4 * MAX_TEXT):
            raise ValueError('EPUB expansion or duplicate member limit')
        def read(name):
            if name not in names or archive.getinfo(name).file_size > MAX_TEXT:
                raise ValueError('missing or oversized EPUB member')
            return archive.read(name)
        container = _xml(read('META-INF/container.xml'))
        ns = '{urn:oasis:names:tc:opendocument:xmlns:container}'
        roots = container.findall(f'{ns}rootfiles/{ns}rootfile')
        if len(roots) != 1:
            raise ValueError('single EPUB rootfile required')
        package_path = _epub_path('', roots[0].get('full-path', ''))
        package = _xml(read(package_path))
        ns = '{http://www.idpf.org/2007/opf}'
        manifest = {}
        for item in package.findall(f'{ns}manifest/{ns}item'):
            key = item.get('id')
            if not key or key in manifest:
                raise ValueError('invalid EPUB manifest identifier')
            manifest[key] = item
        spine = package.findall(f'{ns}spine/{ns}itemref')
        if not spine or len(spine) > 256:
            raise ValueError('invalid EPUB reading order')
        parts, size, seen = [], 0, set()
        for itemref in spine:
            item = manifest.get(itemref.get('idref'))
            if item is None or item.get('media-type') not in ('application/xhtml+xml', 'text/html'):
                raise ValueError('unsupported EPUB spine item')
            name = _epub_path(posixpath.dirname(package_path), item.get('href', ''))
            if name in seen:
                raise ValueError('repeated EPUB spine document')
            seen.add(name)
            parser = _HTML()
            parser.feed(read(name).decode('utf-8'))
            parser.close()
            text = ''.join(parser.parts)
            size += len(text.encode('utf-8')) + (1 if parts else 0)
            if size > MAX_TEXT:
                raise ValueError('extracted text too large')
            parts.append(text)
        return '\n'.join(parts)


def extract(data, suffix):
    # Bound input at the extraction boundary, even for non-file callers.
    if not isinstance(data, (bytes, bytearray)) or len(data) > MAX_TEXT:
        raise ValueError('reference input too large or not bytes')
    if suffix in ('.txt','.md'): text = data.decode('utf-8')
    elif suffix in ('.html','.htm'):
        parser = _HTML(); parser.feed(data.decode('utf-8')); parser.close()
        text = ''.join(parser.parts)
    elif suffix == '.docx':
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            if (len(entries)>256 or len({e.filename for e in entries}) != len(entries)
                    or sum(e.file_size for e in entries)>4*MAX_TEXT):
                raise ValueError('document expansion limit')
            matches = [e for e in entries if e.filename=='word/document.xml']
            if len(matches)!=1 or matches[0].file_size>MAX_TEXT:
                raise ValueError('invalid document body')
            raw = archive.read(matches[0])
        ns = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
        tree = _xml(raw)
        text = '\n'.join(''.join(t.text or '' for t in p.iter(ns+'t')) for p in tree.iter(ns+'p'))
    elif suffix == '.epub':
        text = _epub(data)
    else: raise ValueError('unsupported reference format')
    if len(text.encode('utf-8'))>MAX_TEXT: raise ValueError('extracted text too large')
    return text
