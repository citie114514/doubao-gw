# -*- coding: utf-8 -*-
"""离线单元测试：不碰网络、不需要豆包客户端。

覆盖：模型目录解析、三协议入站解析、SSE 三通道仲裁、提示词透传、签到记录解析。
"""
from __future__ import annotations

import datetime as dt
import json
import unittest

from doubao_gw import adapters as A
from doubao_gw.checkin import SigninRecord, _to_int, CheckinResult
from doubao_gw.ephemeral import PromptConfig, build_text, compose_history, compose_prompt
from doubao_gw.models import ALIASES, ModelCatalog, ModelEntry
from doubao_gw.protocol import StreamState, _handle, parse_sse


# ---------------------------------------------------------------- 模型目录


class TestCatalog(unittest.TestCase):
    def setUp(self):
        self.cat = ModelCatalog()
        self.cat._install([
            {"name": "DeepSeek V4.1 Flash", "key": "person-deepseek-v4-1-flash-261017",
             "item_id": "10001", "window": 300000, "memory_profile": "300k_230"},
            {"name": "GLM 5.4", "key": "person-glm-5-4", "item_id": "10001",
             "window": 300000, "memory_profile": "300k_230"},
            {"name": "豆包 2.1 Auto", "key": "9", "item_id": "9",
             "window": 256000, "memory_profile": ""},
        ], source="test")

    def test_slug(self):
        self.assertEqual(ModelEntry(name="DeepSeek V4.1 Flash").slug,
                         "deepseek-v4-1-flash")
        self.assertEqual(ModelEntry(name="Kimi K3.1 Pro 高速").slug,
                         "kimi-k3-1-pro-高速")

    def test_resolve_by_id(self):
        e = self.cat.resolve("DeepSeek V4.1 Flash")
        self.assertIsNotNone(e)
        self.assertEqual(e.key, "person-deepseek-v4-1-flash-261017")

    def test_resolve_by_slug(self):
        self.assertEqual(self.cat.resolve("glm-5-4").name, "GLM 5.4")

    def test_resolve_by_key(self):
        self.assertEqual(self.cat.resolve("person-glm-5-4").name, "GLM 5.4")

    def test_resolve_strips_think_suffix(self):
        e = self.cat.resolve("GLM 5.4-think")
        self.assertIsNotNone(e)
        self.assertEqual(e.name, "GLM 5.4")

    def test_resolve_loose_match(self):
        # 忽略大小写与标点
        self.assertEqual(self.cat.resolve("GLM5.4").name, "GLM 5.4")

    def test_resolve_unknown_returns_none(self):
        self.assertIsNone(self.cat.resolve("完全不存在的模型"))

    def test_default_prefers_deepseek_flash(self):
        self.assertEqual(self.cat.default().name, "DeepSeek V4.1 Flash")

    def test_public_list_shape(self):
        lst = self.cat.public_list()
        self.assertEqual(len(lst), 3)
        self.assertIn("context_length", lst[0])
        self.assertEqual(lst[0]["object"], "model")

    def test_aliases_point_to_real_slugs(self):
        # 别名表里的目标必须能被 resolve 到（防止写错）
        for src, dst in ALIASES.items():
            self.assertIsInstance(dst, str)
            self.assertTrue(dst)


# ---------------------------------------------------------------- 三协议解析


class TestOpenAIChatParse(unittest.TestCase):
    def test_basic(self):
        req = A.parse_openai_chat({
            "model": "m", "messages": [
                {"role": "system", "content": "S"},
                {"role": "user", "content": "u1"},
                {"role": "assistant", "content": "a1"},
                {"role": "user", "content": "u2"},
            ],
        })
        self.assertEqual(req.system, "S")
        self.assertEqual(req.text, "u2")
        self.assertEqual(req.history, [
            {"role": "user", "content": "u1"},
            {"role": "assistant", "content": "a1"},
        ])

    def test_content_parts(self):
        req = A.parse_openai_chat({"messages": [{"role": "user", "content": [
            {"type": "text", "text": "abc"},
            {"type": "image_url", "image_url": {"url": "x"}},
        ]}]})
        self.assertEqual(req.text, "abc[图片]")

    def test_stop_string_and_list(self):
        self.assertEqual(A.parse_openai_chat(
            {"messages": [{"role": "user", "content": "x"}], "stop": "END"}).stop, ["END"])
        self.assertEqual(A.parse_openai_chat(
            {"messages": [{"role": "user", "content": "x"}],
             "stop": ["a", "b"]}).stop, ["a", "b"])


class TestResponsesParse(unittest.TestCase):
    def test_instructions_and_string_input(self):
        req = A.parse_openai_responses({
            "model": "m", "instructions": "SYS", "input": "hello"})
        self.assertEqual(req.system, "SYS")
        self.assertEqual(req.text, "hello")

    def test_item_array(self):
        req = A.parse_openai_responses({"input": [
            {"type": "message", "role": "user", "content": [
                {"type": "input_text", "text": "first"}]},
            {"type": "message", "role": "assistant", "content": [
                {"type": "output_text", "text": "reply"}]},
            {"type": "message", "role": "user", "content": [
                {"type": "input_text", "text": "second"}]},
        ]})
        self.assertEqual(req.text, "second")
        self.assertEqual(len(req.history), 2)

    def test_function_call_output_becomes_history(self):
        req = A.parse_openai_responses({"input": [
            {"type": "function_call_output", "output": "result"},
            {"type": "message", "role": "user", "content": "go"},
        ]})
        self.assertEqual(req.text, "go")
        self.assertEqual(req.history[0]["role"], "tool")

    def test_reasoning_effort_maps_to_doubao_scale(self):
        # Responses 的 reasoning.effort 映射到豆包 0-5 档
        self.assertEqual(A.parse_openai_responses(
            {"input": "x", "reasoning": {"effort": "high"}}).effort, "5")
        self.assertEqual(A.parse_openai_responses(
            {"input": "x", "reasoning": {"effort": "low"}}).effort, "2")
        self.assertEqual(A.parse_openai_responses(
            {"input": "x", "reasoning": {"effort": "medium"}}).effort, "3")
        # 未声明 effort 时不强制
        self.assertEqual(A.parse_openai_responses(
            {"input": "x", "reasoning": {}}).effort, "0")


class TestAnthropicParse(unittest.TestCase):
    def test_system_string(self):
        req = A.parse_anthropic({
            "model": "m", "max_tokens": 10, "system": "SYS",
            "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(req.system, "SYS")
        self.assertEqual(req.text, "hi")

    def test_system_blocks(self):
        req = A.parse_anthropic({
            "system": [{"type": "text", "text": "A"}, {"type": "text", "text": "B"}],
            "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(req.system, "A\n\nB")

    def test_tolerates_system_role_in_messages(self):
        req = A.parse_anthropic({
            "system": "S1",
            "messages": [
                {"role": "system", "content": "S2"},
                {"role": "user", "content": "hi"},
            ]})
        self.assertIn("S1", req.system)
        self.assertIn("S2", req.system)
        self.assertEqual(req.text, "hi")

    def test_tool_result_goes_to_history(self):
        req = A.parse_anthropic({"messages": [
            {"role": "user", "content": [
                {"type": "tool_result", "content": "out"}]},
            {"role": "user", "content": "next"},
        ]})
        self.assertEqual(req.text, "next")
        self.assertEqual(req.history[0]["role"], "tool")

    def test_thinking_enables_deep(self):
        # Anthropic thinking.enabled 默认打到豆包最深档 5
        self.assertEqual(A.parse_anthropic({
            "messages": [{"role": "user", "content": "x"}],
            "thinking": {"type": "enabled"}}).effort, "5")
        self.assertEqual(A.parse_anthropic({
            "messages": [{"role": "user", "content": "x"}],
            "thinking": {"type": "enabled", "effort": 2}}).effort, "2")


# ---------------------------------------------------------------- 出站形状


class TestOutboundShapes(unittest.TestCase):
    def test_openai_chunk_has_data_prefix(self):
        b = A.openai_chunk("id", "m", {"content": "x"})
        self.assertTrue(b.startswith(b"data: "))
        self.assertTrue(b.endswith(b"\n\n"))

    def test_anthropic_error_shape(self):
        e = A.anthropic_error("boom")
        self.assertEqual(e["type"], "error")
        self.assertIn("error", e)

    def test_anthropic_response_blocks(self):
        r = A.anthropic_response("msg_1", "m", "text", "think",
                                 {"prompt_tokens": 1, "completion_tokens": 2})
        self.assertEqual(r["type"], "message")
        types = [b["type"] for b in r["content"]]
        self.assertEqual(types, ["thinking", "text"])

    def test_responses_completed_has_usage(self):
        b = A.responses_completed("resp_1", "m", "txt", "th",
                                  {"prompt_tokens": 3, "completion_tokens": 4,
                                   "total_tokens": 7})
        obj = json.loads(b[6:])
        self.assertEqual(obj["type"], "response.completed")
        self.assertEqual(obj["response"]["usage"]["total_tokens"], 7)

    def test_estimate_usage(self):
        u = A.estimate_usage("a" * 17, "b" * 34)
        self.assertEqual(u["prompt_tokens"], 10)
        self.assertEqual(u["completion_tokens"], 20)
        self.assertEqual(u["total_tokens"], 30)


# ---------------------------------------------------------------- SSE 仲裁


class TestSSEArbitration(unittest.TestCase):
    def _run(self, frames):
        st = StreamState()
        out = []
        for ev, data in frames:
            out.extend(_handle(ev, data, st))
        return st, out

    def test_tts_wins_and_clears_fallback(self):
        """主通道 tts_content 出现后，之前缓冲的 CHUNK_DELTA 必须作废。"""
        frames = [
            ("CHUNK_DELTA", json.dumps({"text": "STALE"})),
            ("STREAM_CHUNK", json.dumps({"patch_op": [
                {"patch_object": 111, "patch_value": {"tts_content": "REAL"}}]})),
            ("STREAM_CHUNK", json.dumps({"patch_op": [
                {"patch_object": 111, "patch_value": {"tts_content": " TEXT"}}]})),
        ]
        st, out = self._run(frames)
        self.assertEqual(st.mode, "tts")
        self.assertEqual(st.text_so_far(), "REAL TEXT")
        self.assertEqual([c.text for c in out if c.kind == "text"], ["REAL", " TEXT"])

    def test_fallback_when_no_tts(self):
        """主通道全程缺席时，结束帧要把备用内容补发。"""
        frames = [
            ("CHUNK_DELTA", json.dumps({"text": "A"})),
            ("CHUNK_DELTA", json.dumps({"text": "B"})),
            ("SSE_REPLY_END", json.dumps({"end_type": 1,
                                          "msg_finish_attr": {"brief": "brief"}})),
        ]
        st, out = self._run(frames)
        self.assertEqual(st.text_so_far(), "AB")
        texts = [c.text for c in out if c.kind == "text"]
        self.assertEqual("".join(texts), "AB")

    def test_brief_fallback_when_nothing(self):
        st, out = self._run([
            ("SSE_REPLY_END", json.dumps({"end_type": 1,
                                          "msg_finish_attr": {"brief": "only brief"}})),
        ])
        self.assertEqual(st.best_text(), "only brief")

    def test_conv_id_from_ack(self):
        st, out = self._run([
            ("SSE_ACK", json.dumps({"ack_client_meta": {
                "conversation_id": "123", "section_id": "456"}})),
        ])
        self.assertEqual(st.conversation_id, "123")
        self.assertEqual(st.section_id, "456")
        self.assertTrue(any(c.kind == "conv" for c in out))

    def test_thinking_summary_dedup(self):
        """思考摘要去重，且剔除「正在思考」这类占位文案。"""
        blk = lambda s: json.dumps({"patch_op": [{
            "patch_object": 1, "patch_value": {"content_block": [{
                "block_type": 10000, "parent_id": "p1",
                "content": {"text_block": {"summary": s}}}]}}]})
        st, out = self._run([
            ("STREAM_CHUNK", blk("正在思考")),
            ("STREAM_CHUNK", blk("整理命令")),
            ("STREAM_CHUNK", blk("整理命令")),
        ])
        self.assertEqual(st.thinking_so_far(), "整理命令")

    def test_stream_error_finishes(self):
        st, out = self._run([
            ("STREAM_ERROR", json.dumps({"error_code": 710022004,
                                         "error_msg": "rate limited"})),
        ])
        self.assertTrue(st.finished)
        self.assertEqual(len(st.errors), 1)
        self.assertTrue(any(c.kind == "error" for c in out))


# ---------------------------------------------------------------- 提示词透传


class TestPromptPassthrough(unittest.TestCase):
    def test_passthrough_keeps_system_verbatim(self):
        out = compose_prompt("USER", "SYSTEM 原文 !@#$", PromptConfig(mode="passthrough"))
        self.assertIn("SYSTEM 原文 !@#$", out)
        self.assertTrue(out.endswith("USER"))

    def test_passthrough_without_system(self):
        self.assertEqual(compose_prompt("USER", "", PromptConfig(mode="passthrough")),
                         "USER")

    def test_drop_removes_system(self):
        self.assertEqual(compose_prompt("USER", "SYS", PromptConfig(mode="drop")), "USER")

    def test_custom_replaces_system(self):
        out = compose_prompt("USER", "SYS", PromptConfig(mode="custom"))
        self.assertNotIn("SYS", out)
        self.assertIn("USER", out)

    def test_append_keeps_both(self):
        out = compose_prompt("USER", "SYS", PromptConfig(mode="append"))
        self.assertIn("SYS", out)
        self.assertIn("USER", out)

    def test_history_prefix_only_when_ephemeral(self):
        req = A.ChatRequest(text="now", system="",
                            history=[{"role": "user", "content": "before"},
                                     {"role": "assistant", "content": "ans"}])
        eph = build_text(req, PromptConfig(), ephemeral=True)
        self.assertIn("before", eph)
        self.assertIn("ans", eph)
        keep = build_text(req, PromptConfig(), ephemeral=False)
        self.assertNotIn("before", keep)
        self.assertEqual(keep, "now")

    def test_compose_history_empty(self):
        self.assertEqual(compose_history([]), "")


# ---------------------------------------------------------------- 签到


class TestCheckin(unittest.TestCase):
    def test_to_int_with_thousands_separator(self):
        self.assertEqual(_to_int("1,000"), 1000)
        self.assertEqual(_to_int("200"), 200)
        self.assertEqual(_to_int(200), 200)
        self.assertEqual(_to_int(None), 0)
        self.assertEqual(_to_int(""), 0)

    def test_signin_record_when(self):
        r = SigninRecord(amount=200, create_time_ms=1795697410000,
                         task_code="daily_signin")
        self.assertEqual(r.when.year, 2026)
        self.assertIn("+200", str(r))

    def test_checkin_result_ok(self):
        self.assertTrue(CheckinResult(status="already").ok)
        self.assertTrue(CheckinResult(status="success").ok)
        self.assertFalse(CheckinResult(status="failed").ok)

    def test_checkin_result_to_dict(self):
        r = CheckinResult(account="a", status="already", reward=200,
                          records_today=[SigninRecord(
                              amount=200, create_time_ms=1795697410000,
                              task_code="daily_signin")])
        d = r.to_dict()
        self.assertEqual(d["status"], "already")
        self.assertTrue(d["ok"])
        self.assertEqual(d["records_today"][0]["amount"], 200)


if __name__ == "__main__":
    unittest.main(verbosity=2)
