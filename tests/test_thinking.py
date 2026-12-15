import json
import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, SystemMessage, ToolMessage
from langchain_openai import ChatOpenAI
from openai.types.chat import ChatCompletion
from openai.types.chat.parsed_chat_completion import ParsedChatCompletion
from pydantic import BaseModel

from fireflyccw.cli import reply_text
from fireflyccw.conversation.store import ConversationStore
from fireflyccw.runtime import FireflyChatOpenAI, make_model
from fireflyccw.thinking import (
    MAX_REASONING, MAX_STEPS, ThinkParser, ThinkingStream, bounded_thinking,
    message_parts, normalize_reasoning_text, provider_reasoning, safe_detail, split_thinking, tool_result, tool_step,
)


class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.model = FireflyChatOpenAI(model="test-model", api_key="test-key")

    def response(self, field):
        return {
            "id": "completion-test", "object": "chat.completion", "created": 0, "model": "test-model",
            "choices": [{"index": 0, "finish_reason": "stop", "logprobs": None, "message": {
                "role": "assistant", "content": "最终回复", "refusal": None,
                field: "提供商推理",
                "tool_calls": [{"id": "call-1", "type": "function", "function": {
                    "name": "read_file", "arguments": '{"file_path": "/note.txt"}',
                }}],
            }}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 7, "total_tokens": 12},
        }

    def test_result_preserves_base_conversion_and_typed_sdk_extras(self):
        for field in ("reasoning_content", "reasoning"):
            raw = self.response(field)
            for response in (raw, ChatCompletion.model_validate(raw)):
                with self.subTest(field=field, typed=not isinstance(response, dict)):
                    actual = self.model._create_chat_result(response)
                    expected = ChatOpenAI._create_chat_result(self.model, response)
                    message = actual.generations[0].message
                    self.assertEqual(message.additional_kwargs.pop("reasoning_content"), "提供商推理")
                    self.assertEqual(actual, expected)

        class Parsed(BaseModel):
            answer: str

        raw = self.response("reasoning")
        raw["choices"][0]["message"]["parsed"] = {"answer": "ok"}
        raw["choices"][0]["message"]["refusal"] = "refusal-text"
        response = ParsedChatCompletion[Parsed].model_validate(raw)
        result = self.model._create_chat_result(response).generations[0].message
        self.assertEqual(result.additional_kwargs["parsed"], Parsed(answer="ok"))
        self.assertEqual(result.additional_kwargs["refusal"], "refusal-text")
        self.assertEqual(result.additional_kwargs["reasoning_content"], "提供商推理")

    def test_responses_reasoning_dicts_and_lists_are_public_text_only(self):
        for value, expected in [
            ({"type": "reasoning", "summary": [
                {"type": "summary_text", "text": "摘要一"},
                {"type": "summary_text", "text": "摘要二"},
            ], "encrypted_content": "PRIVATE"}, "摘要一摘要二"),
            ([{"thinking": "思考"}, {"reasoning": "推理"}, {"text": "文本", "data": "PRIVATE"}],
             "思考推理文本"),
        ]:
            message = AIMessage(content="答案", additional_kwargs={"reasoning": value})
            self.assertEqual(message.additional_kwargs["reasoning"], value)
            raw = self.response("reasoning")
            raw["choices"][0]["message"]["reasoning"] = value
            result = self.model._create_chat_result(raw).generations[0].message
            self.assertEqual(result.additional_kwargs["reasoning_content"], expected)

        opaque = AIMessage(content="答案", additional_kwargs={
            "reasoning": {"encrypted_content": "PRIVATE", "signature": "PRIVATE", "data": "PRIVATE"},
        })
        self.assertEqual(message_parts(opaque), ("", "答案"))

    def test_stream_reasoning_and_tool_usage_preserved(self):
        for field in ("reasoning_content", "reasoning"):
            chunks = [
                {"choices": [{"delta": {"role": "assistant", "content": "", field: "先想"}, "index": 0}]},
                {"choices": [{"delta": {"content": "答案", field: "再答", "tool_calls": [
                    {"index": 0, "id": "call-1", "type": "function",
                     "function": {"name": "read_file", "arguments": '{"file_path":"/x"}'}},
                ]}, "index": 0, "finish_reason": "tool_calls"}]},
                {"choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 7, "total_tokens": 12}},
            ]
            merged = None
            for raw in chunks:
                generation = self.model._convert_chunk_to_generation_chunk(raw, AIMessageChunk, None)
                baseline = ChatOpenAI._convert_chunk_to_generation_chunk(self.model, raw, AIMessageChunk, None)
                copy = generation.model_copy(deep=True)
                copy.message.additional_kwargs.pop("reasoning_content", None)
                self.assertEqual(copy, baseline)
                merged = generation.message if merged is None else merged + generation.message
            self.assertEqual(merged.additional_kwargs["reasoning_content"], "先想再答")
            self.assertEqual(merged.content, "答案")
            self.assertEqual(merged.tool_calls[0]["args"], {"file_path": "/x"})
            self.assertEqual(merged.usage_metadata["total_tokens"], 12)
        self.assertIsNone(self.model._convert_chunk_to_generation_chunk(
            {"choices": [{"delta": None}]}, AIMessageChunk, None,
        ))
        self.assertIsNone(self.model._convert_chunk_to_generation_chunk(
            {"type": "content.delta"}, AIMessageChunk, None,
        ))
        wrapped = self.model._convert_chunk_to_generation_chunk(
            {"chunk": {"choices": [{"delta": {"reasoning": "wrapped"}}]}}, AIMessageChunk, None,
        )
        self.assertEqual(wrapped.message.additional_kwargs["reasoning_content"], "wrapped")
        empty = self.model._convert_chunk_to_generation_chunk(
            {"chunk": None, "usage": {"prompt_tokens": 1, "completion_tokens": 0, "total_tokens": 1}},
            AIMessageChunk, None,
        )
        self.assertEqual(empty.message.content, "")
        with self.assertRaises(ValueError):
            self.model._convert_chunk_to_generation_chunk(
                {"choices": [None]}, AIMessageChunk, None,
            )
        with self.assertRaises(ValueError):
            self.model._create_chat_result({"choices": None})
        with self.assertRaises(ValueError):
            self.model._create_chat_result({"choices": [{"index": 0}]})

    def test_system_and_developer_both_use_subclass(self):
        messages = [SystemMessage(content="rules"), HumanMessage(content="hello")]
        for role in ("system", "developer"):
            model = make_model("chat", settings={
                "FIREFLY_PROVIDER": "openai", "FIREFLY_MODEL": "test-model",
                "OPENAI_API_KEY": "test-key", "FIREFLY_OPENAI_SYSTEM_ROLE": role,
            })
            self.assertIsInstance(model, FireflyChatOpenAI)
            payload = model._get_request_payload(messages)
            self.assertEqual(payload["messages"][0]["role"], role)
            self.assertEqual(messages[0].type, "system")
            if role == "developer":
                self.assertIs(model.use_responses_api, False)

    def test_system_multi_text_blocks_flattened_for_openai_compat(self):
        blocks = [
            {"type": "text", "text": "你是流萤"},
            {"type": "text", "text": "\n\n## 技能说明"},
            {"type": "text", "text": "【当前时间参考】2026-12-15"},
        ]
        system_msg = SystemMessage(content=list(blocks))
        human_msg = HumanMessage(content=[
            {"type": "text", "text": "看图"},
            {"type": "image_url", "image_url": {"url": "https://example.com/a.png"}},
        ])
        for role in ("system", "developer"):
            model = make_model("chat", settings={
                "FIREFLY_PROVIDER": "openai", "FIREFLY_MODEL": "deepseek-r1:7b",
                "OPENAI_API_KEY": "ollama", "FIREFLY_OPENAI_SYSTEM_ROLE": role,
            })
            payload = model._get_request_payload([system_msg, human_msg])
            self.assertEqual(payload["messages"][0]["role"], role)
            self.assertEqual(
                payload["messages"][0]["content"],
                "你是流萤\n\n## 技能说明\n\n【当前时间参考】2026-12-15",
            )
            self.assertIsInstance(payload["messages"][1]["content"], list)
            self.assertEqual(system_msg.content, blocks)

        # Single text block list also flattens to string.
        single_payload = self.model._get_request_payload([
            SystemMessage(content=[{"type": "text", "text": "单块提示"}]),
            HumanMessage(content="hi"),
        ])
        self.assertEqual(single_payload["messages"][0]["content"], "单块提示")

        # Blocks with extra metadata (e.g. cache_control) are left untouched.
        cached_blocks = [
            {"type": "text", "text": "A", "cache_control": {"type": "ephemeral"}},
            {"type": "text", "text": "B"},
        ]
        cached_payload = self.model._get_request_payload([
            SystemMessage(content=cached_blocks),
            HumanMessage(content="hi"),
        ])
        self.assertEqual(cached_payload["messages"][0]["content"], cached_blocks)


class ThinkingTests(unittest.TestCase):
    def test_reasoning_heading_heuristic(self):
        for sentence, heading in [("Done.", "**Next step**"), ("完成。", "**下一步**"),
                                  ("Ready!", "**Draw**"), ("Why?", "**Inspect**")]:
            expected = sentence + "\n\n" + heading
            self.assertEqual(normalize_reasoning_text(sentence + heading), expected)
            self.assertEqual(normalize_reasoning_text(expected), expected)
        for text in [
            "摘要一摘要二", "**foo** and **bar**", "**A** **B**", "**A**\n**B**",
            "I used **SVG**to draw", "**Step 1**Doing work**Step 2**More work",
            "Done.**lowercase**", "left****right", "****", "**A**\n****\n**B**", "**A****B",
        ]:
            with self.subTest(text=text):
                self.assertEqual(normalize_reasoning_text(text), text)

    def test_reasoning_preserves_code_but_separates_surrounding_headings(self):
        for code in ["`**A****B**`", "``x ` Done.**Next**``", "```md\n**A****B**\n```",
                     "~~~text\nDone.**Next**\n~~~"]:
            with self.subTest(code=code):
                text = f"{code}\n**C****D**"
                self.assertEqual(normalize_reasoning_text(text), f"{code}\n**C**\n\n**D**")

    def test_reasoning_headings_in_summary_and_native_blocks(self):
        summary = [{"type": "summary_text", "text": text} for text in ("**A**", "**B**")]
        expected = "**A**\n\n**B**"
        block = {"type": "reasoning", "summary": summary}
        self.assertEqual(provider_reasoning({"reasoning": block}), expected)
        self.assertEqual(provider_reasoning({"reasoning": summary}), expected)
        self.assertEqual(message_parts(AIMessage(content=[block])), (expected, ""))
        message = AIMessage(content=[
            {"type": "thinking", "thinking": "**A**"},
            {"type": "reasoning", "reasoning": "**B**"},
            {"type": "text", "text": "**A****B**"},
        ])
        self.assertEqual(message_parts(message), (expected, "**A****B**"))

    def test_stream_reasoning_heading_boundaries(self):
        separated = "**A**\n\n**B**"
        for chunks, expected in [
            (("**A**", "**B**"), separated),
            (("**A*", "***B**"), separated),
            (list("**A****B**"), separated),
            (list("Done.**Next**"), "Done.\n\n**Next**"),
            (list("正在核对"), "正在核对"),
            (("先想", "再答"), "先想再答"),
            (("```md\n", "**A****B**", "\n```"), "```md\n**A****B**\n```"),
            (("`", "**A****B**", "`"), "`**A****B**`"),
        ]:
            with self.subTest(chunks=chunks):
                stream = ThinkingStream()
                for chunk in chunks:
                    message = AIMessageChunk(id="turn", content="", additional_kwargs={"reasoning_content": chunk})
                    stream.consume("messages", (message, {"langgraph_node": "model"}))
                raw = "".join(chunks)
                self.assertEqual(stream.reasoning, expected)
                self.assertEqual(stream.snapshot()["reasoning"], expected)
                stream.consume("updates", {"model": {"messages": [
                    AIMessage(id="turn", content=f"<think>{raw}</think>answer"),
                ]}})
                stream.finish()
                self.assertEqual(stream.snapshot()["reasoning"], expected)
                self.assertEqual(stream.content, "answer")

    def test_legacy_reasoning_headings_stay_bounded(self):
        headings = ["**Preparing pelican.html**", "**Planning pelican SVG scene**", "**Defining pelican bike motion**"]
        raw, expected = "".join(headings), "\n\n".join(headings)
        self.assertEqual(provider_reasoning({"reasoning_content": raw}), expected)
        stream = ThinkingStream()
        stream.reasoning = raw
        self.assertEqual(stream.snapshot()["reasoning"], expected)
        self.assertEqual(bounded_thinking({"reasoning": raw})["reasoning"], expected)
        full = bounded_thinking({"reasoning": raw.ljust(MAX_REASONING, "x")})
        self.assertTrue(full["reasoning"].startswith(expected))
        self.assertEqual(len(full["reasoning"]), MAX_REASONING)

    def test_tags_at_every_boundary(self):
        text = "开头<think>先考虑\n再核对</think>结论<think>补充</think>。"
        for cut in range(len(text) + 1):
            parser = ThinkParser()
            parts = [parser.feed(text[:cut]), parser.feed(text[cut:]), parser.finish()]
            self.assertEqual("".join(p[0] for p in parts), "先考虑\n再核对补充")
            self.assertEqual("".join(p[1] for p in parts), "开头结论。")
        parser = ThinkParser()
        parts = [parser.feed(char) for char in text] + [parser.finish()]
        self.assertEqual("".join(p[1] for p in parts), "开头结论。")

    def test_unclosed_nested_case_and_plain_text(self):
        for text, expected in [
            ("<think>不能进正文", ("不能进正文", "")),
            ("答复<think>尚未结束</thi", ("尚未结束", "答复")),
            ("<THINK>外<think>内</think>外</THINK>答", ("外内外", "答")),
            ("2 < 3", ("", "2 < 3")),
            ("末尾 <", ("", "末尾 <")),
        ]:
            self.assertEqual(split_thinking(text), expected)
        self.assertEqual(reply_text({"messages": [
            AIMessage(content="<think>秘密</think>过渡", tool_calls=[
                {"id": "call", "name": "ls", "args": {}},
            ]),
            ToolMessage(content="绝不当成答案", tool_call_id="call"),
            AIMessage(content="<think>分析</think>干净回复"),
        ]}), "干净回复")

    def test_native_blocks_and_opaque_blocks(self):
        message = AIMessage(content=[
            {"type": "thinking", "thinking": "甲", "signature": "PRIVATE"},
            {"type": "reasoning", "reasoning": "乙"},
            {"type": "reasoning", "summary": [{"type": "summary_text", "text": "丙"}],
             "encrypted_content": "PRIVATE"},
            {"type": "redacted_thinking", "data": "PRIVATE"},
            {"type": "text", "text": "<think>丁</think>答案"},
        ], additional_kwargs={"reasoning_content": "甲乙丙"})
        self.assertEqual(message_parts(message), ("甲乙丙", "<think>丁</think>答案"))
        self.assertEqual(reply_text({"messages": [message]}), "答案")
        self.assertEqual(reply_text({"messages": [AIMessage(content=[
            {"type": "text", "text": "第一段"}, {"type": "text", "text": "第二段"},
        ])]}), "第一段\n第二段")

    def test_project_overview_step_label_and_path(self):
        for args, expected in (({}, "/"), ({"path": ""}, "/"), ({"path": "/可用文献"}, "/可用文献")):
            with self.subTest(args=args):
                step = tool_step({"id": "overview", "name": "project_overview", "args": args})
                self.assertEqual(step["label"], "查看项目结构")
                self.assertEqual(step["detail"], expected)

    def test_tool_summaries_do_not_copy_payloads(self):
        secret = "sk-secret-key"
        for name in ("write_file", "edit_file", "revise_document", "draft_document",
                     "write_todos", "task", "unknown"):
            step = tool_step({"id": "call", "name": name, "args": {
                "file_path": "/docs/note.md", "content": secret * 1000,
                "old_string": secret, "new_string": secret, "description": secret,
                "edits": [{"quote": secret, "replacement": secret}],
                "blocks": [{"text": secret}], "todos": [{"content": secret}],
                "api_key": secret, "subagent_type": "general-purpose",
            }})
            self.assertNotIn(secret, json.dumps(step))
            self.assertLessEqual(len(step["detail"]), 180)
        detail = safe_detail("上海 api_key=sk-sensitive Bearer TOPSECRET " + "A" * 200)
        self.assertNotIn("sensitive", detail)
        self.assertNotIn("TOPSECRET", detail)
        self.assertNotIn("A" * 40, detail)
        self.assertEqual(tool_result(ToolMessage(content=secret * 1000, tool_call_id="x")),
                         ("done", "已完成"))
        self.assertEqual(tool_result(ToolMessage(content=secret, status="error", tool_call_id="x")),
                         ("error", "执行失败"))
        self.assertEqual(tool_result(ToolMessage(content='{"saved":false}', tool_call_id="x")),
                         ("error", "执行失败"))

    def test_accumulator_reconciles_turns_and_ignores_other_nodes(self):
        stream = ThinkingStream()
        stream.consume("messages", (AIMessageChunk(content="内部摘要", id="summary"),
                                    {"langgraph_node": "SummarizationMiddleware.before_model"}))
        stream.consume("messages", (ToolMessage(content="工具原文", tool_call_id="call"),
                                    {"langgraph_node": "tools"}))
        for text in ("<thi", "nk>分析", "</think>先查文件"):
            stream.consume("messages", (AIMessageChunk(content=text, id="first"), {"langgraph_node": "model"}))
        call = {"id": "call", "name": "read_file", "args": {"file_path": "/file.md"}}
        self.assertTrue(stream.consume("updates", {"model": {"messages": [
            AIMessage(id="first", content="<think>分析</think>先查文件", tool_calls=[call]),
        ]}}))
        self.assertEqual(stream.content, "")
        self.assertTrue(stream.consume("updates", {"tools": {"messages": [
            ToolMessage(content="工具原文", tool_call_id="call"),
        ]}}))
        stream.consume("messages", (AIMessageChunk(id="last", content="答",
                                                   additional_kwargs={"reasoning_content": "核对"}),
                                    {"langgraph_node": "model"}))
        stream.consume("updates", {"model": {"messages": [
            AIMessage(id="last", content="答案", additional_kwargs={"reasoning_content": "核对"}),
        ]}})
        stream.consume("updates", {"model": {"messages": [
            AIMessage(id="last", content="答案", additional_kwargs={"reasoning_content": "核对"}),
        ]}})
        stream.finish()
        value = stream.snapshot()
        self.assertEqual(value["content"], "答案")
        self.assertEqual(value["reasoning"], "分析\n\n核对")
        self.assertEqual(value["steps"][0]["status"], "done")
        self.assertNotIn("工具原文", json.dumps(value, ensure_ascii=False))

    def test_update_reconciles_missing_chunk_id_and_missing_tool_ids(self):
        stream = ThinkingStream()
        stream.consume("messages", (
            AIMessageChunk(content="<think>A", id=None),
            {"langgraph_node": "model", "langgraph_step": 3},
        ))
        stream.consume("updates", {"model": {"messages": [
            AIMessage(id="provider-turn", content="<think>A</think>", tool_calls=[
                {"name": "ls", "args": {}, "id": None},
                {"name": "read_file", "args": {}, "id": None},
            ]),
        ]}})
        self.assertEqual(stream.snapshot()["reasoning"], "A")
        self.assertEqual(sorted(stream.steps), [
            "model-3-tool-0", "model-3-tool-1",
        ])
        self.assertIn("model-3", stream.completed_turns)
        self.assertIn("provider-turn", stream.completed_turns)

    def test_interrupted_thought_and_tool_failure(self):
        stream = ThinkingStream()
        stream.consume("messages", (AIMessageChunk(id="first", content="<think>未完成思考"),
                                    {"langgraph_node": "model"}))
        stream.finish(failed=True)
        self.assertEqual(stream.snapshot()["reasoning"], "未完成思考")
        self.assertEqual(stream.content, "")
        stream.consume("updates", {"model": {"messages": [AIMessage(id="tool", content="", tool_calls=[
            {"id": "call", "name": "read_file", "args": {"file_path": "/missing.txt"}},
            {"id": "pending", "name": "ls", "args": {"path": "/"}},
        ])]}})
        stream.consume("updates", {"tools": {"messages": [
            ToolMessage(tool_call_id="call", content="Error: PRIVATE", status="error"),
        ]}})
        stream.finish(failed=True)
        self.assertEqual([s["status"] for s in stream.snapshot()["steps"]], ["error", "error"])
        self.assertEqual(stream.snapshot()["steps"][1]["result"], "请求中断")
        self.assertNotIn("PRIVATE", json.dumps(stream.snapshot()))


class StoreTests(unittest.TestCase):
    def test_legacy_migration_bounded_trace_and_reload(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            with sqlite3.connect(root / "conversations.sqlite") as db:
                db.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, conversation_id TEXT, role TEXT, content TEXT)")
                db.execute("INSERT INTO messages VALUES (1,'old','assistant','旧消息')")
            db.close()
            store = ConversationStore(root)
            self.assertIsNone(store.messages("old")[0]["thinking"])
            key = store.create("chat")
            step = tool_step({"id": "x", "name": "ls", "args": {"path": "/"}})
            trace = {"reasoning": "思" * (MAX_REASONING + 100),
                     "steps": [step] * (MAX_STEPS + 5), "duration_ms": 3400}
            store.append(key, "assistant", "答案", thinking=trace)
            store.append(key, "assistant", "普通回复", thinking={"reasoning": "", "steps": []})
            store.close()
            restored = ConversationStore(root)
            try:
                value = restored.messages(key)
                self.assertEqual(len(value[0]["thinking"]["reasoning"]), MAX_REASONING)
                self.assertEqual(len(value[0]["thinking"]["steps"]), MAX_STEPS)
                self.assertEqual(value[0]["thinking"]["duration_ms"], 3400)
                self.assertIsNone(value[1]["thinking"])
                with restored.db:
                    restored.db.execute("UPDATE messages SET thinking_json='broken' WHERE id=1")
                self.assertIsNone(restored.messages("old")[0]["thinking"])
            finally:
                restored.close()
        self.assertIsNone(bounded_thinking(None))
        self.assertEqual(bounded_thinking({
            "reasoning": "有效", "steps": {"invalid": []}, "duration_ms": float("nan"),
        }), {"reasoning": "有效", "steps": [], "duration_ms": 0})

    def test_academic_tool_steps_use_chinese_labels(self):
        self.assertEqual(tool_step({"id": "1", "name": "search_literature", "args": {"query": "MPC"}})["label"], "检索文献")
        self.assertEqual(tool_step({"id": "2", "name": "verify_citation", "args": {"doi": "10.1109/5.726791"}})["label"], "核验引文")
        self.assertEqual(tool_step({"id": "3", "name": "fetch_paper_fulltext", "args": {"arxiv_id": "1706.03762"}})["label"], "读取在线全文")
        local_step = tool_step({"id": "4", "name": "read_local_pdf", "args": {"file_path": "/refs/a.pdf", "keyword": "BLEU"}})
        self.assertEqual(local_step["label"], "精读本地 PDF")
        self.assertEqual(local_step["detail"], "/refs/a.pdf · BLEU")

    def test_code_tool_steps_use_chinese_labels_and_redact_command_secrets(self):
        self.assertEqual(tool_step({"id": "1", "name": "repo_overview", "args": {}})["label"], "概览仓库结构")
        search_step = tool_step({"id": "2", "name": "code_search", "args": {"query": "make_model", "path": "src"}})
        self.assertEqual(search_step["label"], "搜索代码")
        self.assertEqual(search_step["detail"], "make_model · src")
        glob_step = tool_step({"id": "3", "name": "glob", "args": {"pattern": "**/*.html"}})
        self.assertEqual(glob_step["label"], "查找文件")
        self.assertEqual(glob_step["detail"], "**/*.html")
        self.assertEqual(tool_step({"id": "4", "name": "git_status", "args": {}})["label"], "查看 Git 状态")
        diff_step = tool_step({"id": "5", "name": "git_diff", "args": {"path": "src/app.py"}})
        self.assertEqual(diff_step["label"], "查看 Git 差异")
        self.assertEqual(diff_step["detail"], "src/app.py")
        cmd_step = tool_step({"id": "6", "name": "run_command", "args": {"command": "pytest -q api_key=sk-secret123"}})
        self.assertEqual(cmd_step["label"], "执行终端命令")
        self.assertNotIn("sk-secret123", cmd_step["detail"])


if __name__ == "__main__":
    unittest.main()
