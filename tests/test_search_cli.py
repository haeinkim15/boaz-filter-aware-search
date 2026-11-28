"""Focused tests for CLI reuse and query caching; no model or DB required."""
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
import sys
import unittest
from unittest.mock import Mock, patch

import numpy as np
from scripts import search_cli


class SearchCliTests(unittest.TestCase):
    def test_text_encoder_reuses_trimmed_query_vector(self):
        encoder = search_cli.TextEncoder.__new__(search_cli.TextEncoder)
        encoder.model = Mock()
        expected = np.zeros(384, dtype=np.float32)
        expected[0] = 1
        encoder.model.encode.return_value = expected
        self.assertIs(encoder.encode(" 가벼운 캠핑 의자 "), expected)
        self.assertIs(encoder.encode("가벼운 캠핑 의자"), expected)
        encoder.model.encode.assert_called_once()
        with self.assertRaises(ValueError):
            encoder.encode(" ")

    def test_interactive_reuses_model_and_connection(self):
        output, timing = StringIO(), StringIO()
        with patch.dict("os.environ", {"DATABASE_URL": "postgresql://unused"}), \
             patch.object(sys, "argv", ["search_cli", "--interactive", "--timings", "--mode", "ann"]), \
             patch("builtins.input", side_effect=["가벼운 캠핑 의자", "lightweight camping chair", "/quit"]), \
             patch.object(search_cli.psycopg, "connect") as connect, \
             patch.object(search_cli, "TextEncoder") as encoder_class, \
             patch.object(search_cli, "PgvectorSearch") as client_class, \
             redirect_stdout(output), redirect_stderr(timing):
            encoder_class.return_value.load_ms = 100
            client_class.return_value.search.return_value = [{"product_id": 1}]
            search_cli.main()
            connect.assert_called_once()
            encoder_class.assert_called_once()
            self.assertEqual(client_class.return_value.search.call_count, 2)
        self.assertEqual(output.getvalue().count('"product_id"'), 2)
        self.assertEqual(timing.getvalue().count('"search_ms"'), 2)
        self.assertIn('"model_load_ms"', timing.getvalue())


if __name__ == "__main__":
    unittest.main()

