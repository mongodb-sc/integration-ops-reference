"""Conversation memory (LangGraph graph + checkpointer), offline with a fake model."""

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver

from context_layer.conversation import Conversation


class Recorder(FakeMessagesListChatModel):
    seen: list = []

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        type(self).seen.append(list(messages))
        return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)


def make(n=20, **kw):
    Recorder.seen = []
    llm = Recorder(responses=[AIMessage(f"answer {i}") for i in range(n)])
    return Conversation(None, "x", checkpointer=InMemorySaver(), **kw), llm


def test_history_persisted_and_system_not_stored():
    conv, llm = make()
    assert conv.ask(llm, "u1", "first", system="CONTEXT A").content == "answer 0"
    conv.ask(llm, "u1", "second", system="CONTEXT B")
    sent = Recorder.seen[-1]
    assert sent[0].type == "system" and sent[0].content == "CONTEXT B"      # this turn's context only
    assert [m.content for m in sent[1:]] == ["first", "answer 0", "second"]  # history + question
    stored = conv.messages("u1")
    assert [m.type for m in stored] == ["human", "ai", "human", "ai"]
    assert all(m.type != "system" for m in stored)
    assert conv.messages("someone-else") == []


def test_history_limit_and_max_messages():
    conv, llm = make(history_limit=2, max_messages=4)
    for q in ["q1", "q2", "q3", "q4"]:
        conv.ask(llm, "u", q)
    assert [m.content for m in Recorder.seen[-1][-3:]] == ["q3", "answer 2", "q4"]   # 2 history + question
    assert [m.content for m in conv.messages("u")] == ["q3", "answer 2", "q4", "answer 3"]
    conv.clear("u")
    assert conv.count("u") == 0
