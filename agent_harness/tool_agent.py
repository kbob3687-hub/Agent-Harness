"""Run a bounded, provider-native tool loop inside an already authorized scope."""

import json
import re
from time import perf_counter

from .grounded_model import SYSTEM_PROMPT, _decode
from .model_client import ChatModel


MAX_TOOLS = 3
MAX_REQUESTS = 4
REF = re.compile(r"[A-Z]\d+#[a-z]+")
FEEDBACK_REQUEST = re.compile(
    r"请(?:帮我)?(?:登记|提交|创建)(?:一张|一个)?(?:补证|反馈|待办|工单)"
)
TOOL_PROMPT = """
初始线索和 search_docs 只给摘录。要引用条款，先用 read_clause_context 打开正文。
优先打开与问题最相关的条款。发现签发单、其他编号或明确转引时，循线打开原文。
只有找不到关键证据时才换词调用 supplement_search，同一查询不重复。缺的是用户条件时就提问。
submit_feedback 只在读过相关条款、确认缺的是正式来源时提议补证，最终状态应为 need_evidence。
用户明确要求登记补证且正文已写明当前没有执行依据时，下一步调用 submit_feedback，
用说明缺口的正文编号提出待办。保留一个调用预算给登记，勿用口头建议代替工具结果。
不得改变已锁定项目、权限、日期和快照。工具调用总共最多三次，保留足够预算读决定性条款。
最后按上述 JSON 契约返回，引用只能使用已打开的条款。"""


def _tool(name, description, field):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {field: {"type": "string"}},
                "required": [field],
                "additionalProperties": False,
            },
        },
    }


TOOLS = [
    _tool(
        "search_docs",
        "按查询检索授权范围内的条款线索。返回编号、标题和短摘录。",
        "query",
    ),
    _tool(
        "read_clause_context",
        "按确切编号阅读授权且有效的条款正文、时效及关联编号。",
        "ref",
    ),
    _tool(
        "supplement_search", "首轮缺少关键依据时，改用文档名、别名或新词补检。", "query"
    ),
    _tool(
        "submit_feedback", "用已阅读的相关条款提议补证。正式登记仍需服务端校验。", "ref"
    ),
]


class ToolCallingChatModel(ChatModel):
    def next_turn(self, trace, messages, evidence_ids, tools_enabled):
        config = {**self.config, "max_tokens": 768}
        if tools_enabled:
            # Intermediate responses carry native tool calls, not final JSON text.
            config.pop("response_format", None)
            config.update(tools=TOOLS, tool_choice="auto")
        trace.data["model_calls"] += 1
        trace.log(
            "model_input",
            attempt=trace.data["model_calls"],
            config=config,
            messages=list(messages),
            evidence_ids=sorted(evidence_ids),
        )
        started = perf_counter()
        try:
            completion = self.client.chat.completions.create(
                messages=messages, **config
            )
        except self.api_error_type as error:
            trace.log(
                "model_error",
                error=type(error).__name__,
                http_status=getattr(error, "status_code", None),
                duration_ms=round((perf_counter() - started) * 1000, 3),
            )
            return None, [], "provider_error"
        choice = next(iter(completion.choices), None)
        calls = (
            [
                call.model_dump(include={"id", "type", "function"})
                for call in (choice.message.tool_calls or [])
            ]
            if choice
            else []
        )
        content = choice.message.content if choice and not calls else None
        finish = choice.finish_reason if choice else None
        trace.log(
            "model_output",
            response_id=completion.id,
            model=completion.model,
            finish_reason=finish,
            content=content,
            tool_calls=calls,
            usage=completion.usage.model_dump(exclude_none=True)
            if completion.usage
            else None,
            duration_ms=round((perf_counter() - started) * 1000, 3),
        )
        if calls:
            return None, calls, None
        if not content or finish != "stop":
            return None, [], "incomplete_response"
        try:
            output, repaired = _decode(content)
        except json.JSONDecodeError:
            return None, [], "invalid_json"
        if repaired:
            trace.log("model_json_repair", kind="quote_known_field_names")
        if not (
            isinstance(output, dict)
            and output.get("status") in ("answer", "clarify", "need_evidence")
            and isinstance(output.get("answer"), str)
            and output["answer"].strip()
            and isinstance(output.get("citations"), list)
            and all(isinstance(ref, str) for ref in output["citations"])
        ):
            return None, [], "invalid_fields"
        return output, [], None


def run(harness, trace, context, found, rows, search, lineage, finish):
    by_ref = {row["ref"]: row for row in rows}
    read = {}
    proposed = None

    def clues(matches):
        return [
            dict(
                ref=row["ref"],
                title=harness.docs[row["doc"]]["title"],
                snippet=row["body"][:96],
                source_type=row["source_type"],
                space=row["space"],
            )
            for row in matches[:5]
        ]

    initial = clues(found)
    seen = {item["ref"] for item in initial}
    queries = {" ".join(context["question"].split()).casefold()}
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT + TOOL_PROMPT},
        {
            "role": "user",
            "content": json.dumps(
                {**context, "initial_clues": initial}, ensure_ascii=False
            ),
        },
    ]
    calls_used = 0
    asked_for_feedback = bool(FEEDBACK_REQUEST.search(context["question"]))
    feedback_reminded = False
    reason = "request_budget_exhausted"
    for request in range(MAX_REQUESTS):
        enabled = calls_used < MAX_TOOLS and request < MAX_REQUESTS - 1
        output, calls, problem = harness.model.next_turn(trace, messages, seen, enabled)
        if calls and not enabled:
            reason = "tools_disabled"
            break
        if calls:
            messages.append({"role": "assistant", "tool_calls": calls})
            for call in calls:
                fn = call["function"]
                name = fn["name"]
                raw = fn["arguments"]
                returned = set()
                try:
                    args = json.loads(raw) if len(raw) <= 1024 else None
                except json.JSONDecodeError:
                    args = None
                if calls_used >= MAX_TOOLS:
                    result = {"error": "tool_budget_exhausted"}
                    trace.log(
                        "tool_rejected",
                        tool=name,
                        call_id=call["id"],
                        reason=result["error"],
                    )
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call["id"],
                            "content": json.dumps(result),
                        }
                    )
                    continue
                calls_used += 1
                result = {"error": "invalid_arguments"}
                field = (
                    "query" if name in ("search_docs", "supplement_search") else "ref"
                )
                value = (
                    args.get(field)
                    if isinstance(args, dict) and set(args) == {field}
                    else None
                )
                if isinstance(value, str) and 0 < len(value.strip()) <= 160:
                    value = value.strip()
                    if name in ("search_docs", "supplement_search"):
                        key = " ".join(value.split()).casefold()
                        if key in queries:
                            result = {"error": "duplicate_query"}
                        else:
                            queries.add(key)
                            matches = clues(search(value))
                            result = {"clues": matches}
                            returned = {item["ref"] for item in matches}
                    elif name == "read_clause_context":
                        row = by_ref.get(value)
                        if row is None:
                            result = {"error": "not_available_in_scope"}
                        else:
                            read[value] = row
                            result = {
                                **harness._evidence(row),
                                "valid_from": row["valid_from"],
                                "valid_until": row["valid_until"],
                                "replacement_chain": lineage(row),
                                "related_refs": sorted(
                                    (set(REF.findall(row["body"])) & by_ref.keys())
                                    - {value}
                                ),
                            }
                            returned = {value}
                    elif name == "submit_feedback":
                        if value not in read or proposed is not None:
                            result = {
                                "error": "requires_read_evidence_and_one_proposal"
                            }
                        else:
                            proposed = value
                            result = {"state": "proposed", "ref": value}
                    else:
                        result = {"error": "unknown_tool"}
                trace.log(
                    "tool_step",
                    tool_index=calls_used,
                    tool=name,
                    call_id=call["id"],
                    arguments=args if args is not None else raw[:1024],
                    result=result,
                    returned_refs=sorted(returned),
                    new_refs=sorted(returned - seen),
                )
                seen.update(returned)
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": json.dumps(result, ensure_ascii=False),
                    }
                )
            continue
        if output is not None:
            if (
                asked_for_feedback
                and not feedback_reminded
                and request < MAX_REQUESTS - 2
                and calls_used < MAX_TOOLS
                and proposed is None
                and output.get("status") == "need_evidence"
                and isinstance(output.get("topic_ref"), str)
                and output["topic_ref"] in read
            ):
                feedback_reminded = True
                trace.log("feedback_requested_retry", evidence_ref=output["topic_ref"])
                messages.append(
                    {
                        "role": "user",
                        "content": f"原问题明确要求登记补证，{output['topic_ref']} 已读且尚未登记。请现在调用 submit_feedback 完成待办提议。",
                    }
                )
                continue
            verdict = finish(output, read, proposed, calls_used)
            if verdict is not None:
                return verdict
            problem = "scope_or_quote_validation_failed"
        if problem == "provider_error":
            reason = problem
            break
        trace.log("model_validation", decision="rejected", reason=problem)
        reason = problem
        messages.append(
            {"role": "user", "content": "请按 JSON 契约、仅用已阅读的证据完成回答。"}
        )
    trace.log(
        "agent_stop", reason=reason, tool_calls=calls_used, read_refs=sorted(read)
    )
    return None
