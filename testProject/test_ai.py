"""Synthetic AI protocol, storage and review tests. No external API calls."""
import test_support
import base64
import io
import json
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from PIL import Image
from src import paths
from src.web import ai_api, ai_rules


class APIFormats(unittest.TestCase):
    def test_builtin_tag_rules_cover_both_formats_and_all_stages(self):
        for clause in ("不添加署名或账号标签", "不创建或使用 artist", "优先用简短的中文名",
                       "英文名更常见", "不适合公开展示时，用英文", "一个常用标签能概括的内容只标一次",
                       "不要把含义相近但有区别的旧标签合并"):
            self.assertIn(clause, ai_rules.NAMING_RULES)
        for key, mode in ai_rules.BUILTINS.items():
            for compact in (True, False):
                prompts = ai_rules.prompts(mode, compact)
                for stage, rules in prompts.items():
                    with self.subTest(mode=key, compact=compact, stage=stage):
                        self.assertNotIn("copyright、artist", rules)
                        self.assertNotIn("角色、出处、画师", rules)
                        if stage in ("classify", "recheck", "batch_tags"):
                            self.assertIn("不使用 artist", rules)
                            self.assertIn("未分类的署名列入 uncertain", rules)
                            self.assertNotIn(ai_rules.NAMING_RULES, rules)
                        else:
                            self.assertIn(ai_rules.NAMING_RULES, rules)

    def test_result_cache_reopens_evicts_and_coalesces(self):
        from src.db import AITagCache
        def row(name):
            return [dict(name=name,category="general",action="add",reason="",target="")]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"library.db"
            disk = AITagCache(path)
            disk.max_entries = 2
            disk.put("a",row("one"))
            disk.put("b",[])
            self.assertEqual(AITagCache(path).get("a"),row("one"))
            disk.put("c",row("three"))
            self.assertIsNone(disk.get("b"))
            disk.max_bytes=1
            disk.put("a",row("oversize"))
            self.assertIsNone(disk.get("a"))
            disk.max_bytes=4096
            cache=ai_api.ai_cache.TagResults(disk)
            entered,release=threading.Event(),threading.Event()
            def slow():
                entered.set()
                release.wait(5)
                return row("reused")
            with ThreadPoolExecutor(max_workers=2) as pool:
                first=pool.submit(cache.resolve,"shared",False,slow)
                self.assertTrue(entered.wait(3))
                second=pool.submit(cache.resolve,"shared",False,lambda:self.fail("重复调用模型"))
                release.set()
                self.assertEqual(first.result(3),(row("reused"),False))
                self.assertEqual(second.result(3),(row("reused"),True))
            def fail():
                raise ValueError("无效")
            with self.assertRaisesRegex(ValueError,"无效"):
                cache.resolve("failed",False,fail)
            self.assertIsNone(disk.get("failed"))
            self.assertEqual(cache.resolve("failed",False,lambda:[]),([],False))
            self.assertEqual(AITagCache(path).get("failed"),[])

    def test_tagging_prefix_and_numbered_changes(self):
        base = dict(common=["海 鸥","长椅"], vocabulary=["长椅","临时","海 鸥"], current=["长椅","新词"],
                    current_categories={"长椅":"家具","新词":""}, categories=["家具","鸟类"],
                    tag_categories={"长椅":"家具","临时":"","海 鸥":"鸟类"})
        p1, item, rows = ai_api.tagging_input(base)
        p2, other, _ = ai_api.tagging_input(dict(base, title="另一件", current=["临时"], common=base["common"][::-1]))
        self.assertEqual(p1,p2)
        by_name = {name:number for number,name,_ in rows}
        self.assertEqual(item["current"],[by_name["长椅"],[by_name["新词"],"新词",""]])
        self.assertNotEqual(item,other)
        self.assertNotIn("临时",p1.split("Library data:\n")[1])
        self.assertEqual(p1.count("海 鸥"),1)
        amended = dict(base, current_categories={"长椅":"","新词":""})
        self.assertIn([by_name["长椅"],""],ai_api.tagging_input(amended)[1]["current"])
        result = {"add":[by_name["海 鸥"],by_name["长椅"],999,0,True],
                  "new":{"general":["蓝天"],"主题":["不能省略理由"]}}
        with patch.object(ai_api,"generate",return_value=json.dumps(result)):
            rows=ai_api.suggest({},base,None)
        self.assertEqual([(r["name"],r["category"]) for r in rows],[("海 鸥","鸟类"),("蓝天","general")])

    def test_compact_work_changes_restore_labels_and_reject_invalid_references(self):
        data=dict(common=["bicycle","自行车"],vocabulary=["bicycle","自行车","海鸥"],
                  tag_categories={"bicycle":"车","自行车":"车","海鸥":"鸟类"},
                  current=["bicycle","自行车","燕子","seagull"],current_categories={"燕子":"","seagull":""},
                  categories=["鸟类","车"])
        _,_,rows=ai_api.tagging_input(data)
        ids={name:i for i,name,_ in rows}
        reply=dict(suggestions=[["remove",ids["bicycle"],ids["自行车"],"同义"],
                                ["remove",ids["自行车"],999,"错误引用"],
                                ["add","沿海骑行","情境","海边骑车"],
                                ["alias",ids["seagull"],ids["海鸥"],"中英同义"],
                                ["add",False,"主题","无效编号"]],
                   classifications=[["鸟类",[ids["燕子"],ids["seagull"],999,False],"鸟名"]])
        with patch.object(ai_api,"generate",return_value=json.dumps(reply)):
            found=ai_api.suggest({},data,None)
        self.assertEqual([(s["action"],s["name"],s["target"]) for s in found],
                         [("remove","bicycle","自行车"),("add","沿海骑行",""),
                          ("alias","seagull","海鸥"),("move","燕子","")])

    def test_compact_text_classification_matches_literal_names(self):
        names=[f"长名称_{i}" for i in range(100)]
        data=dict(mode="tags_only", current=names, current_categories=dict.fromkeys(names,""), categories=["事物"])
        old=dict(classifications=[dict(names=names,category="事物",reason="作品名称")])
        new=dict(classifications=[["事物",[*range(1,101),1,0,101,True],"作品名称"]])
        with patch.object(ai_api,"generate",side_effect=[json.dumps(r) for r in (old,new)]) as send:
            expected=ai_api.suggest({},data,None)
            actual=ai_api.suggest({},dict(data,title="另一件"),None)
        self.assertEqual(len(actual),100)
        self.assertEqual(expected,actual)
        self.assertEqual(send.call_args_list[0].kwargs["prefix"],send.call_args_list[1].kwargs["prefix"])
        self.assertLess(len(json.dumps(new,ensure_ascii=False)),len(json.dumps(old,ensure_ascii=False)))

    def test_organization_compact_groups_and_reference_boundaries(self):
        tags={i:dict(name=f"词{i}",category_name="",aliases=[]) for i in range(1,7)}
        answer={"suggestions":[["move",[1,2,1,6,True],"花卉","花名"],["merge",[3,6],6,"同义"],
                               ["rename",4,"BLUE SKY","统一拼写"],["split",5,[["黄花","花卉"],["春天","季节"]],"独立检索"]]}
        with patch.object(ai_api,"generate",return_value=json.dumps(answer)) as send:
            result=ai_api.organize_tags({},tags,["季节","花卉"],source_ids=range(1,6))
        self.assertEqual([(p["id"],p["action"]) for p in result],[(1,"move"),(2,"move"),(3,"merge"),(4,"rename"),(5,"split")])
        self.assertEqual(result[2]["target_id"],6)
        self.assertEqual(result[3]["name"],"blue_sky")
        self.assertEqual(result[4]["parts"][1],dict(name="春天",category="季节"))
        self.assertEqual(json.loads(send.call_args.args[1].split("Input data:\n")[1])["reference_tags"],[[6,"词6"]])

    def test_organization_does_not_guess_merge_direction(self):
        tags={i:dict(name=f"词{i}",category_name="",aliases=[]) for i in (1,2,3)}
        ambiguous=["merge",[2,1],"同义"]
        valid=["merge",3,1,"同义"]
        seen=[]
        from src.db import AITagCache
        with tempfile.TemporaryDirectory() as tmp, patch.object(ai_api,"generate",side_effect=[
            json.dumps({"suggestions":[ambiguous]}),
            '{"suggestions":[["merge",3,1,"同义"],["merge',
            json.dumps({"suggestions":[ambiguous,valid]})
        ]) as generate:
            cache=ai_api.ai_cache.TagResults(AITagCache(Path(tmp)/"library.db"))
            with self.assertRaisesRegex(ValueError,"要保留的标签"):
                ai_api.organize_tags({},tags,[],cache=cache)
            with self.assertRaisesRegex(ValueError,"JSON"):
                ai_api.organize_tags({},tags,[],cache=cache)
            result=ai_api.organize_tags({"activity":lambda k,v:seen.append((k,v))},tags,[],cache=cache)
            self.assertEqual(result,[dict(action="merge",id=3,target_id=1,reason="同义")])
            self.assertTrue(any("1 条合并建议" in v for k,v in seen if k=="status"))
            self.assertEqual(ai_api.organize_tags({},tags,[],cache=cache),result)
            self.assertEqual(generate.call_count,3)

    def test_direct_provider_cache_and_economy_controls(self):
        catalogs=ai_api.ModelCatalogs()
        p=dict(format="responses",model="gpt-5.6",base="https://api.openai.com/v1",key="")
        reply={"output":[{"content":[{"type":"output_text","text":"ok"}]}]}
        with patch.object(ai_api,"request",return_value=reply) as request:
            ai_api.generate({**p,**catalogs.economical_effort(p)},"work",b"jpeg",prefix="stable")
            body=request.call_args.args[2]
            self.assertEqual(body["reasoning"],{"effort":"none"})
            self.assertEqual(body["prompt_cache_options"],{"mode":"explicit"})
            self.assertIn("prompt_cache_breakpoint",body["input"][0]["content"][0])
            self.assertNotIn("prompt_cache_breakpoint",json.dumps(body["input"][1]))
            for title in ("first","second"):
                ai_api.generate(dict(p,model="gpt-5.2"),title,prefix="stable")
            keys=[c.args[2]["prompt_cache_key"] for c in request.call_args_list[1:]]
            self.assertEqual(keys[0],keys[1])
            custom=dict(p,base="https://gateway.example.test")
            self.assertEqual(catalogs.economical_effort(custom),{})
            ai_api.generate(custom,"work",prefix="stable")
            self.assertNotIn("prompt_cache",json.dumps(request.call_args.args[2]))
            deep=dict(p,model="deepseek-v4-pro",base="https://api.deepseek.com")
            request.side_effect=[ai_api.ResponsesUnavailable("unsupported",404),{"choices":[{"message":{"content":"ok"}}]}]
            ai_api.generate({**deep,**catalogs.economical_effort(deep)},"work",prefix="stable")
            self.assertEqual(request.call_args.args[2]["thinking"],{"type":"disabled"})
            self.assertNotIn("reasoning_effort",request.call_args.args[2])

    def test_economy_uses_minimum_gemini_budget_and_respects_manual_low(self):
        catalogs=ai_api.ModelCatalogs()
        for variant, budget in (("pro",128),("flash",0),("flash-lite",0)):
            with self.subTest(variant=variant):
                p=dict(format="gemini",model="gemini-2.5-"+variant,base="https://generativelanguage.googleapis.com/v1beta",key="")
                def budget_for(options):
                    fields=ai_api.ai_reasoning.request_fields({**p,**options})
                    return fields["generationConfig"]["thinkingConfig"]["thinkingBudget"]
                self.assertEqual(budget_for(catalogs.economical_effort(p)),budget)
                self.assertEqual(budget_for(dict(effort_mode="budget",effort="low")),1024)

    def test_model_reads_shared_text_before_work_in_each_format(self):
        replies = dict(chat={"choices":[{"message":{"content":"ok"}}]},
                       responses={"output":[{"content":[{"type":"output_text","text":"ok"}]}]},
                       anthropic={"content":[{"type":"text","text":"ok"}]},
                       gemini={"candidates":[{"content":{"parts":[{"text":"ok"}]}}]},
                       ollama={"message":{"content":"ok"}})
        for fmt, reply in replies.items():
            with self.subTest(fmt=fmt), patch.object(ai_api,"request",return_value=reply) as send:
                ai_api.generate(dict(format=fmt,model="m"), "item-text", b"image", prefix="shared-text")
                body=send.call_args.args[2]
                serialized=json.dumps(body)
                self.assertLess(serialized.index("shared-text"),serialized.index("item-text"))
                self.assertLess(serialized.index("shared-text"),serialized.index("aW1hZ2U="))
                if fmt=="anthropic":
                    self.assertEqual(body["messages"][0]["content"][0]["cache_control"],{"type":"ephemeral"})

                send.reset_mock()
                ai_api.generate(dict(format=fmt,model="m"), "", prefix="rules",
                                turns=[("first", b"image"), ("second", b"other")])
                send.assert_called_once()
                body=send.call_args.args[2]
                turns=body.get("messages") or body.get("contents") or body.get("input")
                self.assertIn("first",json.dumps(turns[-2]))
                self.assertIn("second",json.dumps(turns[-1]))
                self.assertIn("aW1hZ2U=",json.dumps(turns[-2]))
                self.assertIn("b3RoZXI=",json.dumps(turns[-1]))
                self.assertEqual(json.dumps(body).count("rules"),1)

    def test_provider_usage_keeps_missing_fields_distinct_from_zero(self):
        normalize=ai_api.ai_cache.token_usage
        self.assertEqual(normalize("chat",{}),{})
        self.assertEqual(normalize("chat",{"usage":{"prompt_tokens":12,"prompt_cache_hit_tokens":0}}),
                         dict(input=12,cached=0,uncached=12))
        for fmt in ("chat","responses"):
            self.assertEqual(normalize(fmt,{"usage":{"prompt_cache_hit_tokens":77824,
                             "prompt_cache_miss_tokens":21222,"prompt_tokens_details":{"cached_tokens":0},
                             "completion_tokens":369720}}),
                             dict(input=99046,cached=77824,uncached=21222,output=369720))
        self.assertEqual(normalize("anthropic",{"usage":{"input_tokens":7,"cache_read_input_tokens":8,
                          "cache_creation_input_tokens":5,"output_tokens":9}}),
                         dict(input=20,cached=8,written=5,uncached=12,output=9))
        self.assertEqual(normalize("gemini",{"usageMetadata":{"promptTokenCount":12,"cachedContentTokenCount":4,
                          "candidatesTokenCount":6,"thoughtsTokenCount":2}}),
                         dict(input=12,cached=4,uncached=8,output=8,reasoning=2))
        self.assertEqual(normalize("ollama",{"eval_count":2}),dict(output=2))

    def test_only_successful_chat_fallback_is_remembered_for_same_connection(self):
        p=dict(format="responses", model="model", key="a", protocol_hints=ai_api.ai_cache.ProtocolHints())
        ok={"choices":[{"message":{"content":"ok"}}]}
        nope=ai_api.ResponsesUnavailable("missing",404)
        with patch.object(ai_api,"request",side_effect=[nope,ai_api.AIConnectionError("denied"),nope,ok,ok,nope,ok]) as send:
            with self.assertRaises(ai_api.AIConnectionError):
                ai_api.generate(p,"test")
            for profile in (p,p,dict(p,key="b")):
                self.assertEqual(ai_api.generate(profile,"test"),"ok")
            self.assertEqual([c.args[1] for c in send.call_args_list],
                             ["responses","chat/completions","responses","chat/completions","chat/completions","responses","chat/completions"])

    def test_compatible_messages_gateway_remembers_rejected_marker(self):
        p = dict(format="anthropic", model="demo", key="", base="https://example.test",
                 protocol_hints=ai_api.ai_cache.ProtocolHints())
        rejected=HTTPError(p["base"],400,"error",{},io.BytesIO(b'unknown field cache_control'))
        reply=b'{"content":[{"type":"text","text":"ok"}]}'
        with patch.object(ai_api,"build_opener") as opener:
            send=opener.return_value.open
            send.side_effect=[rejected,io.BytesIO(reply),io.BytesIO(reply)]
            for _ in range(2):
                self.assertEqual(ai_api.generate(p,"variable",b"sample",prefix="library"),"ok")
            blocks=[json.loads(call.args[0].data)["messages"][0]["content"] for call in send.call_args_list]
            self.assertIn("cache_control",blocks[0][0])
            del blocks[0][0]["cache_control"]
            self.assertEqual(blocks,[blocks[0]]*3)

    def test_live_review_provider_events_and_incomplete_streams(self):
        samples = {
            "responses": [
                {"type":"response.reasoning_summary_text.delta","delta":"摘要"},
                {"type":"response.output_text.delta","delta":"文字"},
                {"type":"response.completed"}],
            "chat": [
                {"choices":[{"delta":{"reasoning_content":"返回的思考","signature":"hidden"}}]},
                {"choices":[{"delta":{"content":"文字","tool_calls":[{"function":{"name":"lookup"}}]}}]},
                {"choices":[{"delta":{},"finish_reason":"stop"}]}],
            "anthropic": [
                {"type":"content_block_start","content_block":{"type":"thinking","thinking":"返回的思考","signature":"hidden"}},
                {"type":"content_block_delta","delta":{"type":"text_delta","text":"文字"}},
                {"type":"message_stop"}],
            "gemini": [
                {"candidates":[{"content":{"parts":[{"thought":True,"text":"摘要"}]}}]},
                {"candidates":[{"content":{"parts":[{"text":"文字"}]}}]},
                {"candidates":[{"finishReason":"STOP"}]}],
            "ollama": [{"message":{"content":"文字","thinking":"返回的思考"}},{"done":True}]
        }
        for fmt, events in samples.items():
            seen=[]
            profile=dict(format=fmt,model="demo",base="http://localhost:1234",key="",tag_organization=True,
                         activity=lambda k,v:seen.append((k,v)))
            def reply(records):
                payload=[json.dumps(e,ensure_ascii=False) for e in records]
                wire=''.join(e+'\n' if fmt=="ollama" else 'data: '+e+'\n\n' for e in payload)
                response=io.BytesIO(wire.encode())
                response.headers=Message()
                response.headers["Content-Type"]="application/x-ndjson" if fmt=="ollama" else "text/event-stream"
                return response
            with self.subTest(fmt=fmt), patch.object(ai_api,"build_opener") as opener:
                transport=opener.return_value.open
                transport.return_value=reply(events)
                self.assertEqual(ai_api.generate(profile,"整理"),"文字")
                request=transport.call_args.args[0]
                if fmt=="gemini": self.assertIn(":streamGenerateContent?alt=sse",request.full_url)
                else: self.assertIs(json.loads(request.data)["stream"],True)
                self.assertIn(("output","文字"),seen)
                self.assertNotIn("hidden",str(seen))
                if fmt in ("responses","gemini"):self.assertIn(("summary","摘要"),seen)
                else:self.assertIn(("reasoning","返回的思考"),seen)
                if fmt=="chat":self.assertIn(("tool","lookup"),seen)
                transport.return_value=reply(events[:-1])
                with self.assertRaisesRegex(ValueError,"完整"):
                    ai_api.generate(profile,"整理")

    def review_events(self, fmt, samples, seen):
        wire = "".join(("" if fmt == "ollama" else "data: ") + json.dumps(e) + "\n\n" for e in samples)
        return ai_api.ai_stream.read_reply(io.BytesIO(wire.encode()), fmt,
            lambda k, v: seen.append((k, v)), 100000, secret="synthetic-secret")

    @staticmethod
    def tool_details(seen):
        calls = {}
        for kind, data in seen:
            if kind == "tool_detail":
                calls.setdefault(data["key"], {}).update(data)
        return list(calls.values())

    def test_review_deepseek_chat_parallel_tools_usage_and_progress(self):
        def chunk(delta, **fields):
            return {"model":"deepseek-v4-pro", "choices":[dict(delta=delta, **fields)]}
        search = dict(index=0, id="server1", type="deepseek_web_search",
                      action=dict(type="search", queries=["角色名称"]))
        end = dict(search, status="completed", sources=[dict(title="作品表", url="https://example.test/")])
        events = [
            chunk(dict(reasoning_content="检查标签")),
            chunk({}, server_tool_event=dict(type="step_reasoning_done", step=0)),
            chunk({}, server_tool_event=dict(type="call_started", step=0, call=search)),
            chunk({}, server_tool_event=dict(type="call_completed", step=0, call=end)),
            chunk(dict(reasoning_content="归类", tool_calls=[
                dict(index=0,id="callA",function=dict(name="compare",arguments='{"a":')),
                dict(index=1,id="callB",function=dict(name="find",arguments='{"api_key":"pri'))])),
            chunk(dict(tool_calls=[
                dict(index=1,function=dict(arguments='vate","q":"风景"}')),
                dict(index=0,function=dict(arguments='2}'))])),
            chunk(dict(content='{"suggestions":[]}')),
            chunk(dict(server_tool_calls=[dict(index=0,reasoning_content="检查标签",calls=[
                dict(end,signature="never-echo")])]),finish_reason="stop"),
            {"choices":[], "usage":dict(prompt_cache_hit_tokens=120,prompt_cache_miss_tokens=40,
                completion_tokens=48,completion_tokens_details={"reasoning_tokens":32},
                server_tool_use={"tool_search":1})}]
        seen = []
        self.assertEqual(self.review_events("chat", events, seen), '{"suggestions":[]}')
        self.assertEqual("".join(v for k,v in seen if k=="reasoning"), "检查标签归类")
        self.assertEqual([v for k,v in seen if k=="model"], ["deepseek-v4-pro"])
        self.assertNotIn("private", str(seen))
        self.assertNotIn("never-echo", str(seen))
        server, first, second = self.tool_details(seen)
        self.assertEqual((server["step"],server["status"]), ("1","completed"))
        self.assertIn("作品表", server["result"])
        self.assertEqual((first["id"],json.loads(first["arguments"])), ("callA",{"a":2}))
        self.assertEqual(json.loads(second["arguments"]), {"q":"风景"})
        self.assertEqual(dict(seen)["usage"],dict(input=160,cached=120,uncached=40,output=48,reasoning=32,tool_search=1))

    def test_review_responses_deduplicates_final_thought_and_arguments(self):
        thought = {"type":"reasoning","content":[dict(type="reasoning_text",text="检查名称")],
                   "summary":[dict(type="summary_text",text="核对")],"encrypted_content":"hidden"}
        call = dict(type="function_call", name="lookup", call_id="call-1", arguments='{"name":"雪"}')
        events = [
            dict(type="response.reasoning_text.delta",output_index=0,delta="检查"),
            dict(type="response.reasoning_text.done",output_index=0,text="检查名称"),
            dict(type="response.reasoning_summary_text.delta",output_index=0,delta="核"),
            dict(type="response.output_item.done",output_index=0,item=thought),
            dict(type="response.output_item.added",output_index=1,item=dict(call,arguments="")),
            dict(type="response.function_call_arguments.delta",output_index=1,delta='{"name":'),
            dict(type="response.function_call_arguments.done",output_index=1,arguments=call["arguments"]),
            dict(type="response.output_item.done",output_index=1,item=call),
            dict(type="response.completed",response=dict(model="deepseek-flash",output=[
                thought, call, dict(type="message",content=[dict(type="output_text",text="正文")])]))]
        seen = []
        self.assertEqual(self.review_events("responses",events,seen), "正文")
        for kind, expected in (("summary","核对"),("reasoning","检查名称"),("tool","lookup")):
            self.assertEqual("".join(v for k,v in seen if k==kind),expected)
        self.assertNotIn("hidden",str(seen))
        self.assertEqual(json.loads(self.tool_details(seen)[0]["arguments"]), {"name":"雪"})

    def test_review_complete_json_activity_for_five_formats(self):
        samples = {
            "chat":dict(choices=[dict(message=dict(reasoning_content="思考",content="正文",
                server_tool_calls=[dict(index=0,reasoning_content="核对",calls=[
                    dict(type="read",action={"url":"https://example.test"},signature="hidden")])]))]),
            "responses":dict(output=[dict(type="reasoning",encrypted_content="hidden",
                content=[dict(type="reasoning_text",text="思考")]),dict(type="web_search_call",
                action={"query":"雪"}),dict(type="message",content=[dict(type="output_text",text="正文")])]),
            "anthropic":dict(content=[dict(type="redacted_thinking",data="hidden"),
                dict(type="thinking",thinking="思考",signature="hidden"),
                dict(type="tool_use",name="look",input={"value":12}),dict(type="text",text="正文")]),
            "gemini":dict(candidates=[dict(content=dict(parts=[dict(thought=True,text="思考",thoughtSignature="hidden"),
                dict(functionCall=dict(name="lookup",args={"text":"雪"})),dict(text="正文")]))]),
            "ollama":dict(message=dict(thinking="思考",content="正文",
                tool_calls=[dict(function=dict(name="look",arguments={"key1":"synthetic-secret"}))]))}
        for fmt,data in samples.items():
            with self.subTest(fmt=fmt), patch.object(ai_api,"request",return_value=data):
                seen=[]
                profile=dict(format=fmt,model="m",key="synthetic-secret",tag_organization=True,
                             activity=lambda k,v:seen.append((k,v)))
                self.assertEqual(ai_api.generate(profile,"输入"),"正文")
                self.assertNotIn("hidden",str(seen))
                self.assertNotIn("synthetic-secret",str(seen))
                self.assertIn(("summary" if fmt=="gemini" else "reasoning","思考"),seen)
                self.assertTrue(self.tool_details(seen)[0]["arguments"])
                self.assertEqual([v for k,v in seen if k=="output"],["正文"])

    def test_review_tool_only_keeps_activity_without_applying_or_executing(self):
        message = dict(content=None,tool_calls=[dict(id="id",function=dict(name="write",arguments='{"n":1}'))])
        for stream in (True, False):
            seen=[]
            with self.subTest(stream=stream), self.assertRaisesRegex(ValueError,"只返回了工具调用"):
                if stream:
                    self.review_events("chat",[dict(choices=[dict(delta=message,finish_reason="tool_calls")])],seen)
                else:
                    with patch.object(ai_api,"request",return_value=dict(choices=[dict(message=message)])) as send:
                        try:
                            ai_api.generate(dict(format="chat",model="m",activity=lambda k,v:seen.append((k,v))),"输入")
                        finally:
                            send.assert_called_once()
            self.assertEqual(self.tool_details(seen)[0]["name"],"write")
            self.assertFalse(any(k=="output" for k,v in seen))

    def test_review_split_think_tags_and_anthropic_input(self):
        seen=[]
        events=[dict(choices=[dict(delta=dict(content=v))]) for v in
                ("  <th","ink>思考</th","ink>",'{"text":"<think>"}')]
        events.append(dict(choices=[dict(finish_reason="stop")]))
        self.assertEqual(self.review_events("chat",events,seen),'{"text":"<think>"}')
        self.assertEqual([v for k,v in seen if k=="reasoning"],["思考"])
        seen=[]
        events=[
            dict(type="content_block_start",index=1,content_block=dict(type="server_tool_use",name="search",id="a")),
            dict(type="content_block_delta",index=1,delta=dict(type="input_json_delta",partial_json='{"q":')),
            dict(type="content_block_delta",index=1,delta=dict(type="input_json_delta",partial_json='"雪"}')),
            dict(type="content_block_stop",index=1),
            dict(type="content_block_start",index=2,content_block=dict(type="web_search_tool_result",
                 tool_use_id="a",content=[dict(title="雪景",encrypted_content="hidden")])),
            dict(type="content_block_delta",index=3,delta=dict(type="text_delta",text="正文")),
            dict(type="message_stop")]
        self.assertEqual(self.review_events("anthropic",events,seen),"正文")
        call,=self.tool_details(seen)
        self.assertEqual(json.loads(call["arguments"]),{"q":"雪"})
        self.assertIn("雪景",call["result"])
        self.assertNotIn("hidden",str(seen))

    def test_review_mixed_content_limits_and_interrupted_generation(self):
        message = dict(content=[dict(type="thinking",thinking="检查分类"),dict(type="text",text='{"suggestions":[]}')],
                       tool_calls=[dict(function=dict(name="lookup",arguments={"name":i})) for i in range(52)])
        seen=[]
        self.assertEqual(self.review_events("chat",[dict(choices=[dict(delta=message,finish_reason="stop")])],seen),
                         '{"suggestions":[]}')
        self.assertEqual([v for k,v in seen if k=="reasoning"],["检查分类"])
        self.assertEqual(len(self.tool_details(seen)),48)
        self.assertEqual(sum("仅展示前" in v for k,v in seen if k=="status"),1)
        for reason in ("aborted","insufficient_system_resource","content_filter"):
            with self.subTest(reason=reason):
                seen=[]
                text=dict(content='{"suggestions":[]}')
                with self.assertRaises(ValueError):
                    self.review_events("chat",[dict(choices=[dict(delta=text,finish_reason=reason)])],seen)
                self.assertIn(("finish",reason),seen)
                with patch.object(ai_api,"request",return_value=dict(choices=[dict(message=text,finish_reason=reason)])):
                    with self.assertRaises(ValueError):
                        ai_api.generate(dict(format="chat",model="demo"),"输入")

    def test_review_responses_final_text_completes_partial_deltas_once(self):
        answer='{"suggestions":[["merge",2,1,"同义"]]}'
        final={"type":"response.completed","response":{"output":[
            {"type":"message","content":[{"type":"output_text","text":answer}]}]}}
        for prefix in ("",answer[:22],answer):
            with self.subTest(prefix=prefix):
                events=[{"type":"response.output_text.delta","delta":prefix},final]
                wire="".join("data: "+json.dumps(e)+"\n\n" for e in events)
                seen=[]
                result=ai_api.ai_stream.read_reply(io.BytesIO(wire.encode()),"responses",lambda k,v:seen.append((k,v)),10000)
                self.assertEqual(result,answer)
                self.assertEqual("".join(v for k,v in seen if k=="output"),answer)

    def test_review_stream_distinguishes_output_limits_and_disconnects(self):
        cases={
            "responses":{"type":"response.incomplete","response":{"incomplete_details":{"reason":"max_output_tokens"}}},
            "chat":{"choices":[{"finish_reason":"length"}]},
            "anthropic":{"type":"message_delta","delta":{"stop_reason":"max_tokens"}},
            "gemini":{"candidates":[{"finishReason":"MAX_TOKENS"}]},
            "ollama":{"done":True,"done_reason":"length"},
        }
        for fmt,event in cases.items():
            with self.subTest(fmt=fmt):
                wire=("" if fmt=="ollama" else "data: ")+json.dumps(event)+"\n\n"
                with self.assertRaisesRegex(ValueError,"达到输出长度上限"):
                    ai_api.ai_stream.read_reply(io.BytesIO(wire.encode()),fmt,lambda *_:None,10000)
        for wire in (b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n', b'data: {"choices":['):
            with self.assertRaisesRegex(ValueError,"不完整"):
                ai_api.ai_stream.read_reply(io.BytesIO(wire),"chat",lambda *_:None,10000)
        with self.assertRaisesRegex(ValueError,"未完整|不完整") as error:
            ai_api.ai_stream.read_reply(io.BytesIO(b'data: {"type":"response.incomplete"}\n\n'),"responses",lambda *_:None,10000)
        self.assertNotIn("输出长度",str(error.exception))
        with self.assertRaisesRegex(ValueError,"接收上限"):
            ai_api.ai_stream.read_reply(io.BytesIO(b'data: {"type":"response.completed"}\n\n'),"responses",lambda *_:None,10)
        for reason,message in [("max_output_tokens","输出长度上限"),("other","不完整")]:
            reply=dict(status="incomplete",incomplete_details=dict(reason=reason),output=[])
            with patch.object(ai_api,"request",return_value=reply),self.assertRaisesRegex(ValueError,message):
                ai_api.generate(dict(format="responses",model="example"),"整理")

    def test_request_stream_usage_only_from_supported_chat_endpoints(self):
        for host in ("api.openai.com","api.deepseek.com","custom.example.test"):
            with self.subTest(host=host), patch.object(ai_api,"build_opener") as opener:
                profile=dict(format="chat",model="demo",base="https://"+host,key="",activity=lambda *_:None)
                response=io.BytesIO(b'{}')
                response.headers=Message()
                transport=opener.return_value.open
                transport.return_value=response
                ai_api.request(profile,"chat/completions",{"model":"demo"})
                options=json.loads(transport.call_args.args[0].data).get("stream_options")
                self.assertEqual(options,None if host=="custom.example.test" else {"include_usage":True})

    def test_streamed_usage_takes_final_cumulative_values(self):
        samples={
            "chat":[{"choices":[{"finish_reason":"stop"}]},
                    {"choices":[],"usage":{"prompt_tokens":10,"completion_tokens":4,"prompt_cache_hit_tokens":6}}],
            "responses":[{"type":"response.completed","response":{"usage":{"input_tokens":10,"output_tokens":4,
                          "input_tokens_details":{"cached_tokens":6}}}}],
            "anthropic":[{"type":"message_start","message":{"usage":{"input_tokens":4,"cache_read_input_tokens":6,"output_tokens":1}}},
                         {"type":"message_delta","usage":{"output_tokens":4}},{"type":"message_stop"}],
            "gemini":[{"usageMetadata":{"candidatesTokenCount":1}},{"candidates":[{"finishReason":"STOP"}],
                       "usageMetadata":{"promptTokenCount":10,"cachedContentTokenCount":6,"candidatesTokenCount":3,"thoughtsTokenCount":1}}],
            "ollama":[{"done":True,"prompt_eval_count":10,"eval_count":4}]
        }
        for fmt, events in samples.items():
            with self.subTest(fmt=fmt):
                counts={}
                wire="".join(("" if fmt=="ollama" else "data: ")+json.dumps(e)+"\n\n" for e in events)
                ai_api.ai_stream.read_reply(io.BytesIO(wire.encode()),fmt,lambda *_:None,10000,counts)
                self.assertEqual((counts["input"],counts["output"]),(10,4))
                self.assertEqual(counts.get("cached"),None if fmt=="ollama" else 6)

    def test_review_falls_back_when_service_explicitly_rejects_streaming(self):
        seen=[]
        profile=dict(format="chat",model="demo",base="http://localhost:1234",key="",tag_organization=True,
                     activity=lambda k,v:seen.append((k,v)))
        unsupported=HTTPError(profile["base"],400,"Bad request",{},io.BytesIO(b'{"error":"streaming not supported"}'))
        success=io.BytesIO(b'{"choices":[{"message":{"content":"ok","tool_calls":[{"function":{"name":"lookup"}}]}}]}')
        with patch.object(ai_api,"build_opener") as opener:
            transport=opener.return_value.open
            transport.side_effect=[unsupported,success]
            self.assertEqual(ai_api.generate(profile,"整理"),"ok")
            self.assertEqual(transport.call_count,2)
            first,second=[json.loads(call.args[0].data) for call in transport.call_args_list]
            self.assertIs(first.pop("stream"),True)
            self.assertEqual(first,second)
            self.assertIn(("tool","lookup"),seen)
            self.assertEqual(seen[-1],("output","ok"))

    def test_real_loopback_model_request_and_redirect(self):
        received = []

        class Endpoint(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                received.append((self.path, self.headers.get("Authorization")))
                if self.path == "/v1/models":
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b'{"data":[{"id":"sample-vision"}]}')
                else:
                    self.send_response(307)
                    self.send_header("Location", "/should-never-receive-key")
                    self.end_headers()

            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                received.append((self.path, request["model"]))
                if self.path == "/v1/responses":
                    self.send_error(404, "Unknown endpoint")
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"choices":[{"message":{"content":"blue"}}]}')

        server = ThreadingHTTPServer(("127.0.0.1",0), Endpoint)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            base = f"http://127.0.0.1:{server.server_port}"
            profile = dict(format="chat", base=base+"/v1", model="sample-vision", key="test-only")
            self.assertEqual(ai_api.models(profile), ["sample-vision"])
            self.assertEqual(ai_api.generate(profile, "describe", b"synthetic"), "blue")
            self.assertEqual(ai_api.generate(dict(profile,format="responses"), "describe", b"synthetic"), "blue")
            with self.assertRaisesRegex(ValueError, "307"):
                ai_api.models(dict(profile,base=base+"/redirect"))
            self.assertEqual(received,[("/v1/models","Bearer test-only"),("/v1/chat/completions","sample-vision"),
                                       ("/v1/responses","sample-vision"),("/v1/chat/completions","sample-vision"),
                                       ("/redirect/models","Bearer test-only")])
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_five_formats_at_wire_boundary(self):
        class Reply(io.BytesIO):
            pass

        for fmt, endpoint, models, answer in (
            ("chat", "chat/completions", {"data": [{"id": "v"}]}, {"choices": [{"message": {"content": "ok"}}]}),
            ("responses", "responses", {"data": [{"id": "v"}]}, {"output": [{"content": [{"type":"output_text","text":"ok"}]}]}),
            ("anthropic", "messages", {"data": [{"id": "v"}]}, {"content": [{"type":"text","text":"ok"}]}),
            ("gemini", "models/v:generateContent", {"models":[{"name":"models/v"}]}, {"candidates":[{"content":{"parts":[{"text":"ok"}]}}]}),
            ("ollama", "chat", {"models":[{"name":"v"}]}, {"message":{"content":"ok"}})
        ):
            with self.subTest(fmt=fmt), patch.object(ai_api, "build_opener") as opener:
                p = dict(base="http://localhost:6666/v1", model="v", key="synthetic", format=fmt)
                image = io.BytesIO()
                Image.new("RGB", (16, 16)).save(image, "JPEG")
                def serve(request, timeout):
                    self.assertNotIn("synthetic", request.full_url)
                    headers = {k.lower():v for k,v in request.header_items()}
                    self.assertEqual(headers.get("x-api-key") or headers.get("x-goog-api-key") or headers.get("authorization").split()[-1], "synthetic")
                    if not request.data:
                        self.assertTrue(request.full_url.endswith("/tags" if fmt=="ollama" else "/models"))
                        return Reply(json.dumps(models).encode())
                    self.assertEqual(request.full_url, p["base"] + "/" + endpoint)
                    body = json.loads(request.data)
                    if fmt=="chat": encoded=body["messages"][0]["content"][1]["image_url"]["url"].split(",")[1]
                    if fmt=="responses": encoded=body["input"][0]["content"][1]["image_url"].split(",")[1]
                    if fmt=="anthropic": encoded=body["messages"][0]["content"][0]["source"]["data"]
                    if fmt=="gemini": encoded=body["contents"][0]["parts"][1]["inlineData"]["data"]
                    if fmt=="ollama": encoded=body["messages"][0]["images"][0]
                    self.assertEqual(base64.b64decode(encoded), image.getvalue())
                    return Reply(json.dumps(answer).encode())
                opener.return_value.open.side_effect = serve
                self.assertEqual(ai_api.models(p), ["v"])
                self.assertEqual(ai_api.generate(p, "test", image.getvalue()), "ok")

    def test_model_effort_discovery_and_wire_parameters(self):
        claude = {"effort":{"low":{"supported":True}, "max":{"supported":False}},
                  "thinking":{"types":{"adaptive":{"supported":True}}}}
        cases = [
            ("responses", "custom", {"supported_reasoning_levels":[{"effort":"high"}]}, ["high"], {"reasoning":{"effort":"high"}}),
            ("chat", "custom", {"reasoning_effort":{"enum":["low"]}}, ["low"], {"reasoning_effort":"low"}),
            ("anthropic", "custom", {"capabilities":claude}, ["low"], {"thinking":{"type":"adaptive"}, "output_config":{"effort":"low"}}),
            ("gemini", "custom", {"supportedThinkingLevels":["HIGH"]}, ["high"], {"generationConfig":{"thinkingConfig":{"thinkingLevel":"HIGH"}}}),
            ("gemini", "gemini-2.5-flash", {}, ["low","medium","high"], {"generationConfig":{"thinkingConfig":{"thinkingBudget":1024}}}),
            ("ollama", "custom", {"thinking":{"values":[False, True]}}, ["@off","@on"], {"think":False}),
            ("ollama", "custom", {"thinking":{"values":["balanced","slow"]}}, ["balanced","slow"], {"think":"balanced"}),
        ]
        reply = {"choices":[{"message":{"content":"ok"}}],"output":[{"content":[{"type":"output_text","text":"ok"}]}],
                 "content":[{"type":"text","text":"ok"}],"candidates":[{"content":{"parts":[{"text":"ok"}]}}],"message":{"content":"ok"}}
        for fmt, model, row, levels, expected in cases:
            native = fmt in ("gemini", "ollama")
            catalog = {"models" if native else "data":[{("name" if native else "id"):model, **row}]}
            profile = dict(format=fmt,model=model,base="https://example.test",key="")
            cache = ai_api.ModelCatalogs()
            with self.subTest(fmt=fmt,model=model), patch.object(ai_api,"request",side_effect=[catalog,reply,reply]) as send:
                mode, found = cache.thinking(profile,cache.read(profile),model)
                self.assertEqual(found,levels)
                self.assertEqual(ai_api.generate(dict(profile,effort=found[0],effort_mode=mode),"test"),"ok")
                payload = send.call_args.args[2]
                self.assertEqual({k:payload[k] for k in expected},expected)
                ai_api.generate(profile,"test")
                self.assertFalse(expected.keys() & send.call_args.args[2].keys())

    def test_ollama_details_fetched_on_demand_and_keys_isolated(self):
        cache = ai_api.ModelCatalogs()
        profile = dict(format="ollama",base="http://localhost:11434/api",key="test")
        with patch.object(ai_api,"request",side_effect=[{"models":[{"name":"v"}]}, {"thinking":{"values":[False]}}]) as send:
            self.assertIsNone(cache.read(profile,cached_only=True))
            catalog = cache.read(profile)
            self.assertEqual(cache.thinking(profile,catalog,"v")[1],[])
            self.assertEqual(cache.thinking(profile,cache.read(profile),"v")[1],[])
            self.assertIsNone(cache.read(dict(profile,key="other"),cached_only=True))
            self.assertEqual([c.args[1] for c in send.call_args_list],["tags","show"])

    def test_catalog_follows_all_pages_and_reports_cycles(self):
        def page(profile, route):
            number = int(route.split('=')[-1]) if '?' in route else 1
            row = dict(name='models/model-'+str(number))
            if number == 1:
                row['supportedGenerationMethods'] = ['embedContent']
            result = dict(models=[row])
            if number < 19:
                result['nextPageToken'] = str(number+1)
            return result
        with patch.object(ai_api, 'request', side_effect=page):
            found = ai_api.models({'format':'gemini'})
        self.assertEqual(len(found),19)
        self.assertEqual(found[-1],'model-1')
        with patch.object(ai_api, 'request', return_value=dict(models=[],nextPageToken='repeated')):
            with self.assertRaisesRegex(ValueError,'重复'):
                ai_api.models({'format':'gemini'})

    def test_tested_catalog_survives_restart_and_rejects_stale_credentials(self):
        with tempfile.TemporaryDirectory() as root, patch.object(paths,'DATA_DIR',Path(root)):
            store = ai_api.Connections()
            draft = dict(base='https://example.test/v1',key='test-key',model='a')
            profile = store.resolve(draft)
            receipt = store.begin_catalog(profile,['a','b'])
            store.finish_probe(profile,receipt,'vision')
            with self.assertRaisesRegex(ValueError,'变化'):
                store.finish_probe(dict(profile,key='other',model='b'),receipt,'text')
            store.finish_probe(dict(profile,model='b'),receipt,'text')
            saved = store.change(dict(draft,catalog_id=receipt,model='b'))['profiles'][0]
            self.assertEqual(ai_api.Connections().public()[0]['model_tests'],{'a':'vision','b':'text'})
            active = store.resolve({'id':saved['id']})
            first, second = [store.begin_catalog(active,['b']) for _ in range(2)]
            store.finish_probe(active,second,'vision')
            store.finish_probe(active,first,'failure')
            self.assertEqual(store.public()[0]['model_tests'],{'b':'vision'})
            changed = store.change(dict(id=saved['id'],key='replaced'))['profiles'][0]
            self.assertEqual((changed['model_tests'],changed['test_status']),({},'untested'))

    def test_automatic_model_order_uses_advertised_capabilities(self):
        rows = [
            {"id":"z-unknown"}, {"id":"embedding","output_modalities":["embedding"]},
            {"id":"text","architecture":{"input_modalities":["text"],"output_modalities":["text"]}},
            {"id":"z-vision","capabilities":{"image_input":{"supported":True}}},
            {"id":"a-vision","architecture":{"input_modalities":["image","text"],"output_modalities":["text"]}},
            {"id":"z-unknown"}, {"id":"a-unknown"}, {"id":"  "}, {"id":"bad\nmodel"},
        ]
        with patch.object(ai_api,"request",return_value={"data":rows}):
            self.assertEqual(ai_api.models({"format":"responses"}),
                             ["z-vision","a-vision","z-unknown","a-unknown","embedding","text"])
        for invalid in ({"data":[]}, {"data":[{"id":None}]}, {"message":"model list unavailable"}):
            with self.subTest(invalid=invalid), patch.object(ai_api,"request",return_value=invalid):
                with self.assertRaisesRegex(ai_api.AIConnectionError,"模型目录"):
                    ai_api.models({"format":"chat"})
        with patch.object(ai_api,"request",return_value={"models":[{"model":"local-vision"}]}):
            self.assertEqual(ai_api.models({"format":"ollama"}),["local-vision"])

    def test_provider_default_names_and_existing_names(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(paths, "DATA_DIR", Path(directory)):
            store = ai_api.Connections()
            for base, provider in (
                ("https://api.openai.com/v1", "OpenAI"),
                ("https://API.DEEPSEEK.COM:443/v1", "DeepSeek"),
                ("http://[::1]:11434/v1", "Ollama"),
                ("https://example.test/path/openai.com", "example.test"),
                ("https://openai.com.example.test:8443/v1", "openai.com.example.test"),
            ):
                with self.subTest(base=base):
                    saved = store.change(dict(base=base, model="vision"))["profiles"][-1]
                    self.assertEqual((saved["name"], saved["provider"]), (provider, provider))
            custom = store.change(dict(base="https://api.openai.com/v1", model="vision",name="工作用"))
            profile_id = custom["id"]
            store.change(dict(id=profile_id, base="https://openrouter.ai/api/v1"))
            self.assertEqual(store.resolve(dict(id=profile_id))["name"], "工作用")
            store.change(dict(id=profile_id, name="   "))
            self.assertEqual(ai_api.Connections().resolve(dict(id=profile_id))["name"], "OpenRouter")

    def test_saved_credentials_and_change_of_destination(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(paths, "DATA_DIR", Path(directory)):
            store = ai_api.Connections()
            cfg = dict(name="one", model="test", key="synthetic", format="responses", base="https://example.test/v1")
            first = store.change(cfg)["id"]
            second = store.change(dict(cfg, name="two"))["id"]
            if os.name == "nt":
                self.assertNotIn("synthetic", store.path.read_text(encoding="utf-8"))
            self.assertNotIn("synthetic", json.dumps(store.public()))
            self.assertEqual(ai_api.Connections().resolve({"id": first})["key"], "synthetic")
            with self.assertRaises(ValueError):
                store.change(dict(id=first, base="https://other.test"))
            with self.assertRaises(ValueError):
                store.change(dict(cfg,base="http://example.test"))
            store.change(dict(id=first,model="v2"))
            self.assertEqual(store.resolve({"id":first})["model"], "v2")
            store.change({"id":first},delete=True)
            self.assertEqual([r["id"] for r in store.public()], [second])

    def test_responses_fallback_preserves_image_and_only_retries_protocol_mismatch(self):
        p = dict(format="responses", base="https://example.test/v1", model="vision", key="test", effort="high")
        for code, detail, fallback in (
            (404, "Cannot POST /v1/responses", True), (405,"Method not allowed",True),
            (400,"unknown endpoint",True), (501,"Not implemented",True),
            (404,"model_not_found",False), (404,"The model x does not exist",False),
            (404,"unknown_model",False), (404,"DeploymentNotFound",False), (422,"does not support /v1/responses",True),
            (400,"invalid image",False), (401,"unauthorized",False), (403,"Forbidden",False),
            (429,"quota",False), (500,"internal error",False),
        ):
            with self.subTest(code=code,detail=detail), patch.object(ai_api, "build_opener") as opener:
                error=HTTPError(p["base"]+"/responses",code,"rejected",{},io.BytesIO(detail.encode()))
                send=opener.return_value.open
                send.side_effect=[error,io.BytesIO(b'{"choices":[{"message":{"content":"blue"}}]}')]
                if fallback:
                    self.assertEqual(ai_api.generate(p,"color?",b"pixels"),"blue")
                    first, second=[call.args[0] for call in send.call_args_list]
                    self.assertEqual(first.full_url,p["base"]+"/responses")
                    self.assertEqual(second.full_url,p["base"]+"/chat/completions")
                    self.assertEqual(first.get_header("Authorization"),second.get_header("Authorization"))
                    primary=json.loads(first.data)["input"][0]["content"]
                    chat=json.loads(second.data)["messages"][0]["content"]
                    self.assertEqual(json.loads(first.data)["reasoning"],{"effort":"high"})
                    self.assertEqual(json.loads(second.data)["reasoning_effort"],"high")
                    self.assertEqual((primary[0]["text"],primary[1]["image_url"]),(chat[0]["text"],chat[1]["image_url"]["url"]))
                else:
                    with self.assertRaisesRegex(ValueError,str(code)) as caught:
                        ai_api.generate(p,"color?",b"pixels")
                    self.assertIn(detail,str(caught.exception))
                    self.assertEqual(send.call_count,1)

    def test_formats_and_test_status_follow_effective_settings(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(paths,"DATA_DIR",Path(directory)):
            store=ai_api.Connections()
            draft=dict(base="https://example.test/v1",key="",model="v",name="A")
            self.assertEqual(store.resolve(draft)["format"],"responses")
            for fmt in ("chat","unknown"):
                with self.subTest(fmt=fmt), self.assertRaises(ValueError):
                    store.change(dict(draft,format=fmt))
            profile=store.resolve(draft)
            store.record_test(profile,"success","test-1")
            entry=store.change(dict(draft,test_id="test-1"))["profiles"][0]
            self.assertEqual(entry["test_status"],"success")
            repeated=store.change(dict(draft,name="another draft",test_id="test-1"))["profiles"][-1]
            self.assertEqual(repeated["test_status"],"untested")
            saved=store.resolve({"id":entry["id"]})
            store.record_test(saved,"failure")
            self.assertEqual(ai_api.Connections().public()[0]["test_status"],"failure")
            store.change(dict(id=entry["id"],model="new"))
            store.record_test(saved,"success","stale")
            self.assertEqual(store.public()[0]["test_status"],"untested")
            other=store.change(dict(draft,name="B",key="new key",test_id="test-1"))["profiles"][-1]
            self.assertEqual(other["test_status"],"untested")
            records=[dict(draft,id=fmt,format=fmt) for fmt in ("chat","anthropic","gemini","ollama")]
            store.path.write_text(json.dumps(records),encoding="utf-8")
            for old in records:
                store.change(dict(id=old["id"],name="renamed"))
                self.assertEqual(store.resolve({"id":old["id"]})["format"],old["format"])

    def test_create_native_profiles_and_change_existing_format(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(paths, "DATA_DIR", Path(directory)):
            store = ai_api.Connections()
            for fmt in ("responses", "anthropic", "gemini", "ollama"):
                with self.subTest(fmt=fmt):
                    base = ai_api.FORMAT_PRESETS[fmt]["base"]
                    result = store.change(dict(format=fmt, base=base, model="vision", key="test-only"))
                    self.assertEqual(store.resolve(dict(id=result["id"]))["format"], fmt)
            pid = result["id"]
            saved = store.resolve(dict(id=pid))
            store.record_test(saved,"success")
            with self.assertRaisesRegex(ValueError,"重新填写密钥"):
                store.change(dict(id=pid,format="gemini"))
            self.assertEqual(store.resolve(dict(id=pid))["format"],"ollama")
            migrated = store.change(dict(id=pid,format="gemini",key="replacement"))["profiles"][-1]
            self.assertEqual((migrated["format"],migrated["test_status"]),("gemini","untested"))
            self.assertEqual(store.resolve(dict(id=pid))["key"],"replacement")
            with self.assertRaisesRegex(ValueError,"Responses"):
                store.change(dict(id=pid,format="chat",key=""))

    def test_suggestions_are_scoped_and_validated(self):
        metadata = {"current":["wrong_tag"],"vocabulary":["blue_hair"]}
        response = {"suggestions":[
            {"action":"add","name":"Long Hair","category":"general"},
            {"action":"add","name":"long_hair"},
            {"action":"add","name":"rating:g"},
            {"action":"remove","name":"absent_tag"},
            {"action":"remove","name":"wrong_tag","target":None},
            {"action":"alias","name":"青髪","target":"blue_hair"},
            {"action":"alias","name":"a","target":"missing"},
        ]}
        with patch.object(ai_api,"generate",return_value=json.dumps(response)):
            result = ai_api.suggest({}, metadata, None)
        self.assertEqual([(p["action"],p["name"]) for p in result],
                         [("add","long_hair"),("remove","wrong_tag"),("alias","青髪")])
        with patch.object(ai_api,"generate",return_value="invalid"), self.assertRaises(ValueError):
            ai_api.suggest({},metadata,None)

    def test_duplicate_removals_keep_an_attached_spelling(self):
        metadata = dict(current=["单车", "bicycle", "自行车", "山地自行车"], vocabulary=["bike", "自行车"],
                        current_categories={"自行车":"交通工具","单车":"","bicycle":"","山地自行车":"交通工具"})
        reply = dict(suggestions=[
            dict(action="alias", name="单车", target="自行车", reason="自行车的另一种说法"),
            dict(action="remove", name="bicycle", target="自行车", reason="英文写法"),
            dict(action="remove", name="自行车", reason="与另两项重复"),
            dict(action="remove", name="山地自行车", target="bike", reason="仅词表中有此名称"),
            dict(action="remove", name="bike", target="自行车"),
            dict(action="remove", name="山地自行车", target="山地自行车"),
        ], classifications=[dict(names=["单车","bicycle"], category="交通工具")])
        with patch.object(ai_api, "generate", return_value=json.dumps(reply)):
            proposals = ai_api.suggest({}, metadata, None)
        self.assertEqual([(p["action"], p["name"], p["target"]) for p in proposals],
                         [("remove","单车","自行车"), ("remove","bicycle","自行车")])

    def test_public_display_reasons_are_independent_and_use_exact_tags(self):
        dirty, other = "nsfw_(because_dirty)", "nsfw_(because_other)"
        metadata = dict(current=[], vocabulary=[dirty], tag_categories={dirty: "展示提示"}, categories=["元信息"])
        cases = [
            ({}, []),
            ({"because_dirty": "画面有明显性暗示"}, [(dirty, "展示提示", "画面有明显性暗示")]),
            ({"because_other": "简介提到血腥场景"}, [(other, "元信息", "简介提到血腥场景")]),
            ({"because_dirty": "明显性暗示", "because_other": "画面血腥"},
             [(dirty, "展示提示", "明显性暗示"), (other, "元信息", "画面血腥")]),
            ({"because_dirty": False, "because_other": " ", "unknown": "来源未说明"}, []),
        ]
        for display, expected in cases:
            reply = dict(public_display=display, suggestions=[
                dict(action="add", name=name, category="meta") for name in ("sfw", "nsfw", "nsfw_(unknown)")])
            with self.subTest(display=display), patch.object(ai_api, "generate", return_value=json.dumps(reply)) as model:
                rows = ai_api.suggest({}, metadata, None)
                self.assertEqual([(r["name"], r["category"], r["reason"]) for r in rows], expected)
                model.assert_called_once()

    def test_existing_display_marks_are_reused_and_unclassified_drafts_get_a_category(self):
        dirty, other = "nsfw_(because_dirty)", "nsfw_(because_other)"
        metadata = dict(current=[dirty, other], current_categories={dirty: "展示提示", other: ""},
                        vocabulary=[dirty], categories=["元信息"])
        reply = dict(public_display=dict(because_dirty="明确性暗示", because_other="简介提示血腥"))
        with patch.object(ai_api, "generate", return_value=json.dumps(reply)):
            rows = ai_api.suggest({}, metadata, None)
        self.assertEqual([(r["action"], r["name"], r["category"]) for r in rows], [("move", other, "元信息")])

    def test_library_categories_and_reviewable_moves(self):
        metadata = dict(current=["海鸥"], vocabulary=["海鸥", "蓝色"], categories=["鸟类", "颜色", "角色"],
                        tag_categories={"海鸥": "颜色", "蓝色": "颜色"})
        rows = [
            dict(action="add", name="tern", category="鸟类"),
            dict(action="add", name="hero", category="character", reason="标题明确写有角色名"),
            dict(action="move", name="蓝色", category="海鸟", reason="不在当前作品"),
            dict(action="move", name="缺席", category="鸟类", reason="不在样本内"),
            dict(action="move", name="海鸥", category="鸟类", reason=""),
            dict(action="move", name="海鸥", category="海鸟", reason="和同类海鸟一起整理"),
        ]
        with patch.object(ai_api, "generate", return_value=json.dumps(dict(suggestions=rows))) as model:
            result = ai_api.suggest({}, metadata, None)
        data = json.loads(model.call_args.args[1].split("Input data:\n")[1])
        self.assertIn([1, "海鸥", "颜色"], data["extra"])
        self.assertEqual(data["current"], [1])
        self.assertEqual([(v["name"], v["category"]) for v in result],
                         [("tern", "鸟类"), ("hero", "角色"), ("海鸥", "海鸟")])

    def test_browsing_tags_keep_their_categories_in_a_new_library(self):
        metadata = dict(current=[], vocabulary=[], categories=[], tag_categories={})
        rows = [
            dict(action="add", name="花束", category="general", reason="人物手持花束"),
            dict(action="add", name="墓前献花", category="情境", reason="人物将花束放到墓碑前"),
            dict(action="add", name="追思", category="主题", reason="配文写着怀念故人"),
            dict(action="add", name="石碑", category="临时猜测的分类"),
        ]
        with patch.object(ai_api, "generate", return_value=json.dumps(dict(suggestions=rows))):
            result = ai_api.suggest({}, metadata, None)
        self.assertEqual([(item["name"], item["category"]) for item in result],
                         [("花束", "general"), ("墓前献花", "情境"), ("追思", "主题"), ("石碑", "general")])

    def test_classify_draft_tags_beyond_vocabulary_and_suggestion_limit(self):
        names = [f"来源{i}" for i in range(65)]
        metadata = dict(current=names, current_categories=dict.fromkeys(names,""), vocabulary=[], categories=["事物"])
        reply = dict(classifications=[dict(names=names+["范围外"], category="事物", reason="来源明确")],
                     suggestions=[dict(name=names[0], action="add",category="事物",reason="分类"),
                                  dict(name="画框",action="add",category="装裱方式",reason="现有分类无法描述装裱")])
        with patch.object(ai_api,"generate",return_value=json.dumps(reply)) as model:
            rows=ai_api.suggest({},metadata,None)
        model.assert_called_once()
        self.assertEqual([r["name"] for r in rows if r["action"]=="move"],names)
        self.assertIn(("画框","装裱方式"),[(r["name"],r["category"]) for r in rows])

    def test_classification_has_own_limit_and_rejects_ambiguous_evidence(self):
        names = [f"item{i:02d}" for i in range(65)]
        metadata = dict(current=names, current_categories=dict.fromkeys(names, ""), categories=["鸟类","颜色","角色"],
                        vocabulary=[])
        moves = [["move",str(i),"鸟类","鸟名"] for i in range(1,66)]
        reply = dict(suggestions=moves, new={"鸟类":[f"bird{i}" for i in range(70)]})
        with patch.object(ai_api,"generate",return_value=json.dumps(reply)):
            rows=ai_api.suggest({},metadata,None)
        self.assertEqual([r["name"] for r in rows if r["action"]=="move"],names)
        self.assertEqual(sum(r["action"]=="add" for r in rows),40)
        reply = dict(classifications=[["", [1], "无效"], ["鸟类", ["1",2,3,"04",True,999]],
                                      ["颜色",[2],"重复且冲突"], ["角色",[4],""], ["未知",[5],"不确定"]],
                     uncertain=[3,"6"], suggestions=[dict(action="add",name="hero",category="character")])
        audit={}
        with patch.object(ai_api,"generate",return_value=json.dumps(reply)):
            rows=ai_api.suggest({},metadata,None,audit=audit)
        self.assertEqual([(r["name"],r["category"]) for r in rows],[(names[0],"鸟类")])
        self.assertEqual(audit["conflicts"],set(names[1:3]))
        self.assertIn(names[5],audit["uncertain"])
        self.assertGreaterEqual(audit["invalid"],6)

    def test_ai_existing_unclassified_add_does_not_guess_or_pick_first_conflict(self):
        metadata=dict(current=[],vocabulary=["A","B","C"],tag_categories={"A":"","B":"","C":""},categories=["鸟类","颜色"])
        reply=dict(suggestions=[["add","A","鸟类","鸟名"],["add","A","颜色","颜色名"],
                                dict(action="add",name="B"),dict(action="add",name="C")],
                   new={"鸟类":["C"]})
        audit={}
        with patch.object(ai_api,"generate",return_value=json.dumps(reply)):
            rows=ai_api.suggest({},metadata,None,audit=audit)
        self.assertEqual(audit["conflicts"],{"A"})
        self.assertEqual([(r["name"],r["category"]) for r in rows],[("B",""),("C","鸟类")])
        self.assertNotIn("fallback",rows[1])

    def test_tagging_presets_only_choose_known_efforts(self):
        catalogs=ai_api.ModelCatalogs()
        profile=dict(format="responses",model="gpt-5.2",base="https://api.openai.com/v1",key="")
        with patch.object(ai_api,"request",side_effect=AssertionError("unexpected network")):
            for preset, level in (("economy","low"),("balanced","medium"),("accurate","high")):
                self.assertEqual(catalogs.economical_effort(profile,preset)["effort"],level)
                self.assertEqual(catalogs.economical_effort(dict(profile,base="https://example.test"),preset),{})

    def test_organization_uses_tagging_names_and_limits_actions_to_supplied_ids(self):
        tags={2:dict(name="Sky",category_name="颜色",aliases=["天空"]),3:dict(name="blue",category_name="",aliases=[])}
        changes=[dict(id=2,action="rename",name=n,reason="命名") for n in ("rating:g","-sky","BLUE   SKY")]
        changes.extend([dict(id=4,action="move",category="场景",reason="范围外"),
                        dict(id=2,action="merge",target_id=9,reason="目标不在范围内"),
                        dict(id=3,action="move",category="general",reason="按库内分类"),
                        dict(id=2,action="delete",reason="无效操作")])
        with patch.object(ai_api,"generate",return_value=json.dumps(dict(suggestions=changes))) as model:
            result=ai_api.organize_tags({},tags,["一般"])
        self.assertIn(ai_api.NAMING_RULES,model.call_args.kwargs["prefix"])
        self.assertIsNone(model.call_args.args[2])
        self.assertEqual([(p["id"],p["action"],p.get("name") or p["category"]) for p in result],
                         [(2,"rename","blue_sky"),(3,"move","一般")])

    def test_reference_tags_are_merge_targets_only(self):
        tags={n:dict(name=name,category_name="",aliases=[]) for n,name in [(1,"gull"),(2,"海鸥")]}
        rows=[dict(id=1,action="merge",target_id=2,reason="同义词"),
              dict(id=2,action="move",category="鸟",reason="参考词")]
        with patch.object(ai_api,"generate",return_value=json.dumps(dict(suggestions=rows))):
            result=ai_api.organize_tags({},tags,[],source_ids=[1])
        self.assertEqual(result,[rows[0]])

    def test_text_organization_uses_model_output_budget_and_reports_truncation(self):
        profile=dict(format="anthropic",model="provider-model")
        tags={1:dict(name="燕鸥",category_name="",aliases=[])}
        reply=dict(content=[dict(type="text",text='{"suggestions":[]}')],stop_reason="max_tokens")
        with patch.object(ai_api,"request",side_effect=[dict(max_tokens=32768),reply]) as send:
            with self.assertRaisesRegex(ValueError,"输出长度"):
                ai_api.organize_tags(profile,tags,[])
            self.assertEqual(send.call_args.args[2]["max_tokens"],32768)
        with patch.object(ai_api,"request",side_effect=[ai_api.AIConnectionError("无模型详情"),dict(reply,stop_reason="end_turn")]):
            self.assertEqual(ai_api.organize_tags(profile,tags,[]),[])


if __name__ == "__main__":
    unittest.main()

