"""Collector failures emit safe, immediate diagnostics before expensive scraping."""

import io
import json
import os
from contextlib import redirect_stdout
from unittest import TestCase
from unittest.mock import patch

import httpx

from gsme_rag.schedules import collector
from gsme_rag.schedules.transport import verify


class CollectorTests(TestCase):
    def test_missing_configuration_fails_before_browser_and_emits_log(self):
        for env in ({}, {"GSME_MUSE_BACKEND_HOSTPORT":"muse:10000"}):
            output = io.StringIO()
            with patch.dict(os.environ,env,clear=True), patch.object(collector,"collect") as collect, redirect_stdout(output):
                with self.assertRaises(SystemExit) as error:
                    collector.main()
            self.assertEqual(error.exception.code,1)
            collect.assert_not_called()
            lines = [json.loads(line) for line in output.getvalue().splitlines()]
            self.assertEqual(lines[0]["collector_stage"],"starting")
            self.assertEqual(lines[-1]["error_type"],"CollectorConfigurationError")

    def test_internal_transfer_is_signed_and_progress_is_logged(self):
        secret = "synthetic-secret-with-more-than-32-characters"
        env = {"GSME_MUSE_BACKEND_HOSTPORT":"muse:10000","GSME_MUSE_SYNC_SECRET":secret}
        output = io.StringIO()
        with patch.dict(os.environ,env,clear=True), patch.object(collector,"collect",return_value={"full":{},"shared":{}}), patch("httpx.Client") as client, redirect_stdout(output):
            response = client.return_value.__enter__.return_value.post.return_value
            response.status_code = 200
            response.json.return_value = {"sources":[]}
            collector.main()
            args,kwargs = client.return_value.__enter__.return_value.post.call_args
        self.assertEqual(args[0],"http://muse:10000/internal/muse/schedules")
        headers = kwargs["headers"]
        self.assertTrue(verify(secret,headers["X-GSME-Source-Timestamp"],headers["X-GSME-Source-Signature"],kwargs["content"]))
        self.assertIn('"collector_stage": "publish_response"',output.getvalue())
        self.assertNotIn(secret,output.getvalue())

    def test_http_failure_does_not_print_internal_urls_or_credentials(self):
        output = io.StringIO()
        env = {"GSME_MUSE_BACKEND_HOSTPORT":"muse:10000","GSME_MUSE_SYNC_SECRET":"synthetic-secret-with-more-than-32-characters"}
        error = httpx.ConnectError("private-sentinel-in-url")
        with patch.dict(os.environ,env,clear=True), patch.object(collector,"collect",side_effect=error), redirect_stdout(output):
            with self.assertRaises(SystemExit):
                collector.main()
        self.assertIn("ConnectError",output.getvalue())
        self.assertNotIn("private-sentinel",output.getvalue())
