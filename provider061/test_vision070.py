import asyncio
import base64
import io
import socket
import unittest
from unittest.mock import patch

from PIL import Image

import vision070 as vision


def encoded(fmt='PNG', size=(32, 16), color=(250, 20, 2), **kwargs):
    out = io.BytesIO()
    Image.new('RGB', size, color).save(out, fmt, **kwargs)
    return out.getvalue()


def uri(data, mime='image/png'):
    return f'data:{mime};base64,' + base64.b64encode(data).decode('ascii')


class FormatTests(unittest.TestCase):
    def test_formats(self):
        for fmt in ('PNG', 'JPEG', 'WEBP'):
            with self.subTest(fmt=fmt):
                mime = 'image/' + fmt.lower()
                p = asyncio.run(asyncio.to_thread(vision.prepare_image, uri(encoded(fmt), mime)))
                self.assertEqual(set(p), {'name', 'mimeType', 'buffer'})
                self.assertEqual(p['mimeType'], mime)
                with Image.open(io.BytesIO(p['buffer'])) as image:
                    self.assertEqual(image.format, fmt)
                    self.assertEqual(image.size, (32, 16))
                    self.assertGreater(image.getchannel('R').getextrema()[0], 235)

    def test_invalid(self):
        for fmt in ('PNG', 'JPEG', 'WEBP'):
            raw = encoded(fmt)
            for data in (raw[:-1], raw[:len(raw)//2], b'not-image', raw + b'private'):
                with self.subTest(fmt=fmt, length=len(data)), self.assertRaises(vision.VisionError):
                    vision.prepare_image(uri(data, 'image/' + fmt.lower()))
        for url in (uri(encoded('JPEG')), uri(encoded(), 'image/svg+xml'),
                    'data:image/png;base64,%%%', 'data:image/png,SGVsbG8=', '', None,
                    {'url': uri(encoded())}, 'file:///tmp/other', 'http://example.org/a'):
            with self.assertRaises(vision.VisionError):
                vision.prepare_image(url)

    def test_one_file_only_and_strict_crc(self):
        for fmt in ('PNG', 'JPEG', 'WEBP'):
            data = encoded(fmt)
            with self.subTest(fmt=fmt), self.assertRaises(vision.VisionError):
                vision.prepare_image(uri(data + data, 'image/' + fmt.lower()))
        bad = bytearray(encoded())
        bad[-13] ^= 1
        with self.assertRaises(vision.VisionError):
            vision.prepare_image(uri(bad))
        progressive = encoded('JPEG', progressive=True)
        self.assertEqual(vision.prepare_image(uri(progressive, 'image/jpeg'))['mimeType'], 'image/jpeg')

    def test_animated_and_malformed_webp(self):
        for fmt in ('PNG', 'WEBP'):
            data = encoded(fmt, save_all=True, duration=100, append_images=[Image.new('RGB', (32, 16))])
            with self.subTest(fmt=fmt), self.assertRaises(vision.VisionError):
                vision.prepare_image(uri(data, 'image/' + fmt.lower()))
        data = bytearray(encoded('WEBP'))
        data[26:30] = b'\xff\x3f\xff\x3f'
        with patch.object(Image, 'open', side_effect=AssertionError('late size check')):
            with self.assertRaisesRegex(vision.VisionError, 'resolution'):
                vision.prepare_image(uri(data, 'image/webp'))


class HttpsTests(unittest.TestCase):
    def test_no_local_schemes_or_credentials(self):
        with patch('socket.getaddrinfo', side_effect=AssertionError('DNS not permitted')):
            for host in ('localhost', 'srv.local', 'private.internal', '127.0.0.1',
                         '[::1]', '[::ffff:7f00:1]', '[64:ff9b::a00:1]', '169.254.169.254',
                         '10.23.1.1', '172.20.1.7', '192.168.1.5', '100.64.0.1', '224.0.0.1',
                         'user:password@example.org', 'example.org:8080', 'example.org\\@x',
                         '%31%32%37.0.0.1', 'example.org\n', 'x.invalid#private'):
                with self.subTest(host=host), self.assertRaises(vision.VisionError) as err:
                    vision.prepare_image('https://' + host + '/private')
                self.assertNotIn('private', str(err.exception))

    def test_dns_all_answers_checked(self):
        for host in ('example.org', '0x7f.0.0.1', '127.1', '2130706433'):
            with patch('socket.getaddrinfo', return_value=answers('8.8.8.8', '127.0.0.1')), \
                    patch('socket.socket.connect', side_effect=AssertionError('blocked before connect')):
                with self.assertRaisesRegex(vision.VisionError, 'public'):
                    vision.prepare_image(f'https://{host}/private')

    def test_pinned_tls_request_no_redirects_or_leaks(self):
        from unittest.mock import MagicMock
        for status, mime, body in [(200, 'image/png', encoded()), (302, 'image/png', encoded()),
                                   (200, 'image/jpeg', encoded()), (200, 'text/html', encoded()),
                                   (200, 'image/png', b'X' * 513)]:
            tls = MagicMock()
            response = (f'HTTP/1.1 {status} Test\r\nContent-Type: {mime}\r\n'
                        'Location: https://localhost/secret\r\n\r\n').encode() + body
            tls.wrap_socket.return_value.makefile.return_value = io.BytesIO(response)
            with self.subTest(status=status, mime=mime, n=len(body)), \
                    patch('socket.getaddrinfo', return_value=answers('8.8.8.8')) as dns, \
                    patch('socket.socket') as sock, patch('ssl.create_default_context', return_value=tls), \
                    patch.object(vision, 'MAX_BYTES', 512):
                url = 'https://example.org/p?secret=1'
                if status == 200 and mime == 'image/png' and len(body) <= 512:
                    self.assertEqual(vision.prepare_image(url)['mimeType'], mime)
                else:
                    with self.assertRaises(vision.VisionError) as err:
                        vision.prepare_image(url)
                    self.assertNotIn('secret', str(err.exception))
                dns.assert_called_once()
                sock.return_value.__enter__.return_value.connect.assert_called_once_with(('8.8.8.8', 443))
                self.assertEqual(tls.wrap_socket.call_args.kwargs['server_hostname'], 'example.org')
                self.assertIn(b'Host: example.org\r\n', tls.wrap_socket.return_value.sendall.call_args.args[0])

    def test_connection_close_with_content_length(self):
        # Local socketpair only. Exercise http.client's real close and file-wrapper lifetimes.
        client, server = socket.socketpair()
        body = encoded()
        with server, client, patch('socket.socket') as raw, patch('ssl.create_default_context') as ctx:
            ctx.return_value.wrap_socket.return_value = client
            server.sendall((f'HTTP/1.1 200 OK\r\nContent-Type: image/png\r\nContent-Length: {len(body)}\r\n'
                            'Connection: close\r\n\r\n').encode() + body)
            server.shutdown(socket.SHUT_WR)
            self.assertEqual(vision.prepare_image('https://8.8.8.8/x')['mimeType'], 'image/png')
            raw.return_value.__enter__.return_value.connect.assert_called_once()
            self.assertIn(b'GET /x HTTP/1.1', server.recv(2048))

    def test_numeric_ipv6_sni_and_host(self):
        ip = '2606:4700:4700::1111'
        with patch('socket.socket') as raw, patch('ssl.create_default_context') as ctx:
            tls = ctx.return_value.wrap_socket.return_value
            tls.makefile.return_value = io.BytesIO(b'HTTP/1.1 200 OK\r\nContent-Type: image/png\r\n\r\n' + encoded())
            vision.prepare_image('https://[' + ip + ']/image')
            raw.return_value.__enter__.return_value.connect.assert_called_once_with((ip, 443))
            self.assertEqual(ctx.return_value.wrap_socket.call_args.kwargs['server_hostname'], ip)
            self.assertIn(f'Host: [{ip}]\r\n'.encode(), tls.sendall.call_args.args[0])


def answers(*ips):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, '', (ip, 443)) for ip in ips]


class BatchTests(unittest.TestCase):
    def test_multiple_and_duplicated(self):
        urls = [uri(encoded()), uri(encoded('JPEG'), 'image/jpeg'), uri(encoded())]
        batch = vision.prepare_images(urls)
        self.assertEqual([p['mimeType'] for p in batch], ['image/png', 'image/jpeg', 'image/png'])
        self.assertEqual(len(set(p['name'] for p in batch)), 3)
        self.assertEqual(batch[0]['buffer'], batch[2]['buffer'])
        self.assertNotIn('private', str(batch))

    def test_bounds_before_io(self):
        with patch.object(vision, '_read') as read:
            for urls in ([], [''] * (vision.MAX_IMAGES + 1), 'invalid'):
                with self.assertRaises(vision.VisionError):
                    vision.prepare_images(urls)
            read.assert_not_called()
        data = encoded()
        with patch.object(vision, 'MAX_BYTES', len(data) - 1):
            with self.assertRaisesRegex(vision.VisionError, 'byte limit'):
                vision.prepare_image(uri(data))
        for size in ((vision.MAX_SIDE + 1, 1), (4001, 4000)):
            with self.assertRaisesRegex(vision.VisionError, 'resolution'):
                vision._dimensions(*size)

    def test_source_and_processed_aggregate(self):
        from PIL.PngImagePlugin import PngInfo
        meta = PngInfo()
        meta.add_text('Comment', 'private' * 250)
        raw = encoded(pnginfo=meta)
        payloads = [vision.prepare_image(uri(raw)) for _ in range(2)]
        with patch.object(vision, 'MAX_TOTAL_BYTES', len(raw)):
            with self.assertRaisesRegex(vision.VisionError, 'total'):
                vision.prepare_images([uri(raw)] * 2)
            with self.assertRaisesRegex(vision.VisionError, 'total'):
                vision.validate_images(payloads)
        with patch.object(vision, 'MAX_TOTAL_BYTES', len(payloads[0]['buffer'])):
            with self.assertRaisesRegex(vision.VisionError, 'total'):
                vision.validate_images([vision.prepare_image(uri(encoded())) for _ in range(2)])

    def test_payload_cannot_be_substituted(self):
        p = vision.prepare_image(uri(encoded()))
        for invalid in ([p, p], [dict(p, name='../../x')], [dict(p, buffer=b'other')],
                        [p] * (vision.MAX_IMAGES + 1), [], None):
            with self.assertRaises(vision.VisionError):
                vision.validate_images(invalid)
        p['buffer'] = encoded('JPEG')
        with self.assertRaises(vision.VisionError):
            vision.validate_images([p])


class AttachTests(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_before_page_access(self):
        class NoAccess:
            @property
            def url(self):
                raise AssertionError('invalid batch reached UI')

        with self.assertRaisesRegex(vision.VisionError, 'unverified'):
            await vision.attach(NoAccess(), [{'name': 'unsafe', 'buffer': b'x'}])

    async def test_unsupported_or_closed_page(self):
        payload = vision.prepare_image(uri(encoded()))
        with self.assertRaisesRegex(vision.VisionError, 'unconfirmed'):
            await vision.attach(None, [payload])

    async def test_no_diagnostic_leak_or_cancel_swallow(self):
        class BrokenPage:
            error: BaseException

            @property
            def url(self):
                raise self.error

        p = BrokenPage()
        payload = vision.prepare_image(uri(encoded()))
        p.error = RuntimeError('private link')
        with self.assertRaises(vision.VisionError) as err:
            await vision.attach(p, [payload])
        self.assertNotIn('private', str(err.exception))
        p.error = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await vision.attach(p, [payload])


class ProcessingTests(unittest.TestCase):
    def test_scale_aspect_and_small_strokes(self):
        img = Image.new('RGB', (4096, 1024), 'white')
        for x in range(40, 100, 8):
            img.paste('black', (x, 50, x + 3, 70))
        out = io.BytesIO()
        img.save(out, 'PNG')
        p = vision.prepare_image(uri(out.getvalue()))
        with Image.open(io.BytesIO(p['buffer'])) as scaled:
            self.assertEqual(scaled.size, (3072, 768))
            row = list(scaled.convert('L').crop((25, 45, 80, 46)).tobytes())
            self.assertEqual(sum(a >= 128 > b for a, b in zip(row, row[1:])), 8)

    def test_orientation_alpha_and_metadata(self):
        exif = Image.Exif()
        exif[274] = 6
        exif[270] = 'private metadata'
        p = vision.prepare_image(uri(encoded('JPEG', exif=exif), 'image/jpeg'))
        with Image.open(io.BytesIO(p['buffer'])) as img:
            self.assertEqual(img.size, (16, 32))
            self.assertFalse(img.getexif())
        self.assertNotIn(b'private', p['buffer'])
        for fmt in ('PNG', 'WEBP'):
            out = io.BytesIO()
            Image.new('RGBA', (7, 5), (10, 30, 40, 137)).save(out, fmt)
            p = vision.prepare_image(uri(out.getvalue(), 'image/' + fmt.lower()))
            with Image.open(io.BytesIO(p['buffer'])) as img:
                self.assertEqual(img.getchannel('A').getextrema(), (137, 137))

    def test_scoped_reuse_thread_version_and_changed_content(self):
        from unittest.mock import Mock
        allowed = Mock(return_value=True)
        one = vision.VisionCache('owner', 'dialog', allowed)
        other = vision.VisionCache('owner', 'other', allowed)
        third = vision.VisionCache('other', 'dialog', allowed)
        url = uri(encoded())
        with patch.object(vision, '_render', wraps=vision._render) as render:
            with one.active():
                a = asyncio.run(asyncio.to_thread(vision.prepare_image, url))
                b = vision.prepare_image(url)
                self.assertNotEqual(a['name'], b['name'])
                self.assertEqual(render.call_count, 1)
                allowed.assert_called_with('owner', 'dialog')
                vision.prepare_image(uri(encoded(color='blue')))
                with patch.object(vision, 'TARGET_SIDE', 20):
                    vision.prepare_image(url)
                with patch.object(vision, 'VERSION', 'changed'):
                    vision.prepare_image(url)
                self.assertEqual(render.call_count, 4)
            for cache in other, third:
                with cache.active():
                    with self.assertRaisesRegex(vision.VisionError, 'scope'):
                        vision.validate_images([a])
                    vision.prepare_image(url)
            vision.prepare_image(url)
            self.assertEqual(render.call_count, 7)

    def test_access_revocation_lru_and_recheck(self):
        access = True
        cache = vision.VisionCache('a', 'd', lambda *_: access)
        url = uri(encoded())
        with cache.active(), patch.object(vision, '_render', wraps=vision._render) as render, \
                patch.object(vision, 'MAX_CACHE_ENTRIES', 1):
            vision.prepare_image(url)
            vision.prepare_image(uri(encoded(color='blue')))
            last = vision.prepare_image(url)
            self.assertEqual(render.call_count, 3)
            access = False
            with self.assertRaisesRegex(vision.VisionError, 'access'):
                vision.validate_images([last])
            with self.assertRaisesRegex(vision.VisionError, 'access'), patch.object(vision, '_read') as read:
                vision.prepare_image(url)
            read.assert_not_called()
            access = True
            with self.assertRaisesRegex(vision.VisionError, 'access'):
                vision.prepare_image(url)
            self.assertEqual(cache.cached_bytes, 0)

    def test_revoked_during_processing(self):
        cache = vision.VisionCache('a', 'd', lambda *_: True)
        def revoke(*args):
            cache.revoke()
            return b'unusable'
        with cache.active(), patch.object(vision, '_render', side_effect=revoke):
            with self.assertRaisesRegex(vision.VisionError, 'access'):
                vision.prepare_image(uri(encoded()))
        self.assertEqual(cache.cached_bytes, 0)
