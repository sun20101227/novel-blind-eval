import asyncio
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('web_load_probe', Path(__file__).resolve().parents[1]/'tools/load_web.py')
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


class ReadProbeTests(unittest.IsolatedAsyncioTestCase):
    async def run_probe(self, head, body=b'', delay=0, timeout=.2):
        async def handle(reader, writer):
            try:
                await reader.readuntil(b'\r\n\r\n')
                writer.write(head)
                await writer.drain()
                await asyncio.sleep(delay)
                writer.write(body)
                await writer.drain()
            except (OSError, asyncio.CancelledError):
                pass
            finally:
                writer.close()
        server = await asyncio.start_server(handle, '127.0.0.1', 0)
        try:
            return await probe.request('127.0.0.1', server.sockets[0].getsockname()[1], '/read', timeout)
        finally:
            server.close()
            await server.wait_closed()

    async def test_total_deadline_includes_body(self):
        result = await self.run_probe(b'HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n', b'{}', .3, .05)
        self.assertFalse(result['ok'])
        self.assertEqual(result['status'], 'TimeoutError')
        self.assertLess(result['ms'], 200)

    async def test_rejection_is_recorded_not_retried_as_success(self):
        result = await self.run_probe(b'HTTP/1.1 503 Busy\r\nContent-Length: 2\r\n\r\n', b'{}')
        self.assertFalse(result['ok'])
        self.assertEqual(result['status'], '503')

    async def test_large_response_and_truncated_body_fail(self):
        large = await self.run_probe(b'HTTP/1.1 200 OK\r\nContent-Length: 99999999\r\n\r\n')
        self.assertEqual(large['status'], 'ValueError')
        short = await self.run_probe(b'HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n', b'{}')
        self.assertEqual(short['status'], 'IncompleteReadError')


if __name__ == '__main__':
    unittest.main()
