"""Synthetic only. No browser, accounts, API or network."""
import base64
import hashlib
import io
import os
import subprocess
import unittest
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image

import media073 as media
import media073_mp4 as mp4
import vision070 as vision


def uri(data, mime='video/mp4'):
    return 'data:' + mime + ';base64,' + base64.b64encode(data).decode('ascii')


def clip(sound=True, seconds=1, rate=4):
    # Seekable anonymous output, ordinary (nonfragmented) MP4, no fixture files.
    with mp4._ramfile() as out:
        args = ['/usr/bin/taskset', '-c', str(min(os.sched_getaffinity(0))),
                '/usr/bin/ffmpeg', '-v', 'error', '-nostdin', '-filter_threads', '1',
                '-threads', '1', '-f', 'lavfi', '-i', f'testsrc2=s=64x48:r={rate}:d={seconds}']
        if sound:
            args += ['-threads', '1', '-f', 'lavfi', '-i', f'sine=frequency=600:d={seconds}',
                     '-c:a', 'aac', '-threads:a', '1']
        subprocess.run([*args, '-metadata', 'title=fixture-private', '-c:v', 'libx264',
                        '-threads:v', '1', '-f', 'mp4', '-y', '/proc/self/fd/1'],
                       stdout=out, check=True, timeout=10)
        out.seek(0)
        return out.read()


class Mp4(unittest.TestCase):
    def test_remux_for_stream_only_receivers(self):
        for audio in (False, True):
            raw, _ = mp4.prepare(clip(audio), audio)
            self.assertLess(raw.index(b'moov'), raw.index(b'mdat'))
            subprocess.run(['ffmpeg','-nostdin','-xerror','-v','error','-i','pipe:0',
                            '-map','0:v:0','-f','null','-'], input=raw, timeout=10, check=True)

    def test_frame_worker_limits(self):
        data = clip()
        with patch.object(subprocess, 'run', wraps=subprocess.run) as run:
            frames, _ = mp4.prepare(data, True, extract=True)
        self.assertEqual(len(frames), 4)
        worker, = [c for c in run.call_args_list if 'rawvideo' in c.args[0]]
        self.assertIn('--as=536870912', worker.args[0])
        self.assertIn('--stack=8388608', worker.args[0])
        self.assertEqual(worker.kwargs['env']['MALLOC_ARENA_MAX'], '1')

    def test_remux_and_extract(self):
        data = clip()
        self.assertIn(b'fixture-private', data)
        self.assertEqual(mp4.decode(uri(data)), data)
        clean, times = mp4.prepare(data, True)
        self.assertEqual(times, ())
        self.assertNotIn(b'fixture-private', clean)
        urls, times = mp4.prepare(clean, True, extract=True)
        self.assertEqual(times, (0, 250, 500, 750))
        images = vision.prepare_images(urls)
        self.assertEqual(len(images), 4)
        self.assertEqual(Image.open(io.BytesIO(images[0]['buffer'])).size, (64, 48))
        self.assertNotEqual(images[0]['buffer'], images[-1]['buffer'])

    def test_bounds_and_tracks(self):
        silent = clip(False)
        self.assertTrue(mp4.prepare(silent, False)[0])
        for raw, sound in ((silent, True), (clip(), False), (clip(False, 13), False),
                           (clip(False, rate=31), False), (silent[:-1], False),
                           (silent + silent, False), (silent + b'private', False)):
            with self.subTest(length=len(raw), sound=sound), self.assertRaises(vision.VisionError):
                mp4.prepare(raw, sound)

    def test_portrait_frame_orientation_and_sampling(self):
        # FFmpeg 8 ignores the legacy rotate tag. Set the version-0 track
        # display matrix directly on this synthetic, single-track fixture.
        import struct
        raw = bytearray(clip(False, rate=8))
        self.assertEqual(raw.count(b'tkhd'), 1)
        track = raw.index(b'tkhd')
        self.assertEqual(raw[track+4], 0)
        matrix = struct.Struct('>9i')
        self.assertEqual(matrix.unpack_from(raw, track+44), (65536,0,0,0,65536,0,0,0,1<<30))
        matrix.pack_into(raw, track+44, 0,-65536,0,65536,0,0,0,0,1<<30)
        rotated = bytes(raw)
        self.assertEqual(mp4._probe(rotated, False)[:2], (48,64))
        frames, times = mp4.prepare(rotated, False, extract=True)
        self.assertEqual(len(frames), 6)
        self.assertEqual(times, (0, 125, 250, 500, 625, 875))
        frame = vision.prepare_image(frames[0])
        self.assertEqual(Image.open(io.BytesIO(frame['buffer'])).size, (48, 64))

    def test_bad_sources_before_tool_and_tool_failure(self):
        raw = clip(False)
        with patch.object(mp4, 'MAX_BYTES', 64), patch.object(mp4, '_run') as run:
            for source in (uri(raw), uri(b'fake'), uri(raw, 'audio/mp4'), '/path', 'https://invalid',
                           'data:video/mp4;base64,%%', None):
                with self.assertRaises(vision.VisionError):
                    mp4.decode(source)
            run.assert_not_called()
        with patch.object(subprocess, 'run', side_effect=FileNotFoundError('private')):
            with self.assertRaises(vision.VisionError) as err:
                mp4.prepare(raw, False)
            self.assertNotIn('private', str(err.exception))


def images() -> dict:
    urls = []
    for color in ('red', 'blue', 'green', 'red'):
        out = io.BytesIO()
        Image.new('RGB', (12, 12), color).save(out, 'PNG')
        urls.append(uri(out.getvalue(), 'image/png'))
    return dict(type='media073', mode='image_sequence', data=urls, sound=False)


class SyntheticRoute:
    """Independent fixture events, including potential file-only resumed routes."""

    def __init__(self, kind='images', audio=False, resume=None):
        self.grants = {'images', 'video', 'sound'}
        self.approved = []
        self.files = []
        self.actual = {}
        self.cap = {}
        self.kind, self.audio = kind, audio
        self.resume = resume
        self.hooks: dict = dict(turn='turn-12', model='gpt-6.2-astra', effort='ultra', resume=resume,
                                approve=self.approve, observe=self.observe)

    def approve(self, request, grant):
        self.approved.append((request, grant))
        return grant in self.grants

    def observe(self, phase, turn, nonce):
        result: dict = dict(phase=phase, turn=turn, nonce=nonce, model='gpt-6.2-astra', effort='ultra',
                            resumed=self.resume is not None, input=self.kind, audio=self.audio)
        if phase == 'capability':
            result.update(child=self.resume, max_items=6)
            result.update(self.cap)
        else:
            result.update(child=self.resume or 'new', sha256=self.hashes())
            result.update(self.actual)
        return result

    def hashes(self):
        return [hashlib.sha256(p['buffer']).hexdigest() for p in self.files]

    async def upload(self, page, files, check):
        check()
        self.files = files

    async def attach(self, batch):
        with patch('vision070_ui.upload', self.upload):
            await vision.attach(None, batch)
        vision.validate_images(batch)  # same hook as the final click


class Handshake(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.av = dict(type='media073', mode='native_av', data=uri(clip()), sound=True)
        cls.silent = dict(type='media073', mode='native_video', data=uri(clip(False)), sound=False)

    async def test_order_and_approval_through_transport(self):
        route = SyntheticRoute()
        part = images()
        text = dict(type='text', text='Compare in order')
        messages = [dict(role='user', content=[text, part])]
        rendered, batch, info = media.render(messages, **route.hooks)
        self.assertNotIn('base64', str(rendered))
        self.assertEqual(info[0]['coverage'], 'prepared')
        self.assertNotIn('confirmed_model', info[0])
        self.assertEqual(route.approved[0][0].source_sha256, tuple(
            hashlib.sha256(base64.b64decode(url.split(',')[1])).hexdigest() for url in part['data']))
        part['data'].reverse()  # caller changes must not reorder the approved batch
        await route.attach(batch)
        self.assertEqual([p['name'] for p in batch], [p['name'] for p in route.files])
        self.assertEqual(len(set(p['name'] for p in batch)), 4)
        self.assertEqual([Image.open(io.BytesIO(p['buffer'])).getpixel((0, 0)) for p in route.files],
                         [(255, 0, 0), (0, 0, 255), (0, 128, 0), (255, 0, 0)])
        result = batch.finish('new')
        self.assertEqual(result['child_input'], 'images')
        self.assertEqual(result['mode'], 'image_sequence')
        self.assertEqual(result['coverage'], 'child_attested')
        self.assertFalse(result['native_video'] or result['native_audio'])
        with self.assertRaises(media.Unconfirmed):
            batch.finish('new')
        with self.assertRaises(media.Unconfirmed):
            await route.attach(batch)

    async def test_picker_handoff_without_browser(self):
        # Exercise the actual Python upload code. The Node suite exercises its
        # JS predicate independently, including ambiguous visible card names.
        route = SyntheticRoute()
        batch = media.prepare(images(), **route.hooks)
        page = Mock(url='fixture')
        edits = page.locator.return_value = AsyncMock()
        edits.count.return_value = 1
        handle, root, picker = AsyncMock(), AsyncMock(), AsyncMock()
        edits.element_handle.return_value.evaluate_handle.return_value = handle
        handle.as_element = Mock(return_value=root)
        root.query_selector_all.return_value = [picker]
        picker.evaluate.return_value = True
        page.evaluate = AsyncMock(side_effect=['clean', 'clean', 'confirmed'])
        page.wait_for_function = AsyncMock()
        page.wait_for_function.return_value.json_value.return_value = 'confirmed'
        await vision.attach(page, batch)
        route.files = picker.set_input_files.call_args.args[0]
        names = [p['name'] for p in route.files]
        self.assertEqual(names, page.wait_for_function.call_args.kwargs['arg']['names'])
        self.assertEqual(names, [p['name'] for p in batch])
        self.assertEqual(batch.finish('new')['count'], len(names))

    async def test_no_receipt_or_reused_history(self):
        route = SyntheticRoute(resume='old')
        history = [dict(role='user', content=[self.av]), dict(role='assistant', content='prior'),
                   dict(role='user', content=[images()])]
        observed = route.observe
        route.hooks['observe'] = lambda phase, *args: (observed(phase, *args) if phase == 'capability' else None)
        rendered, batch, _ = media.render(history, skip=2, **route.hooks)
        self.assertNotIn('base64', str(rendered))
        self.assertEqual({grant for _, grant in route.approved}, {'images'})
        await route.attach(batch)
        with self.assertRaises(media.Unconfirmed):
            batch.finish('old')
        with self.assertRaises(vision.VisionError):
            media.render(history, skip=2, **dict(route.hooks, resume=None))

    async def test_approval_and_capability_before_upload(self):
        route = SyntheticRoute('video', True, 'old')
        route.grants.remove('sound')
        with patch.object(mp4, 'prepare') as decode:
            with self.assertRaisesRegex(vision.VisionError, 'approval'):
                media.prepare(self.av, **route.hooks)
            route.grants.add('sound')
            for cap in ({'input': 'file', 'audio': False}, {'audio': 1}, {'resumed': False},
                        {'child': 'new'}, {'model': 'gpt-6.2-sol'}, {'max_items': 0}):
                route.cap = cap
                with self.subTest(cap=cap), self.assertRaises(media.Unconfirmed):
                    media.prepare(self.av, **route.hooks)
            decode.assert_not_called()
        with self.assertRaises(media.Unconfirmed):
            media.prepare(images(), **dict(route.hooks, observe=None))
        route = SyntheticRoute()
        route.cap = {'max_items': 3}
        with self.assertRaises(media.Unconfirmed):
            media.prepare(images(), **route.hooks)

    async def test_receipt_must_be_exact_current_ordered_child(self):
        route = SyntheticRoute(resume='old')
        for field, value in (('model', 'requested'), ('effort', 'high'), ('phase', 'capability'),
                             ('input', 'dot_description'), ('nonce', 'stale'), ('turn', 'earlier'),
                             ('child', 'parent'), ('resumed', 1), ('sha256', []), ('extra', True),
                             ('sha256', 'reverse')):
            batch = media.prepare(images(), **route.hooks)
            await route.attach(batch)
            route.actual = {field: route.hashes()[::-1] if value == 'reverse' else value}
            with self.subTest(field=field), self.assertRaises(media.Unconfirmed):
                batch.finish('old')
            route.actual.clear()
            with self.assertRaises(media.Unconfirmed):
                batch.finish('old')

    async def test_no_downgrade_on_file_only_or_missing_audio(self):
        route = SyntheticRoute('video', True, 'old')
        for receipt in ({'input': 'file', 'audio': False}, {'input': 'images'}, {'audio': False}):
            batch = media.prepare(self.av, **route.hooks)
            await route.attach(batch)
            self.assertEqual([p['mimeType'] for p in route.files], ['video/mp4'])
            route.actual = receipt
            with self.subTest(receipt=receipt), self.assertRaises(media.Unconfirmed):
                batch.finish('old')

    async def test_distinct_labels(self):
        for mode, source, kind, audio in [('file_only', self.av, 'file', False),
                                          ('native_av', self.av, 'video', True),
                                          ('native_video', self.silent, 'video', False),
                                          ('extracted_frames', self.av, 'images', False)]:
            route = SyntheticRoute(kind, audio, 'old')
            batch = media.prepare(dict(source, mode=mode), **route.hooks)
            await route.attach(batch)
            report = batch.finish('old')
            self.assertEqual((report['mode'], report['child_input']), (mode, kind))
            self.assertIs(report['native_video'], kind == 'video')
            self.assertIs(report['native_audio'], audio)
            self.assertIs(report['contains_audio'], mode in ('file_only', 'native_av'))
            self.assertEqual(report['confirmed_model'], 'gpt-6.2-astra')
            if mode == 'extracted_frames':
                self.assertEqual(report['frame_ms'], [0, 250, 500, 750])
                self.assertEqual([p['mimeType'] for p in route.files], ['image/png'] * 4)
            else:
                self.assertEqual(report['frame_ms'], [])
                self.assertEqual([p['mimeType'] for p in route.files], ['video/mp4'])

    async def test_failure_is_terminal(self):
        route = SyntheticRoute()
        batch = media.prepare(images(), **route.hooks)
        with self.assertRaises(media.Unconfirmed):
            batch.finish('new')
        with self.assertRaises(media.Unconfirmed):
            await route.attach(batch)
        batch = media.prepare(images(), **route.hooks)
        await route.attach(batch)
        route.grants.clear()
        with self.assertRaisesRegex(vision.VisionError, 'approval'):
            vision.validate_images(batch)
        route.grants.add('images')
        with self.assertRaises(media.Unconfirmed):
            batch.finish('new')
        batch = media.prepare(images(), **route.hooks)
        route.cap = {'input': 'file'}
        with self.assertRaises(media.Unconfirmed):
            await route.attach(batch)
        with self.assertRaises(media.Unconfirmed):
            batch.finish('new')

    async def test_inline_only_and_no_mixed_or_spoofed_content(self):
        route = SyntheticRoute()
        with patch.object(vision, 'fetch', side_effect=AssertionError('network')):
            for part in (dict(images(), data=['https://invalid']), dict(images(), data=['/local']),
                         dict(images(), data=[]), dict(images(), data=images()['data'] * 2),
                         dict(images(), sound=0), dict(images(), approved=True),
                         dict(self.av, mode='native_video'), dict(self.silent, mode='native_av')):
                with self.assertRaises(vision.VisionError):
                    media.prepare(part, **route.hooks)
            for content in ([images(), images()], [images(), {'type': 'file'}]):
                with self.assertRaises(vision.VisionError):
                    media.render([dict(role='user', content=content)], **route.hooks)
        self.assertFalse(route.approved)
