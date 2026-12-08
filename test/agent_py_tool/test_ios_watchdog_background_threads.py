#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""看门狗日志保留其它线程的代表栈，并写进 ANR 提示词。"""

import json
import unittest

from tools.crash_log_parser_tool import crash_log_parser
from workflows.anr_freeze_workflow import _build_anr_prompt


_SAMPLE = """\
OS Version: iPhone OS 17.0 (21A)
Exception Type: SIGKILL
Termination Reason: exhausted real (wall clock) time allowance of 10.00 seconds
WatchdogEvent: scene-update
Thread 0 Crashed:
0 libsystem_kernel.dylib  ___ulock_wait
1 BaiduBoxApp  -[FeedDict objectForKey:]
Thread 1 Stack Frames Same as Thread-0:
Thread 2:
0 libsystem_kernel.dylib  ___psynch_cvwait
1 BaiduBoxApp  cybermedia::playercore::DemuxerElement::read_thread()
Thread 3 Stack Frames Same as Thread-2:
Thread 4 Stack Frames Same as Thread-3:
"""


class TestIosWatchdogBackgroundThreads(unittest.TestCase):
    """主线程之外的播放线程不能被解析丢掉。"""

    def test_keeps_representative_background_stack(self):
        """相同栈合并计数，read_thread 仍留在代表线程里。"""
        out = json.loads(crash_log_parser(_SAMPLE))
        threads = out["threads"]
        self.assertGreaterEqual(len(threads), 2)
        self.assertTrue(threads[0]["is_crash_thread"])
        self.assertEqual(threads[0]["name"], "same_stack_count=2")
        background = threads[1]
        self.assertFalse(background["is_crash_thread"])
        self.assertEqual(background["thread_index"], 2)
        self.assertEqual(background["name"], "same_stack_count=3")
        functions = " ".join(frame["function"] for frame in background["frames"])
        self.assertIn("DemuxerElement::read_thread", functions)

    def test_anr_prompt_requires_thread_creation_check(self):
        """ANR 提示词要求核对线程数量，并带上后台栈。"""
        parsed = json.loads(crash_log_parser(_SAMPLE))
        text = _build_anr_prompt(parsed, {}, {}, log_kind="watchdog", problem={})
        self.assertIn("DemuxerElement::read_thread", text)
        self.assertIn("顶层帧只说明主线程卡在哪里", text)
        self.assertIn("不要再向用户索要全线程日志", text)
        self.assertIn("ThreadPool::submit", text)
        self.assertIn("dispatch_sync(dispatch_get_main_queue", text)
        self.assertIn("不要把类名写成 field", text)
        self.assertIn("不算收紧上限", text)
        self.assertIn("next_action.kind 为 propose_fix", text)


if __name__ == "__main__":
    unittest.main()
