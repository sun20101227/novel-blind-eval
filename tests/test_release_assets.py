import hashlib
import io
import json
import tempfile
import tarfile
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import patch

from novel_blind_eval import config, update


class PrivateReleaseTest(unittest.TestCase):
    def test_asset_download_verifies_hash_and_pins_manifest_sha(self):
        sha='b'*40
        new={'sha':sha,'ref':'server-v1.2.3','assets':[{'name':'novel-blind-eval-server-v1.2.3.tar.gz','id':123},
                                                    {'name':'SHA256SUMS.txt','id':124}]}
        buf=io.BytesIO()
        with tarfile.open(fileobj=buf,mode='w:gz') as tf:
            for name,data in {'run.py':'print(1)', 'novel_blind_eval/__init__.py':'', '.novel-blind-eval-install.json':json.dumps({'sha':sha})}.items():
                content=data.encode();info=tarfile.TarInfo('app/'+name);info.size=len(content);tf.addfile(info,io.BytesIO(content))
        packed=buf.getvalue()
        checksum=(hashlib.sha256(packed).hexdigest()+'  dist/novel-blind-eval-server-v1.2.3.tar.gz\n').encode()
        calls=[]
        def api(path,raw=False,asset=False):
            calls.append((path,raw,asset))
            return packed if path.endswith('/123') else checksum
        with tempfile.TemporaryDirectory() as d, patch.object(update,'_api',side_effect=api):
            files=update._download_release(new,Path(d)/'stage')
            self.assertIn('run.py',files)
            self.assertTrue(all(raw and asset for _,raw,asset in calls))
            checksum=b'0'*64+b'  novel-blind-eval-server-v1.2.3.tar.gz\n'
            with self.assertRaises(update.UpdateError):
                update._download_release(new,Path(d)/'corrupt')
            self.assertFalse((Path(d)/'corrupt').exists())

    def test_cross_host_download_redirect_never_forwards_github_token(self):
        req=urllib.request.Request('https://api.github.com/repos/o/r/releases/assets/1',headers={'Authorization':'Bearer private-test-secret'})
        redirected=update.CredentialRedirect().redirect_request(req,None,302,'Found',{},'https://release-assets.githubusercontent.com/file')
        self.assertIsNone(redirected.get_header('Authorization'))
        with self.assertRaises(update.UpdateError):
            update.CredentialRedirect().redirect_request(req,None,302,'Found',{},'http://example.test/file')

    def test_partial_code_replacement_restores_old_files(self):
        with tempfile.TemporaryDirectory() as d:
            base=Path(d);site=base/'site';stage=base/'stage';site.mkdir();stage.mkdir()
            for name in ('a.py','b.py'):
                (site/name).write_text('old')
                (stage/name).write_text('new')
            with patch.object(update,'ROOT',site), patch.multiple(config, STORAGE_BACKEND='local', DATA_DIR=base/'data'):
                old={'sha':'old','files':['a.py','b.py']}
                update._write_manifest(old)
                put=update._put
                def fail(src,dst):
                    if src==stage/'b.py':
                        raise OSError('simulated write failure')
                    put(src,dst)
                with patch.object(update,'_put',side_effect=fail),self.assertRaises(OSError):
                    update._install(stage,['a.py','b.py'],{'sha':'new','date':'now','message':'update'},'old')
                self.assertEqual((site/'a.py').read_text(),'old')
                self.assertEqual((site/'b.py').read_text(),'old')
                self.assertEqual(update._manifest(),old)


if __name__ == '__main__':
    unittest.main()
