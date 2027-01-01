"""Synthetic audio and a loopback provider exercise the actual HTTP pipeline."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import gc
import json
import threading
import time
import unittest
from unittest.mock import patch

from context import Snapshot
from overflow import Service
from pipeline import COOLDOWNS, process_audio, process_request, speech_to_text
from provider import ProviderError, USER_AGENT, wav_bytes
from settings import Settings


NETWORK_BLOCK = 403, b'{"error":{"message":"Access denied. Please check your network settings."}}'
RESTRICTED = 403, b'{"error":{"code":"permissions_error","message":"synthetic"}}'


class TestProvider(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def setup(self):
        super().setup()
        self.server.connections = getattr(self.server, "connections", 0) + 1

    def log_message(self, *_args):
        pass

    def do_POST(self):
        if self.headers.get("User-Agent") != USER_AGENT:
            self.send_error(403)
            return
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.keys = [*getattr(self.server, "keys", []), self.headers.get("Authorization")]
        if failure := getattr(self.server, "failure", None):
            if failure == "slow":
                time.sleep(1.5)
            elif isinstance(failure, tuple):
                self.send_response(failure[0])
                self.send_header("Content-Length", str(len(failure[1])))
                self.end_headers()
                self.wfile.write(failure[1])
            else:
                self.send_error(failure)
            return
        if self.path == "/v1/audio/transcriptions":
            self.server.transcription = body
            response = {"text": "Um synthetic recording"}
        elif self.path == "/v1/chat/completions":
            self.server.cleanup = json.loads(body)
            response = {"choices": [{"message": {"content": "Synthetic recording."}}]}
        else:
            self.send_error(404)
            return
        content = json.dumps(response).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)


class TransportTests(unittest.TestCase):
    def test_recording_to_cleaned_transcript(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), TestProvider)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/v1"
            settings = Settings(vocabulary="heard => Zyntrix\nWrenlow", transcription_url=url, cleanup_url=url, languages="en")
            audio = wav_bytes(b"\x00\x00" * 800, 16000)
            result = process_audio(audio, settings, "test", "test", Snapshot(), "Global")
            self.assertEqual(result.raw, "Um synthetic recording")
            self.assertEqual(result.text, "Synthetic recording.")
            self.assertIn(audio, server.transcription)
            self.assertIn(b"Zyntrix, Wrenlow", server.transcription)
            self.assertEqual(server.connections, 1)  # One connection carries both requests.
            self.assertIn(b'name="language"', server.transcription)
            self.assertEqual(json.loads(server.cleanup["messages"][1]["content"])["RAW_TRANSCRIPTION"], result.raw)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


class BackupSpeechTests(unittest.TestCase):
    def setUp(self):
        gc.collect()  # Tk objects of earlier tests must not be freed on a server thread.
        self.main, self.backup = (self.serve() for _ in range(2))
        COOLDOWNS.clear()
        self.addCleanup(COOLDOWNS.clear)
        self.audio = wav_bytes(b"\x00\x00" * 800, 16000)

    def serve(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), TestProvider)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        server.keys, server.url = [], f"http://127.0.0.1:{server.server_port}/v1"
        return server

    def hear(self, main=None):
        settings = Settings(transcription_url=main or self.main.url, backup_url=self.backup.url, backup_model="local-model")
        return speech_to_text(self.audio, settings, "main-key", backup_key="backup-key")

    def test_backup_answers_when_the_main_service_is_down_and_keys_stay_apart(self):
        for failure in (503, 429):
            COOLDOWNS.clear()
            self.main.failure, self.main.keys, self.backup.keys = failure, [], []
            self.assertEqual(self.hear(), "Um synthetic recording")
            self.assertEqual(self.hear(), "Um synthetic recording")  # The main service is resting, so it is not asked.
            self.assertEqual((self.main.keys, self.backup.keys), (["Bearer main-key"], ["Bearer backup-key"] * 2))
        self.assertIn(b"local-model", self.backup.transcription)

    def test_unreachable_and_slow_services(self):
        self.assertEqual(self.hear("http://127.0.0.1:9/v1"), "Um synthetic recording")
        self.main.failure = "slow"
        with patch("pipeline.min", side_effect=lambda *_: .3, create=True):  # The scaled limit is six seconds or more.
            self.assertEqual(self.hear(), "Um synthetic recording")

    def test_rejected_key_never_reaches_the_backup(self):
        for failure in (401, 403, 400, RESTRICTED):
            self.main.failure = failure
            with self.assertRaises(ProviderError):
                self.hear()
        self.assertEqual(self.backup.keys, [])

    def test_a_resting_main_service_is_still_asked_when_the_backup_fails(self):
        self.main.failure = 503
        self.hear()
        self.main.failure, self.backup.failure = None, 500
        self.assertEqual(self.hear(), "Um synthetic recording")

    def spare(self):
        return Service("Cloudflare", "spare-key", self.backup.url, "spare-speech", self.backup.url, "spare-text")

    def dictate(self, *spares, work=process_audio, **changes):
        settings = Settings(transcription_url=self.main.url, cleanup_url=self.main.url, **changes)
        arguments = (Snapshot(),) if work is process_request else (Snapshot(), "Global")
        return work(self.audio, settings, "main-key", "main-key", *arguments, spares=spares)

    def test_a_refused_network_uses_the_spare_and_skips_the_rest_of_that_host(self):
        self.main.failure = NETWORK_BLOCK
        result = self.dictate(self.spare(), backup_url=self.main.url, backup_model="other-model")
        self.assertEqual((result.text, result.uncleaned), ("Synthetic recording.", False))
        self.assertEqual((self.main.keys, self.backup.keys), (["Bearer main-key"], ["Bearer spare-key"] * 2))
        for name in COOLDOWNS:
            COOLDOWNS[name] = 0  # The short rest is over, and so is the block.
        self.main.failure, self.main.keys, self.backup.keys = None, [], []
        self.dictate(self.spare())
        self.assertEqual((self.main.keys, self.backup.keys), (["Bearer main-key"] * 2, []))

    def test_a_refused_network_without_a_spare_says_what_to_do(self):
        self.main.failure = NETWORK_BLOCK
        with self.assertRaises(ProviderError) as raised:
            self.dictate()
        self.assertIn("is blocking this network", str(raised.exception))
        self.assertIn("free Cloudflare or Google key in Providers", str(raised.exception))
        self.assertTrue(raised.exception.blocked)
        self.main.failure = None
        self.assertEqual(self.dictate().text, "Synthetic recording.")  # No wait once the VPN is off.

    def test_cleanup_alone_refused(self):
        self.main.failure = NETWORK_BLOCK
        here = dict(transcription_url=self.backup.url, cleanup_url=self.main.url)
        for attempt in range(2):  # The second time the host is resting, and the reason is still the real one.
            result = process_audio(self.audio, Settings(**here), "backup-key", "main-key", Snapshot(), "Global")
            self.assertEqual((result.text, result.uncleaned), ("Um synthetic recording", True))
            self.assertIn("is blocking this network", result.warning)
            self.assertIn("free Cloudflare or Google key", result.warning)
        self.assertEqual(self.main.keys, ["Bearer main-key"])
        with self.assertRaises(ProviderError) as raised:
            process_audio(self.audio, Settings(**here, edit_mode=True), "backup-key", "main-key", Snapshot(selected="old"), "Global")
        self.assertIn("left intact. The provider is blocking this network", str(raised.exception))
        self.assertTrue(raised.exception.brief)

    def test_a_request_to_notype_never_goes_to_a_spare(self):
        for failure in (NETWORK_BLOCK, 401, RESTRICTED):
            COOLDOWNS.clear()
            self.main.failure = failure
            with patch("pipeline.speech_to_text", return_value="say I am coming"), self.assertRaises(ProviderError) as raised:
                self.dictate(self.spare(), work=process_request)
            self.assertEqual(bool(raised.exception.blocked), failure is NETWORK_BLOCK)
        self.assertEqual(self.backup.keys, [])

    def test_a_rejected_key_or_model_sends_audio_and_text_nowhere_else(self):
        for failure in (401, RESTRICTED):
            self.main.failure = failure
            with self.assertRaises(ProviderError) as raised:
                self.dictate(self.spare())
            self.assertNotIn("free Cloudflare", str(raised.exception))
            with patch("pipeline.speech_to_text", return_value="synthetic words"):
                self.assertTrue(self.dictate(self.spare()).uncleaned)
        self.assertEqual(self.backup.keys, [])


if __name__ == "__main__":
    unittest.main()
