"""Optional written answer from Claude, an OpenAI-compatible API, or local Ollama."""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request

from rag.config import (
    ANTHROPIC_API_KEY,
    ANTHROPIC_BASE_URL,
    ANTHROPIC_MODEL,
    ANTHROPIC_TIMEOUT,
    LLM_PROVIDER,
    OLLAMA_BASE_URL,
    OLLAMA_MODEL,
    OLLAMA_NUM_CTX,
    OLLAMA_TIMEOUT,
    OPENAI_API_KEY,
    OPENAI_BASE_URL,
    OPENAI_MODEL,
)
from rag.search import Hit, asks_for_features, model_declaration_terms, quoted_phrases, term_pattern
from rag.usage import Meter, Stage, token_counts

_THINK_BLOCK = re.compile(r"<think>.*?</think>\s*", re.DOTALL | re.IGNORECASE)

_QUERY_INSTRUCTIONS = (
    "You answer questions about a software repository using only the retrieved "
    "code passages. Cite file paths and line numbers from the passages. If the "
    "passages do not contain the answer, say what is missing. Do not invent "
    "files, methods, or behaviour."
)
_PHRASE_INSTRUCTIONS = (
    " The question quotes text to find. Words that appear in a passage are a match, "
    "including inside a Cucumber step pattern where a capture such as ([^']*) follows "
    "the words. Cite every matching passage with its path and line numbers, and quote "
    "the matching line. Do not say the text is missing, or that there is no exact match, "
    "when those words appear in a passage. Matching lines are listed under the question "
    "and shown to the user before your reply. Explain each listed line, including a "
    "step definition. Do not cite a different line from the same passage."
)
_MODEL_LIST_INSTRUCTIONS = (
    " The question asks which models declare a name. These passages are the model "
    "files that contain that declaration. List every model, with its class name, "
    "file path, and the declaration. A matching line is listed under the question. "
    "Cite that path and line. When one model is shown, say it is the only one. "
    "Do not add a model that is not in the passages."
)
_FEATURE_LIST_INSTRUCTIONS = (
    " The question asks for feature files. List each feature file once, with its "
    "scenario name and line numbers. Do not describe step definitions, page "
    "objects, or any file that is not a feature."
)
_TRACE_INSTRUCTIONS = (
    " These passages contain a feature file and the code that carries a step out. "
    "Answer as a numbered sequence for the feature step that is shown: the step "
    "text, the step definition that matches it, each method that definition calls, "
    "and the browser action in those methods, such as fill_in or click. Cite the "
    "path and line numbers at each stage. If a stage is not in the passages, say so "
    "and stop."
)
_DRAFT_INSTRUCTIONS = (
    " The question asks for a Cucumber feature. Quote only Gherkin lines that "
    "appear in the passages. Cite the path and line number of each quoted line. "
    "When a requested check has no Gherkin line in the passages, name that check "
    "and stop. Do not write a substitute step."
)
_TESTING_INSTRUCTIONS = (
    " The question asks how to run or debug Cucumber under features/. "
    "Cover the whole suite, a group, one scenario, and how to debug a scenario "
    "that is being written. A group is a directory, a tag, or a Cucumber profile. "
    "Quote only commands, tags, profiles, and environment variables that appear "
    "in the passages, and cite the path and line of each. When the question names "
    "a feature file, run it with bundle exec cucumber and the full path of that "
    "file from the passages, including every directory under features/. A Feature "
    "path line gives that path. Do not drop a directory, and do not write cucumber "
    "a second time. A passage that repeats it, such as bundle exec cucumber "
    "cucumber features/summary.feature, is the same command. A tag or profile uses "
    "the command shape from the passages with that name. The line number is the "
    "line shown for that Scenario, written on the full feature path. "
    "Debugging a scenario that is being written means the commands in the "
    "passages that narrow the run or show the browser: a line number on a "
    "feature file, a @wip tag or wip profile, SHOW_BROWSER, or DRIVER. Quote "
    "those when they appear. Matching lines are listed under the question. "
    "Explain each listed line and do not replace it with a different command. "
    "A profile line is quoted as written, including @wip:3 and --wip. Do not "
    "rewrite a line that says not @wip into a command that runs @wip, and do "
    "not add -p unless that exact command is one of the listed lines. Do not say "
    "debugging is missing when one of those commands is in the passages, and "
    "do not introduce byebug or pry. "
    "When the passages come from more than one repository, give each repository "
    "separately. Do not describe RSpec, Minitest, spec/, or test/, and do not "
    "quote a command that runs those. Do not invent a file:line form. The feature "
    "command is bundle exec cucumber and the Feature path, which the passages show "
    "separately. Do not invent any other command. If a part has no command in the passages, "
    "say what is missing."
)
_IMPACT_INSTRUCTIONS = (
    "You assess the impact of changing a named part of a software repository. "
    "Use only the retrieved passages. Organise the answer as: what it is, where "
    "it is defined, what references it (including tests and "
    "views), and what to retest or update if it changes. A via line is the path "
    "of calls from that passage back to the name. Cite that path with the file "
    "and line numbers. A ⇢ in a via line is a call by a name that is defined in "
    "more than one place. Describe that caller as possible, not certain. "
    "A passage of kind unresolved is a dynamic call such as "
    "send or define_method whose target is not known. Say that the chain stops "
    "there, and do not guess what it calls. Cite path and line numbers. If the "
    "evidence is thin, say so. Do not invent files or call sites."
)


class AnswerError(RuntimeError):
    pass


def language_model_configured() -> bool:
    if LLM_PROVIDER == "ollama":
        return bool(OLLAMA_MODEL)
    if LLM_PROVIDER == "openai":
        return bool(OPENAI_API_KEY)
    if LLM_PROVIDER == "anthropic":
        return bool(ANTHROPIC_API_KEY)
    raise ValueError("LLM_PROVIDER must be openai, anthropic, or ollama")


def active_model(override: str | None = None) -> str:
    if override and override.strip():
        return override.strip()
    if LLM_PROVIDER == "ollama":
        return OLLAMA_MODEL
    if LLM_PROVIDER == "anthropic":
        return ANTHROPIC_MODEL
    return OPENAI_MODEL


def configuration_hint() -> str:
    return (
        "Set LLM_PROVIDER=ollama to use a local Ollama model, "
        "set ANTHROPIC_API_KEY to use Claude, "
        "or set OPENAI_API_KEY to use a hosted model."
    )


def answer(
    question: str,
    hits: list[Hit],
    *,
    impact: bool,
    model: str | None = None,
    meter: Meter | None = None,
    draft: bool = False,
    phrases: list[str] | None = None,
    testing: bool = False,
) -> str | None:
    if not hits or not language_model_configured():
        return None
    chosen = active_model(model)
    started = time.perf_counter()
    prompt = completion = None
    try:
        if LLM_PROVIDER == "ollama":
            text, body = _complete_ollama(
                question, hits, impact=impact, model=chosen, draft=draft, phrases=phrases,
                testing=testing,
            )
        elif LLM_PROVIDER == "anthropic":
            text, body = _complete_anthropic(
                question, hits, impact=impact, model=chosen, draft=draft, phrases=phrases,
                testing=testing,
            )
        else:
            text, body = _complete_openai(
                question, hits, impact=impact, model=chosen, draft=draft, phrases=phrases,
                testing=testing,
            )
        prompt, completion = token_counts(body)
        return _with_matches(question, hits, text, phrases)
    finally:
        if meter is not None:
            meter.add(Stage(
                "Write the answer",
                time.perf_counter() - started,
                prompt_tokens=prompt,
                completion_tokens=completion,
                model=chosen,
            ))


def visible_answer(text: str) -> str:
    """Drop a reasoning trace wrapped in think tags and keep the reply."""
    cleaned = _THINK_BLOCK.sub("", text).strip()
    return cleaned


def passage_limits(num_ctx: int) -> tuple[int, int, int]:
    """How many passages fit in an Ollama context window.

    Returns max hits, characters per passage, and total passage characters.
    Code tokenises at roughly three characters per token. Two thousand tokens
    stay reserved for the instructions, the question, and the reply.
    """
    usable_tokens = max(1024, num_ctx - 2048)
    total_chars = usable_tokens * 3
    per_passage = min(2500, total_chars)
    return 8, per_passage, total_chars


def ollama_payload(
    model: str,
    question: str,
    hits: list[Hit],
    *,
    impact: bool,
    num_ctx: int,
    draft: bool = False,
    phrases: list[str] | None = None,
    testing: bool = False,
) -> dict:
    max_hits, per_passage, total_chars = passage_limits(num_ctx)
    return {
        "model": model,
        "stream": False,
        "messages": _messages(
            question,
            hits,
            impact=impact,
            max_hits=max_hits,
            per_passage=per_passage,
            total_chars=total_chars,
            draft=draft,
            phrases=phrases,
            testing=testing,
        ),
        "options": {"temperature": 0.1, "num_ctx": num_ctx, "num_predict": 1024},
    }


_ANTHROPIC_ANSWER_TOKENS = 8192
_ANTHROPIC_VERSION = "2023-06-01"


def anthropic_root() -> str:
    """Host root for the Messages API. A copied /v1 suffix is removed."""
    root = ANTHROPIC_BASE_URL.rstrip("/")
    if root.endswith("/v1"):
        root = root[:-3]
    return root


def anthropic_payload(
    model: str,
    messages: list[dict[str, str]],
    *,
    max_tokens: int,
) -> dict:
    """Messages API body. The system text sits beside the chat, not inside it."""
    system = "\n\n".join(
        item["content"] for item in messages if item.get("role") == "system" and item.get("content")
    )
    chat = [
        {"role": item["role"], "content": item["content"]}
        for item in messages
        if item.get("role") in {"user", "assistant"} and item.get("content")
    ]
    payload = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": chat,
    }
    if system:
        payload["system"] = system
    return payload


def anthropic_text(body: dict) -> str:
    """Reply text. A thinking block is left out."""
    content = body.get("content") if isinstance(body, dict) else None
    if not isinstance(content, list) or not content:
        raise AnswerError("Claude returned an unexpected response.")
    parts = [
        block["text"]
        for block in content
        if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str)
    ]
    text = visible_answer("\n".join(parts))
    if text:
        return text
    raise AnswerError("Claude returned no answer text.")


def complete_anthropic(
    model: str,
    messages: list[dict[str, str]],
    *,
    max_tokens: int,
    timeout: int,
    unreachable: str,
) -> tuple[str, dict]:
    payload = anthropic_payload(model, messages, max_tokens=max_tokens)
    request = urllib.request.Request(
        f"{anthropic_root()}/v1/messages",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "x-api-key": ANTHROPIC_API_KEY,
            "anthropic-version": _ANTHROPIC_VERSION,
            "content-type": "application/json",
        },
        method="POST",
    )
    body = _post_json(request, timeout=timeout, unreachable=unreachable)
    return anthropic_text(body), body


def _complete_anthropic(
    question: str,
    hits: list[Hit],
    *,
    impact: bool,
    model: str,
    draft: bool = False,
    phrases: list[str] | None = None,
    testing: bool = False,
) -> tuple[str, dict]:
    messages = _messages(
        question, hits, impact=impact, max_hits=12, per_passage=3500, total_chars=None,
        draft=draft, phrases=phrases, testing=testing,
    )
    return complete_anthropic(
        model,
        messages,
        max_tokens=_ANTHROPIC_ANSWER_TOKENS,
        timeout=ANTHROPIC_TIMEOUT,
        unreachable="Could not reach Claude. Check ANTHROPIC_BASE_URL",
    )


def _complete_openai(
    question: str,
    hits: list[Hit],
    *,
    impact: bool,
    model: str,
    draft: bool = False,
    phrases: list[str] | None = None,
    testing: bool = False,
) -> tuple[str, dict]:
    payload = {
        "model": model,
        "temperature": 0.1,
        "messages": _messages(
            question, hits, impact=impact, max_hits=12, per_passage=3500, total_chars=None,
            draft=draft, phrases=phrases, testing=testing,
        ),
    }
    request = urllib.request.Request(
        f"{OPENAI_BASE_URL}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {OPENAI_API_KEY}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    body = _post_json(request, timeout=90, unreachable="Language model request failed")
    try:
        text = body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise AnswerError("Language model returned an unexpected response.") from exc
    return visible_answer(text) or text.strip(), body


def _complete_ollama(
    question: str,
    hits: list[Hit],
    *,
    impact: bool,
    model: str,
    draft: bool = False,
    phrases: list[str] | None = None,
    testing: bool = False,
) -> tuple[str, dict]:
    root = OLLAMA_BASE_URL[:-3] if OLLAMA_BASE_URL.endswith("/v1") else OLLAMA_BASE_URL
    payload = ollama_payload(
        model, question, hits, impact=impact, num_ctx=OLLAMA_NUM_CTX, draft=draft,
        phrases=phrases, testing=testing,
    )
    request = urllib.request.Request(
        f"{root}/api/chat",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    body = _post_json(
        request,
        timeout=OLLAMA_TIMEOUT,
        unreachable=f"Could not reach Ollama at {root}. Start Ollama on the host and check OLLAMA_BASE_URL",
    )
    message = body.get("message") if isinstance(body, dict) else None
    text = message.get("content") if isinstance(message, dict) else None
    if not isinstance(text, str):
        raise AnswerError("Ollama returned an unexpected response.")
    cleaned = visible_answer(text)
    if cleaned:
        return cleaned, body
    raise AnswerError(
        "Ollama returned no answer text. A reasoning model can spend the request on its trace. "
        "qwen2.5-coder:32b-instruct-q5_K_M is a better fit for these questions."
    )


def _messages(
    question: str,
    hits: list[Hit],
    *,
    impact: bool,
    max_hits: int,
    per_passage: int,
    total_chars: int | None,
    draft: bool = False,
    phrases: list[str] | None = None,
    testing: bool = False,
) -> list[dict[str, str]]:
    instructions = (
        _IMPACT_INSTRUCTIONS
        if impact
        else _query_instructions(question, hits, draft=draft, testing=testing)
    )
    passages = _format_passages(hits, max_hits=max_hits, per_passage=per_passage, total_chars=total_chars)
    listed = format_matching_lines(question, hits, phrases)
    found = f"Matching lines:\n{listed}\n\n" if listed else ""
    if testing:
        feature_path: list[str] = []
        for hit in hits:
            path = hit.path.replace("\\", "/").lstrip("/")
            if path.endswith(".feature") and path not in feature_path:
                feature_path.append(path)
        if feature_path:
            found += "Feature path:\n" + "\n".join(feature_path) + "\n\n"
    return [
        {"role": "system", "content": instructions},
        {"role": "user", "content": f"Question:\n{question}\n\n{found}Retrieved passages:\n{passages}"},
    ]


def matching_lines(
    question: str,
    hits: list[Hit],
    phrases: list[str] | None = None,
) -> list[tuple[str, int, str]]:
    """Lines in the retrieved passages that contain a quoted or Gherkin step."""
    patterns = [_phrase_pattern(phrase) for phrase in _match_phrases(question, phrases)]
    if not patterns:
        return []
    found: list[tuple[str, int, str]] = []
    for hit in hits:
        for offset, line in enumerate(hit.content.splitlines()):
            if any(pattern.search(line) for pattern in patterns):
                found.append((hit.path, hit.start_line + offset, line.strip()))
    return found


def format_matching_lines(
    question: str,
    hits: list[Hit],
    phrases: list[str] | None = None,
) -> str:
    return "\n".join(
        f"{path}:{line}: {text}" for path, line, text in matching_lines(question, hits, phrases)
    )


def _with_matches(
    question: str,
    hits: list[Hit],
    text: str,
    phrases: list[str] | None = None,
) -> str:
    listed = format_matching_lines(question, hits, phrases)
    if not listed:
        return text
    return f"Matches\n{listed}\n\n{text}"


def _match_phrases(question: str, phrases: list[str] | None) -> list[str]:
    found = list(quoted_phrases(question))
    for phrase in model_declaration_terms(question):
        if phrase not in found:
            found.append(phrase)
    for phrase in phrases or []:
        cleaned = " ".join(phrase.split())
        if cleaned and cleaned not in found:
            found.append(cleaned)
    return found


def _phrase_pattern(phrase: str) -> re.Pattern[str]:
    body = term_pattern(phrase).replace(r"\m", r"\b").replace(r"\M", r"\b")
    return re.compile(body, re.IGNORECASE)


def _query_instructions(
    question: str,
    hits: list[Hit],
    *,
    draft: bool = False,
    testing: bool = False,
) -> str:
    if testing:
        return _QUERY_INSTRUCTIONS + _TESTING_INSTRUCTIONS
    if draft:
        return _QUERY_INSTRUCTIONS + _DRAFT_INSTRUCTIONS
    if model_declaration_terms(question):
        return _QUERY_INSTRUCTIONS + _MODEL_LIST_INSTRUCTIONS
    if quoted_phrases(question):
        return _QUERY_INSTRUCTIONS + _PHRASE_INSTRUCTIONS
    if asks_for_features(question):
        return _QUERY_INSTRUCTIONS + _FEATURE_LIST_INSTRUCTIONS
    paths = {hit.path for hit in hits}
    has_feature = any(path.endswith(".feature") for path in paths)
    has_runner = any(
        "step_definitions" in path or "page_objects" in path or path.endswith("generic_helpers.rb")
        for path in paths
    )
    if has_feature and has_runner:
        return _QUERY_INSTRUCTIONS + _TRACE_INSTRUCTIONS
    return _QUERY_INSTRUCTIONS


def _post_json(request: urllib.request.Request, *, timeout: int, unreachable: str) -> dict:
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        raise AnswerError(f"Language model request failed ({exc.code}): {detail}") from exc
    except urllib.error.URLError as exc:
        raise AnswerError(f"{unreachable}: {exc.reason}") from exc
    except json.JSONDecodeError as exc:
        raise AnswerError("Language model returned an unexpected response.") from exc


def _format_passages(
    hits: list[Hit],
    *,
    max_hits: int,
    per_passage: int,
    total_chars: int | None,
) -> str:
    blocks: list[str] = []
    used = 0
    for hit in hits:
        if len(blocks) >= max_hits:
            break
        body = hit.content if len(hit.content) <= per_passage else hit.content[:per_passage] + "\n..."
        symbol = f" symbol {hit.symbol}" if hit.symbol else ""
        block = f"[{len(blocks) + 1}] {hit.repo} {hit.path}:{hit.start_line}-{hit.end_line}{symbol}\n{body}"
        if total_chars is not None and blocks and used + len(block) > total_chars:
            break
        blocks.append(block)
        used += len(block)
    return "\n\n".join(blocks)
