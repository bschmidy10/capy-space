"""Mini bar reply lifecycle. No desktop, network, credential provider or clipboard."""
import io
from pathlib import Path
import queue
import sys
import unittest
from unittest.mock import Mock, patch
import urllib.error

if sys.platform != "win32":
    raise unittest.SkipTest("the Windows (Tk) mini bar; the Mac mini bar is MiniBarPanel.swift")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import minibar


class ReplyRecovery(unittest.TestCase):
    def setUp(self):
        self.bar = minibar.MiniBar(Mock())

    def test_stale_transport_errors_and_eof_stay_in_the_original_queue(self):
        for error, kind in ((urllib.error.HTTPError("fixture", 423, "Locked", {}, None), "locked"),
                            (OSError("synthetic transport failure"), "text")):
            with self.subTest(kind=kind):
                previous = queue.Queue()
                with patch.object(minibar, "_req", side_effect=error):
                    self.bar._stream({"q": "old fixture question"}, previous)
                self.assertEqual(previous.get_nowait()[0], kind)
                self.assertEqual(previous.get_nowait()[0], "done")
                self.assertTrue(self.bar.q.empty())

    def test_legacy_plain_text_stream_retains_chunk_order_and_done(self):
        response = io.BytesIO(b"One\nTwo")
        response.headers = {"Content-Type": "text/plain"}
        with patch.object(minibar, "_req", return_value=response):
            self.bar._stream({"q": "fixture question"}, self.bar.q)
        self.assertEqual([self.bar.q.get_nowait() for _ in range(4)],
                         [("kind", "chat", {}), ("text", "One\n", True),
                          ("text", "Two", False), ("done", None, None)])

    def test_delayed_unlock_never_replays_in_a_different_bar(self):
        original = self.bar.q
        self.bar.last_q = "original fixture question"
        with patch.object(minibar.threading, "Thread") as thread:
            self.bar._unlock()
            complete_unlock = thread.call_args.kwargs["target"]
        self.bar.q = queue.Queue()
        self.bar.last_q = "new fixture question"
        with patch.object(minibar, "_req", return_value=io.BytesIO(b'{"unlocked":true}')):
            complete_unlock()
        self.assertEqual(original.get_nowait(), ("retry", "original fixture question", None))
        self.assertTrue(self.bar.q.empty())

    def test_unlock_completion_only_retries_in_a_visible_bar(self):
        self.bar.w = Mock()
        self.bar.send = Mock()
        for visible in (False, True):
            self.bar.w.winfo_viewable.return_value = visible
            self.bar.q.put(("retry", "fixture question", None))
            self.bar._pump()
            if visible:
                self.bar.send.assert_called_once_with("fixture question")
            else:
                self.bar.send.assert_not_called()


if __name__ == "__main__":
    unittest.main()


class Launcher(unittest.TestCase):
    """The launcher list in the Windows bar: Enter and Ctrl+1-9 run rows, and nothing runs for stale text."""

    def setUp(self):
        self.bar = minibar.MiniBar(Mock())
        self.bar.w = Mock()
        self.bar.out = Mock(winfo_ismapped=Mock(return_value=False))
        self.bar.entry = Mock(get=Mock(return_value="2*21"))
        self.bar.hide = Mock()
        self.bar.send = Mock()
        self.bar.items_for = "2*21"
        self.bar.items = [{"id": "calc:2*21", "kind": "calc", "title": "42", "action": {"type": "copy", "text": "42"}},
                          {"id": "ask", "kind": "ask", "title": "Ask", "action": {"type": "ask", "q": "2*21"}}]

    def test_enter_runs_the_selected_row(self):
        with patch.object(minibar, "_post_quietly"):
            self.bar._enter()
        self.bar.root.clipboard_append.assert_called_once_with("42")
        self.bar.hide.assert_called_once()

    def test_ask_row_sends_the_typed_question(self):
        with patch.object(minibar, "_post_quietly"):
            self.bar._run(1)
        self.bar.send.assert_called_once_with(None)

    def test_enter_waits_for_the_list_of_the_final_text(self):
        self.bar.items_for = "2*2"
        with patch.object(self.bar, "_search_now") as search:
            self.bar._enter()
        self.assertTrue(self.bar.enter_pending)
        search.assert_called_once()
        self.bar.root.clipboard_append.assert_not_called()

    def test_nothing_runs_while_an_answer_is_shown(self):
        self.bar.out.winfo_ismapped.return_value = True
        self.bar._run(0)
        self.bar.root.clipboard_append.assert_not_called()
