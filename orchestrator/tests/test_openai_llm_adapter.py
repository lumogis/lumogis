# SPDX-License-Identifier: AGPL-3.0-only
# Copyright (C) 2026 Proptagon Pty Ltd
"""LUM-974: OpenAI/Ollama adapter request shape, tool arguments, truncation, usage.

The fakes copy what the real client does: ``chat.completions.create`` returns a response
object (or an iterator of chunk objects with ``choices == []`` on the trailing usage
chunk, as measured on Ollama 0.20.3), and a failed tool argument is the provider's text,
not an exception.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import httpx
import pytest
from adapters import anthropic_llm
from adapters.openai_llm import OpenAILLM
from adapters.openai_llm import _parse_tool_arguments

OLLAMA = "http://ollama:11434/v1"
CLOUD = "https://api.openai.com/v1"
SECRET = "SECRET-TOKEN-123"


def _adapter(base_url=OLLAMA, **kw) -> OpenAILLM:
    return OpenAILLM(model="m", base_url=base_url, **kw)


class _Create:
    """Replaces ``chat.completions.create``; records kwargs and returns the next reply."""

    def __init__(self, *replies) -> None:
        self.replies = list(replies)
        self.kwargs: list[dict] = []

    def __call__(self, **kwargs):
        self.kwargs.append(kwargs)
        return self.replies.pop(0)


def _install(llm: OpenAILLM, *replies) -> _Create:
    create = _Create(*replies)
    llm._client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    return create


def _tc(id_="c1", name="search_files", arguments="{}"):
    return SimpleNamespace(id=id_, function=SimpleNamespace(name=name, arguments=arguments))


def _response(text="", tool_calls=None, finish="stop", prompt_tokens=None):
    msg = SimpleNamespace(content=text, tool_calls=tool_calls)
    usage = SimpleNamespace(prompt_tokens=prompt_tokens) if prompt_tokens is not None else None
    return SimpleNamespace(
        choices=[SimpleNamespace(message=msg, finish_reason=finish)], usage=usage
    )


def _chunk(content=None, tool_calls=None, finish=None):
    delta = SimpleNamespace(content=content, tool_calls=tool_calls)
    return SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=finish)], usage=None)


def _usage_chunk(prompt_tokens):
    return SimpleNamespace(choices=[], usage=SimpleNamespace(prompt_tokens=prompt_tokens))


def _tc_delta(index=0, id_=None, name=None, arguments=None):
    return SimpleNamespace(
        index=index, id=id_, function=SimpleNamespace(name=name, arguments=arguments)
    )


def _records(caplog, code):
    return [r.getMessage() for r in caplog.records if r.getMessage().startswith(code)]


# -- request shape ---------------------------------------------------------------------


def test_ollama_request_has_no_options() -> None:
    llm = _adapter(context_budget=8192)
    kwargs = llm._build_kwargs([{"role": "user", "content": "hi"}], None, None, 100)
    assert "extra_body" not in kwargs


@pytest.mark.parametrize("base_url", [OLLAMA, "https://api.example.com/v1"])
def test_chat_sends_temperature_when_given(base_url) -> None:
    # LUM-1063: entity extraction asks for 0.2; it must reach the request on both adapters.
    # api.openai.com is the exception: test_llm_current_models.py.
    llm = _adapter(base_url)
    create = _install(llm, _response("[]"))
    llm.chat([{"role": "user", "content": "hi"}], temperature=0.2)
    assert create.kwargs[0]["temperature"] == 0.2


@pytest.mark.parametrize("base_url", [OLLAMA, CLOUD])
def test_chat_and_stream_send_no_temperature_by_default(base_url) -> None:
    # Absent means the server's default; chat answers (chat_stream) never gain one.
    llm = _adapter(base_url)
    create = _install(llm, _response("x"), iter([_chunk("a", finish="stop")]))
    llm.chat([{"role": "user", "content": "hi"}])
    list(llm.chat_stream([{"role": "user", "content": "hi"}]))
    assert "temperature" not in create.kwargs[0]
    assert "temperature" not in create.kwargs[1]


def test_ollama_stream_requests_usage_cloud_does_not() -> None:
    ollama = _adapter()
    create = _install(ollama, iter([_chunk("a", finish="stop")]))
    list(ollama.chat_stream([{"role": "user", "content": "hi"}]))
    assert create.kwargs[0]["stream_options"] == {"include_usage": True}

    cloud = _adapter(CLOUD)
    create = _install(cloud, iter([_chunk("a", finish="stop")]))
    list(cloud.chat_stream([{"role": "user", "content": "hi"}]))
    assert "stream_options" not in create.kwargs[0]

    create = _install(ollama, _response("x"))
    ollama.chat([{"role": "user", "content": "hi"}])
    assert "stream_options" not in create.kwargs[0]


def test_timeouts() -> None:
    ollama = _adapter().__dict__["_client"].timeout
    assert ollama.read == 300.0 and ollama.connect == 10.0
    assert _adapter(CLOUD)._client.timeout == 120.0
    # A timed-out Ollama request is not resent (the SDK default would resend it twice).
    assert _adapter()._client.max_retries == 0
    assert _adapter(CLOUD)._client.max_retries > 0


def test_is_ollama_parameter() -> None:
    two_users = [{"role": "user", "content": "a"}, {"role": "user", "content": "b"}]
    ip = "http://192.168.1.20:11434/v1"
    assert (
        len(_adapter(ip, is_ollama=True)._build_kwargs(two_users, None, None, 10)["messages"]) == 2
    )
    # None keeps today's base-url test: an IP address is not Ollama, so the messages merge.
    assert len(_adapter(ip)._build_kwargs(two_users, None, None, 10)["messages"]) == 1
    llm = _adapter(ip, is_ollama=True)
    create = _install(llm, iter([_chunk("a", finish="stop")]))
    list(llm.chat_stream([{"role": "user", "content": "hi"}]))
    assert create.kwargs[0]["stream_options"] == {"include_usage": True}


# -- tool arguments ---------------------------------------------------------------------


@pytest.mark.parametrize("raw", [None, "", "   "])
def test_parse_tool_arguments_empty_is_no_arguments(raw) -> None:
    assert _parse_tool_arguments(raw) == ({}, None)


@pytest.mark.parametrize(
    ("raw", "expected_error"),
    [
        ('{"q": "x"}', None),
        (" {} ", None),
        ('{"q": ', "not valid JSON ("),
        ("[1,2]", "expected a JSON object, got list"),
        ('"s"', "expected a JSON object, got str"),
        ("3", "expected a JSON object, got int"),
        ("null", "expected a JSON object, got NoneType"),
    ],
)
def test_parse_tool_arguments(raw, expected_error) -> None:
    args, error = _parse_tool_arguments(raw)
    if expected_error is None:
        assert error is None and isinstance(args, dict)
    else:
        assert args == {} and error is not None and error.startswith(expected_error)
        assert " at char " in error if expected_error.startswith("not valid") else True


def test_nonstream_malformed_arguments_marked_and_logged(caplog) -> None:
    llm = _adapter()
    _install(llm, _response(tool_calls=[_tc(arguments='{"path": "' + SECRET)], finish="tool_calls"))
    with caplog.at_level(logging.WARNING):
        resp = llm.chat([{"role": "user", "content": "hi"}])
    (tc,) = resp.tool_calls
    assert tc.arguments == {} and tc.argument_error.startswith("not valid JSON")
    assert len(_records(caplog, "llm_tool_arguments_invalid")) == 1
    assert SECRET not in caplog.text


def test_stream_malformed_arguments_marked_and_logged(caplog) -> None:
    llm = _adapter()
    pieces = ['{"path": "', SECRET[:6], SECRET[6:]]
    chunks = [_chunk(tool_calls=[_tc_delta(0, "c1", "search_files", pieces[0])])]
    chunks += [_chunk(tool_calls=[_tc_delta(0, arguments=p)]) for p in pieces[1:]]
    chunks.append(_chunk(finish="tool_calls"))
    _install(llm, iter(chunks))
    with caplog.at_level(logging.WARNING):
        events = list(llm.chat_stream([{"role": "user", "content": "hi"}]))
    assert [e.type for e in events] == ["tool_call", "end"]
    assert events[0].tool_call.argument_error.startswith("not valid JSON")
    assert events[1].stop_reason == "tool_calls"
    assert len(_records(caplog, "llm_tool_arguments_invalid")) == 1
    assert SECRET not in caplog.text


def test_stream_good_arguments_unchanged(caplog) -> None:
    llm = _adapter()
    chunks = [
        _chunk(tool_calls=[_tc_delta(0, "c1", "search_files", '{"que')]),
        _chunk(tool_calls=[_tc_delta(0, arguments='ry": "x"}')]),
        _chunk(finish="tool_calls"),
    ]
    _install(llm, iter(chunks))
    with caplog.at_level(logging.WARNING):
        events = list(llm.chat_stream([{"role": "user", "content": "hi"}]))
    assert events[0].tool_call.arguments == {"query": "x"}
    assert events[0].tool_call.argument_error is None
    assert _records(caplog, "llm_") == []


# -- stop reasons ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("finish", "expected"),
    [
        ("stop", "stop"),
        ("tool_calls", "tool_calls"),
        (None, "stop"),
        ("content_filter", "stop"),
        ("length", "length"),
    ],
)
def test_stop_reason_mapping(finish, expected) -> None:
    llm = _adapter(CLOUD)
    _install(llm, _response("x", finish=finish))
    assert llm.chat([{"role": "user", "content": "hi"}]).stop_reason == expected


def test_length_maps_nonstream_and_stream(caplog) -> None:
    llm = _adapter(CLOUD)
    _install(llm, _response("half an ans", finish="length"))
    with caplog.at_level(logging.WARNING):
        resp = llm.chat([{"role": "user", "content": "hi"}])
    assert (resp.text, resp.stop_reason) == ("half an ans", "length")
    assert len(_records(caplog, "llm_output_truncated")) == 1

    caplog.clear()
    _install(llm, iter([_chunk("half"), _chunk(" an ans", finish="length")]))
    with caplog.at_level(logging.WARNING):
        events = list(llm.chat_stream([{"role": "user", "content": "hi"}]))
    assert "".join(e.content for e in events if e.type == "text") == "half an ans"
    assert events[-1].stop_reason == "length"
    assert len(_records(caplog, "llm_output_truncated")) == 1


# -- Ollama prompt shortfall -----------------------------------------------------------

_LONG = [{"role": "user", "content": "word " * 6000}]  # ~7,500 estimated tokens


def test_ollama_prompt_shortfall_nonstream(caplog) -> None:
    llm = _adapter()
    _install(llm, _response("x", prompt_tokens=26))
    with caplog.at_level(logging.WARNING):
        llm.chat(_LONG)
    (msg,) = _records(caplog, "llm_prompt_truncated")
    assert "prompt_tokens=26" in msg and "sent_estimate=" in msg

    caplog.clear()
    _install(llm, _response("x", prompt_tokens=7458))
    with caplog.at_level(logging.WARNING):
        llm.chat(_LONG)
    assert _records(caplog, "llm_prompt_truncated") == []


def test_ollama_prompt_shortfall_stream_reads_trailing_usage(caplog) -> None:
    llm = _adapter()
    _install(llm, iter([_chunk("hi"), _chunk(finish="stop"), _usage_chunk(26)]))
    with caplog.at_level(logging.WARNING):
        events = list(llm.chat_stream(_LONG))
    assert [e.type for e in events] == ["text", "end"]
    assert len(_records(caplog, "llm_prompt_truncated")) == 1


def test_cloud_stream_ends_on_the_finish_chunk() -> None:
    consumed: list[str] = []

    def chunks():
        for name, c in (
            ("text", _chunk("hi")),
            ("finish", _chunk(finish="stop")),
            ("usage", _usage_chunk(1)),
        ):
            consumed.append(name)
            yield c

    llm = _adapter(CLOUD)
    _install(llm, chunks())
    events = list(llm.chat_stream(_LONG))
    assert [e.type for e in events] == ["text", "end"]
    assert consumed == ["text", "finish"]  # the usage chunk was never read


def test_stream_without_usage_chunk_is_fine(caplog) -> None:
    llm = _adapter()
    _install(llm, iter([_chunk("hi"), _chunk(finish="stop")]))
    with caplog.at_level(logging.WARNING):
        events = list(llm.chat_stream(_LONG))
    assert [e.type for e in events] == ["text", "end"]
    assert _records(caplog, "llm_prompt_truncated") == []


def test_cloud_never_checks_shortfall(caplog) -> None:
    llm = _adapter(CLOUD)
    _install(llm, _response("x", prompt_tokens=1))
    with caplog.at_level(logging.WARNING):
        llm.chat(_LONG)
    assert _records(caplog, "llm_prompt_truncated") == []


def test_event_order_text_tools_end() -> None:
    llm = _adapter()
    chunks = [
        _chunk("a"),
        _chunk(tool_calls=[_tc_delta(0, "c1", "search_files", "{}")]),
        _chunk("b"),
        _chunk(finish="tool_calls"),
        _usage_chunk(10),
    ]
    _install(llm, iter(chunks))
    types = [e.type for e in llm.chat_stream([{"role": "user", "content": "hi"}])]
    assert types == ["text", "text", "tool_call", "end"]


def _raising(items, exc):
    def gen():
        yield from items
        raise exc

    return gen()


def test_stream_transport_error_after_finish_keeps_answer() -> None:
    llm = _adapter()
    _install(llm, _raising([_chunk("hi"), _chunk(finish="stop")], httpx.ReadError("reset")))
    events = list(llm.chat_stream([{"role": "user", "content": "hi"}]))
    assert [e.type for e in events] == ["text", "end"]


def test_stream_errors_before_finish_or_of_other_kinds_propagate() -> None:
    llm = _adapter()
    _install(llm, _raising([_chunk("hi")], httpx.ReadError("reset")))
    with pytest.raises(httpx.ReadError):
        list(llm.chat_stream([{"role": "user", "content": "hi"}]))
    _install(llm, _raising([_chunk("hi"), _chunk(finish="stop")], ValueError("boom")))
    with pytest.raises(ValueError):
        list(llm.chat_stream([{"role": "user", "content": "hi"}]))


# -- stream close (LUM-1041) ------------------------------------------------------------


class _ClosingStream:
    """The SDK's ``Stream``: iterable, and ``close()`` shuts the HTTP response."""

    def __init__(self, chunks) -> None:
        self._it = iter(chunks)
        self.close_calls = 0

    def __iter__(self):
        return self

    def __next__(self):
        return next(self._it)

    def close(self) -> None:
        self.close_calls += 1


def test_chat_stream_closes_sdk_stream_on_generator_close() -> None:
    llm = _adapter(CLOUD)
    stream = _ClosingStream([_chunk("Hello there, this is long enough"), _chunk(" more")])
    _install(llm, stream)
    gen = llm.chat_stream([{"role": "user", "content": "hi"}])
    first = next(gen)
    assert first.type == "text"
    assert stream.close_calls == 0
    gen.close()
    assert stream.close_calls == 1


def test_chat_stream_closes_sdk_stream_on_normal_end() -> None:
    for base in (OLLAMA, CLOUD):
        llm = _adapter(base)
        stream = _ClosingStream([_chunk("a", finish="stop")])
        _install(llm, stream)
        events = list(llm.chat_stream([{"role": "user", "content": "hi"}]))
        assert events[-1].type == "end"
        assert stream.close_calls == 1


def test_chat_stream_closes_sdk_stream_when_it_raises() -> None:
    llm = _adapter()

    class _Raising(_ClosingStream):
        def __next__(self):
            raise httpx.ReadError("reset")

    stream = _Raising([])
    _install(llm, stream)
    with pytest.raises(httpx.ReadError):
        list(llm.chat_stream([{"role": "user", "content": "hi"}]))
    assert stream.close_calls == 1


# -- Anthropic -------------------------------------------------------------------------


def _anthropic_response(stop_reason, blocks=()):
    return SimpleNamespace(content=list(blocks), stop_reason=stop_reason)


def test_anthropic_max_tokens_maps_to_length() -> None:
    parse = anthropic_llm.AnthropicLLM._parse_response
    assert parse(_anthropic_response("max_tokens")).stop_reason == "length"
    assert parse(_anthropic_response("tool_use")).stop_reason == "tool_calls"
    assert parse(_anthropic_response("end_turn")).stop_reason == "stop"


def test_anthropic_stream_cut_tool_call_ends_length(caplog) -> None:
    block = SimpleNamespace(type="tool_use", id="t1", name="search_files", input={"path": "/etc"})

    class _Stream:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def __iter__(self):
            yield SimpleNamespace(type="content_block_stop", content_block=block)

        def get_final_message(self):
            return SimpleNamespace(stop_reason="max_tokens")

    llm = anthropic_llm.AnthropicLLM(model="claude-x", api_key="k")
    llm._client = SimpleNamespace(messages=SimpleNamespace(stream=lambda **kw: _Stream()))
    with caplog.at_level(logging.WARNING):
        events = list(llm.chat_stream([{"role": "user", "content": "hi"}]))
    assert [e.type for e in events] == ["tool_call", "end"]
    assert events[-1].stop_reason == "length"
    assert len(_records(caplog, "llm_output_truncated")) == 1
