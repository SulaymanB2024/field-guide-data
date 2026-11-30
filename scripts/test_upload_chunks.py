import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import upload_chunks as uploader


class UploadTests(unittest.TestCase):
    def run_upload(self, private=True, bad_digest=False, existing=False):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / 'index.zip'
            source.write_bytes(b'private research index')
            digest = hashlib.sha256(source.read_bytes()).hexdigest()
            name = source.name + '.part-001-of-001'
            asset = {'name':name, 'state':'uploaded', 'size':source.stat().st_size,
                     'digest':'sha256:' + ('0'*64 if bad_digest else digest)}
            release = {'id':123, 'tag_name':'test', 'draft':True,
                       'assets':[asset] if existing else []}
            uploads = []
            def fake_gh(*args, **kwargs):
                if args[1] == 'repos/owner/private':
                    return json.dumps({'private':private,'full_name':'owner/private'})
                if args[1].startswith('https://uploads.github.com/'):
                    uploads.append((args,kwargs))
                    release['assets'] = [asset]
                    return json.dumps(asset)
                return json.dumps(release)
            argv = ['upload_chunks.py','--repo','owner/private','--tag','test','--release-id','123',
                    '--manifest',str(root/'manifest.json'),'--scratch',str(root/'transfer'),
                    '--bounded-transfer','--chunk-mib','1',str(source)]
            with patch.object(sys,'argv',argv), patch.object(uploader,'gh',fake_gh):
                uploader.main()
            manifest = json.loads((root/'manifest.json').read_text())
            return uploads, manifest

    def test_exact_private_release_upload_and_verified_manifest(self):
        uploads, manifest = self.run_upload()
        self.assertEqual(len(uploads), 1)
        self.assertEqual(uploads[0][0][1], 'https://uploads.github.com/repos/owner/private/releases/123/assets?name=index.zip.part-001-of-001')
        self.assertLess(uploads[0][1]['bounded_bytes'], 1024*1024)
        self.assertTrue(manifest['artifacts'][0]['complete'])

    def test_public_repository_refused_before_any_upload(self):
        with self.assertRaises(SystemExit):
            self.run_upload(private=False)

    def test_digest_mismatch_is_not_retried_or_marked_complete(self):
        with self.assertRaisesRegex(RuntimeError,'digest or size'):
            self.run_upload(bad_digest=True)

    def test_verified_existing_asset_is_reused(self):
        uploads, manifest = self.run_upload(existing=True)
        self.assertEqual(uploads, [])
        self.assertTrue(manifest['artifacts'][0]['complete'])


if __name__ == '__main__':
    unittest.main()
